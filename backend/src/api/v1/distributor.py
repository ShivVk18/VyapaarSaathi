"""
The caller's own distributor: profile, setup progress and WhatsApp channel.
Distributors are created by sign-up (POST /auth/register) or with the operator
CLI (python -m src.cli create-distributor).

Previously this router was unauthenticated: it listed every tenant and
accepted the full table model on creation (client-chosen id, is_active,
timestamps). Every route is now scoped to the authenticated user's
distributor.
"""

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlmodel import Session

from src.core.config import settings
from src.core.database import get_session
from src.core.permissions import P
from src.core.request_context import Actor
from src.core.security import get_actor, get_current_distributor, require_permissions
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.schemas.distributor import (
    DistributorRead,
    DistributorUpdate,
    OnboardingRead,
    OnboardingStepUpdate,
    UnknownSenderRead,
    WhatsAppChannelRead,
    WhatsAppConnectionRequest,
)
from src.services import onboarding_service, whatsapp_channel_service
from src.services.audit_service import audit, changes, snapshot
from src.services.exceptions import NotFoundError


router = APIRouter(prefix="/distributors", tags=["Distributors"])

READ = [Depends(require_permissions(P.DISTRIBUTOR_READ))]
MANAGE = [Depends(require_permissions(P.DISTRIBUTOR_MANAGE))]
EDITABLE = ("name", "business_name", "email", "address", "city", "state", "gstin", "default_credit_limit")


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


# --- setup wizard -------------------------------------------------------------------------

@router.get("/me/onboarding", response_model=OnboardingRead, dependencies=READ)
def get_onboarding(distributor: Distributor = Depends(get_current_distributor),
                   session: Session = Depends(get_session)):
    return vars(onboarding_service.progress(session, distributor))


@router.put("/me/onboarding", response_model=OnboardingRead, dependencies=MANAGE)
def save_onboarding_step(body: OnboardingStepUpdate, distributor: Distributor = Depends(get_current_distributor),
                         session: Session = Depends(get_session)):
    """Remember the step to resume at. A completed setup stays completed."""
    return vars(onboarding_service.progress(
        session, onboarding_service.save_step(session, distributor.id, body.step)))


@router.post("/me/onboarding/complete", response_model=OnboardingRead, dependencies=MANAGE)
def complete_onboarding(distributor: Distributor = Depends(get_current_distributor),
                        actor: Actor = Depends(get_actor), session: Session = Depends(get_session)):
    """409 ONBOARDING_INCOMPLETE, with what is `missing`, until there is a product, stock and a retailer."""
    return vars(onboarding_service.progress(
        session, onboarding_service.complete(session, distributor.id, actor=actor)))


# --- WhatsApp channel -----------------------------------------------------------------------

def _channel(session: Session, distributor_id: UUID) -> dict:
    return {**vars(whatsapp_channel_service.view(session, distributor_id)), "sending": settings.MESSAGING_PROVIDER}


@router.get("/me/whatsapp", response_model=WhatsAppChannelRead, dependencies=READ)
def get_whatsapp(distributor: Distributor = Depends(get_current_distributor),
                 session: Session = Depends(get_session)):
    return _channel(session, distributor.id)


@router.post("/me/whatsapp/request", response_model=WhatsAppChannelRead, dependencies=MANAGE)
def request_whatsapp(body: WhatsAppConnectionRequest, distributor: Distributor = Depends(get_current_distributor),
                     actor: Actor = Depends(get_actor), session: Session = Depends(get_session)):
    """Ask for the number to be connected. An administrator links it (python -m src.cli connect-whatsapp)."""
    whatsapp_channel_service.request_connection(session, distributor.id, body.phone, actor=actor)
    return _channel(session, distributor.id)


@router.post("/me/whatsapp/disconnect", response_model=WhatsAppChannelRead, dependencies=MANAGE)
def disconnect_whatsapp(distributor: Distributor = Depends(get_current_distributor),
                        actor: Actor = Depends(get_actor), session: Session = Depends(get_session)):
    whatsapp_channel_service.disconnect(session, distributor.id, actor=actor)
    return _channel(session, distributor.id)


@router.get("/me/whatsapp/unknown-senders", response_model=list[UnknownSenderRead],
            dependencies=[Depends(require_permissions(P.RETAILERS_READ))])
def list_unknown_senders(distributor: Distributor = Depends(get_current_distributor),
                         session: Session = Depends(get_session)):
    """Numbers that wrote in the last 30 days and are not a retailer yet. Their messages created nothing."""
    return [vars(s) for s in whatsapp_channel_service.unknown_senders(session, distributor.id)]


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
