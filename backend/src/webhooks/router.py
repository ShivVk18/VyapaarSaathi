from collections.abc import Callable
from contextlib import AbstractContextManager
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlmodel import Session

from src.core.database import get_session, get_session_factory
from src.webhooks import service
from src.webhooks.base import WebhookError
from src.webhooks.rate_limit import enforce_webhook_rate_limit
from src.webhooks.registry import get_provider


router = APIRouter(
    prefix="/webhooks",
    tags=["Webhooks"],
)

MAX_BODY_BYTES = 256 * 1024


@router.post(
    "/{provider}/{distributor_id}",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(enforce_webhook_rate_limit)],
    responses={
        200: {"description": "Duplicate delivery; already accepted"},
        401: {"description": "Signature missing or invalid"},
        404: {"description": "Unknown provider or distributor"},
        413: {"description": "Body too large"},
        429: {"description": "Rate limit exceeded"},
        422: {"description": "Payload is not a valid event"},
        503: {"description": "Provider secret not configured"},
    },
)
async def receive_webhook(
    provider: str,
    distributor_id: UUID,
    request: Request,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    session_factory: Callable[[], AbstractContextManager[Session]] = Depends(get_session_factory),
):
    """
    Authenticate, validate and store the event, then acknowledge. Business
    processing runs after the response. Safe to retry: a repeated event id
    is acknowledged with 200 and not processed twice.

    Authentication is the provider's signature only; no tenant headers.
    """
    adapter = get_provider(provider)
    if adapter is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown webhook provider")

    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Body too large")

    try:
        adapter.verify_signature(request.headers, body)
        event = adapter.parse(body)
    except WebhookError as exc:
        raise HTTPException(
            exc.status_code, detail={"code": exc.code, "message": exc.message}
        ) from None

    result = await run_in_threadpool(service.ingest, session, distributor_id, adapter.name, event)

    if result.should_process:
        background_tasks.add_task(
            service.process_event_in_background, session_factory, result.event_id
        )

    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED if result.created else status.HTTP_200_OK,
        content={
            "status": "accepted" if result.created else "duplicate",
            "event_id": str(result.event_id),
        },
        background=background_tasks,
    )
