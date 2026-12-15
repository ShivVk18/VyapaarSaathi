from typing import TYPE_CHECKING

from enum import Enum
from uuid import UUID

from sqlmodel import Field, Relationship, UniqueConstraint

from src.models.base import BaseModel

if TYPE_CHECKING:
    from src.models.distributor import Distributor


class UserRole(str, Enum):
    OWNER = "OWNER"
    STAFF = "STAFF"


class User(BaseModel, table=True):
    __tablename__ = "users"

    __table_args__ = (
        UniqueConstraint(
            "distributor_id",
            "email",
            name="uq_user_distributor_email",
        ),
    )

    distributor_id: UUID = Field(
        foreign_key="distributors.id",
        index=True,
    )

    name: str = Field(max_length=150)
    email: str = Field(max_length=255)
    password_hash: str

    role: UserRole = Field(default=UserRole.STAFF)
    is_active: bool = Field(default=True)

    distributor: "Distributor" = Relationship(back_populates="users")