"""
Context management: applies what a message says to the conversation's
draft.

The context is always one conversation (so one retailer of one
distributor): its active draft and that retailer's own past orders. Lines
are changed only through the operations below. Products are resolved
only through ProductResolver (this distributor's active catalogue), and
order history only through queries filtered by distributor and retailer.

Supported:
  - new lines and additions ("aur 5 oil ke dabbe add kar do");
  - quantity corrections ("5 ke badle 10", "2 kam bhejna", "Maggi 10 kar do");
  - removals ("Maggi hata do");
  - answers to open questions: a number or name choosing an option, a
    quantity for a line missing one, "haan" accepting a proposal;
  - repeat orders ("kal wala order repeat kar do"): the referenced order is
    looked up and its items copied as new lines, which are then validated
    against today's catalogue, stock and prices and shown to the retailer
    before anything is confirmed;
  - previous-rate requests, recorded for validation (prices never change).
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field
from sqlmodel import Session, select

from src.models.order import Order, OrderStatus
from src.models.order_draft import DecisionOutcome
from src.models.order_item import OrderItem
from src.models.product import Product
from src.services.ai.lexicon import compact, normalize, sizes_in
from src.services.ai.product_resolver import CatalogProduct, ProductResolver, score_product
from src.services.ai.rules import plain_decimal
from src.services.ai.schemas import Confirmation, DayHint, ExtractedItem, ItemOperation, OrderExtraction


IST = timezone(timedelta(hours=5, minutes=30))
REFERENCE_MATCH = 0.6
_ORDINALS = {"pehla": 1, "pahla": 1, "first": 1, "doosra": 2, "dusra": 2, "second": 2,
             "teesra": 3, "tisra": 3, "third": 3, "chautha": 4, "fourth": 4}
_OPTION_TYPES = {"PRODUCT_AMBIGUOUS", "PRODUCT_UNRESOLVED", "INSUFFICIENT_STOCK", "NO_INVENTORY", "PRODUCT_INACTIVE"}
_QUANTITY_TYPES = {"QUANTITY_MISSING", "QUANTITY_INVALID", "QUANTITY_NOT_WHOLE", "QUANTITY_TOO_LARGE",
                   "UNIT_CONVERSION_UNDEFINED", "DUPLICATE_PRODUCT"}


class DraftLine(BaseModel):
    line_id: str = Field(default_factory=lambda: uuid4().hex[:12])
    product_mention: str | None = None
    unit_mention: str | None = None
    size_mention: str | None = None
    quantity: Decimal | None = None
    product_id: UUID | None = None
    product_name: str | None = None
    product_unit: str | None = None
    match_confidence: float | None = None
    matching_method: str | None = None
    unresolved_reason: str | None = None
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    # Previews from the last validation (database prices).
    unit_price: Decimal | None = None
    price_source: str | None = None
    subtotal: Decimal | None = None
    source: str = "MESSAGE"
    repeat_of_order_id: UUID | None = None

    def dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


@dataclass
class ApplyResult:
    lines: list[DraftLine]
    changes: list[dict[str, Any]] = field(default_factory=list)
    acknowledged: set[str] = field(default_factory=set)
    retailer_confirmed: bool = False
    cancel_draft: bool = False
    # Questions that come from interpreting the message itself
    # ("which item should change?"), asked in addition to validation's.
    questions: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.changes)


class AnswerError(ValueError):
    pass


def _q(value: Decimal | None) -> str | None:
    return str(value) if value is not None else None


class ContextManager:
    def __init__(self, session: Session, distributor_id: UUID, retailer_id: UUID,
                 resolver: ProductResolver, *, now: datetime | None = None) -> None:
        self.session = session
        self.distributor_id = distributor_id
        self.retailer_id = retailer_id
        self.resolver = resolver
        self.now = now or datetime.now(timezone.utc)

    # --- resolution ------------------------------------------------------------

    def _resolve_into(self, line: DraftLine) -> None:
        if not line.product_mention:
            return
        res = self.resolver.resolve(line.product_mention, size=line.size_mention, unit=line.unit_mention)
        line.candidates = [a.model_dump(mode="json") for a in res.alternative_matches]
        line.match_confidence = res.confidence
        line.matching_method = res.matching_method.value
        if res.requires_clarification:
            line.product_id = line.product_name = line.product_unit = None
            line.unresolved_reason = res.clarification_reason.value if res.clarification_reason else None
        else:
            line.product_id, line.product_name, line.product_unit = (
                res.matched_product_id, res.matched_product_name, res.matched_unit)
            line.unresolved_reason = None

    def set_product(self, line: DraftLine, product_id: UUID) -> None:
        product = self.session.exec(select(Product).where(
            Product.id == product_id, Product.distributor_id == self.distributor_id,
            Product.is_active == True,  # noqa: E712
        )).first()
        if product is None:
            raise AnswerError("PRODUCT_NOT_FOUND")
        line.product_id, line.product_name, line.product_unit = product.id, product.name, product.unit
        line.unresolved_reason, line.candidates = None, []
        line.match_confidence, line.matching_method = 1.0, "SELECTED"
        if line.unit_mention and line.unit_mention != product.unit:
            line.unit_mention = None  # the chosen product defines the unit

    # --- targeting existing lines ---------------------------------------------

    def _target(self, lines: list[DraftLine], item: ExtractedItem) -> tuple[DraftLine | None, str | None]:
        if item.product_mention:
            scored = []
            for line in lines:
                score = 0.0
                if line.product_name:
                    score, _ = score_product(item.product_mention, CatalogProduct.build(
                        id=line.product_id or uuid4(), name=line.product_name, sku="", unit=line.product_unit or ""))
                if line.product_mention and compact(line.product_mention) == compact(item.product_mention):
                    score = 1.0
                scored.append((score, line))
            scored.sort(key=lambda t: -t[0])
            good = [s for s in scored if s[0] >= REFERENCE_MATCH]
            if good and (len(good) == 1 or good[0][0] - good[1][0] >= 0.08):
                return good[0][1], None
            if len(good) > 1:
                return None, f"'{item.product_mention}' se kaunsa item matlab hai? " + ", ".join(
                    (s[1].product_name or s[1].product_mention or "?") for s in good[:4])
            return None, None
        if item.from_quantity is not None:
            matches = [line for line in lines if line.quantity == item.from_quantity]
            if len(matches) == 1:
                return matches[0], None
        if len(lines) == 1:
            return lines[0], None
        if not lines:
            return None, "Abhi koi order nahi hai. Kya bhejna hai?"
        listed = ", ".join(f"{line.product_name or line.product_mention} ({line.quantity or '?'})" for line in lines[:6])
        return None, f"Kis item ki quantity badalni hai? {listed}"

    # --- answers ---------------------------------------------------------------

    def apply_answer(
        self, lines: list[DraftLine], clarification: dict[str, Any], *,
        product_id: UUID | None = None, quantity: Decimal | None = None, accept: bool | None = None,
    ) -> tuple[dict[str, Any] | None, str | None, bool]:
        """
        Apply an answer to one open question. Returns (change, acknowledged_key,
        cancel_draft). Raises AnswerError if the answer does not fit the question.
        """
        ctype = clarification["type"]
        line = next((l for l in lines if l.line_id == clarification.get("line_id")), None)

        if ctype in ("DUPLICATE_ORDER", "PRICE_CHANGED_SINCE_LAST_ORDER"):
            if accept is True:
                return {"op": "ACKNOWLEDGE", "issue": clarification["id"]}, clarification["id"], False
            if accept is False and ctype == "DUPLICATE_ORDER":
                return {"op": "CANCEL", "reason": "duplicate order declined"}, None, True
            raise AnswerError("ANSWER_REQUIRES_ACCEPT")

        if line is None:
            raise AnswerError("CLARIFICATION_NOT_FOUND")

        if product_id is not None:
            options = {str(o["product_id"]) for o in clarification.get("options", [])}
            if ctype in ("INSUFFICIENT_STOCK", "NO_INVENTORY") and options and str(product_id) not in options:
                raise AnswerError("PRODUCT_NOT_AN_OPTION")
            before = line.product_id
            self.set_product(line, product_id)
            change = {"op": "SET_PRODUCT", "line_id": line.line_id, "from": _q(before), "to": str(product_id)}
            if quantity is not None:
                line.quantity = quantity
                change["quantity"] = str(quantity)
            return change, None, False

        if quantity is not None:
            if quantity <= 0:
                raise AnswerError("QUANTITY_INVALID")
            before = line.quantity
            line.quantity = quantity
            if ctype == "UNIT_CONVERSION_UNDEFINED":
                line.unit_mention = line.product_unit  # quantity now given in the product's unit
            return {"op": "SET", "line_id": line.line_id, "from": _q(before), "to": str(quantity)}, None, False

        if accept is True and clarification.get("proposed_quantity"):
            before = line.quantity
            line.quantity = Decimal(clarification["proposed_quantity"])
            return {"op": "SET", "line_id": line.line_id, "from": _q(before), "to": str(line.quantity),
                    "reason": "accepted available quantity"}, None, False
        if accept is True and len(clarification.get("options", [])) == 1 and ctype in ("INSUFFICIENT_STOCK", "NO_INVENTORY"):
            return self.apply_answer(lines, clarification, product_id=UUID(clarification["options"][0]["product_id"]))
        if accept is False and ctype in ("INSUFFICIENT_STOCK", "NO_INVENTORY", "PRODUCT_INACTIVE"):
            lines.remove(line)
            return {"op": "REMOVE", "line_id": line.line_id, "reason": "declined"}, None, False
        raise AnswerError("ANSWER_DOES_NOT_FIT")

    def _option_from_text(self, text: str, clarification: dict[str, Any]) -> UUID | None:
        options = clarification.get("options") or []
        if not options:
            return None
        norm = normalize(text)
        words = norm.split()
        index = None
        if len(words) <= 3:
            for w in words:
                if w in _ORDINALS:
                    index = _ORDINALS[w]
                elif w.isdigit() and len(words) <= 2:
                    index = int(w)
        if index is not None and 1 <= index <= len(options):
            return UUID(options[index - 1]["product_id"])
        res = self.resolver.resolve_within(text, [UUID(o["product_id"]) for o in options])
        if not res.requires_clarification and res.matched_product_id:
            return res.matched_product_id
        # "250g wala" / "250 wala" -> the one option with that pack size
        text_sizes = sizes_in(text)
        numbers = set(re.findall(r"(?<![\d.])\d+(?:\.\d+)?", norm))
        for wanted in (lambda sizes: bool(sizes & text_sizes),
                       lambda sizes: any(re.match(r"\d+(?:\.\d+)?", s).group(0) in numbers for s in sizes)):
            hits = [o for o in options if wanted(sizes_in(o["product_name"]))]
            if len(hits) == 1:
                return UUID(hits[0]["product_id"])
        return None

    # --- repeat orders ---------------------------------------------------------

    def find_reference_order(self, day_hint: DayHint | None) -> tuple[Order | None, list[Order]]:
        """The retailer's order being referred to, or the candidates if unclear."""
        since = self.now - timedelta(days=21)
        orders = list(self.session.exec(
            select(Order).where(
                Order.distributor_id == self.distributor_id,
                Order.retailer_id == self.retailer_id,
                Order.status.notin_([OrderStatus.CANCELLED, OrderStatus.REJECTED]),
                Order.created_at >= since,
            ).order_by(Order.created_at.desc())
        ).all())
        today = self.now.astimezone(IST).date()
        if day_hint == DayHint.YESTERDAY:
            orders = [o for o in orders if o.created_at.astimezone(IST).date() == today - timedelta(days=1)]
        elif day_hint == DayHint.TODAY:
            orders = [o for o in orders if o.created_at.astimezone(IST).date() == today]
        elif day_hint == DayHint.LAST_WEEK:
            orders = [o for o in orders if 7 <= (today - o.created_at.astimezone(IST).date()).days <= 14]
        else:
            orders = orders[:1]
        if len(orders) == 1:
            return orders[0], orders
        return None, orders

    def _repeat(self, lines: list[DraftLine], extraction: OrderExtraction, result: ApplyResult) -> None:
        hint = extraction.order_reference.day_hint if extraction.order_reference else None
        order, candidates = self.find_reference_order(hint)
        if order is None:
            if candidates:
                result.questions.append("Kaunsa order repeat karna hai? " + ", ".join(o.order_number for o in candidates[:5]))
            else:
                result.questions.append("Pichla order nahi mila. Kripya batayein kya bhejna hai.")
            return
        items = self.session.exec(select(OrderItem).where(OrderItem.order_id == order.id)
                                  .order_by(OrderItem.created_at, OrderItem.id)).all()
        products = {p.id: p for p in self.session.exec(select(Product).where(
            Product.id.in_([i.product_id for i in items]), Product.distributor_id == self.distributor_id)).all()}
        for item in items:
            product = products.get(item.product_id)
            existing = next((l for l in lines if l.product_id == item.product_id), None)
            if existing:
                result.questions.append(f"{existing.product_name} pehle se order mein hai; quantity nahi badli.")
                continue
            line = DraftLine(
                product_mention=item.product_name_snapshot, quantity=plain_decimal(item.quantity),
                product_id=item.product_id, product_name=product.name if product else item.product_name_snapshot,
                product_unit=product.unit if product else None, match_confidence=1.0,
                matching_method="REPEAT_ORDER", source="REPEAT", repeat_of_order_id=order.id,
            )
            lines.append(line)
        result.changes.append({"op": "REPEAT_ORDER", "order_id": str(order.id), "order_number": order.order_number,
                               "item_count": len(items)})

    # --- main entry -----------------------------------------------------------

    def apply(
        self,
        *,
        lines: list[DraftLine],
        clarifications: list[dict[str, Any]],
        decision: DecisionOutcome | None,
        extraction: OrderExtraction,
        raw_text: str,
    ) -> ApplyResult:
        lines = [l.model_copy(deep=True) for l in lines]
        result = ApplyResult(lines=lines)
        items = list(extraction.items)
        named = [i for i in items if i.product_mention]
        first_open = clarifications[0] if clarifications else None

        # 1. yes / no replies to the open question or the final summary
        if extraction.confirmation is not None and not named:
            lone_qty = next((i.quantity for i in items if i.quantity), None)
            if extraction.confirmation == Confirmation.YES:
                target = next((c for c in clarifications if c.get("accepts_yes")), None)
                if target:
                    change, ack, cancel = self.apply_answer(lines, target, accept=True, quantity=lone_qty
                                                            if target.get("proposed_quantity") and lone_qty
                                                            and lone_qty <= Decimal(target["proposed_quantity"]) else None)
                    self._record(result, change, ack, cancel)
                elif not clarifications and decision in (DecisionOutcome.READY_FOR_CONFIRMATION,
                                                         DecisionOutcome.CREDIT_LIMIT_EXCEEDED):
                    result.retailer_confirmed = True
                return result
            target = next((c for c in clarifications if c["type"] == "DUPLICATE_ORDER"), None)
            if target:
                self._record(result, *self.apply_answer(lines, target, accept=False))
            else:
                result.questions.append("Theek hai. Kya badlav karna hai?")
            return result

        # 2. a choice among offered options ("1", "100g wala")
        if first_open and first_open["type"] in _OPTION_TYPES and not any(i.quantity and i.product_mention for i in items):
            chosen = self._option_from_text(raw_text, first_open)
            if chosen:
                line = next((l for l in lines if l.line_id == first_open.get("line_id")), None)
                lone_qty = next((i.quantity for i in items if i.quantity and not i.product_mention), None)
                # "2" chose option 2; it is a quantity only if the line still lacks one
                # and the message said more than the number.
                fill = lone_qty if line is not None and line.quantity is None and len(normalize(raw_text).split()) > 1 else None
                change, _, _ = self.apply_answer(lines, first_open, product_id=chosen, quantity=fill)
                self._record(result, change)
                return result

        # 3. order lines and corrections
        for item in items:
            self._apply_item(lines, item, clarifications, result)

        # 4. repeat a previous order
        if extraction.order_reference is not None:
            self._repeat(lines, extraction, result)
        return result

    def _record(self, result: ApplyResult, change: dict | None, ack: str | None = None, cancel: bool = False) -> None:
        if change:
            result.changes.append(change)
        if ack:
            result.acknowledged.add(ack)
        result.cancel_draft = result.cancel_draft or cancel

    def _apply_item(self, lines: list[DraftLine], item: ExtractedItem, clarifications: list[dict], result: ApplyResult) -> None:
        op = item.operation
        if op == ItemOperation.ADD:
            if not item.product_mention:
                # A bare quantity answers "kitna chahiye?" for the line that asked.
                waiting = next((c for c in clarifications if c["type"] in _QUANTITY_TYPES), None)
                line = next((l for l in lines if waiting and l.line_id == waiting.get("line_id")), None)
                if line is None:
                    missing = [l for l in lines if l.quantity is None]
                    line = missing[0] if len(missing) == 1 else None
                if line is not None and item.quantity is not None:
                    change, _, _ = self.apply_answer(lines, waiting or {"type": "QUANTITY_MISSING", "id": "", "line_id": line.line_id},
                                                     quantity=item.quantity)
                    if item.unit_mention and not (waiting and waiting["type"] == "UNIT_CONVERSION_UNDEFINED"):
                        line.unit_mention = item.unit_mention
                    self._record(result, change)
                else:
                    result.questions.append(f"{item.quantity} kis product ke liye? Product ka naam batayein.")
                return

            new = DraftLine(product_mention=item.product_mention, unit_mention=item.unit_mention,
                            size_mention=item.size_mention, quantity=item.quantity)
            self._resolve_into(new)
            same = next((l for l in lines if new.product_id and l.product_id == new.product_id), None) or next(
                (l for l in lines if not l.product_id and not new.product_id and l.product_mention
                 and compact(l.product_mention) == compact(new.product_mention or "")), None)
            if same is not None:
                if same.quantity is not None and new.quantity is not None and (same.unit_mention or None) in (None, new.unit_mention) \
                        and (new.unit_mention or None) in (None, same.unit_mention):
                    before = same.quantity
                    same.quantity = plain_decimal(same.quantity + new.quantity)
                    result.changes.append({"op": "INCREASE", "line_id": same.line_id, "from": _q(before),
                                           "to": _q(same.quantity), "by": _q(new.quantity)})
                elif same.quantity is None and new.quantity is not None:
                    same.quantity, same.unit_mention = new.quantity, new.unit_mention or same.unit_mention
                    result.changes.append({"op": "SET", "line_id": same.line_id, "from": None, "to": _q(new.quantity)})
                else:
                    result.questions.append(f"{same.product_name or same.product_mention} pehle se order mein hai. "
                                            "Total kitna chahiye?")
                return
            lines.append(new)
            result.changes.append({"op": "ADD", "line_id": new.line_id, "product_mention": new.product_mention,
                                   "quantity": _q(new.quantity), "unit_mention": new.unit_mention,
                                   "product_id": _q(new.product_id) if new.product_id else None})
            return

        target, question = self._target(lines, item)
        if target is None:
            if question:
                result.questions.append(question)
            elif op in (ItemOperation.SET, ItemOperation.INCREASE) and item.product_mention and item.quantity:
                # "Maggi 10 kar do" with no Maggi on the draft yet: it is an addition.
                self._apply_item(lines, item.model_copy(update={"operation": ItemOperation.ADD}), clarifications, result)
            else:
                result.questions.append(f"'{item.product_mention}' abhi order mein nahi hai.")
            return

        before = target.quantity
        if op == ItemOperation.REMOVE:
            lines.remove(target)
            result.changes.append({"op": "REMOVE", "line_id": target.line_id,
                                   "product": target.product_name or target.product_mention})
            return
        if item.quantity is None:
            result.questions.append(f"{target.product_name or target.product_mention} ki quantity kitni karni hai?")
            return
        if op == ItemOperation.SET:
            target.quantity = item.quantity
            if item.unit_mention:
                target.unit_mention = item.unit_mention
        elif before is None:
            result.questions.append(f"{target.product_name or target.product_mention} kitna chahiye?")
            return
        elif op == ItemOperation.INCREASE:
            target.quantity = plain_decimal(before + item.quantity)
        elif op == ItemOperation.DECREASE:
            remaining = before - item.quantity
            if remaining < 0:
                result.questions.append(f"{target.product_name}: {before} mein se {item.quantity} kam nahi ho sakte.")
                return
            if remaining == 0:
                lines.remove(target)
                result.changes.append({"op": "REMOVE", "line_id": target.line_id, "reason": "reduced to zero"})
                return
            target.quantity = plain_decimal(remaining)
        result.changes.append({"op": op.value, "line_id": target.line_id, "from": _q(before), "to": _q(target.quantity)})

