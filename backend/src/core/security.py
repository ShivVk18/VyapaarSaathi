from uuid import UUID

from fastapi import Depends, Header, HTTPException, status
from sqlmodel import Session

from src.core.database import get_session
from src.core.request_context import ANONYMOUS_USER_ACTOR, Actor
from src.models.distributor import Distributor
from src.models.user import User, UserRole


# ---------------------------------------------------------------------------
# TEMPORARY DEVELOPMENT TENANT RESOLUTION — NOT SAFE FOR PRODUCTION
#
# Authentication is not implemented yet, so the current tenant is taken from
# the `X-Distributor-ID` request header. Any client can send any value, so
# this provides tenant *scoping*, not *authorization*.
#
# Before production, replace the body of this function so the distributor is
# derived from a verified credential (e.g. JWT -> User -> user.distributor_id).
# Route handlers depend only on this function, so they will not need changes.
# ---------------------------------------------------------------------------
def get_current_distributor(
    x_distributor_id: UUID = Header(
        ...,
        description="DEV ONLY: tenant id until authentication is implemented.",
    ),
    session: Session = Depends(get_session),
) -> Distributor:
    distributor = session.get(Distributor, x_distributor_id)

    if not distributor or not distributor.is_active:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Distributor not found",
        )

    return distributor


# ---------------------------------------------------------------------------
# TEMPORARY DEVELOPMENT USER RESOLUTION — NOT SAFE FOR PRODUCTION
#
# Identifies the acting user from the `X-User-ID` header. The user must
# belong to the current distributor and be active. As with X-Distributor-ID,
# any client can claim any user, so OWNER-only rules (e.g. approvals) are not
# truly enforced until this is replaced by a verified credential.
# ---------------------------------------------------------------------------
def get_current_user(
    x_user_id: UUID = Header(
        ...,
        description="DEV ONLY: acting user id until authentication is implemented.",
    ),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
) -> User:
    user = session.get(User, x_user_id)

    if not user or user.distributor_id != distributor.id or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not recognised for this distributor",
        )

    return user


# ---------------------------------------------------------------------------
# Optional acting user, for audit attribution on routes that only require a
# tenant. If X-User-ID is sent it must be valid (401 otherwise); if absent,
# the action is attributed to an unidentified USER. Same DEV-ONLY caveat as
# above.
# ---------------------------------------------------------------------------
def get_optional_user(
    x_user_id: UUID | None = Header(
        default=None,
        description="DEV ONLY: optional acting user id, recorded in audit logs.",
    ),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
) -> User | None:
    if x_user_id is None:
        return None
    return get_current_user(x_user_id, distributor, session)


def get_actor(user: User | None = Depends(get_optional_user)) -> Actor:
    return Actor.user(user) if user else ANONYMOUS_USER_ACTOR


def require_owner(user: User = Depends(get_current_user)) -> User:
    """Distributor administrators only (audit logs, outbox management)."""
    if user.role != UserRole.OWNER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "OWNER_REQUIRED", "message": "Only distributor owners can do this"},
        )
    return user
