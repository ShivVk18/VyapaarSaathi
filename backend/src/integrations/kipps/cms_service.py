"""
Kipps CMS (contacts) as a CrmProvider.

Documented at https://backend.kipps.ai/api/docs/ (contacts, tags and
custom-fields groups) and https://docs.kipps.ai/contacts/custom-fields.

Details the documentation leaves open, and what is done about them:
  - Whether PATCH replaces or merges `tags` and `custom_fields` is not
    stated. Both are therefore read first, merged here and written whole,
    which is correct either way.
  - `custom_fields` has no read schema. If a contact's value is neither empty
    nor an object, nothing is written rather than risk dropping its data.
  - The create response has no documented id, so a new contact is looked up
    by its phone number.
  - Custom fields must exist before contacts can use them, and an admin
    creates them: run `python -m src.cli kipps-setup --apply` once.
"""

from src.integrations.crm import ContactRef, QuotationState, RetailerContact, SalesInterest
from src.integrations.kipps.client import KippsClient
from src.integrations.kipps.schemas import Contact, ContactWriteRequest
from src.integrations.messaging import ProviderError
from src.integrations.phone import InvalidPhoneNumber, normalize_phone


F_RETAILER_ID = "vs_retailer_id"
F_INTENT = "vs_sales_intent"
F_INQUIRY = "vs_last_inquiry"
F_INQUIRED_AT = "vs_last_inquiry_at"
F_QUOTATION = "vs_quotation_number"
F_QUOTATION_STATUS = "vs_quotation_status"
F_QUOTATION_TOTAL = "vs_quotation_total"
F_VALID_UNTIL = "vs_quotation_valid_until"
F_FOLLOWUP = "vs_followup_status"
F_ORDER = "vs_order_number"
# Created as text fields by kipps-setup.
CUSTOM_FIELDS = (F_RETAILER_ID, F_INTENT, F_INQUIRY, F_INQUIRED_AT, F_QUOTATION, F_QUOTATION_STATUS,
                 F_QUOTATION_TOTAL, F_VALID_UNTIL, F_FOLLOWUP, F_ORDER)


def _same_phone(stored: str, e164: str) -> bool:
    try:
        return normalize_phone(stored) == e164
    except InvalidPhoneNumber:
        return False


class KippsCmsService:
    name = "kipps"

    def __init__(self, client: KippsClient | None = None) -> None:
        self._client = client

    @property
    def client(self) -> KippsClient:
        if self._client is None:
            self._client = KippsClient.from_settings()
        return self._client

    # --- helpers ----------------------------------------------------------------

    def _find(self, phone: str) -> Contact | None:
        # Search without "+": the stored format is whatever the contact was created with.
        for contact in self.client.search_contacts(phone.lstrip("+")[-10:]):
            if _same_phone(contact.phone_number, phone):
                return contact
        return None

    def _load(self, external_id: str | None, phone: str) -> Contact | None:
        if external_id:
            try:
                contact = self.client.get_contact(external_id)
                if _same_phone(contact.phone_number, phone):
                    return contact
            except ProviderError as exc:
                if exc.status_code != 404:
                    raise
        return self._find(phone)

    def _merge_fields(self, contact_id: str, values: dict[str, str]) -> None:
        current = self.client.get_contact(contact_id).custom_fields
        if current and not isinstance(current, dict):
            raise ProviderError("KIPPS_BAD_RESPONSE", "Kipps.AI custom_fields are not an object", retryable=False)
        merged = {**(current or {}), **values}
        if merged != current:
            self.client.update_contact(contact_id, ContactWriteRequest(
                custom_fields={k: "" if v is None else str(v) for k, v in merged.items()}))

    # --- CrmProvider ---------------------------------------------------------------

    def upsert_retailer_contact(self, contact: RetailerContact, *, external_id: str | None) -> ContactRef:
        found = self._load(external_id, contact.phone)
        created = found is None
        if found is None:
            self.client.create_contact(ContactWriteRequest(
                first_name=contact.name[:255], phone_number=contact.phone, source="WHATSAPP",
                custom_fields={F_RETAILER_ID: contact.retailer_id}))
            found = self._find(contact.phone)
            if found is None:
                raise ProviderError("KIPPS_CONTACT_NOT_VISIBLE", "created contact cannot be found yet", retryable=True)
        elif found.first_name != contact.name[:255]:
            self.client.update_contact(str(found.id), ContactWriteRequest(first_name=contact.name[:255]))
        return ContactRef(str(found.id), tuple(t.name for t in found.tags), created)

    def update_sales_interest(self, ref: ContactRef, interest: SalesInterest) -> None:
        self._merge_fields(ref.external_id, {
            F_INTENT: interest.intent, F_INQUIRY: interest.inquiry, F_INQUIRED_AT: interest.inquired_at})

    def update_quotation_status(self, ref: ContactRef, state: QuotationState) -> None:
        self._merge_fields(ref.external_id, {
            F_QUOTATION: state.quotation_number, F_QUOTATION_STATUS: state.status, F_QUOTATION_TOTAL: state.total,
            F_VALID_UNTIL: state.valid_until, F_FOLLOWUP: state.followup_status, F_ORDER: state.order_number})

    def apply_sales_tags(self, ref: ContactRef, tags: list[str], *, managed: frozenset[str]) -> None:
        kept = [t for t in ref.tags if t not in managed]
        wanted = [*kept, *tags]
        if set(wanted) != set(ref.tags):
            self.client.update_contact(ref.external_id, ContactWriteRequest(tags=wanted))
