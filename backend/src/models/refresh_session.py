from datetime import datetime
from enum import Enum
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Index, text
from sqlmodel import Field, SQLModel

from src.models.base import utc_now


class RevocationReason(str, Enum):
    ROTATED = "ROTATED"                  # replaced by a newer token in the family
    LOGOUT = "LOGOUT"
    REUSE_DETECTED = "REUSE_DETECTED"    # a rotated token was presented again
    PASSWORD_CHANGED = "PASSWORD_CHANGED"
    ACCOUNT_DISABLED = "ACCOUNT_DISABLED"


class RefreshSession(SQLModel, table=True):
    """
    One refresh token. Rotation creates a new row in the same family and
    marks the old one ROTATED. Presenting a ROTATED token again means it
    was copied, so the whole family is revoked.

    Access tokens carry the family id (claim "sid"). A family with no live
    row (all revoked or expired) invalidates its access tokens immediately.

    Only the SHA-256 of the token is stored, never the token.
    """

    __tablename__ = "refresh_sessions"

    __table_args__ = (
        # Fast "is this family still live?" check on every request.
        Index(
            "ix_refresh_sessions_family_live",
            "family_id",
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    user_id: UUID = Field(foreign_key="users.id", index=True)
    distributor_id: UUID = Field(foreign_key="distributors.id", index=True)
    family_id: UUID

    token_hash: str = Field(max_length=64, unique=True)

    expires_at: datetime = Field(sa_type=DateTime(timezone=True), nullable=False)
    revoked_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    revoked_reason: RevocationReason | None = Field(default=None)
    replaced_by_id: UUID | None = Field(default=None, foreign_key="refresh_sessions.id")

    created_at: datetime = Field(
        default_factory=utc_now, sa_type=DateTime(timezone=True), nullable=False
    )
    last_used_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))

    # Client-reported, for the user's own session list; never trusted.
    device_info: str | None = Field(default=None, max_length=255)
    ip_address: str | None = Field(default=None, max_length=64)
