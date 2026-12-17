"""
Deterministic answers to stock, price and product questions.

Every fact comes from the database through the same code an order uses:
products through ProductResolver, price and stock through
order_validation.validate_order (retailer-specific price, free stock,
inactive products). Nothing is reserved or changed.

A question about a product that does not resolve to exactly one product
gets a clarifying question listing candidates. A question without a product name gets "which
product?". An order-status question is answered with the retailer's latest
order and its status.
"""

from dataclasses import dataclass, field
from decimal import Decimal

from sqlmodel import Session, select

from src.models.conversation import Conversation
from src.models.order import Order, OrderStatus
from src.services.ai.decision_engine import money, qty
from src.services.ai.product_resolver import ProductResolver
from src.services.ai.schemas import Intent, MessageUnderstanding
from src.services.order_validation import LineInput, validate_order

ANSWERABLE = (Intent.STOCK_ENQUIRY, Intent.PRICE_ENQUIRY, Intent.PRODUCT_ENQUIRY, Intent.ORDER_STATUS)
PRODUCT_QUESTIONS = (Intent.STOCK_ENQUIRY, Intent.PRICE_ENQUIRY, Intent.PRODUCT_ENQUIRY)
MAX_PRODUCTS = 3
REPLY_WHICH_PRODUCT = "Kis product ke baare mein poochh rahe hain? Product ka naam likhein."

_STATUS_TEXT = {
    OrderStatus.RECEIVED: "mil gaya hai, confirm hona baaki hai",
    OrderStatus.NEEDS_CLARIFICATION: "par team aapse kuch poochhegi",
    OrderStatus.PENDING_APPROVAL: "approval ke liye ruka hai",
    OrderStatus.CONFIRMED: "confirm ho gaya hai",
    OrderStatus.REJECTED: "reject ho gaya hai; team aapse baat karegi",
    OrderStatus.PROCESSING: "taiyaar ho raha hai",
    OrderStatus.DISPATCHED: "dispatch ho gaya hai",
    OrderStatus.DELIVERED: "deliver ho gaya hai",
    OrderStatus.CANCELLED: "cancel ho gaya hai",
}


@dataclass
class EnquiryAnswer:
    reply: str
    # True when a product was ambiguous and the reply is a question.
    clarification: bool
    # Amounts the reply may contain (for the reply guard).
    amounts: set[Decimal] = field(default_factory=set)


def _mentions(u: MessageUnderstanding) -> list[tuple[str, Decimal | None, str | None, str | None]]:
    found: list[tuple[str, Decimal | None, str | None, str | None]] = []
    for item in (u.extraction.items if u.extraction else []):
        if item.product_mention:
            found.append((item.product_mention, item.quantity, item.unit_mention, item.size_mention))
    if not found:
        for mention in u.intent.extracted_entities.get("product_mentions") or []:
            if isinstance(mention, str) and mention.strip():
                found.append((mention, None, None, None))
    return found[:MAX_PRODUCTS]


def answer_enquiry(session: Session, conversation: Conversation, u: MessageUnderstanding) -> EnquiryAnswer | None:
    primary = u.intent.intent
    if primary not in ANSWERABLE:
        return None
    if primary == Intent.ORDER_STATUS:
        return _order_status(session, conversation)
    mentions = _mentions(u)
    if not mentions:
        return EnquiryAnswer(REPLY_WHICH_PRODUCT, clarification=True)

    resolver = ProductResolver(session, conversation.distributor_id)
    questions: list[str] = []
    lines: list[LineInput] = []
    for index, (mention, quantity, unit, size) in enumerate(mentions):
        resolution = resolver.resolve(mention, size=size, unit=unit)
        if resolution.matched_product_id is None or resolution.requires_clarification:
            options = [a.product_name for a in resolution.alternative_matches[:3]]
            questions.append(f"'{mention}' mein kaunsa: {', '.join(options)}?" if options
                             else f"'{mention}' hamare paas nahi mila. Product ka naam dobara likhein.")
            continue
        lines.append(LineInput(line_id=str(index), product_id=resolution.matched_product_id,
                               quantity=quantity if quantity and quantity > 0 else Decimal("1"),
                               unit_mention=unit, product_mention=mention))
    if questions:
        return EnquiryAnswer(" ".join(questions), clarification=True)

    report = validate_order(session, conversation.distributor_id, conversation.retailer_id, lines)
    parts: list[str] = []
    amounts: set[Decimal] = set()
    for line, asked in zip(report.lines, lines, strict=True):
        name, unit = line.product_name or "Product", line.product_unit or ""
        if any(i.code.value == "PRODUCT_INACTIVE" for i in line.issues):
            parts.append(f"{name} abhi uplabdh nahi hai.")
            continue
        sentence = [name]
        if primary in (Intent.PRICE_ENQUIRY, Intent.PRODUCT_ENQUIRY) and line.unit_price is not None:
            sentence.append(f"{money(line.unit_price)} per {unit}".strip())
            amounts.add(line.unit_price)
        if primary in (Intent.STOCK_ENQUIRY, Intent.PRODUCT_ENQUIRY):
            available = line.available_quantity or Decimal("0")
            if available <= 0:
                sentence.append("abhi stock mein nahi hai")
            elif available >= asked.quantity:
                sentence.append(f"{qty(asked.quantity)} {unit} available hai" if asked.quantity > 1
                                else "stock mein hai")
            else:
                sentence.append(f"sirf {qty(available)} {unit} available hai")
        parts.append(": ".join([sentence[0], ", ".join(sentence[1:])]) + "." if len(sentence) > 1
                     else f"{name}.")
    return EnquiryAnswer(" ".join(parts) + " Order karna ho to quantity likhein.", clarification=False,
                         amounts=amounts)


def _order_status(session: Session, conversation: Conversation) -> EnquiryAnswer:
    """The retailer's most recent order, from the orders table (no dates or amounts are promised)."""
    order = session.exec(
        select(Order)
        .where(Order.distributor_id == conversation.distributor_id, Order.retailer_id == conversation.retailer_id)
        .order_by(Order.created_at.desc())
        .limit(1)
    ).first()
    if order is None:
        return EnquiryAnswer("Aapka koi order hamare record mein nahi mila.", clarification=False)
    return EnquiryAnswer(f"Aapka order {order.order_number} {_STATUS_TEXT.get(order.status, order.status.value)}.",
                         clarification=False)
