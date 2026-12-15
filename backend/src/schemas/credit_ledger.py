from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import ConfigDict, model_validator
from sqlmodel import Field, SQLModel

from src.models.credit_ledger import TransactionType


class CreditLedgerCreate(SQLModel):
    """
    CREDIT and PAYMENT amounts are positive; ADJUSTMENT is signed
    (negative reduces what the retailer owes).
    """

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    retailer_id: UUID
    order_id: UUID | None = None
    transaction_type: TransactionType
    amount: Decimal = Field(max_digits=14, decimal_places=2)
    description: str = Field(min_length=1, max_length=255)

    @model_validator(mode="after")
    def check_amount_sign(self) -> "CreditLedgerCreate":
        if self.transaction_type == TransactionType.ADJUSTMENT:
            if self.amount == 0:
                raise ValueError("ADJUSTMENT amount must be non-zero")
        elif self.amount <= 0:
            raise ValueError(f"{self.transaction_type.value} amount must be positive")
        return self


class CreditLedgerRead(SQLModel):
    id: UUID
    distributor_id: UUID
    retailer_id: UUID
    order_id: UUID | None
    transaction_type: TransactionType
    amount: Decimal
    description: str
    created_at: datetime


class RetailerBalanceRead(SQLModel):
    retailer_id: UUID
    outstanding_balance: Decimal
    credit_limit: Decimal
    available_credit: Decimal
