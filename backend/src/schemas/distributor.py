from datetime import datetime
from uuid import UUID

from pydantic import ConfigDict, field_validator
from sqlmodel import Field, SQLModel


class DistributorRead(SQLModel):
    id: UUID
    name: str
    business_name: str
    phone: str
    email: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class DistributorUpdate(SQLModel):
    """Phone (the account's identity) and is_active are changed by operators only."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=150)
    business_name: str | None = Field(default=None, min_length=1, max_length=200)
    email: str | None = Field(default=None, max_length=255)

    @field_validator("name", "business_name")
    @classmethod
    def reject_explicit_null(cls, value):
        if value is None:
            raise ValueError("cannot be null")
        return value
