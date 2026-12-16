"""
Audit trail of meaningful business actions.

record_audit_event() only adds the row to the session; the caller's
transaction commits it together with the change it describes, so an audit
entry exists if and only if the change does.

Everything stored passes through sanitize():
  - keys that look like secrets (password, token, api_key, ...) are
    replaced with "[REDACTED]";
  - phone numbers and e-mail addresses are masked (last 4 digits, first
    letter and domain), enough to tell records apart without storing PII;
  - values become JSON-compatible (Decimal and UUID as strings, datetimes
    as ISO 8601, enums as their value).

Rows are immutable: the database rejects UPDATE and DELETE on audit_logs,
and the API offers read endpoints only.
"""

from collections.abc import Iterable, Mapping
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID

from pydantic import BaseModel as PydanticModel
from sqlmodel import Session

from src.core.request_context import Actor, client_ip_var, current_correlation_id
from src.models.audit_log import ActorType, AuditLog


REDACTED = "[REDACTED]"

# Substrings of a key that mark its value as a secret.
_SECRET_KEY_PARTS = (
    "password", "passwd", "secret", "token", "api_key", "apikey",
    "authorization", "credential", "cookie", "private_key", "signature",
)
# Whole keys that are secrets but too short to match as substrings.
_SECRET_KEYS = frozenset({"otp", "pin", "cvv"})
_MASKED_KEY_PARTS = ("phone", "mobile", "email")

MAX_STRING_LENGTH = 2000


def _is_secret_key(key: str) -> bool:
    lowered = key.lower()
    return lowered in _SECRET_KEYS or any(part in lowered for part in _SECRET_KEY_PARTS)


def _mask(value: Any) -> Any:
    if not isinstance(value, str) or not value:
        return value
    if "@" in value:
        local, _, domain = value.partition("@")
        return f"{local[:1]}***@{domain}"
    return "*" * max(len(value) - 4, 0) + value[-4:]


def to_jsonable(value: Any) -> Any:
    """Convert to plain JSON types. Unknown objects become their str()."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:MAX_STRING_LENGTH]
    if isinstance(value, Enum):
        return to_jsonable(value.value)
    if isinstance(value, (Decimal, UUID)):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, PydanticModel):
        return to_jsonable(value.model_dump(mode="json"))
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in value]
    return str(value)[:MAX_STRING_LENGTH]


def sanitize(value: Any) -> Any:
    """JSON-compatible copy with secrets redacted and contact details masked."""
    value = to_jsonable(value)
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if _is_secret_key(key):
                cleaned[key] = REDACTED
            elif any(part in key.lower() for part in _MASKED_KEY_PARTS) and isinstance(item, str):
                cleaned[key] = _mask(item)
            else:
                cleaned[key] = sanitize(item)
        return cleaned
    if isinstance(value, list):
        return [sanitize(item) for item in value]
    return value


def snapshot(obj: Any, fields: Iterable[str]) -> dict[str, Any]:
    """The named attributes of `obj`, for old_values / new_values."""
    return {name: getattr(obj, name) for name in fields}


def changes(old: Mapping[str, Any], new: Mapping[str, Any]) -> tuple[dict, dict]:
    """Only the keys whose values differ, as (old_values, new_values)."""
    changed = [k for k in new if to_jsonable(old.get(k)) != to_jsonable(new[k])]
    return {k: old.get(k) for k in changed}, {k: new[k] for k in changed}


def record_audit_event(
    session: Session,
    distributor_id: UUID,
    actor_type: ActorType,
    action: str,
    entity_type: str,
    entity_id: UUID | str,
    actor_user_id: UUID | None = None,
    old_values: Mapping[str, Any] | None = None,
    new_values: Mapping[str, Any] | None = None,
    description: str | None = None,
    correlation_id: str | None = None,
    ip_address: str | None = None,
) -> AuditLog:
    """
    Add an audit row to the session (no commit). Correlation id and client
    address default to the current request's.
    """
    entry = AuditLog(
        distributor_id=distributor_id,
        actor_type=actor_type,
        actor_user_id=actor_user_id,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id),
        old_values=sanitize(dict(old_values)) if old_values is not None else None,
        new_values=sanitize(dict(new_values)) if new_values is not None else None,
        description=description[:500] if description else None,
        ip_address=ip_address or client_ip_var.get(),
        correlation_id=correlation_id or current_correlation_id(),
    )
    session.add(entry)
    return entry


def audit(
    session: Session,
    actor: Actor,
    distributor_id: UUID,
    action: str,
    entity_type: str,
    entity_id: UUID | str,
    **kwargs: Any,
) -> AuditLog:
    """record_audit_event() taking an Actor instead of its two fields."""
    return record_audit_event(
        session, distributor_id, actor.type, action, entity_type, entity_id,
        actor_user_id=actor.user_id, **kwargs,
    )
