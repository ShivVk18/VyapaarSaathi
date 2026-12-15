from decimal import Decimal
from enum import Enum
from uuid import UUID

from sqlalchemy import CheckConstraint, Numeric
from sqlmodel import Field

from src.models.base import BaseModel


class TransactionType(str, Enum):
    CREDIT = "CREDIT"            # retailer owes more (goods supplied on credit); amount > 0
    PAYMENT = "PAYMENT"          # retailer paid; amount > 0, reduces the balance
    ADJUSTMENT = "ADJUSTMENT"    # signed correction or reversal; amount <> 0


class CreditLedger(BaseModel, table=True):
    """
    Append-only retailer ledger. The outstanding balance is always computed
    from these rows; it is never stored. A database trigger (see migration)
    rejects UPDATE and DELETE.
    """

    __tablename__ = "credit_ledger"

    __table_args__ = (
        CheckConstraint(
            "(transaction_type IN ('CREDIT', 'PAYMENT') AND amount > 0)"
            " OR (transaction_type = 'ADJUSTMENT' AND amount <> 0)",
            name="ck_credit_ledger_amount_sign",
        ),
    )

    distributor_id: UUID = Field(
        foreign_key="distributors.id",
        index=True,
    )

    retailer_id: UUID = Field(
        foreign_key="retailers.id",
        index=True,
    )

    order_id: UUID | None = Field(
        default=None,
        foreign_key="orders.id",
        index=True,
    )

    transaction_type: TransactionType

    amount: Decimal = Field(sa_type=Numeric(14, 2))

    description: str = Field(max_length=255)
