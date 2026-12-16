from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlmodel import Session, select

from src.core.database import get_session
from src.core.permissions import P
from src.core.security import get_current_active_user, get_current_distributor, require_permissions
from src.models.approval import Approval, ApprovalStatus
from src.models.distributor import Distributor
from src.models.user import User
from src.schemas.approval import ApprovalCreate, ApprovalRead
from src.services import approval_service
from src.services.exceptions import NotFoundError


router = APIRouter(
    prefix="/approvals",
    tags=["Approvals"],
)


@router.post("/", response_model=ApprovalRead, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permissions(P.APPROVALS_REQUEST))])
def request_approval(
    approval_in: ApprovalCreate,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """Moves a RECEIVED order to PENDING_APPROVAL. Any user of the distributor."""
    return approval_service.request_approval(
        session,
        user.distributor_id,
        order_id=approval_in.order_id,
        user=user,
        reason=approval_in.reason,
    )


@router.get("/", response_model=list[ApprovalRead], dependencies=[Depends(require_permissions(P.APPROVALS_READ))])
def list_approvals(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    status_filter: ApprovalStatus | None = Query(
        default=ApprovalStatus.PENDING,
        alias="status",
        description="Defaults to PENDING",
    ),
    order_id: UUID | None = Query(default=None),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    statement = select(Approval).where(Approval.distributor_id == distributor.id)

    if status_filter is not None:
        statement = statement.where(Approval.status == status_filter)
    if order_id is not None:
        statement = statement.where(Approval.order_id == order_id)

    statement = (
        statement.order_by(Approval.created_at, Approval.id)
        .offset(skip)
        .limit(limit)
    )
    return session.exec(statement).all()


@router.get("/{approval_id}", response_model=ApprovalRead, dependencies=[Depends(require_permissions(P.APPROVALS_READ))])
def get_approval(
    approval_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    approval = session.exec(
        select(Approval).where(
            Approval.id == approval_id,
            Approval.distributor_id == distributor.id,
        )
    ).first()
    if not approval:
        raise NotFoundError("APPROVAL_NOT_FOUND", "Approval not found")
    return approval


@router.post("/{approval_id}/approve", response_model=ApprovalRead, dependencies=[Depends(require_permissions(P.APPROVALS_DECIDE))])
def approve(
    approval_id: UUID,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """
    OWNER only. Confirms the order in the same transaction, skipping the
    credit-limit check; stock is still verified and reserved.
    """
    return approval_service.approve(session, user.distributor_id, approval_id, user=user)


@router.post("/{approval_id}/reject", response_model=ApprovalRead, dependencies=[Depends(require_permissions(P.APPROVALS_DECIDE))])
def reject(
    approval_id: UUID,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """OWNER only. The order becomes REJECTED."""
    return approval_service.reject(session, user.distributor_id, approval_id, user=user)
