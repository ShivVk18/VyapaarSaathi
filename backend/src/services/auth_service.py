"""
Login, refresh-token rotation, logout and password change.

Token lifecycle:
  login     -> new family: RefreshSession row + access token (sid = family)
  refresh   -> the presented row is marked ROTATED and replaced by a new row
               in the same family; a new access token is issued
  reuse     -> a ROTATED token presented again revokes the whole family
               (the token was copied; legitimate clients never resend one)
  logout    -> the family is revoked; its access tokens stop working at once
  password  -> every family of the user is revoked

Errors are deliberately generic ("Invalid credentials", "Invalid refresh
token") so responses do not reveal which e-mails exist or why a token failed.
Passwords and tokens are never logged.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func
from sqlalchemy import update
from sqlmodel import Session, select

from src.core.config import settings
from src.core.passwords import (
    dummy_verify,
    hash_password,
    password_problems,
    verify_and_maybe_rehash,
    verify_password,
)
from src.core.request_context import Actor, client_ip_var
from src.core.tokens import create_access_token, hash_refresh_token, new_refresh_token
from src.models.audit_log import ActorType
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.models.refresh_session import RefreshSession, RevocationReason
from src.models.user import User
from src.services.audit_service import audit
from src.services.exceptions import AuthenticationError, ConflictError, InvalidInputError


logger = logging.getLogger(__name__)

INVALID_CREDENTIALS = AuthenticationError("INVALID_CREDENTIALS", "Invalid credentials")


def _invalid_refresh() -> AuthenticationError:
    return AuthenticationError("INVALID_REFRESH_TOKEN", "Invalid refresh token")


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime


# --- helpers ----------------------------------------------------------------

def _active_distributor(session: Session, distributor_id: UUID) -> Distributor | None:
    distributor = session.get(Distributor, distributor_id)
    return distributor if distributor and distributor.is_active else None


def _new_session(
    session: Session, user: User, *, family_id: UUID, device_info: str | None, now: datetime
) -> tuple[RefreshSession, str]:
    raw = new_refresh_token()
    row = RefreshSession(
        user_id=user.id,
        distributor_id=user.distributor_id,
        family_id=family_id,
        token_hash=hash_refresh_token(raw),
        expires_at=now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
        created_at=now,
        device_info=device_info[:255] if device_info else None,
        ip_address=client_ip_var.get(),
    )
    session.add(row)
    return row, raw


def _token_pair(user: User, row: RefreshSession, raw_refresh: str, now: datetime) -> TokenPair:
    access, access_expires = create_access_token(
        user_id=user.id,
        distributor_id=user.distributor_id,
        role=user.role.value,
        session_family_id=row.family_id,
        now=now,
    )
    return TokenPair(access, access_expires, raw_refresh, row.expires_at)


def _revoke(session: Session, *conditions, reason: RevocationReason, now: datetime) -> int:
    result = session.execute(
        update(RefreshSession)
        .where(RefreshSession.revoked_at.is_(None), *conditions)
        .values(revoked_at=now, revoked_reason=reason)
    )
    return result.rowcount


def revoke_family(session: Session, family_id: UUID, reason: RevocationReason, now: datetime | None = None) -> int:
    return _revoke(session, RefreshSession.family_id == family_id, reason=reason, now=now or utc_now())


def revoke_all_for_user(session: Session, user_id: UUID, reason: RevocationReason, now: datetime | None = None) -> int:
    return _revoke(session, RefreshSession.user_id == user_id, reason=reason, now=now or utc_now())


def is_family_live(session: Session, family_id: UUID, user_id: UUID) -> bool:
    """True while the family has an unrevoked, unexpired refresh token."""
    return session.exec(
        select(RefreshSession.id).where(
            RefreshSession.family_id == family_id,
            RefreshSession.user_id == user_id,
            RefreshSession.revoked_at.is_(None),
            RefreshSession.expires_at > utc_now(),
        ).limit(1)
    ).first() is not None


# --- login --------------------------------------------------------------------

def authenticate(session: Session, distributor_id: UUID, email: str, password: str) -> User:
    """
    The active user of an active distributor with these credentials, or
    INVALID_CREDENTIALS. E-mail is unique per distributor only, so the
    distributor is part of the lookup. It is compared case-insensitively.
    """
    candidates = session.exec(
        select(User).where(
            User.distributor_id == distributor_id,
            func.lower(User.email) == email.strip().lower(),
        )
    ).all()
    user = candidates[0] if len(candidates) == 1 else None

    if user is None:
        dummy_verify(password)  # same cost as a real check
        raise INVALID_CREDENTIALS

    valid, new_hash = verify_and_maybe_rehash(password, user.password_hash)
    if not valid or not user.is_active or _active_distributor(session, distributor_id) is None:
        raise INVALID_CREDENTIALS

    if new_hash:  # stored hash used outdated parameters
        user.password_hash = new_hash
        session.add(user)
    return user


def _authenticate_by_email(session: Session, email: str, password: str) -> User:
    """
    Sign-in without naming the distributor. One e-mail may have accounts at
    several distributors; only those whose password matches count, so nothing
    is revealed to someone without the password.
    """
    candidates = session.exec(
        select(User).where(func.lower(User.email) == email.strip().lower()).order_by(User.created_at).limit(10)
    ).all()
    if not candidates:
        dummy_verify(password)
        raise INVALID_CREDENTIALS
    matches = []
    for user in candidates:
        valid, new_hash = verify_and_maybe_rehash(password, user.password_hash)
        distributor = _active_distributor(session, user.distributor_id)
        if valid and user.is_active and distributor is not None:
            matches.append((user, distributor, new_hash))
    if not matches:
        raise INVALID_CREDENTIALS
    if len(matches) > 1:
        raise ConflictError(
            "ACCOUNT_CHOICE_REQUIRED", "This e-mail has accounts at several businesses. Choose one.",
            accounts=[{"distributor_id": str(d.id), "business_name": d.business_name} for _, d, _ in matches])
    user, _, new_hash = matches[0]
    if new_hash:
        user.password_hash = new_hash
        session.add(user)
    return user


def login(
    session: Session, *, distributor_id: UUID | None = None, email: str, password: str, device_info: str | None
) -> TokenPair:
    try:
        user = (authenticate(session, distributor_id, email, password) if distributor_id
                else _authenticate_by_email(session, email, password))
    except (AuthenticationError, ConflictError) as exc:
        session.rollback()
        logger.info("Failed login (%s) for distributor %s", exc.code, distributor_id or "not given")
        raise

    return start_session(session, user, device_info=device_info)


def start_session(session: Session, user: User, *, device_info: str | None = None) -> TokenPair:
    """New session family for an authenticated user (commits)."""
    now = utc_now()
    row, raw = _new_session(session, user, family_id=uuid4(), device_info=device_info, now=now)
    audit(session, Actor.user(user), user.distributor_id, "auth.login", "user", user.id,
          new_values={"session_family_id": row.family_id})
    session.commit()
    return _token_pair(user, row, raw, now)


# --- refresh --------------------------------------------------------------------

def refresh(session: Session, raw_token: str, *, device_info: str | None) -> TokenPair:
    now = utc_now()
    row = session.exec(
        select(RefreshSession)
        .where(RefreshSession.token_hash == hash_refresh_token(raw_token))
        .with_for_update()
    ).first()
    if row is None:
        session.rollback()
        raise _invalid_refresh()

    if row.revoked_at is not None:
        if row.revoked_reason == RevocationReason.ROTATED:
            # A replaced token came back: someone holds a copy. Kill the family.
            revoked = revoke_family(session, row.family_id, RevocationReason.REUSE_DETECTED, now)
            audit(session, Actor(ActorType.USER, row.user_id), row.distributor_id,
                  "auth.refresh_token_reused", "refresh_session", row.family_id,
                  new_values={"sessions_revoked": revoked},
                  description="Rotated refresh token presented again; session family revoked")
            session.commit()
            logger.warning("Refresh token reuse detected for family %s", row.family_id)
        else:
            session.rollback()
        raise _invalid_refresh()

    user = session.get(User, row.user_id)
    if row.expires_at <= now:
        session.rollback()
        raise _invalid_refresh()
    if user is None or not user.is_active or _active_distributor(session, row.distributor_id) is None:
        revoke_family(session, row.family_id, RevocationReason.ACCOUNT_DISABLED, now)
        session.commit()
        raise _invalid_refresh()

    new_row, raw = _new_session(session, user, family_id=row.family_id, device_info=device_info, now=now)
    session.flush()
    row.revoked_at = now
    row.revoked_reason = RevocationReason.ROTATED
    row.replaced_by_id = new_row.id
    row.last_used_at = now
    session.add(row)
    session.commit()
    return _token_pair(user, new_row, raw, now)


# --- logout -----------------------------------------------------------------------

def logout(session: Session, raw_token: str) -> None:
    """Revoke the token's family. Unknown or already-revoked tokens are a no-op."""
    row = session.exec(
        select(RefreshSession).where(RefreshSession.token_hash == hash_refresh_token(raw_token))
    ).first()
    if row is None or row.revoked_at is not None:
        session.rollback()
        return
    revoke_family(session, row.family_id, RevocationReason.LOGOUT)
    audit(session, Actor(ActorType.USER, row.user_id), row.distributor_id, "auth.logout",
          "refresh_session", row.family_id)
    session.commit()


# --- password change ----------------------------------------------------------------

def change_password(session: Session, user: User, *, current_password: str, new_password: str) -> None:
    if not verify_password(current_password, user.password_hash):
        raise AuthenticationError("INVALID_CREDENTIALS", "Current password is incorrect")
    if current_password == new_password:
        raise InvalidInputError("WEAK_PASSWORD", "New password must differ from the current one",
                                reasons=["must differ from the current password"])
    problems = password_problems(new_password, email=user.email, name=user.name)
    if problems:
        raise InvalidInputError("WEAK_PASSWORD", "Password does not meet the policy", reasons=problems)

    now = utc_now()
    user.password_hash = hash_password(new_password)
    user.updated_at = now
    session.add(user)
    revoked = revoke_all_for_user(session, user.id, RevocationReason.PASSWORD_CHANGED, now)
    audit(session, Actor.user(user), user.distributor_id, "auth.password_changed", "user", user.id,
          new_values={"sessions_revoked": revoked})
    session.commit()
