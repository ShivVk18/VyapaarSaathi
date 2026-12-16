"""
The caller's own distributor. Distributors are created by operators with the
CLI (python -m src.cli create-distributor), not over HTTP.

Previously this router was unauthenticated: it listed every tenant and
accepted the full table model on creation (client-chosen id, is_active,
timestamps). Every route is now scoped to the authenticated user's
distributor.
"""

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlmodel import Session

from src.core.database import get_session
from src.core.permissions import P
from src.core.request_context import Actor
from src.core.security import get_actor, get_current_distributor, require_permissions
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.schemas.distributor import DistributorRead, DistributorUpdate
from src.services.audit_service import audit, changes, snapshot
from src.services.exceptions import NotFoundError


router = APIRouter(prefix="/distributors", tags=["Distributors"])

READ = [Depends(require_permissions(P.DISTRIBUTOR_READ))]
EDITABLE = ("name", "business_name", "email")


@router.get("/me", response_model=DistributorRead, dependencies=READ)
def get_my_distributor(distributor: Distributor = Depends(get_current_distributor)):
    return distributor


@router.patch(
    "/me",
    response_model=DistributorRead,
    dependencies=[Depends(require_permissions(P.DISTRIBUTOR_MANAGE))],
)
def update_my_distributor(
    body: DistributorUpdate,
    distributor: Distributor = Depends(get_current_distributor),
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    updates = body.model_dump(exclude_unset=True)
    before = snapshot(distributor, EDITABLE)
    distributor.sqlmodel_update(updates)
    old_values, new_values = changes(before, snapshot(distributor, EDITABLE))
    if new_values:
        distributor.updated_at = utc_now()
        session.add(distributor)
        audit(session, actor, distributor.id, "distributor.updated", "distributor", distributor.id,
              old_values=old_values, new_values=new_values)
        session.commit()
        session.refresh(distributor)
    return distributor


@router.get("/", response_model=list[DistributorRead], dependencies=READ)
def list_distributors(distributor: Distributor = Depends(get_current_distributor)):
    """Kept for compatibility: returns only the caller's own distributor."""
    return [distributor]


@router.get("/{distributor_id}", response_model=DistributorRead, dependencies=READ)
def get_distributor(
    distributor_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
):
    """404 for any distributor other than the caller's, to avoid leaking existence."""
    if distributor_id != distributor.id:
        raise NotFoundError("DISTRIBUTOR_NOT_FOUND", "Distributor not found")
    return distributor
