from typing import TYPE_CHECKING

from sqlmodel import Field, Relationship
from src.models.base import BaseModel

if TYPE_CHECKING:
    from src.models.category import Category
    from src.models.product import Product
    from src.models.retailer import Retailer
    from src.models.user import User

class Distributor(BaseModel, table=True):
    __tablename__ = "distributors"

    name: str = Field(max_length=150, index=True)
    business_name: str = Field(max_length=200)
    phone: str = Field(max_length=20, unique=True, index=True)
    email: str | None = Field(default=None, max_length=255)

    is_active: bool = Field(default=True)

    users: list["User"] = Relationship(back_populates="distributor")
    retailers: list["Retailer"] = Relationship(back_populates="distributor")
    categories: list["Category"] = Relationship(back_populates="distributor")
    products: list["Product"] = Relationship(back_populates="distributor")