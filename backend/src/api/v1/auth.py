"""
Dashboard authentication. There is no public registration: distributors and
their first owner are created with the operator CLI (python -m src.cli).
"""

from fastapi import APIRouter, Depends, Response, status
from sqlmodel import Session

from src.core.database import get_session
from src.core.permissions import permissions_for
from src.core.security import get_current_active_user
from src.models.base import utc_now
from src.models.user import User
from src.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    TokenResponse,
    UserProfile,
)
from src.services import auth_service
from src.services.auth_service import TokenPair


router = APIRouter(prefix="/auth", tags=["Authentication"])

UNAUTHORIZED = {401: {"description": "Invalid credentials or token"}}


def _response(pair: TokenPair, response: Response) -> TokenResponse:
    # Tokens must not be cached by browsers or proxies.
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return TokenResponse(
        access_token=pair.access_token,
        expires_in=int((pair.access_expires_at - utc_now()).total_seconds()),
        access_expires_at=pair.access_expires_at,
        refresh_token=pair.refresh_token,
        refresh_expires_at=pair.refresh_expires_at,
    )


@router.post("/login", response_model=TokenResponse, responses=UNAUTHORIZED)
def login(body: LoginRequest, response: Response, session: Session = Depends(get_session)):
    """
    401 INVALID_CREDENTIALS for any failure: unknown e-mail, wrong password,
    inactive user or inactive distributor.
    """
    pair = auth_service.login(
        session,
        distributor_id=body.distributor_id,
        email=body.email,
        password=body.password,
        device_info=body.device_info,
    )
    return _response(pair, response)


@router.post("/refresh", response_model=TokenResponse, responses=UNAUTHORIZED)
def refresh(body: RefreshRequest, response: Response, session: Session = Depends(get_session)):
    """Rotates the refresh token: the presented one stops working."""
    pair = auth_service.refresh(session, body.refresh_token, device_info=body.device_info)
    return _response(pair, response)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(body: LogoutRequest, session: Session = Depends(get_session)):
    """Revokes the session; its access tokens stop working immediately. Idempotent."""
    auth_service.logout(session, body.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me", response_model=UserProfile, responses=UNAUTHORIZED)
def me(user: User = Depends(get_current_active_user)):
    profile = UserProfile.model_validate(user)
    profile.permissions = sorted(p.value for p in permissions_for(user.role))
    return profile


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT, responses=UNAUTHORIZED)
def change_password(
    body: ChangePasswordRequest,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """Signs out every session of the user, including this one: log in again."""
    auth_service.change_password(
        session, user, current_password=body.current_password, new_password=body.new_password
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
