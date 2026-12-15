from typing import TYPE_CHECKING

from uuid import UUID

from sqlmodel import Field, Relationship, UniqueConstraint

from src.models.base import BaseModel

if TYPE_CHECKING:
    from src.models.distributor import Distributor
    from src.models.product import Product


class Category(BaseModel, table=True):
    __tablename__ = "categories"

    __table_args__ = (
        UniqueConstraint(
            "distributor_id",
            "name",
            name="uq_category_distributor_name",
        ),
    )

    distributor_id: UUID = Field(
        foreign_key="distributors.id",
        index=True,
    )

    name: str = Field(max_length=100)
    description: str | None = Field(default=None)

    is_active: bool = Field(default=True)

    distributor: "Distributor" = Relationship(
        back_populates="categories"
    )

    products: list["Product"] = Relationship(back_populates="category")