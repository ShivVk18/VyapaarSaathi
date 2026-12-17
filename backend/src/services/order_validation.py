"""
Deterministic business validation of a proposed order.

The LLM never makes business decisions. Everything here is read from the
database, scoped to the caller's distributor, with Decimal arithmetic:
product existence/activity/ownership, retailer ownership, quantity rules,
unit agreement, stock, retailer-specific price (else base price), credit
headroom and duplicate detection.

This is a *preview*: it takes no locks and changes nothing. The binding
checks run again, under row locks, when the order is confirmed through
order_service.reserve_and_confirm. Prices use the same pricing_service
and the same subtotal rounding as order creation, so the preview matches
what the order will contain.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID

from sqlmodel import Session, select

from src.core.config import settings
from src.models.base import utc_now
from src.models.inventory import Inventory
from src.models.order import Order, OrderStatus
from src.models.order_item import OrderItem
from src.models.product import Product
from src.models.retailer import Retailer
from src.services import credit_service
from src.services.ai.lexicon import COUNTABLE_UNITS, canonical_unit, normalize, units_compatible
from src.services.order_service import MONEY, _subtotal as order_subtotal  # same rounding as orders
from src.services.pricing_service import get_effective_price


QUANTITY_STEP = Decimal("0.001")  # order_items.quantity is NUMERIC(14, 3)


class Severity(str, Enum):
    BLOCKING = "BLOCKING"   # cannot be ordered as asked (e.g. inactive retailer)
    CLARIFY = "CLARIFY"     # needs an answer from the retailer
    WARNING = "WARNING"     # informational; shown in the confirmation summary


class IssueCode(str, Enum):
    NO_ITEMS = "NO_ITEMS"
    RETAILER_NOT_FOUND = "RETAILER_NOT_FOUND"
    RETAILER_INACTIVE = "RETAILER_INACTIVE"
    PRODUCT_UNRESOLVED = "PRODUCT_UNRESOLVED"
    PRODUCT_AMBIGUOUS = "PRODUCT_AMBIGUOUS"
    PRODUCT_NOT_FOUND = "PRODUCT_NOT_FOUND"
    PRODUCT_INACTIVE = "PRODUCT_INACTIVE"
    QUANTITY_MISSING = "QUANTITY_MISSING"
    QUANTITY_INVALID = "QUANTITY_INVALID"
    QUANTITY_NOT_WHOLE = "QUANTITY_NOT_WHOLE"
    QUANTITY_TOO_LARGE = "QUANTITY_TOO_LARGE"
    UNIT_CONVERSION_UNDEFINED = "UNIT_CONVERSION_UNDEFINED"
    UNIT_NOT_STATED = "UNIT_NOT_STATED"
    DUPLICATE_PRODUCT = "DUPLICATE_PRODUCT"
    NO_INVENTORY = "NO_INVENTORY"
    INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"
    CREDIT_LIMIT_EXCEEDED = "CREDIT_LIMIT_EXCEEDED"
    DUPLICATE_ORDER = "DUPLICATE_ORDER"
    PRICE_CHANGED_SINCE_LAST_ORDER = "PRICE_CHANGED_SINCE_LAST_ORDER"
    STATED_PRICE_IGNORED = "STATED_PRICE_IGNORED"


STOCK_ISSUES = frozenset({IssueCode.INSUFFICIENT_STOCK, IssueCode.NO_INVENTORY})

# Issues the retailer may accept with a "yes" (the key is stored on the draft).
ACKNOWLEDGEABLE = frozenset({IssueCode.DUPLICATE_ORDER, IssueCode.PRICE_CHANGED_SINCE_LAST_ORDER})


@dataclass
class Issue:
    code: IssueCode
    severity: Severity
    message: str
    line_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        """Stable identity, used to acknowledge an issue and as a clarification id."""
        ref = self.details.get("order_id") or self.details.get("product_id") or ""
        return f"{self.code.value}:{self.line_id or ''}:{ref}"


@dataclass
class LineInput:
    line_id: str
    product_id: UUID | None
    quantity: Decimal | None
    unit_mention: str | None = None
    product_mention: str | None = None
    # Why product_id is None, when it is: AMBIGUOUS or NO_MATCH.
    unresolved_reason: str | None = None


@dataclass
class LineResult:
    line_id: str
    product_id: UUID | None
    product_name: str | None = None
    product_unit: str | None = None
    category_id: UUID | None = None
    brand: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    price_source: str | None = None
    subtotal: Decimal | None = None
    available_quantity: Decimal | None = None
    issues: list[Issue] = field(default_factory=list)


@dataclass
class ValidationReport:
    retailer_id: UUID
    lines: list[LineResult]
    issues: list[Issue]                      # order-level issues
    total_amount: Decimal | None             # None while any line is unpriced
    credit_limit_exceeded: bool = False

    @property
    def all_issues(self) -> list[Issue]:
        return [*self.issues, *(i for line in self.lines for i in line.issues)]

    def has(self, *codes: IssueCode) -> bool:
        return any(i.code in codes for i in self.all_issues)

    @property
    def is_orderable(self) -> bool:
        """No blocking or clarification issue; a credit excess still needs approval."""
        return not any(i.severity in (Severity.BLOCKING, Severity.CLARIFY) for i in self.all_issues)


def _check_quantity(line: LineInput, product: Product | None, result: LineResult) -> bool:
    q = line.quantity
    if q is None:
        result.issues.append(Issue(IssueCode.QUANTITY_MISSING, Severity.CLARIFY,
                                   "Quantity not given", line.line_id))
        return False
    if q <= 0 or q != q.quantize(QUANTITY_STEP):
        result.issues.append(Issue(IssueCode.QUANTITY_INVALID, Severity.CLARIFY,
                                   "Quantity must be positive with at most 3 decimal places",
                                   line.line_id, {"quantity": str(q)}))
        return False
    if q > settings.AI_MAX_LINE_QUANTITY:
        result.issues.append(Issue(IssueCode.QUANTITY_TOO_LARGE, Severity.CLARIFY,
                                   f"Quantity above the per-line limit of {settings.AI_MAX_LINE_QUANTITY}",
                                   line.line_id, {"quantity": str(q)}))
        return False
    if product is not None and canonical_unit(product.unit) in COUNTABLE_UNITS and q != q.to_integral_value():
        result.issues.append(Issue(IssueCode.QUANTITY_NOT_WHOLE, Severity.CLARIFY,
                                   f"{product.name} is sold per {product.unit}; quantity must be a whole number",
                                   line.line_id, {"quantity": str(q), "unit": product.unit}))
        return False
    return True


def _check_unit(line: LineInput, product: Product, result: LineResult) -> bool:
    if not line.unit_mention:
        result.issues.append(Issue(IssueCode.UNIT_NOT_STATED, Severity.WARNING,
                                   f"No unit given; quantity read as {product.unit}",
                                   line.line_id, {"product_unit": product.unit}))
        return True
    requested, sold = canonical_unit(line.unit_mention), canonical_unit(product.unit)
    same = units_compatible(requested, sold) if requested and sold else normalize(line.unit_mention) == normalize(product.unit)
    if not same:
        # No packaging conversion is defined in the catalogue: never convert.
        result.issues.append(Issue(IssueCode.UNIT_CONVERSION_UNDEFINED, Severity.CLARIFY,
                                   f"{product.name} is sold per {product.unit}, not per {line.unit_mention}",
                                   line.line_id,
                                   {"requested_unit": line.unit_mention, "product_unit": product.unit,
                                    "product_id": str(product.id)}))
        return False
    return True


def stock_alternatives(
    session: Session, distributor_id: UUID, product: LineResult, quantity: Decimal, *, limit: int = 3
) -> list[dict[str, Any]]:
    """Active products of the same category and unit with enough stock (same brand first)."""
    if product.category_id is None or product.product_id is None:
        return []
    rows = session.exec(
        select(Product, Inventory.available_quantity)
        .join(Inventory, (Inventory.product_id == Product.id) & (Inventory.distributor_id == distributor_id))
        .where(
            Product.distributor_id == distributor_id,
            Product.category_id == product.category_id,
            Product.is_active == True,  # noqa: E712
            Product.id != product.product_id,
            Inventory.available_quantity >= quantity,
        )
        .order_by(Product.name)
        .limit(50)
    ).all()
    unit = canonical_unit(product.product_unit)
    fitting = [(p, a) for p, a in rows if units_compatible(canonical_unit(p.unit), unit) or p.unit == product.product_unit]
    fitting.sort(key=lambda pa: (pa[0].brand != product.brand, pa[0].name))
    return [{"product_id": str(p.id), "product_name": p.name, "unit": p.unit, "available": str(a)}
            for p, a in fitting[:limit]]


def _recent_duplicate(
    session: Session, distributor_id: UUID, retailer_id: UUID, items: list[tuple[UUID, Decimal]]
) -> Order | None:
    window = settings.AI_DUPLICATE_ORDER_WINDOW_MINUTES
    if not window or not items:
        return None
    since = utc_now() - timedelta(minutes=window)
    orders = session.exec(
        select(Order).where(
            Order.distributor_id == distributor_id,
            Order.retailer_id == retailer_id,
            Order.created_at >= since,
            Order.status.notin_([OrderStatus.CANCELLED, OrderStatus.REJECTED]),
        ).order_by(Order.created_at.desc()).limit(20)
    ).all()
    wanted = Counter((pid, q.quantize(QUANTITY_STEP)) for pid, q in items)
    for order in orders:
        existing = session.exec(select(OrderItem.product_id, OrderItem.quantity)
                                .where(OrderItem.order_id == order.id)).all()
        if Counter((pid, Decimal(q).quantize(QUANTITY_STEP)) for pid, q in existing) == wanted:
            return order
    return None


def last_ordered_prices(
    session: Session, distributor_id: UUID, retailer_id: UUID, product_ids: list[UUID]
) -> dict[UUID, Decimal]:
    """Unit price each product had on this retailer's most recent non-cancelled order containing it."""
    if not product_ids:
        return {}
    rows = session.exec(
        select(OrderItem.product_id, OrderItem.unit_price)
        .join(Order, Order.id == OrderItem.order_id)
        .where(
            Order.distributor_id == distributor_id,
            Order.retailer_id == retailer_id,
            OrderItem.product_id.in_(product_ids),
            Order.status.notin_([OrderStatus.CANCELLED, OrderStatus.REJECTED]),
        )
        .order_by(Order.created_at.desc())
    ).all()
    prices: dict[UUID, Decimal] = {}
    for product_id, price in rows:
        prices.setdefault(product_id, price)
    return prices


