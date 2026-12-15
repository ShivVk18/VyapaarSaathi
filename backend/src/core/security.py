from uuid import UUID

from fastapi import Depends, Header, HTTPException, status
from sqlmodel import Session

from src.core.database import get_session
from src.models.distributor import Distributor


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
