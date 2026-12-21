"""
One WhatsApp number (agent) shared by several distributors: which of them is a
message for?

route() decides before the message is stored for any tenant. From then on it is
handled like a message to that distributor's own number. In this order:

  1. Only distributors that have the sender as an active retailer count. One: it.
  2. An open "which distributor?" question is answered by a listed number or a name.
  3. A distributor named in the message ("Sharma se 5 peti Maggi").
  4. "haan" / "nahi": the distributor whose quotation is open.
  5. Products: the distributor the retailer is in the middle of an order with, if
     it sells them; else the only one that does.
  6. No product: the distributor the retailer last wrote to (CONTEXT_HOURS).

Whenever that leaves several, the retailer is asked and the message is held until
the answer. Nothing is ever chosen by price or by position in the list.

Deterministic on purpose (rules and catalogues, no LLM): a wrong choice here
would put an order with the wrong business.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID

from sqlmodel import Session, func, select

from src.core.config import settings
from src.integrations.messaging import ProviderError, UnsupportedByProvider
from src.integrations.phone import InvalidPhoneNumber, normalize_phone, stored_forms
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.models.notification import NotificationLanguage as L
from src.models.order_draft import DraftStatus, OrderDraft
from src.models.quotation import QuotationStatus, SalesQuotation
from src.models.retailer import Retailer
from src.models.shared_number_message import SharedMessageStatus as S
from src.models.shared_number_message import SharedNumberMessage
from src.services import notification_service, outbound_message_service, quotation_texts
from src.services.ai import rules
from src.services.ai.decision_engine import qty
from src.services.ai.lexicon import normalize
from src.services.ai.product_resolver import ClarificationReason, ProductResolver
from src.webhooks.base import MESSAGE_RECEIVED, NormalizedInboundMessage, ParsedEvent

logger = logging.getLogger(__name__)

# How long a question stays open, and how long the last distributor counts as the current one.
CONTEXT_HOURS = 24

QUESTION = {
    L.EN: "Hello {0}, you asked for {1}. It is available from these distributors of yours: {2}. "
          "Who would you like to order from? Please reply with the number.",
    L.HI: "नमस्ते {0}, आपने {1} मांगा है। यह आपके इन डिस्ट्रीब्यूटर के पास उपलब्ध है: {2}। "
          "किससे ऑर्डर करना है? उसका नंबर लिखकर जवाब दें।",
    L.HINGLISH: "Namaste {0}, aapne {1} maanga hai. Yeh aapke in distributors ke paas available hai: {2}. "
                "Kisse order karna hai? Uska number likh kar reply karein.",
}

# Words of a business name that do not tell two businesses apart.
_GENERIC = frozenset({
    "traders", "trader", "trading", "agency", "agencies", "distributor", "distributors", "enterprise", "enterprises",
    "store", "stores", "company", "and", "sons", "brothers", "bros", "pvt", "ltd", "limited", "private", "the", "new",
    "shri", "shree", "sri", "wholesale", "wholesalers", "marketing", "sales", "supply", "suppliers", "india", "kirana",
})
_ANSWER = re.compile(r"(?:no|number|option)?\s*(\d{1,2})(?:\s+(?:no|number|wala|wale|wali|se))*")
_PARTICLES = "se|ka|ki|ke|ko|wala|wale|wali|walo|से|का|की|के|को"


@dataclass
class _Candidate:
    """A distributor on this number that has the sender as a retailer."""

    distributor: Distributor
    retailer: Retailer
    resolver: ProductResolver
    open_quotation: str | None = None  # its number

    @property
    def id(self) -> UUID:
        return self.distributor.id

    @property
    def name(self) -> str:
        return self.distributor.business_name or self.distributor.name

    def sells(self, mention: str) -> bool:
        return self.resolver.resolve(mention).clarification_reason not in (
            ClarificationReason.NO_MATCH, ClarificationReason.EMPTY_MENTION)


@dataclass(frozen=True)
class Delivery:
    """A message to store for a distributor."""

    distributor_id: UUID
    event: ParsedEvent


# --- who could be meant -------------------------------------------------------------------

def _candidates(session: Session, distributor_ids: Sequence[UUID], phone: str, now: datetime) -> list[_Candidate]:
    found = []
    for distributor, retailer in session.exec(
        select(Distributor, Retailer).join(Retailer, Retailer.distributor_id == Distributor.id).where(
            Distributor.id.in_(distributor_ids), Distributor.is_active, Retailer.is_active,
            Retailer.phone.in_(stored_forms(phone)))
        .order_by(func.lower(Distributor.business_name), Distributor.id, Retailer.created_at)
    ).all():
        # A number stored twice at one distributor is refused later, by the webhook inbox.
        if not found or found[-1].id != distributor.id:
            found.append(_Candidate(distributor, retailer, ProductResolver(session, distributor.id)))
    for c in found:
        c.open_quotation = session.exec(
            select(SalesQuotation.quotation_number).where(
                SalesQuotation.distributor_id == c.id, SalesQuotation.retailer_id == c.retailer.id,
                SalesQuotation.valid_until > now,
                (SalesQuotation.status == QuotationStatus.SENT)
                | ((SalesQuotation.status == QuotationStatus.DRAFT) & SalesQuotation.outbound_delivery_id.is_not(None)))
            .order_by(SalesQuotation.created_at.desc()).limit(1)).first()
    return found


def _has_open_draft(session: Session, candidate: _Candidate, since: datetime) -> bool:
    return session.exec(
        select(OrderDraft.id).where(
            OrderDraft.distributor_id == candidate.id, OrderDraft.retailer_id == candidate.retailer.id,
            OrderDraft.status == DraftStatus.ACTIVE, OrderDraft.updated_at > since).limit(1)).first() is not None


def _name_words(candidate: _Candidate) -> list[str]:
    return normalize(candidate.name).split()


def _named(candidates: Sequence[_Candidate], text: str) -> list[_Candidate]:
    """The distributors the text names, by full name or by a word only that one has."""
    norm = f" {normalize(text)} "
    full = [c for c in candidates if f" {normalize(c.name)} " in norm]
    if len(full) == 1:
        return full
    said = set(norm.split())
    # "Maggi Agency" must not match every Maggi order, nor a shop writing its own name.
    excluded = set(_GENERIC)
    for c in candidates:
        excluded |= {t for p in c.resolver.catalog for t in p.tokens} | set(normalize(c.retailer.name).split())
    named = []
    for c in candidates:
        others = {w for o in candidates if o is not c for w in _name_words(o)}
        if any(len(w) >= 3 and w in said and w not in excluded and w not in others for w in _name_words(c)):
            named.append(c)
    return named


def _without_name(text: str, candidate: _Candidate) -> str:
    """The order itself: "Sharma se 5 peti Maggi" -> "5 peti Maggi" (else "Sharma" reads as part of a product)."""
    words = [re.escape(w) for w in _name_words(candidate)]
    own = [w for w in words if w not in _GENERIC] or words
    stripped = re.sub(rf"(?i)(?:\bfrom\s+)?(?<!\w)(?:{'|'.join(own)})(?!\w)(?:\s+(?:{'|'.join(words)})(?!\w))*"
                      rf"(?:\s+(?:{_PARTICLES})(?!\w))?", " ", text)
    return re.sub(r"[ \t]+", " ", stripped).strip(" ,:-") or text


# --- the message ---------------------------------------------------------------------------

def _mentions(text: str) -> tuple[list[str], str | None]:
    """Product names in the text, and how to repeat them to the retailer."""
    items = [i for i in rules.analyze(text).extraction.items if i.product_mention]
    if items:
        label = ", ".join(" ".join(filter(None, (qty(i.quantity) if i.quantity else None, i.unit_mention,
                                                i.product_mention, i.size_mention))) for i in items)
        return [i.product_mention for i in items], label[:200]
    names = rules.enquiry_mentions(text)
    norm, parts = normalize(text), []
    for name in names:  # these come without their quantity
        quantity = re.search(rf"(?<!\S)(\d[\d.]*) {re.escape(normalize(name).split()[0])}(?!\S)", norm) if normalize(name) else None
        parts.append(f"{quantity.group(1)} {name}" if quantity else name)
    return names, ", ".join(parts)[:200] or None


def _last_used(session: Session, agent_uuid: UUID, phone: str, since: datetime) -> UUID | None:
    return session.exec(
        select(SharedNumberMessage.distributor_id).where(
            SharedNumberMessage.agent_uuid == agent_uuid, SharedNumberMessage.phone == phone,
            SharedNumberMessage.status == S.ROUTED.value, SharedNumberMessage.updated_at > since)
        .order_by(SharedNumberMessage.updated_at.desc()).limit(1)).first()


def _choose(session: Session, candidates: list[_Candidate], text: str, current: _Candidate | None,
            since: datetime) -> tuple[list[_Candidate], str | None]:
    """The distributors the message can be for (one: decided), and the products it names."""
    if rules.analyze(text).extraction.confirmation is not None:
        waiting = [c for c in candidates if c.open_quotation]
        # A yes to the current distributor's question must not accept another one's quotation.
        if waiting and current is not None and current not in waiting and _has_open_draft(session, current, since):
            waiting = [c for c in candidates if c in waiting or c is current]
        return waiting or ([current] if current else candidates), None

    mentions, label = _mentions(text)
    known = [m for m in mentions if any(c.sells(m) for c in candidates)]
    if not known:
        return ([current] if current else candidates), None
    sellers = ([c for c in candidates if all(c.sells(m) for m in known)]
               or [c for c in candidates if any(c.sells(m) for m in known)])
    if current in sellers and (current.open_quotation or _has_open_draft(session, current, since)):
        return [current], label
    return sellers, label


def _answered(candidates: Sequence[_Candidate], options: Sequence[str], text: str) -> _Candidate | None:
    if match := _ANSWER.fullmatch(normalize(text)):
        position = int(match.group(1))
        chosen = options[position - 1] if 1 <= position <= len(options) else None
        return next((c for c in candidates if str(c.id) == chosen), None)
    if any(c.sells(m) for m in _mentions(text)[0] for c in candidates):
        return None  # a new order that names a distributor, not an answer
    named = _named(candidates, text)
    return named[0] if len(named) == 1 else None


def _ask(session: Session, agent_uuid: UUID, phone: str, event_id: str, options: Sequence[_Candidate],
         current: _Candidate | None, label: str | None) -> str | None:
    """Send the question. Returns an error if it can never be sent; raises ProviderError if a retry may help."""
    reader = current or options[0]
    language = notification_service.message_language(
        reader.retailer, notification_service.get_settings(session, reader.id))
    values = quotation_texts.template_values(
        reader.retailer.name[:100], label or ("ऑर्डर" if language == L.HI else "order"),
        ", ".join(f"{n}) {c.name[:60]}" + (f" ({c.open_quotation})" if c.open_quotation else "")
                  for n, c in enumerate(options, 1)))
    provider = outbound_message_service.provider_for_agent(agent_uuid)
    template = settings.whatsapp_template("CHOOSE_DISTRIBUTOR", language.value)
    try:
        if provider.supports_text:
            provider.send_text(to_phone=phone, text=QUESTION[language].format(*values), idempotency_key=event_id)
        elif template:
            provider.send_template(to_phone=phone, template_name=template, parameters=values, idempotency_key=event_id)
        else:
            return "NO_TEMPLATE: KIPPS_CHOOSE_DISTRIBUTOR_TEMPLATE is not set"
    except UnsupportedByProvider as exc:
        return f"UNSUPPORTED: {exc}"
    except ProviderError as exc:
        if exc.retryable:
            raise
        return f"{exc.code}: {exc.message}"
    return None


# --- entry points ---------------------------------------------------------------------------

def known_events(session: Session, agent_uuid: UUID, event_ids: Sequence[str]) -> set[str]:
    return set(session.exec(select(SharedNumberMessage.external_event_id).where(
        SharedNumberMessage.agent_uuid == agent_uuid, SharedNumberMessage.external_event_id.in_(event_ids))).all())


def route(session: Session, agent_uuid: UUID, distributor_ids: Sequence[UUID], phone: str, event: ParsedEvent, *,
          now: datetime | None = None) -> Delivery | None:
    """
    Record the message and return what to store for whom, or None if nothing is
    due yet. Runs in the caller's transaction and commits nothing, so the record
    and the stored message succeed or fail together.
    """
    now = now or utc_now()
    since = now - timedelta(hours=CONTEXT_HOURS)
    try:
        phone = normalize_phone(phone)
    except InvalidPhoneNumber:
        phone, event = phone[:20], replace(event, message=None)
    session.exec(select(func.pg_advisory_xact_lock(func.hashtextextended(f"{agent_uuid}:{phone}", 0))))
    if known_events(session, agent_uuid, [event.external_event_id]):
        return None  # another poller was faster

    def record(status: S, **fields) -> None:
        session.add(SharedNumberMessage(agent_uuid=agent_uuid, external_event_id=event.external_event_id, phone=phone,
                                        status=status.value, created_at=now, updated_at=now, **fields))
        session.flush()
        if status in (S.FAILED, S.UNKNOWN_SENDER):
            logger.warning("Message %s on shared agent %s: %s %s", event.external_event_id, agent_uuid, status.value,
                           fields.get("last_error") or "")

    if event.event_type != MESSAGE_RECEIVED or event.message is None:
        record(S.IGNORED)
        return None
    candidates = _candidates(session, distributor_ids, phone, now)
    if not candidates:
        record(S.UNKNOWN_SENDER)
        return None

    text = event.message.content or ""
    question = session.exec(
        select(SharedNumberMessage).where(
            SharedNumberMessage.agent_uuid == agent_uuid, SharedNumberMessage.phone == phone,
            SharedNumberMessage.status == S.WAITING.value)
        .order_by(SharedNumberMessage.created_at.desc()).limit(1)).first()
    last = _last_used(session, agent_uuid, phone, since)
    current = next((c for c in candidates if c.id == last), None)

    def close(status: S, distributor_id: UUID | None = None) -> None:
        question.status, question.distributor_id = status.value, distributor_id
        question.event, question.options, question.updated_at = None, None, now
        session.add(question)

    if question is not None and question.created_at <= since:
        close(S.REPLACED)
        question = None
    if question is not None:
        chosen = _answered(candidates, question.options or [], text)
        if chosen is not None:
            held = _load(question.event)
            close(S.ROUTED, chosen.id)
            record(S.ANSWER)
            return Delivery(chosen.id, held)
        if not any(c.sells(m) for m in _mentions(text)[0] for c in candidates):
            # Not an answer and not a new order: ask again about the order that is held.
            listed = [c for o in question.options or [] for c in candidates if str(c.id) == o] or candidates
            held = _load(question.event)
            _, label = _mentions(held.message.content or "")
            error = _ask(session, agent_uuid, phone, event.external_event_id, listed, current, label)
            question.options = [str(c.id) for c in listed]
            session.add(question)
            record(S.FAILED if error else S.ANSWER, last_error=error)
            return None
        close(S.REPLACED)

    named = _named(candidates, text)
    label = None
    if len(candidates) == 1:
        options = candidates
    elif len(named) == 1:
        options = named
        content = _without_name(text, named[0])
        event = replace(event, message=event.message.model_copy(update={"content": content}))
    else:
        options, label = _choose(session, named or candidates, text, current, since)
    if len(options) == 1:
        record(S.ROUTED, distributor_id=options[0].id)
        return Delivery(options[0].id, event)

    error = _ask(session, agent_uuid, phone, event.external_event_id, options, current, label)
    if error:
        record(S.FAILED, last_error=error[:500])
    else:
        record(S.WAITING, options=[str(c.id) for c in options], event=_dump(event))
    return None


def _dump(event: ParsedEvent) -> dict:
    return {"external_event_id": event.external_event_id, "event_type": event.event_type, "payload": event.payload,
            "message": event.message.model_dump(mode="json")}


def _load(data: dict) -> ParsedEvent:
    return ParsedEvent(data["external_event_id"], data["event_type"],
                       NormalizedInboundMessage.model_validate(data["message"]), data["payload"])
