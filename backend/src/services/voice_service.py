"""
Kipps.AI voice agent: a retailer phones, asks for prices, and accepts.

The agent calls two endpoints (api/v1/voice) during the call and speaks the
`say` text of the answer. The distributor comes from the agent's key
(VoiceKey), the retailer from the caller's phone number, never from what was
said. Prices come from the database exactly as for WhatsApp.

A quotation made here is a staff-style quotation (no conversation draft),
marked SENT because it was read out. So it expires, gets the usual WhatsApp
follow-up, and a "haan" on WhatsApp accepts it as well. Accepting on the call
uses the same path as WhatsApp: the quotation becomes ACCEPTED and the
AcceptedQuotationConverter creates the order in status RECEIVED. Staff
confirm it; nothing here confirms an order or reserves stock.
"""

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID

from sqlmodel import Session, select

from src.core.database import atomic
from src.core.request_context import AI_AGENT_ACTOR, Actor
from src.integrations.phone import InvalidPhoneNumber, normalize_phone, stored_forms
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.models.notification import NotificationLanguage
from src.models.quotation import QuotationStatus, SalesQuotation
from src.models.retailer import Retailer
from src.models.voice_key import VoiceKey
from src.services import notification_service, quotation_service
from src.services.ai.analyzer import get_analyzer
from src.services.ai.decision_engine import qty
from src.services.ai.enquiry import _mentions
from src.services.ai.product_resolver import ProductResolver
from src.services.audit_service import audit
from src.services.exceptions import ConflictError, NotFoundError, ServiceError
from src.services.order_validation import STOCK_ISSUES, LineInput, validate_order


KEY_PREFIX = "vsv_"
NOTE = "Voice call"
MAX_ORDER_TEXT = 500

L = NotificationLanguage


# --- keys ----------------------------------------------------------------------------------

def _digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def issue_key(session: Session, distributor_id: UUID, *, actor: Actor) -> str:
    """A new key for the distributor's voice agent. Any previous key stops working. Shown once."""
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    with atomic(session):
        if session.get(Distributor, distributor_id) is None:
            raise NotFoundError("DISTRIBUTOR_NOT_FOUND", "Distributor not found")
        row = session.exec(select(VoiceKey).where(VoiceKey.distributor_id == distributor_id)
                           .with_for_update()).first() or VoiceKey(distributor_id=distributor_id, key_hash="", key_hint="")
        row.key_hash, row.key_hint, row.last_used_at, row.updated_at = _digest(key), key[-4:], None, utc_now()
        session.add(row)
        session.flush()
        audit(session, actor, distributor_id, "voice.key_issued", "voice_key", row.id, new_values={"key_hint": row.key_hint})
    return key


def revoke_key(session: Session, distributor_id: UUID, *, actor: Actor) -> bool:
    with atomic(session):
        row = session.exec(select(VoiceKey).where(VoiceKey.distributor_id == distributor_id)).first()
        if row is None:
            return False
        audit(session, actor, distributor_id, "voice.key_revoked", "voice_key", row.id,
              old_values={"key_hint": row.key_hint})
        session.delete(row)
    return True


def distributor_for_key(session: Session, key: str | None) -> UUID | None:
    """The active distributor whose voice agent holds this key, or None."""
    if not key or not key.startswith(KEY_PREFIX):
        return None
    digest = _digest(key)
    row = session.exec(select(VoiceKey).where(VoiceKey.key_hash == digest)).first()
    if row is None or not hmac.compare_digest(row.key_hash, digest):
        return None
    distributor = session.get(Distributor, row.distributor_id)
    if distributor is None or not distributor.is_active:
        return None
    row.last_used_at = utc_now()
    session.add(row)
    session.commit()
    return distributor.id


# --- what the agent says ------------------------------------------------------------------------

