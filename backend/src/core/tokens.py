"""
Access tokens (signed JWT) and refresh tokens (opaque random strings).

Access token claims:
    iss, aud         validated on every request
    sub              user id
    distributor_id   tenant of the user
    role             informational only; authorization reads the role from
                     the database, so role changes apply immediately
    sid              refresh-session family; revoking the family (logout,
                     password change, reuse detection) invalidates the token
    jti              unique token id
    typ              "access", so no other kind of JWT is accepted
    iat, nbf, exp    expiry enforced (ACCESS_TOKEN_EXPIRE_MINUTES)

Refresh tokens are 384 random bits, never JWTs. Only their SHA-256 digest is
stored. That is sufficient for high-entropy secrets: unlike passwords, they
cannot be guessed, so no slow hash is needed.
"""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import jwt

from src.core.config import settings
from src.models.base import utc_now


ACCESS_TOKEN_TYPE = "access"
LEEWAY_SECONDS = 10


class InvalidTokenError(Exception):
    """The token is missing, malformed, expired, or fails a claim check."""


@dataclass(frozen=True)
class AccessClaims:
    user_id: UUID
    distributor_id: UUID
    role: str
    session_family_id: UUID
    jti: str
    expires_at: datetime


def create_access_token(
    *, user_id: UUID, distributor_id: UUID, role: str, session_family_id: UUID,
    now: datetime | None = None,
) -> tuple[str, datetime]:
    now = now or utc_now()
    expires_at = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    claims = {
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
        "sub": str(user_id),
        "distributor_id": str(distributor_id),
        "role": role,
        "sid": str(session_family_id),
        "jti": uuid4().hex,
        "typ": ACCESS_TOKEN_TYPE,
        "iat": now,
        "nbf": now,
        "exp": expires_at,
    }
    token = jwt.encode(
        claims, settings.JWT_SECRET_KEY.get_secret_value(), algorithm=settings.JWT_ALGORITHM
    )
    return token, expires_at


def decode_access_token(token: str) -> AccessClaims:
    try:
        claims = jwt.decode(
            token,
            settings.JWT_SECRET_KEY.get_secret_value(),
            algorithms=[settings.JWT_ALGORITHM],  # never trust the header's alg
            audience=settings.JWT_AUDIENCE,
            issuer=settings.JWT_ISSUER,
            leeway=LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "nbf", "iss", "aud", "sub", "jti"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidTokenError(type(exc).__name__) from None

    if claims.get("typ") != ACCESS_TOKEN_TYPE:
        raise InvalidTokenError("WrongTokenType")
    try:
        return AccessClaims(
            user_id=UUID(claims["sub"]),
            distributor_id=UUID(claims["distributor_id"]),
            role=str(claims["role"]),
            session_family_id=UUID(claims["sid"]),
            jti=str(claims["jti"]),
            expires_at=datetime.fromtimestamp(claims["exp"], tz=timezone.utc),
        )
    except (KeyError, ValueError, TypeError):
        raise InvalidTokenError("MalformedClaims") from None


def new_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
