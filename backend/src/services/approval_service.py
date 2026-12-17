"""
Approval requests for orders that cannot be confirmed normally (typically
because they exceed the retailer's credit limit).

- Any active user of the distributor may request approval for a RECEIVED order.
- Only users with approvals:decide (OWNER) may approve or reject.
- Approving confirms the order in the same transaction, skipping only the
  credit-limit check; stock is still verified and reserved.
"""

from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.core.database import atomic
from src.core.request_context import Actor
from src.models.approval import Approval, ApprovalStatus
from src.models.base import utc_now
from src.models.order import Order, OrderStatus
from src.models.order_item import OrderItem
from src.core.permissions import Permission, has_permission
from src.models.user import User
from src.services.exceptions import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
)
from src.services.audit_service import audit
from src.services.event_service import record_domain_event
from src.services.order_service import set_status, lock_order, reserve_and_confirm


def _require_decider(user: User) -> None:
    # Also enforced by the router; repeated here so the service is safe to call directly.
    if not has_permission(user, Permission.APPROVALS_DECIDE):
        raise PermissionDeniedError(
            "PERMISSION_DENIED", "You do not have permission to approve or reject orders",
            required_permissions=[Permission.APPROVALS_DECIDE.value],
        )


def _get_approval(session: Session, distributor_id: UUID, approval_id: UUID, *, lock: bool = False) -> Approval:
    statement = select(Approval).where(
        Approval.id == approval_id,
        Approval.distributor_id == distributor_id,
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    approval = session.exec(statement).first()
    if not approval:
        raise NotFoundError("APPROVAL_NOT_FOUND", "Approval not found")
    return approval


def request_approval(
    session: Session,
    distributor_id: UUID,
    *,
    order_id: UUID,
    user: User,
    reason: str,
    reason_code: str | None = None,
) -> Approval:
    """
    RECEIVED -> PENDING_APPROVAL. `reason_code` classifies the request for
    notifications (e.g. CREDIT_LIMIT_EXCEEDED); `reason` is the free text.
    """
    try:
        with atomic(session):
            try:
                order = lock_order(session, distributor_id, order_id)
            except NotFoundError as exc:
                raise InvalidInputError(exc.code, exc.message) from exc

            if order.status != OrderStatus.RECEIVED:
                raise ConflictError(
                    "INVALID_STATUS_TRANSITION",
                    f"Approval can only be requested for RECEIVED orders, "
                    f"not {order.status.value}",
                    current_status=order.status.value,
                )

            has_items = session.exec(
                select(OrderItem.id).where(OrderItem.order_id == order.id).limit(1)
            ).first()
            if not has_items:
                raise InvalidInputError("ORDER_HAS_NO_ITEMS", "Order has no items")

            approval = Approval(
                distributor_id=distributor_id,
                order_id=order.id,
                requested_by=user.id,
                reason=reason,
            )
            session.add(approval)
            set_status(order, OrderStatus.PENDING_APPROVAL)
            session.add(order)
            audit(session, Actor.user(user), distributor_id, "approval.requested", "approval",
                  approval.id, new_values={"order_id": order.id, "reason": reason})
            record_domain_event(session, distributor_id, "approval.requested", "approval", approval.id, {
                "approval_id": approval.id, "order_id": order.id, "order_number": order.order_number,
                "retailer_id": order.retailer_id, "total_amount": order.total_amount,
                "reason_code": reason_code, "requested_by": user.id,
            })
    except IntegrityError as exc:
        if "uq_approval_order_pending" in str(exc.orig):
            raise ConflictError(
                "APPROVAL_ALREADY_PENDING", "Order already has a pending approval"
            ) from exc
        raise

    session.refresh(approval)
    return approval


def _decide(
    session: Session,
    distributor_id: UUID,
    approval_id: UUID,
    user: User,
    decision: ApprovalStatus,
) -> Approval:
    _require_decider(user)

    with atomic(session):
        # Lock order before approval, matching the global lock order.
        order_id = _get_approval(session, distributor_id, approval_id).order_id
        order = lock_order(session, distributor_id, order_id)
        approval = _get_approval(session, distributor_id, approval_id, lock=True)

        if approval.status != ApprovalStatus.PENDING:
            raise ConflictError(
                "APPROVAL_ALREADY_DECIDED",
                f"Approval is already {approval.status.value}",
                current_status=approval.status.value,
            )

        actor = Actor.user(user)
        if decision == ApprovalStatus.APPROVED:
            reserve_and_confirm(session, order, enforce_credit_limit=False, actor=actor)
        else:
            set_status(order, OrderStatus.REJECTED)
            session.add(order)
            record_domain_event(session, distributor_id, "order.rejected", "order", order.id, {
                "order_id": order.id, "order_number": order.order_number,
                "retailer_id": order.retailer_id, "approval_id": approval.id,
            })

        approval.status = decision
        approval.approved_by = user.id
        approval.updated_at = utc_now()
        session.add(approval)
        audit(session, actor, distributor_id,
              "approval.approved" if decision == ApprovalStatus.APPROVED else "approval.rejected",
              "approval", approval.id,
              old_values={"status": ApprovalStatus.PENDING},
              new_values={"status": decision, "order_id": order.id})

    session.refresh(approval)
    return approval


def approve(session: Session, distributor_id: UUID, approval_id: UUID, *, user: User) -> Approval:
    return _decide(session, distributor_id, approval_id, user, ApprovalStatus.APPROVED)


def reject(session: Session, distributor_id: UUID, approval_id: UUID, *, user: User) -> Approval:
    return _decide(session, distributor_id, approval_id, user, ApprovalStatus.REJECTED)