TEXT: dict[str, dict[NotificationLanguage, str]] = {
    "unknown_caller": {
        L.HINGLISH: "Maaf kijiye, yeh number hamare retailers mein nahi hai. Hamari team aapse sampark karegi.",
        L.HI: "माफ़ कीजिए, यह नंबर हमारे रिटेलर्स में नहीं है। हमारी टीम आपसे संपर्क करेगी।",
        L.EN: "Sorry, this number is not registered with us. Our team will get in touch with you.",
    },
    "which_items": {
        L.HINGLISH: "Kaunsa saman aur kitni quantity chahiye?",
        L.HI: "कौन सा सामान और कितनी मात्रा चाहिए?",
        L.EN: "Which products and what quantity do you need?",
    },
    "which_one": {
        L.HINGLISH: "{mention} mein kaunsa chahiye: {options}?",
        L.HI: "{mention} में कौन सा चाहिए: {options}?",
        L.EN: "Which {mention} do you mean: {options}?",
    },
    "not_found": {
        L.HINGLISH: "{mention} hamare paas nahi mila.",
        L.HI: "{mention} हमारे पास नहीं मिला।",
        L.EN: "We could not find {mention}.",
    },
    "how_many": {
        L.HINGLISH: "{product} kitna chahiye?",
        L.HI: "{product} कितना चाहिए?",
        L.EN: "How much {product} do you need?",
    },
    "short": {
        L.HINGLISH: "{product} abhi sirf {available} {unit} hai.",
        L.HI: "{product} अभी सिर्फ़ {available} {unit} है।",
        L.EN: "Only {available} {unit} of {product} is in stock.",
    },
    "out": {
        L.HINGLISH: "{product} abhi stock mein nahi hai.",
        L.HI: "{product} अभी स्टॉक में नहीं है।",
        L.EN: "{product} is out of stock.",
    },
    "cannot_quote": {
        L.HINGLISH: "Abhi iska rate nahi de sakte. Hamari team aapko call karegi.",
        L.HI: "अभी इसका रेट नहीं दे सकते। हमारी टीम आपको कॉल करेगी।",
        L.EN: "We cannot give a price for this right now. Our team will call you.",
    },
    "quoted": {
        L.HINGLISH: "{lines}. Total {total}. Quotation number {number}. Order confirm karein?",
        L.HI: "{lines}। कुल {total}। कोटेशन नंबर {number}। ऑर्डर कन्फ़र्म करें?",
        L.EN: "{lines}. Total {total}. Quotation number {number}. Shall I place the order?",
    },
    "line": {
        L.HINGLISH: "{quantity} {unit} {product}, {price} per {unit}",
        L.HI: "{quantity} {unit} {product}, {price} प्रति {unit}",
        L.EN: "{quantity} {unit} {product} at {price} per {unit}",
    },
    "accepted": {
        L.HINGLISH: "Dhanyavaad! Aapka order {number} note ho gaya hai. Hamari team jaldi confirm karegi.",
        L.HI: "धन्यवाद! आपका ऑर्डर {number} नोट हो गया है। हमारी टीम जल्दी कन्फ़र्म करेगी।",
        L.EN: "Thank you! Your order for {number} has been noted. Our team will confirm it shortly.",
    },
    "no_quotation": {
        L.HINGLISH: "Yeh quotation nahi mila. Kya main naya rate bataun?",
        L.HI: "यह कोटेशन नहीं मिला। क्या मैं नया रेट बताऊँ?",
        L.EN: "I could not find that quotation. Shall I give you a fresh price?",
    },
    "expired": {
        L.HINGLISH: "Quotation {number} ki validity khatam ho gayi hai. Kya main naya rate bataun?",
        L.HI: "कोटेशन {number} की वैधता ख़त्म हो गई है। क्या मैं नया रेट बताऊँ?",
        L.EN: "Quotation {number} has expired. Shall I give you a fresh price?",
    },
    "closed": {
        L.HINGLISH: "Quotation {number} ab khula nahi hai. Kya main naya rate bataun?",
        L.HI: "कोटेशन {number} अब खुला नहीं है। क्या मैं नया रेट बताऊँ?",
        L.EN: "Quotation {number} is no longer open. Shall I give you a fresh price?",
    },
}

