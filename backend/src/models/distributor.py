from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime
from sqlmodel import Field, Relationship

from src.models.base import BaseModel

if TYPE_CHECKING:
    from src.models.category import Category
    from src.models.product import Product
    from src.models.retailer import Retailer
    from src.models.user import User


class OnboardingStatus(str, Enum):
    NOT_STARTED = "NOT_STARTED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"


class OnboardingStep(str, Enum):
    PROFILE = "PROFILE"
    CONFIGURATION = "CONFIGURATION"
    PRODUCTS = "PRODUCTS"
    INVENTORY = "INVENTORY"
    RETAILERS = "RETAILERS"
    WHATSAPP = "WHATSAPP"
    REVIEW = "REVIEW"


class Distributor(BaseModel, table=True):
    __tablename__ = "distributors"

    __table_args__ = (
        CheckConstraint("onboarding_status IN ('NOT_STARTED', 'IN_PROGRESS', 'COMPLETED')",
                        name="ck_distributor_onboarding_status"),
        CheckConstraint("default_credit_limit >= 0", name="ck_distributor_default_credit_limit"),
    )

    name: str = Field(max_length=150, index=True)
    business_name: str = Field(max_length=200)
    phone: str = Field(max_length=20, unique=True, index=True)
    email: str | None = Field(default=None, max_length=255)

    address: str | None = Field(default=None, max_length=500)
    city: str | None = Field(default=None, max_length=100)
    state: str | None = Field(default=None, max_length=100)
    gstin: str | None = Field(default=None, max_length=15)
    # Given to a new retailer when none is entered. 0 = no credit.
    default_credit_limit: Decimal = Field(default=Decimal("0"), max_digits=12, decimal_places=2)

    is_active: bool = Field(default=True)

    # Setup wizard. The step is only where to resume; what is done is counted from the data.
    onboarding_status: str = Field(default=OnboardingStatus.NOT_STARTED.value, max_length=20)
    onboarding_step: str = Field(default=OnboardingStep.PROFILE.value, max_length=20)
    onboarding_completed_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))

    users: list["User"] = Relationship(back_populates="distributor")
    retailers: list["Retailer"] = Relationship(back_populates="distributor")
    categories: list["Category"] = Relationship(back_populates="distributor")
    products: list["Product"] = Relationship(back_populates="distributor")