"""
Provider-neutral CRM/CMS interface.

Business code builds these values from the database and calls a CrmProvider;
it knows nothing about Kipps.AI. Implementations raise
src.integrations.messaging.ProviderError (retryable or not).

Every method writes the *current* state and may be repeated safely.
"""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class RetailerContact:
    retailer_id: str
    name: str
    phone: str                     # E.164


@dataclass(frozen=True)
class SalesInterest:
    intent: str                    # e.g. PRICE_ENQUIRY
    inquiry: str                   # "10 peti Coca-Cola 250ml, 5 peti Thums Up"
    inquired_at: str               # ISO 8601


@dataclass(frozen=True)
class QuotationState:
    quotation_number: str
    status: str
    total: str                     # "2400.00", INR
    valid_until: str               # ISO 8601
    followup_status: str           # "" while none is scheduled
    order_number: str              # "" until converted


@dataclass(frozen=True)
class ContactRef:
    external_id: str
    tags: tuple[str, ...] = ()
    created: bool = False


class CrmProvider(Protocol):
    name: str

    def upsert_retailer_contact(self, contact: RetailerContact, *, external_id: str | None) -> ContactRef:
        """Find the contact (by stored id, else by phone) and update it, or create it."""

    def update_sales_interest(self, ref: ContactRef, interest: SalesInterest) -> None:
        """Save the latest inquiry and intent on the contact."""

    def update_quotation_status(self, ref: ContactRef, state: QuotationState) -> None:
        """Save the latest quotation, its follow-up and its order on the contact."""

    def apply_sales_tags(self, ref: ContactRef, tags: list[str], *, managed: frozenset[str]) -> None:
        """Make `tags` the only ones of the `managed` set on the contact; leave other tags alone."""