_RUPEES = {L.HINGLISH: ("rupaye", "paise"), L.HI: ("रुपये", "पैसे"), L.EN: ("rupees", "paise")}


def spoken_amount(amount: Decimal, language: NotificationLanguage) -> str:
    """350.50 -> "350 rupaye 50 paise": read aloud correctly by a voice, unlike "₹350.50"."""
    value = amount.quantize(Decimal("0.01"))
    rupees, paise = divmod(int(value * 100), 100)
    unit, sub = _RUPEES[language]
    return f"{rupees} {unit}" + (f" {paise} {sub}" if paise else "")


def _say(language: NotificationLanguage, key: str, **values) -> str:
    return TEXT[key][language].format(**values)


# --- answers -------------------------------------------------------------------------------------

@dataclass(frozen=True)
class VoiceLine:
    product: str
    quantity: Decimal
    unit: str
    unit_price: Decimal
    line_total: Decimal


@dataclass(frozen=True)
class VoiceReply:
    # QUOTED, NEEDS_DETAILS, OUT_OF_STOCK, CANNOT_QUOTE, UNKNOWN_CALLER,
    # ACCEPTED, QUOTATION_NOT_FOUND, QUOTATION_EXPIRED, QUOTATION_CLOSED
    status: str
    say: str
    quotation_number: str | None = None
    total_amount: Decimal | None = None
    items: list[VoiceLine] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in ("QUOTED", "ACCEPTED")


def _retailer(session: Session, distributor_id: UUID, phone: str) -> Retailer | None:
    try:
        e164 = normalize_phone(phone)
    except InvalidPhoneNumber:
        return None
    return session.exec(select(Retailer).where(
        Retailer.distributor_id == distributor_id, Retailer.is_active == True,  # noqa: E712
        Retailer.phone.in_(stored_forms(e164)))).first()


def _language(session: Session, distributor_id: UUID, retailer: Retailer | None) -> NotificationLanguage:
    tenant = notification_service.get_settings(session, distributor_id)
    return notification_service.message_language(retailer, tenant) if retailer else tenant.default_language


def quote(session: Session, distributor_id: UUID, *, phone: str, order: str) -> VoiceReply:
    """Price what the caller asked for and issue a quotation, or say what is missing."""
    retailer = _retailer(session, distributor_id, phone)
    language = _language(session, distributor_id, retailer)
    if retailer is None:
        return VoiceReply("UNKNOWN_CALLER", _say(language, "unknown_caller"))

    understanding = get_analyzer().understand(order[:MAX_ORDER_TEXT])
    mentions = _mentions(understanding)
    if not mentions:
        return VoiceReply("NEEDS_DETAILS", _say(language, "which_items"))

    resolver = ProductResolver(session, distributor_id)
    questions: list[str] = []
    wanted: dict[UUID, Decimal] = {}
    names: dict[UUID, str] = {}
    for mention, quantity, unit, size in mentions:
        resolution = resolver.resolve(mention, size=size, unit=unit)
        if resolution.matched_product_id is None or resolution.requires_clarification:
            options = [a.product_name for a in resolution.alternative_matches[:3]]
            questions.append(_say(language, "which_one", mention=mention, options=", ".join(options)) if options
                             else _say(language, "not_found", mention=mention))
            continue
        if quantity is None:
            questions.append(_say(language, "how_many", product=resolution.matched_product_name))
            continue
        product_id = resolution.matched_product_id
        wanted[product_id] = wanted.get(product_id, Decimal(0)) + quantity
        names[product_id] = resolution.matched_product_name
    if questions:
        return VoiceReply("NEEDS_DETAILS", " ".join(questions))

    report = validate_order(session, distributor_id, retailer.id, [
        LineInput(line_id=str(n), product_id=pid, quantity=q) for n, (pid, q) in enumerate(wanted.items())])
    shortages = [
        _say(language, "out", product=line.product_name) if not line.available_quantity
        else _say(language, "short", product=line.product_name, available=qty(line.available_quantity),
                  unit=line.product_unit or "")
        for line in report.lines if any(i.code in STOCK_ISSUES for i in line.issues)]
    if shortages:
        return VoiceReply("OUT_OF_STOCK", " ".join(shortages))

    try:
        with atomic(session):
            lines = quotation_service.price_lines(session, distributor_id, retailer.id, list(wanted.items()))
            quotation = quotation_service._issue_in_tx(session, SalesQuotation(
                distributor_id=distributor_id, retailer_id=retailer.id, notes=NOTE,
                quotation_number="", subtotal=Decimal(0), total_amount=Decimal(0),
                valid_until=quotation_service._valid_until(session, distributor_id, None, utc_now())),
                lines, AI_AGENT_ACTOR)
            # It was read out to the retailer: that is the sending.
            quotation_service.mark_sent_in_tx(session, quotation, actor=AI_AGENT_ACTOR)
    except ServiceError:
        return VoiceReply("CANNOT_QUOTE", _say(language, "cannot_quote"))

    items = [VoiceLine(i.product_name_snapshot, i.quantity, i.unit_snapshot, i.unit_price, i.line_total)
             for i in quotation_service.items_of(session, quotation.id)]
    spoken = "; ".join(_say(language, "line", quantity=qty(i.quantity), unit=i.unit, product=i.product,
                            price=spoken_amount(i.unit_price, language)) for i in items)
    say = _say(language, "quoted", lines=spoken, total=spoken_amount(quotation.total_amount, language),
               number=_spoken_number(quotation.quotation_number))
    return VoiceReply("QUOTED", say, quotation.quotation_number, quotation.total_amount, items)


