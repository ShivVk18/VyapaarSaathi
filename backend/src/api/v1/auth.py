"""
Dashboard authentication and sign-up. Operators can also create distributors
and users with the CLI (python -m src.cli).
"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlmodel import Session

from src.core.config import settings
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
    RegisterRequest,
    TokenResponse,
    UserProfile,
)
from src.services import auth_service, onboarding_service
from src.services.auth_service import TokenPair
from src.services.exceptions import NotFoundError
from src.webhooks.rate_limit import limiter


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


def _limit(request: Request, action: str, who: str, per_minute: int) -> None:
    client = request.client.host if request.client else "unknown"
    if not limiter.allow(f"auth:{action}:{client}:{who}", per_minute):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            detail={"code": "RATE_LIMITED", "message": "Too many attempts. Try again in a minute."},
                            headers={"Retry-After": "60"})


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED, responses={
    409: {"description": "EMAIL_TAKEN or PHONE_TAKEN"}, 422: {"description": "Invalid input or WEAK_PASSWORD"},
    429: {"description": "Too many attempts"}})
def register(body: RegisterRequest, request: Request, response: Response, session: Session = Depends(get_session)):
    """Create a distributor with its owner and sign the owner in. E-mail and phone are not verified."""
    if not settings.REGISTRATION_ENABLED:
        raise NotFoundError("REGISTRATION_DISABLED", "Sign-up is not open")
    # The dashboard server is one client address for all its visitors.
    _limit(request, "register", "", settings.AUTH_RATE_LIMIT_PER_MINUTE * 3)
    _, owner = onboarding_service.register_distributor(
        session, owner_name=body.name, business_name=body.business_name, email=body.email, phone=body.phone,
        password=body.password.get_secret_value())
    return _response(auth_service.start_session(session, owner, device_info=body.device_info), response)


@router.post("/login", response_model=TokenResponse, responses=UNAUTHORIZED)
def login(body: LoginRequest, request: Request, response: Response, session: Session = Depends(get_session)):
    """
    401 INVALID_CREDENTIALS for any failure: unknown e-mail, wrong password,
    inactive user or inactive distributor.
    """
    _limit(request, "login", body.email.strip().lower(), settings.AUTH_RATE_LIMIT_PER_MINUTE)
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
