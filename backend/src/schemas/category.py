from datetime import datetime
from uuid import UUID

from pydantic import ConfigDict, field_validator
from sqlmodel import Field, SQLModel


class CategoryCreate(SQLModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    description: str | None = None


class CategoryUpdate(SQLModel):
    """Only these fields can be changed; anything else is rejected (422)."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = None

    @field_validator("name")
    @classmethod
    def reject_explicit_null(cls, value):
        # Omit a field to leave it unchanged; this column cannot be null.
        if value is None:
            raise ValueError("cannot be null")
        return value


class CategoryRead(SQLModel):
    id: UUID
    distributor_id: UUID
    name: str
    description: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime
