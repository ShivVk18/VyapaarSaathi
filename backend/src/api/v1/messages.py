from uuid import UUID

from fastapi import APIRouter, Depends
from sqlmodel import Session

from src.core.database import get_session
from src.core.permissions import P
from src.core.security import get_current_distributor, require_permissions
from src.models.distributor import Distributor
from src.schemas.message import MessageRead
from src.services import message_service


router = APIRouter(
    prefix="/messages",
    tags=["Messages"],
)


# Messages are created under /conversations/{id}/messages and are never
# edited or deleted through the API.
@router.get("/{message_id}", response_model=MessageRead, dependencies=[Depends(require_permissions(P.CONVERSATIONS_READ))])
def get_message(
    message_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    return message_service.get_message(session, distributor.id, message_id)
