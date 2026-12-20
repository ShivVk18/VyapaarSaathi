from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from src.services.exceptions import (
    AuthenticationError,
    ConflictError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
    ServiceError,
    UpstreamError,
)


def commit_or_409(session: Session, conflicts: dict[str, str]) -> None:
    """
    Commit the session. If a unique constraint named in `conflicts` is
    violated, roll back and raise 409 with the mapped message. Any other
    integrity error is rolled back and re-raised.
    """
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        for constraint_name, detail in conflicts.items():
            if constraint_name in str(exc.orig):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=detail,
                ) from exc
        raise


SERVICE_ERROR_STATUS: dict[type[ServiceError], int] = {
    NotFoundError: status.HTTP_404_NOT_FOUND,
    InvalidInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ConflictError: status.HTTP_409_CONFLICT,
    PermissionDeniedError: status.HTTP_403_FORBIDDEN,
    AuthenticationError: status.HTTP_401_UNAUTHORIZED,
    UpstreamError: status.HTTP_502_BAD_GATEWAY,
}


async def service_error_handler(request: Request, exc: ServiceError) -> JSONResponse:
    """
    Turn a business-rule error from a service into an HTTP response:
    {"detail": {"code": ..., "message": ..., **details}}.
    """
    status_code = next(
        (code for cls, code in SERVICE_ERROR_STATUS.items() if isinstance(exc, cls)),
        status.HTTP_400_BAD_REQUEST,
    )
    headers = {"WWW-Authenticate": "Bearer"} if status_code == status.HTTP_401_UNAUTHORIZED else None
    return JSONResponse(
        status_code=status_code,
        content={"detail": {"code": exc.code, "message": exc.message, **exc.details}},
        headers=headers,
    )