def _spoken_number(number: str) -> str:
    """QTN-000012 -> "12": the agent should say a short number, and accepts either form back."""
    return str(int(number.rsplit("-", 1)[-1])) if re.fullmatch(r"QTN-\d+", number) else number


def _quotation_number(raw: str) -> str | None:
    digits = re.sub(r"\D", "", raw or "")
    return f"QTN-{int(digits):06d}" if digits and len(digits) <= 9 else None


def accept(session: Session, distributor_id: UUID, *, phone: str, quotation_number: str) -> VoiceReply:
    """The caller said yes to a quotation of theirs. The order is created RECEIVED for staff to confirm."""
    retailer = _retailer(session, distributor_id, phone)
    language = _language(session, distributor_id, retailer)
    if retailer is None:
        return VoiceReply("UNKNOWN_CALLER", _say(language, "unknown_caller"))
    number = _quotation_number(quotation_number)
    if number is None:
        return VoiceReply("QUOTATION_NOT_FOUND", _say(language, "no_quotation"))

    quotation = session.exec(select(SalesQuotation).where(
        SalesQuotation.distributor_id == distributor_id, SalesQuotation.retailer_id == retailer.id,
        SalesQuotation.quotation_number == number)).first()
    if quotation is None:
        status = "QUOTATION_NOT_FOUND"
    elif quotation.status in (QuotationStatus.ACCEPTED, QuotationStatus.CONVERTED):
        status = "ACCEPTED"  # said yes twice
    else:
        try:
            # Same as staff recording a yes: only a SENT quotation, expiry checked, the draft kept in step.
            quotation = quotation_service.accept_quotation(session, distributor_id, quotation.id, actor=AI_AGENT_ACTOR)
            status = "ACCEPTED"
        except ConflictError as exc:
            status = "QUOTATION_EXPIRED" if exc.code == "QUOTATION_EXPIRED" else "QUOTATION_CLOSED"

    spoken = _spoken_number(number)
    say = {
        "ACCEPTED": lambda: _say(language, "accepted", number=spoken),
        "QUOTATION_NOT_FOUND": lambda: _say(language, "no_quotation"),
        "QUOTATION_EXPIRED": lambda: _say(language, "expired", number=spoken),
        "QUOTATION_CLOSED": lambda: _say(language, "closed", number=spoken),
    }[status]()
    return VoiceReply(status, say, number, quotation.total_amount if quotation else None)
