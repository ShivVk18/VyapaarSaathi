import re
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import ConfigDict, field_validator
from sqlmodel import Field, SQLModel

from src.models.distributor import OnboardingStep


class DistributorRead(SQLModel):
    id: UUID
    name: str
    business_name: str
    phone: str
    email: str | None
    address: str | None = None
    city: str | None = None
    state: str | None = None
    gstin: str | None = None
    default_credit_limit: Decimal = Decimal("0")
    onboarding_status: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class DistributorUpdate(SQLModel):
    """Phone (the account's identity) and is_active are changed by operators only."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=150)
    business_name: str | None = Field(default=None, min_length=1, max_length=200)
    email: str | None = Field(default=None, max_length=255)
    address: str | None = Field(default=None, max_length=500)
    city: str | None = Field(default=None, max_length=100)
    state: str | None = Field(default=None, max_length=100)
    gstin: str | None = None
    # For new retailers without a limit of their own. Existing retailers keep theirs.
    default_credit_limit: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)

    @field_validator("gstin")
    @classmethod
    def valid_gstin(cls, value):
        if not value:
            return None
        value = value.strip().upper()
        if not re.fullmatch(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]", value):
            raise ValueError("is not a valid GSTIN")
        return value

    @field_validator("name", "business_name", "default_credit_limit")
    @classmethod
    def reject_explicit_null(cls, value):
        if value is None:
            raise ValueError("cannot be null")
        return value


class OnboardingRead(SQLModel):
    status: str
    step: str
    products: int
    stocked_products: int
    retailers: int
    whatsapp: str
    # What must still be added before the setup can be completed.
    missing: list[str]


class OnboardingStepUpdate(SQLModel):
    model_config = ConfigDict(extra="forbid")

    step: OnboardingStep


class WhatsAppChannelRead(SQLModel):
    """NOT_CONNECTED, REQUESTED (an administrator has to link it), CONNECTED or DISABLED."""

    status: str
    phone: str | None
    connected_at: datetime | None
    last_message_at: datetime | None
    # "kipps": real messages; "console": simulated; "none": stored only.
    sending: str


class WhatsAppConnectionRequest(SQLModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    phone: str = Field(min_length=7, max_length=20)


class UnknownSenderRead(SQLModel):
    phone: str
    message_count: int
    last_message_at: datetime