def validate_order(
    session: Session,
    distributor_id: UUID,
    retailer_id: UUID,
    lines: list[LineInput],
    *,
    previous_rate_requested: bool = False,
    stated_price: Decimal | None = None,
    acknowledged: set[str] | frozenset[str] = frozenset(),
) -> ValidationReport:
    order_issues: list[Issue] = []
    results: list[LineResult] = []

    retailer = session.exec(
        select(Retailer).where(Retailer.id == retailer_id, Retailer.distributor_id == distributor_id)
    ).first()
    if retailer is None:
        order_issues.append(Issue(IssueCode.RETAILER_NOT_FOUND, Severity.BLOCKING, "Retailer not found"))
    elif not retailer.is_active:
        order_issues.append(Issue(IssueCode.RETAILER_INACTIVE, Severity.BLOCKING, "Retailer is inactive"))
    if not lines:
        order_issues.append(Issue(IssueCode.NO_ITEMS, Severity.CLARIFY, "No items in the order"))

    ids = [line.product_id for line in lines if line.product_id]
    products = {
        p.id: p for p in session.exec(
            select(Product).where(Product.id.in_(ids), Product.distributor_id == distributor_id)
        ).all()
    } if ids else {}
    inventory = {
        row.product_id: row for row in session.exec(
            select(Inventory).where(Inventory.product_id.in_(ids), Inventory.distributor_id == distributor_id)
        ).all()
    } if ids else {}
    seen: set[UUID] = set()

    for line in lines:
        result = LineResult(line_id=line.line_id, product_id=line.product_id, quantity=line.quantity)
        results.append(result)

        if line.product_id is None:
            ambiguous = line.unresolved_reason == "AMBIGUOUS"
            result.issues.append(Issue(
                IssueCode.PRODUCT_AMBIGUOUS if ambiguous else IssueCode.PRODUCT_UNRESOLVED,
                Severity.CLARIFY,
                f"Which product is '{line.product_mention}'?" if ambiguous
                else f"No product found for '{line.product_mention}'",
                line.line_id, {"product_mention": line.product_mention},
            ))
            _check_quantity(line, None, result)
            continue

        product = products.get(line.product_id)
        if product is None:
            # Unknown here or another distributor's product: same answer, no leak.
            result.issues.append(Issue(IssueCode.PRODUCT_NOT_FOUND, Severity.BLOCKING, "Product not found",
                                       line.line_id, {"product_id": str(line.product_id)}))
            continue
        result.product_name, result.product_unit = product.name, product.unit
        result.category_id, result.brand = product.category_id, product.brand
        if not product.is_active:
            result.issues.append(Issue(IssueCode.PRODUCT_INACTIVE, Severity.CLARIFY,
                                       f"{product.name} is not available any more", line.line_id,
                                       {"product_id": str(product.id)}))
            continue
        if product.id in seen:
            result.issues.append(Issue(IssueCode.DUPLICATE_PRODUCT, Severity.CLARIFY,
                                       f"{product.name} appears more than once", line.line_id,
                                       {"product_id": str(product.id)}))
            continue
        seen.add(product.id)

        quantity_ok = _check_quantity(line, product, result)
        unit_ok = _check_unit(line, product, result)

        if retailer is not None:
            price, source = get_effective_price(session, retailer.id, product)
            result.unit_price, result.price_source = price, source
            if quantity_ok and unit_ok:
                result.subtotal = order_subtotal(line.quantity, price)

        stock = inventory.get(product.id)
        result.available_quantity = stock.available_quantity if stock else Decimal("0")
        if quantity_ok and unit_ok:
            if stock is None:
                result.issues.append(Issue(IssueCode.NO_INVENTORY, Severity.CLARIFY,
                                           f"{product.name} is not stocked", line.line_id,
                                           {"product_id": str(product.id), "available": "0",
                                            "requested": str(line.quantity)}))
            elif stock.available_quantity < line.quantity:
                result.issues.append(Issue(IssueCode.INSUFFICIENT_STOCK, Severity.CLARIFY,
                                           f"Only {stock.available_quantity} {product.unit} of {product.name} available",
                                           line.line_id,
                                           {"product_id": str(product.id), "requested": str(line.quantity),
                                            "available": str(stock.available_quantity)}))

    # Previous-rate requests: prices always come from current pricing rules.
    if previous_rate_requested and retailer is not None:
        previous = last_ordered_prices(session, distributor_id, retailer.id, [r.product_id for r in results if r.unit_price is not None])
        for r in results:
            old = previous.get(r.product_id) if r.product_id else None
            if old is not None and r.unit_price is not None and old != r.unit_price:
                r.issues.append(Issue(IssueCode.PRICE_CHANGED_SINCE_LAST_ORDER, Severity.CLARIFY,
                                      f"{r.product_name}: last rate {old}, current rate {r.unit_price}",
                                      r.line_id, {"product_id": str(r.product_id), "previous_price": str(old),
                                                  "current_price": str(r.unit_price)}))
    if stated_price is not None:
        order_issues.append(Issue(IssueCode.STATED_PRICE_IGNORED, Severity.WARNING,
                                  "A price in the message was ignored; current rates apply",
                                  details={"stated_amount": str(stated_price)}))

    priced = [r for r in results if r.subtotal is not None]
    total = (sum((r.subtotal for r in priced), Decimal("0")).quantize(MONEY)
             if results and len(priced) == len(results) else None)

    credit_exceeded = False
    if total is not None and retailer is not None:
        balance = credit_service.get_outstanding_balance(session, distributor_id, retailer.id)
        if balance + total > retailer.credit_limit:
            credit_exceeded = True
            # Amounts are not exposed: balances need credit:read.
            order_issues.append(Issue(IssueCode.CREDIT_LIMIT_EXCEEDED, Severity.WARNING,
                                      "Order would exceed the retailer's credit limit; approval required"))

    if total is not None and retailer is not None:
        duplicate = _recent_duplicate(session, distributor_id, retailer.id,
                                      [(r.product_id, r.quantity) for r in results])
        if duplicate is not None:
            order_issues.append(Issue(IssueCode.DUPLICATE_ORDER, Severity.CLARIFY,
                                      f"Same order already placed recently ({duplicate.order_number})",
                                      details={"order_id": str(duplicate.id), "order_number": duplicate.order_number}))

    # Accepted by the retailer: kept as warnings so the history shows them.
    for issue in [*order_issues, *(i for r in results for i in r.issues)]:
        if issue.code in ACKNOWLEDGEABLE and issue.key in acknowledged:
            issue.severity = Severity.WARNING

    return ValidationReport(retailer_id=retailer_id, lines=results, issues=order_issues,
                            total_amount=total, credit_limit_exceeded=credit_exceeded)
