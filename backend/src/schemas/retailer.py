from datetime import datetime
from typing import Annotated
from decimal import Decimal
from uuid import UUID

from pydantic import ConfigDict, StringConstraints, field_validator
from sqlmodel import Field, SQLModel

from src.models.notification import NotificationLanguage


# Digits with an optional leading "+", e.g. "9876543210" or "+919876543210".
PhoneNumber = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=20, pattern=r"^\+?[0-9]{7,15}$"),
]


class RetailerCreate(SQLModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str = Field(min_length=1, max_length=150)
    phone: PhoneNumber
    address: str | None = None
    credit_limit: Decimal = Field(
        default=Decimal("0.00"),
        ge=0,
        max_digits=12,
        decimal_places=2,
    )


class RetailerUpdate(SQLModel):
    """Only these fields can be changed; anything else is rejected (422)."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=150)
    phone: PhoneNumber | None = None
    address: str | None = None
    credit_limit: Decimal | None = Field(
        default=None,
        ge=0,
        max_digits=12,
        decimal_places=2,
    )
    # Proactive WhatsApp notifications and reminders (not conversation replies).
    notifications_opt_out: bool | None = None
    # null = the distributor's default language.
    preferred_language: NotificationLanguage | None = None

    @field_validator("name", "phone", "credit_limit", "notifications_opt_out")
    @classmethod
    def reject_explicit_null(cls, value):
        # Omit a field to leave it unchanged; these columns cannot be null.
        if value is None:
            raise ValueError("cannot be null")
        return value


class RetailerRead(SQLModel):
    id: UUID
    distributor_id: UUID
    name: str
    phone: str
    address: str | None
    credit_limit: Decimal
    is_active: bool
    notifications_opt_out: bool = False
    preferred_language: NotificationLanguage | None = None
    created_at: datetime
