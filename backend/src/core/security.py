"""
Authentication and authorization dependencies for dashboard (user) APIs.

    get_current_user           valid access token, live session, user exists
    get_current_active_user    ...and the user and their distributor are active
    get_current_distributor    the active user's distributor (the tenant)
    require_permissions(*p)    ...and the user's role grants every permission
    require_roles(*r)          ...and the user has one of these roles
    get_actor                  the active user, as an audit Actor

The tenant is always derived from the authenticated user (its database row,
not the token's claims). No distributor_id from a header, body or query
string is ever used for authorization.

Webhooks do not use these dependencies; they authenticate with provider
signatures (src/webhooks).
"""

from collections.abc import Callable
from fastapi import Depends
from fastapi.security import OAuth2PasswordBearer
from sqlmodel import Session

from src.core.database import get_session
from src.core.permissions import Permission, has_permission
from src.core.request_context import Actor
from src.core.tokens import InvalidTokenError, decode_access_token
from src.models.distributor import Distributor
from src.models.user import User, UserRole
from src.services.auth_service import is_family_live
from src.services.exceptions import AuthenticationError, PermissionDeniedError


# tokenUrl documents where tokens come from. The login endpoint takes JSON
# (email, password, distributor_id), so Swagger's password form cannot use
# it. Call /auth/login and send "Authorization: Bearer <token>".
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)


def _unauthenticated(message: str = "Not authenticated") -> AuthenticationError:
    return AuthenticationError("NOT_AUTHENTICATED", message)


def get_current_user(
    token: str | None = Depends(oauth2_scheme),
    session: Session = Depends(get_session),
) -> User:
    if not token:
        raise _unauthenticated()
    try:
        claims = decode_access_token(token)
    except InvalidTokenError:
        raise _unauthenticated("Invalid or expired token") from None

    if not is_family_live(session, claims.session_family_id, claims.user_id):
        raise _unauthenticated("Session has ended")

    user = session.get(User, claims.user_id)
    if user is None or user.distributor_id != claims.distributor_id:
        raise _unauthenticated("Invalid or expired token")
    return user


def get_current_active_user(
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> User:
    distributor = session.get(Distributor, user.distributor_id)
    if not user.is_active or distributor is None or not distributor.is_active:
        raise _unauthenticated("Account is disabled")
    return user


def get_current_distributor(
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
) -> Distributor:
    return session.get(Distributor, user.distributor_id)


def require_permissions(*permissions: Permission) -> Callable[..., User]:
    """Dependency factory: the active user, if their role grants all `permissions`."""

    def dependency(user: User = Depends(get_current_active_user)) -> User:
        missing = [p.value for p in permissions if not has_permission(user, p)]
        if missing:
            raise PermissionDeniedError(
                "PERMISSION_DENIED",
                "You do not have permission to perform this action",
                required_permissions=missing,
            )
        return user

    dependency.__name__ = f"require_{'_'.join(p.name.lower() for p in permissions)}"
    return dependency


def require_roles(*roles: UserRole) -> Callable[..., User]:
    """Dependency factory: the active user, if they have one of `roles`. Prefer permissions."""

    def dependency(user: User = Depends(get_current_active_user)) -> User:
        if user.role not in roles:
            raise PermissionDeniedError(
                "ROLE_REQUIRED",
                "Your role does not allow this action",
                required_roles=[r.value for r in roles],
            )
        return user

    return dependency


def get_actor(user: User = Depends(get_current_active_user)) -> Actor:
    return Actor.user(user)
