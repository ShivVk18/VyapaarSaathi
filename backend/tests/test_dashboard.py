"""
Dashboard analytics. Most tests build orders and ledger rows with exact
timestamps (ORM inserts) and call the services with a fixed `now`, so
period boundaries and timezones are deterministic. API tests cover
validation, RBAC and tenant isolation.
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlmodel import select

from src.models.approval import Approval
from src.models.audit_log import AuditLog
from src.models.conversation import Conversation, ConversationChannel, ConversationStatus
from src.models.credit_ledger import CreditLedger, TransactionType as TT
from src.models.order import Order, OrderStatus as S
from src.models.order_item import OrderItem
from src.models.user import UserRole
from src.services.order_service import _subtotal
from src.services.dashboard import credit, insights, inventory, orders, overview, retailers, sales
from src.services.dashboard.common import DateRange, resolve_range
from tests.conftest import auth_headers, make_product, make_stocked_product, make_user

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc
# Thursday 17 Dec 2026, 12:00 IST.
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=IST)


@pytest.fixture()
def did(headers) -> UUID:
    return UUID(headers["X-Distributor-ID"])


@pytest.fixture()
def shop(client, headers):
    """Two retailers, three products in two categories (no stock unless a test adds it)."""
    def retailer(name, phone, limit):
        response = client.post("/api/v1/retailers/", json={"name": name, "phone": phone, "credit_limit": limit},
                               headers=headers)
        assert response.status_code == 201, response.text
        return UUID(response.json()["id"])

    cola = make_product(client, headers, sku="COLA", base_price="40.00")
    chips = make_product(client, headers, sku="CHIPS", base_price="20.00")
    soap = make_product(client, headers, sku="SOAP", base_price="33.33")
    return SimpleNamespace(
        sharma=retailer("Sharma Kirana", "9876543210", "1000"),
        gupta=retailer("Gupta Stores", "9876543211", "500"),
        cola=UUID(cola["id"]), chips=UUID(chips["id"]), soap=UUID(soap["id"]),
        cola_category=UUID(cola["category_id"]),
    )


_numbers = iter(range(1, 100_000))


def add_order(session, did, retailer_id, status, at, items, *, updated_at=None) -> Order:
    """items: [(product_id, quantity, unit_price)]. Totals follow the order service's rules."""
    lines = [(p, Decimal(q), Decimal(price)) for p, q, price in items]
    total = sum((_subtotal(q, price) for _, q, price in lines), Decimal("0.00"))
    order = Order(distributor_id=did, retailer_id=retailer_id, order_number=f"T-{next(_numbers):05d}",
                  status=status, total_amount=total, created_at=at, updated_at=updated_at or at)
    session.add(order)
    session.flush()
    for product_id, q, price in lines:
        session.add(OrderItem(order_id=order.id, product_id=product_id, quantity=q, unit_price=price,
                              product_name_snapshot="x", subtotal=_subtotal(q, price), created_at=at, updated_at=at))
    session.commit()
    return order


def ledger(session, did, retailer_id, kind, amount, at, order_id=None):
    session.add(CreditLedger(distributor_id=did, retailer_id=retailer_id, transaction_type=kind,
                             amount=Decimal(amount), description="test", order_id=order_id,
                             created_at=at, updated_at=at))
    session.commit()


def rng(start, end, tz=IST) -> DateRange:
    return DateRange(start, end, tz)


# --- empty data ------------------------------------------------------------------------

def test_everything_is_zero_without_data(session, did):
    o = overview.overview(session, did, now=NOW, include_credit=True)
    assert (o["orders_today"], o["sales_today"], o["sales_this_month"], o["outstanding_credit"],
            o["active_products"], o["low_stock_products"]) == (0, Decimal("0.00"), Decimal("0.00"),
                                                                Decimal("0.00"), 0, 0)
    r = rng(date(2026, 12, 11), date(2026, 12, 17))
    s = sales.sales(session, did, r, group_by="day", basis="booked", f=sales.SalesFilter(), now=NOW)
    assert s["total_sales"] == Decimal("0.00") and s["average_order_value"] == Decimal("0.00")
    assert len(s["series"]) == 7 and all(p["sales"] == 0 for p in s["series"])
    assert s["previous_period"]["sales_change_pct"] is None
    od = orders.orders(session, did, r, group_by="week", now=NOW, top=5, stale_hours=24)
    assert set(od["orders_by_status"].values()) == {0} and od["rejection_and_cancellation_rate_pct"] is None
    assert od["lead_times"]["placed_to_confirmed_hours"] is None
    inv = inventory.inventory(session, did, r, now=NOW, top=5, slow_moving_days=30)
    assert inv["active_products"] == 0 and inv["slow_moving"]["sufficient_history"] is False
    cr = credit.credit(session, did, r, group_by="day", now=NOW, top=5, approaching_pct=80, skip=0, limit=10)
    assert cr["total_outstanding"] == 0 and cr["trend"][-1]["closing_balance"] == 0
    ins = insights.insights(session, did, now=NOW, include_credit=True, rules=insights.Rules(), types=None,
                            skip=0, limit=10)
    assert ins["total"] == 0


# --- overview -----------------------------------------------------------------------------

def test_overview_counts_each_order_once_and_excludes_unsold_from_sales(client, session, headers, did, shop):
    today = NOW - timedelta(hours=2)
    monday = datetime(2026, 12, 14, 9, tzinfo=IST)
    month_start = datetime(2026, 12, 1, 9, tzinfo=IST)
    last_month = datetime(2026, 11, 30, 23, tzinfo=IST)
    c = shop.cola
    add_order(session, did, shop.sharma, S.CONFIRMED, today, [(c, 2, "40.00")])            # 80 today
    add_order(session, did, shop.sharma, S.DELIVERED, today, [(c, 1, "40.00")], updated_at=NOW)  # 40 today
    add_order(session, did, shop.gupta, S.RECEIVED, today, [(c, 10, "40.00")])             # pending, not sales
    add_order(session, did, shop.gupta, S.PENDING_APPROVAL, today, [(c, 5, "40.00")])      # awaiting approval
    add_order(session, did, shop.gupta, S.CANCELLED, today, [(c, 3, "40.00")])             # excluded
    add_order(session, did, shop.gupta, S.REJECTED, today, [(c, 3, "40.00")])              # excluded
    add_order(session, did, shop.sharma, S.DISPATCHED, monday, [(c, 1, "40.00")])          # week
    add_order(session, did, shop.sharma, S.PROCESSING, month_start, [(c, 1, "40.00")])     # month
    add_order(session, did, shop.sharma, S.DELIVERED, last_month, [(c, 100, "40.00")])     # previous month
    add_order(session, did, shop.gupta, S.NEEDS_CLARIFICATION, NOW - timedelta(days=3), [(c, 1, "40.00")])
    add_order(session, did, shop.gupta, S.RECEIVED, NOW - timedelta(days=2), [(c, 1, "40.00")])  # stale

    o = overview.overview(session, did, now=NOW, include_credit=False)
    assert o["orders_today"] == 4                                    # not the cancelled or rejected ones
    assert o["orders_pending_confirmation"] == 3                     # 2 RECEIVED + 1 NEEDS_CLARIFICATION
    assert o["orders_awaiting_approval"] == 1
    assert o["orders_in_progress"] == 3                              # CONFIRMED, DISPATCHED, PROCESSING
    assert o["orders_delivered_today"] == 1
    assert o["orders_requiring_attention"] == 3                      # clarification, approval, stale RECEIVED
    assert o["sales_today"] == Decimal("120.00")
    assert o["sales_this_week"] == Decimal("160.00")
    assert o["sales_this_month"] == Decimal("200.00")
    assert o["outstanding_credit"] is None and o["business_date"] == date(2026, 12, 17)
    assert o["active_retailers"] == 2 and o["active_products"] == 3
    assert o["out_of_stock_products"] == 3                            # no inventory rows yet


# --- sales -----------------------------------------------------------------------------------

def test_sales_series_previous_period_and_decimal_precision(session, did, shop):
    d = lambda day, h=10: datetime(2026, 12, day, h, tzinfo=IST)  # noqa: E731
    for _ in range(3):                                            # 3 x 33.33 = 99.99
        add_order(session, did, shop.sharma, S.CONFIRMED, d(15), [(shop.soap, 1, "33.33")])
    add_order(session, did, shop.gupta, S.DELIVERED, d(17), [(shop.cola, "0.5", "40.01")])  # 20.005 -> 20.01
    add_order(session, did, shop.gupta, S.CANCELLED, d(16), [(shop.cola, 9, "40.00")])
    add_order(session, did, shop.gupta, S.CONFIRMED, d(9), [(shop.cola, 1, "40.00")])       # previous week

    r = rng(date(2026, 12, 11), date(2026, 12, 17))
    s = sales.sales(session, did, r, group_by="day", basis="booked", f=sales.SalesFilter(), now=NOW)
    assert s["total_sales"] == Decimal("120.00") and s["order_count"] == 4
    assert s["average_order_value"] == Decimal("30.00")
    by_day = {p["period_start"]: p for p in s["series"]}
    assert by_day[date(2026, 12, 15)]["sales"] == Decimal("99.99")
    assert by_day[date(2026, 12, 15)]["average_order_value"] == Decimal("33.33")
    assert by_day[date(2026, 12, 16)]["sales"] == Decimal("0.00")           # cancelled order excluded
    prev = s["previous_period"]
    assert (prev["start_date"], prev["end_date"], prev["total_sales"]) == (date(2026, 12, 4), date(2026, 12, 10),
                                                                           Decimal("40.00"))
    assert prev["sales_change_pct"] == Decimal("200.0") and prev["order_count_change_pct"] == Decimal("300.0")

    weekly = sales.sales(session, did, rng(date(2026, 12, 1), date(2026, 12, 17)), group_by="week",
                         basis="booked", f=sales.SalesFilter(), now=NOW)
    assert [p["period_start"] for p in weekly["series"]] == [date(2026, 11, 30), date(2026, 12, 7),
                                                             date(2026, 12, 14)]
    assert [p["sales"] for p in weekly["series"]] == [Decimal("0.00"), Decimal("40.00"), Decimal("120.00")]


def test_sales_filters_count_only_matching_lines(session, did, shop):
    at = NOW - timedelta(hours=1)
    add_order(session, did, shop.sharma, S.CONFIRMED, at, [(shop.cola, 2, "40.00"), (shop.chips, 1, "20.00")])
    add_order(session, did, shop.gupta, S.CONFIRMED, at, [(shop.cola, 1, "40.00")])
    r = rng(date(2026, 12, 17), date(2026, 12, 17))
    by_product = sales.sales(session, did, r, group_by="day", basis="booked", now=NOW,
                             f=sales.SalesFilter(product_id=shop.cola))
    assert (by_product["total_sales"], by_product["order_count"]) == (Decimal("120.00"), 2)
    by_retailer = sales.sales(session, did, r, group_by="day", basis="booked", now=NOW,
                              f=sales.SalesFilter(retailer_id=shop.sharma))
    assert (by_retailer["total_sales"], by_retailer["order_count"]) == (Decimal("100.00"), 1)
    by_category = sales.sales(session, did, r, group_by="month", basis="booked", now=NOW,
                              f=sales.SalesFilter(category_id=shop.cola_category, retailer_id=shop.sharma))
    assert by_category["total_sales"] == Decimal("80.00")


def test_delivered_basis_uses_delivery_date(session, did, shop):
    placed = datetime(2026, 12, 10, 10, tzinfo=IST)
    add_order(session, did, shop.sharma, S.DELIVERED, placed, [(shop.cola, 1, "40.00")],
              updated_at=datetime(2026, 12, 16, 18, tzinfo=IST))
    add_order(session, did, shop.sharma, S.DISPATCHED, placed, [(shop.cola, 1, "40.00")])
    r = rng(date(2026, 12, 14), date(2026, 12, 17))
    delivered = sales.sales(session, did, r, group_by="day", basis="delivered", f=sales.SalesFilter(), now=NOW)
    assert delivered["total_sales"] == Decimal("40.00")
    assert {p["period_start"]: p["sales"] for p in delivered["series"]}[date(2026, 12, 16)] == Decimal("40.00")
    booked = sales.sales(session, did, r, group_by="day", basis="booked", f=sales.SalesFilter(), now=NOW)
    assert booked["total_sales"] == Decimal("0.00")                 # both were placed on the 10th


def test_timezone_decides_the_business_day(client, session, headers, did, shop):
    # 16 Dec 18:45 UTC is 17 Dec 00:15 in India.
    add_order(session, did, shop.sharma, S.CONFIRMED, datetime(2026, 12, 16, 18, 45, tzinfo=UTC),
              [(shop.cola, 1, "40.00")])
    r = rng(date(2026, 12, 16), date(2026, 12, 17))
    ist = {p["period_start"]: p["sales"] for p in sales.sales(
        session, did, r, group_by="day", basis="booked", f=sales.SalesFilter(), now=NOW)["series"]}
    assert ist == {date(2026, 12, 16): Decimal("0.00"), date(2026, 12, 17): Decimal("40.00")}
    assert overview.overview(session, did, now=NOW, include_credit=False)["sales_today"] == Decimal("40.00")

    client.put("/api/v1/notification-settings/", json={"timezone": "UTC"}, headers=headers)
    utc = {p["period_start"]: p["sales"] for p in sales.sales(
        session, did, rng(date(2026, 12, 16), date(2026, 12, 17), ZoneInfo("UTC")), group_by="day", basis="booked",
        f=sales.SalesFilter(), now=NOW)["series"]}
    assert utc == {date(2026, 12, 16): Decimal("40.00"), date(2026, 12, 17): Decimal("0.00")}
    assert overview.overview(session, did, now=NOW, include_credit=False)["sales_today"] == Decimal("0.00")


def test_month_buckets_follow_local_time(session, did, shop):
    # 30 Nov 19:00 UTC = 1 Dec 00:30 IST: December in India.
    add_order(session, did, shop.sharma, S.CONFIRMED, datetime(2026, 11, 30, 19, tzinfo=UTC),
              [(shop.cola, 1, "40.00")])
    s = sales.sales(session, did, rng(date(2026, 11, 1), date(2026, 12, 17)), group_by="month", basis="booked",
                    f=sales.SalesFilter(), now=NOW)
    assert [(p["period_start"], p["sales"]) for p in s["series"]] == [
        (date(2026, 11, 1), Decimal("0.00")), (date(2026, 12, 1), Decimal("40.00"))]


def test_date_range_validation():
    with pytest.raises(Exception) as exc:
        resolve_range(date(2026, 12, 10), date(2026, 12, 1), IST, now=NOW)
    assert exc.value.code == "INVALID_DATE_RANGE"
    with pytest.raises(Exception):
        resolve_range(date(2024, 1, 1), date(2026, 12, 17), IST, now=NOW)
    with pytest.raises(Exception):
        resolve_range(date(2025, 1, 1), date(2026, 12, 17), IST, now=NOW, group_by="day")
    assert resolve_range(date(2025, 1, 1), date(2026, 12, 17), IST, now=NOW, group_by="month").days == 716
    default = resolve_range(None, None, IST, now=NOW)
    assert (default.start, default.end) == (date(2026, 11, 18), date(2026, 12, 17))


def test_sales_api_validation(client, headers, shop, other_headers):
    get = lambda **p: client.get("/api/v1/dashboard/sales", params=p, headers=headers)  # noqa: E731
    assert get(start_date="2026-12-10", end_date="2026-12-01").status_code == 422
    assert get(start_date="2026-12-01", end_date="2026-12-10", group_by="hour").status_code == 422
    assert get(start_date="2025-01-01", end_date="2026-12-10", group_by="day").json()["detail"]["code"] == \
        "DATE_RANGE_TOO_LONG"
    assert get(start_date="not-a-date").status_code == 422
    assert get(retailer_id=str(uuid4())).status_code == 404
    ok = get(start_date="2026-12-01", end_date="2026-12-10", group_by="week")
    assert ok.status_code == 200 and ok.json()["total_sales"] == "0.00"


# --- orders ----------------------------------------------------------------------------------------

def test_order_analytics(session, did, shop):
    at = NOW - timedelta(hours=3)
    add_order(session, did, shop.sharma, S.CONFIRMED, at, [(shop.chips, 10, "20.00")])     # 200, qty 10
    add_order(session, did, shop.gupta, S.DELIVERED, at, [(shop.cola, 6, "40.00")])        # 240, qty 6
    add_order(session, did, shop.gupta, S.DELIVERED, at, [(shop.cola, 1, "40.00")])
    add_order(session, did, shop.sharma, S.CANCELLED, at, [(shop.soap, 50, "33.33")])      # not demand
    add_order(session, did, shop.sharma, S.REJECTED, at, [(shop.soap, 50, "33.33")])
    clarify = add_order(session, did, shop.gupta, S.NEEDS_CLARIFICATION, NOW - timedelta(hours=30),
                        [(shop.cola, 1, "40.00")])
    add_order(session, did, shop.gupta, S.RECEIVED, NOW - timedelta(hours=2), [(shop.cola, 1, "40.00")])

    r = rng(date(2026, 12, 10), date(2026, 12, 17))
    o = orders.orders(session, did, r, group_by="day", now=NOW, top=5, stale_hours=24)
    assert o["orders_by_status"]["DELIVERED"] == 2 and o["orders_by_status"]["CANCELLED"] == 1
    assert o["placed_orders"] == 5 and o["booked_orders"] == 3
    assert o["average_order_value"] == Decimal("160.00")                 # 480 / 3
    assert [p["name"] for p in o["top_products_by_quantity"]] == ["Product CHIPS", "Product COLA"]
    assert [p["name"] for p in o["top_products_by_revenue"]] == ["Product COLA", "Product CHIPS"]
    assert o["top_products_by_revenue"][0]["revenue"] == Decimal("280.00")
    assert o["needing_clarification"]["count"] == 1
    assert o["needing_clarification"]["oldest"][0]["order_id"] == clarify.id
    assert o["needing_clarification"]["oldest"][0]["waiting_hours"] == Decimal("30.0")
    assert (o["rejected_orders"], o["cancelled_orders"]) == (1, 1)
    assert o["rejection_and_cancellation_rate_pct"] == Decimal("28.6")   # 2 of 7
    b = {x["status"]: x for x in o["bottlenecks"]}
    assert b["NEEDS_CLARIFICATION"]["over_threshold"] == 1 and b["RECEIVED"]["over_threshold"] == 0
    assert b["CONFIRMED"]["open_orders"] == 1 and b["PENDING_APPROVAL"]["average_hours_in_status"] is None
    assert sum(t["placed_orders"] for t in o["trend"]) == 5


def test_lead_times_come_from_the_audit_trail(client, session, headers, did):
    retailer = client.post("/api/v1/retailers/", json={"name": "Lead", "phone": "9876500000",
                                                       "credit_limit": "10000"}, headers=headers).json()
    product = make_stocked_product(client, headers, "LEAD", "10.00", "100")
    # Placed five hours ago; confirmed and dispatched now through the API (which writes the audit trail).
    order = add_order(session, did, UUID(retailer["id"]), S.RECEIVED, datetime.now(UTC) - timedelta(hours=5),
                      [(UUID(product["id"]), 1, "10.00")])
    assert client.post(f"/api/v1/orders/{order.id}/confirm", headers=headers).status_code == 200
    assert client.post(f"/api/v1/orders/{order.id}/status", json={"status": "DISPATCHED"},
                       headers=headers).status_code == 200
    now = datetime.now(UTC)
    lead = orders.orders(session, did, rng(now.astimezone(IST).date() - timedelta(days=1),
                                           now.astimezone(IST).date()),
                         group_by="day", now=now, top=5, stale_hours=24)["lead_times"]
    assert Decimal("4.9") <= lead["placed_to_confirmed_hours"] <= Decimal("5.1") and lead["confirmed_orders"] == 1
    assert lead["confirmed_to_dispatched_hours"] == Decimal("0.0") and lead["dispatched_orders"] == 1
    assert lead["dispatched_to_delivered_hours"] is None and lead["delivered_orders"] == 0


# --- retailers -----------------------------------------------------------------------------------

def test_retailer_analytics(client, session, headers, did, shop):
    at = NOW - timedelta(days=1)
    add_order(session, did, shop.sharma, S.CONFIRMED, at, [(shop.cola, 10, "40.00")])     # 400 in 1 order
    for _ in range(3):
        add_order(session, did, shop.gupta, S.CONFIRMED, at, [(shop.chips, 1, "20.00")])  # 60 in 3 orders
    lapsed = client.post("/api/v1/retailers/", json={"name": "Old Mart", "phone": "9876543212"},
                         headers=headers).json()
    add_order(session, did, UUID(lapsed["id"]), S.DELIVERED, NOW - timedelta(days=60), [(shop.cola, 1, "40.00")])
    ledger(session, did, shop.sharma, TT.CREDIT, "400.00", at)

    r = rng(date(2026, 12, 1), date(2026, 12, 17))
    out = retailers.retailers(session, did, r, now=NOW, include_credit=True, top=5, inactive_days=30, skip=0,
                              limit=10, sort_by="sales")
    assert out["active_retailers"] == 3
    assert [x["name"] for x in out["top_by_sales"]] == ["Sharma Kirana", "Gupta Stores"]
    assert [x["name"] for x in out["top_by_order_count"]] == ["Gupta Stores", "Sharma Kirana"]
    assert out["inactive"]["count"] == 1 and out["inactive"]["retailers"][0]["name"] == "Old Mart"
    assert out["inactive"]["retailers"][0]["lifetime_orders"] == 1
    first = out["retailers"]["items"][0]
    assert first["name"] == "Sharma Kirana" and first["outstanding_balance"] == Decimal("400.00")
    assert "phone" not in first

    staff_view = retailers.retailers(session, did, r, now=NOW, include_credit=False, top=5, inactive_days=30,
                                     skip=1, limit=1, sort_by="outstanding")
    assert staff_view["retailers"]["sort_by"] == "sales"            # credit sort not offered to staff
    assert staff_view["retailers"]["total"] == 3 and len(staff_view["retailers"]["items"]) == 1
    assert staff_view["retailers"]["items"][0]["outstanding_balance"] is None


# --- inventory -------------------------------------------------------------------------------------

def test_inventory_levels_thresholds_and_value(client, session, headers, did):
    plenty = make_stocked_product(client, headers, "PLENTY", "10.00", "500")
    make_stocked_product(client, headers, "LOW", "2.50", "8")          # <= default threshold 10
    custom = make_stocked_product(client, headers, "CUSTOM", "100.00", "30")
    make_product(client, headers, sku="UNTRACKED", base_price="5.00")        # no inventory row
    inv_id = client.get(f"/api/v1/inventory/product/{custom['id']}", headers=headers).json()["id"]
    response = client.put(f"/api/v1/inventory/{inv_id}/low-stock-threshold", json={"low_stock_threshold": "50"},
                          headers=headers)
    assert response.status_code == 200 and response.json()["low_stock_threshold"] == "50.000"

    today = datetime.now(IST).date()
    inv = inventory.inventory(session, did, rng(today, today), now=datetime.now(UTC), top=10, slow_moving_days=30)
    assert inv["active_products"] == 4
    assert [p["sku"] for p in inv["out_of_stock"]["products"]] == ["UNTRACKED"]
    assert inv["out_of_stock"]["products"][0]["tracked"] is False
    assert {p["sku"] for p in inv["low_stock"]["products"]} == {"LOW", "CUSTOM"}
    assert {p["sku"]: p["threshold_is_default"] for p in inv["low_stock"]["products"]} == {"LOW": True,
                                                                                             "CUSTOM": False}
    assert inv["stock_value_at_base_price"]["total"] == Decimal("8020.00")   # 5000 + 20 + 3000
    assert inv["cost_valuation"]["available"] is False
    assert plenty["sku"] == "PLENTY"


def test_stock_outs_are_rebuilt_from_the_stock_ledger(client, session, headers, did):
    retailer = client.post("/api/v1/retailers/", json={"name": "S", "phone": "9876500001", "credit_limit": "9999"},
                           headers=headers).json()
    product = make_stocked_product(client, headers, "SCARCE", "10.00", "2")
    inv_id = client.get(f"/api/v1/inventory/product/{product['id']}", headers=headers).json()["id"]

    def sell_out():
        order = client.post("/api/v1/orders/", json={"retailer_id": retailer["id"], "items": [
            {"product_id": product["id"], "quantity": "2"}]}, headers=headers).json()
        assert client.post(f"/api/v1/orders/{order['id']}/confirm", headers=headers).status_code == 200

    sell_out()                                                                   # 2 -> 0
    client.post(f"/api/v1/inventory/{inv_id}/adjust", json={"quantity_delta": "2", "reason": "restock",
                                                             "movement_type": "STOCK_IN"}, headers=headers)
    sell_out()                                                                   # 2 -> 0 again
    today = datetime.now(IST).date()
    now = datetime.now(UTC)
    inv = inventory.inventory(session, did, rng(today, today), now=now, top=5, slow_moving_days=30)
    assert [(x["sku"], x["stock_outs"]) for x in inv["stock_outs"]] == [("SCARCE", 2)]
    found = insights.insights(session, did, now=now, include_credit=False, rules=insights.Rules(),
                              types=["FREQUENT_STOCK_OUT"], skip=0, limit=10)
    [item] = found["items"]
    assert item["severity"] == "critical" and item["related_entity_id"] == UUID(product["id"])
    assert item["metrics"]["stock_outs"] == 2


def test_slow_movers_need_enough_history(client, session, headers, did, shop):
    stocked = make_stocked_product(client, headers, "STILL", "10.00", "40")
    today = NOW.date()
    add_order(session, did, shop.sharma, S.CONFIRMED, NOW - timedelta(days=2), [(shop.cola, 1, "40.00")])
    short = inventory.inventory(session, did, rng(today, today), now=NOW, top=5, slow_moving_days=30)
    assert short["slow_moving"] == {"days": 30, "sufficient_history": False, "count": 0, "products": []}

    add_order(session, did, shop.sharma, S.DELIVERED, NOW - timedelta(days=90), [(UUID(stocked["id"]), 1, "10.00")])
    long = inventory.inventory(session, did, rng(today, today), now=NOW, top=5, slow_moving_days=30)
    assert long["slow_moving"]["sufficient_history"] is True
    assert [p["sku"] for p in long["slow_moving"]["products"]] == ["STILL"]
    assert long["slow_moving"]["products"][0]["stock_value_at_base_price"] == Decimal("400.00")


# --- credit --------------------------------------------------------------------------------------------

def test_credit_analytics_from_the_ledger(client, session, headers, did, shop):
    third = UUID(client.post("/api/v1/retailers/", json={"name": "Advance Co", "phone": "9876543213",
                                                         "credit_limit": "100"}, headers=headers).json()["id"])
    d = lambda day: datetime(2026, 12, day, 10, tzinfo=IST)  # noqa: E731
    ledger(session, did, shop.sharma, TT.CREDIT, "700.00", d(1))
    ledger(session, did, shop.sharma, TT.CREDIT, "500.10", d(14))
    ledger(session, did, shop.sharma, TT.PAYMENT, "100.05", d(15))      # Sharma: 1100.05 / limit 1000
    ledger(session, did, shop.gupta, TT.CREDIT, "450.00", d(16))        # Gupta: 450 / 500 = 90%
    ledger(session, did, third, TT.PAYMENT, "30.00", d(16))             # advance: -30
    # A DELIVERED order with no ledger entry adds nothing: balances come from the ledger only.
    add_order(session, did, shop.gupta, S.DELIVERED, d(16), [(shop.cola, 100, "40.00")])

    r = rng(date(2026, 12, 14), date(2026, 12, 17))
    c = credit.credit(session, did, r, group_by="day", now=NOW, top=5, approaching_pct=80, skip=0, limit=10)
    assert c["total_outstanding"] == Decimal("1550.05") and c["total_advances"] == Decimal("30.00")
    assert c["net_balance"] == Decimal("1520.05") and c["retailers_with_balance"] == 2
    assert [x["name"] for x in c["exceeding_limit"]["retailers"]] == ["Sharma Kirana"]
    assert c["exceeding_limit"]["retailers"][0]["utilization_pct"] == Decimal("110.0")
    assert [x["name"] for x in c["approaching_limit"]["retailers"]] == ["Gupta Stores"]
    assert c["overdue"]["available"] is False and c["overdue"]["total"] is None
    assert [x["name"] for x in c["exposure"]["items"]] == ["Sharma Kirana", "Gupta Stores", "Advance Co"]
    assert [p["closing_balance"] for p in c["trend"]] == [Decimal("1200.10"), Decimal("1100.05"),
                                                         Decimal("1520.05"), Decimal("1520.05")]
    assert c["trend"][0]["credit"] == Decimal("500.10") and c["trend"][1]["payments"] == Decimal("100.05")

    client.put("/api/v1/notification-settings/", json={"payment_terms_days": 7}, headers=headers)
    overdue = credit.credit(session, did, r, group_by="day", now=NOW, top=5, approaching_pct=80, skip=0,
                            limit=10)["overdue"]
    # FIFO: Sharma's 1100.05 includes 500.10 charged within 7 days, so 599.95 is overdue.
    assert overdue["available"] is True and overdue["total"] == Decimal("599.95")
    assert [(x["name"], x["overdue"]) for x in overdue["retailers"]] == [("Sharma Kirana", Decimal("599.95"))]


# --- insights ----------------------------------------------------------------------------------------------

def test_rule_based_insights(client, session, headers, did, shop):
    staff = make_user(session, str(did), UserRole.STAFF)
    # Stale approval, 30 hours old.
    pending = add_order(session, did, shop.gupta, S.PENDING_APPROVAL, NOW - timedelta(hours=30),
                        [(shop.cola, 1, "40.00")])
    approval = Approval(distributor_id=did, order_id=pending.id, requested_by=staff.id, reason="limit",
                        created_at=NOW - timedelta(hours=30), updated_at=NOW - timedelta(hours=30))
    session.add(approval)
    # Declining retailer: 4 orders 31-59 days ago, 1 in the last 30 days.
    for days in (35, 40, 45, 50):
        add_order(session, did, shop.sharma, S.DELIVERED, NOW - timedelta(days=days), [(shop.soap, 1, "33.33")])
    add_order(session, did, shop.sharma, S.CONFIRMED, NOW - timedelta(days=3), [(shop.soap, 1, "33.33")])
    # High demand: chips 3 orders x 10 this week, 4 in the 4 weeks before.
    for _ in range(3):
        add_order(session, did, shop.gupta, S.CONFIRMED, NOW - timedelta(days=2), [(shop.chips, 10, "20.00")])
    add_order(session, did, shop.gupta, S.DELIVERED, NOW - timedelta(days=20), [(shop.chips, 4, "20.00")])
    # Credit near the limit, and a conversation waiting for a person.
    ledger(session, did, shop.gupta, TT.CREDIT, "450.00", NOW - timedelta(days=1))
    session.add(Conversation(distributor_id=did, retailer_id=shop.sharma, channel=ConversationChannel.WHATSAPP,
                             status=ConversationStatus.NEEDS_HUMAN, created_at=NOW - timedelta(hours=1),
                             updated_at=NOW - timedelta(hours=1)))
    session.commit()

    out = insights.insights(session, did, now=NOW, include_credit=True, rules=insights.Rules(), types=None,
                            skip=0, limit=50)
    by_type = {i["type"]: i for i in out["items"]}
    assert set(by_type) == {"STALE_APPROVAL", "DECLINING_RETAILER", "HIGH_DEMAND", "HIGH_CREDIT_EXPOSURE",
                            "CONVERSATION_NEEDS_PERSON"}
    assert by_type["STALE_APPROVAL"]["related_entity_id"] == approval.id
    assert by_type["STALE_APPROVAL"]["metrics"]["pending_hours"] == Decimal("30.0")
    assert by_type["STALE_APPROVAL"]["created_at"] == approval.created_at
    assert by_type["DECLINING_RETAILER"]["metrics"] == {"recent_orders": 1, "previous_orders": 4}
    assert by_type["HIGH_DEMAND"]["metrics"]["quantity_7d"] == Decimal("30.000")
    assert by_type["HIGH_CREDIT_EXPOSURE"]["severity"] == "warning"
    assert all({"type", "title", "description", "severity", "related_entity_id", "created_at", "rule"} <= set(i)
               for i in out["items"])
    again = insights.insights(session, did, now=NOW, include_credit=True, rules=insights.Rules(), types=None,
                              skip=0, limit=50)
    assert again["items"] == out["items"]                         # deterministic

    no_credit = insights.insights(session, did, now=NOW, include_credit=False, rules=insights.Rules(), types=None,
                                  skip=0, limit=50)
    assert "HIGH_CREDIT_EXPOSURE" not in {i["type"] for i in no_credit["items"]}
    lenient = insights.insights(session, did, now=NOW, include_credit=True,
                                rules=insights.Rules(approval_hours=48), types=["STALE_APPROVAL"], skip=0, limit=5)
    assert lenient["total"] == 0


# --- API: RBAC and tenant isolation ------------------------------------------------------------------------

ENDPOINTS = ["overview", "sales", "orders", "retailers", "inventory", "insights"]


def test_dashboard_rbac(client, session, headers):
    staff = auth_headers(session, make_user(session, headers["X-Distributor-ID"], UserRole.STAFF))
    for name in ENDPOINTS:
        assert client.get(f"/api/v1/dashboard/{name}", headers=staff).status_code == 200, name
        assert client.get(f"/api/v1/dashboard/{name}").status_code == 401, name
    assert client.get("/api/v1/dashboard/credit", headers=staff).status_code == 403
    assert client.get("/api/v1/dashboard/credit", headers=headers).status_code == 200
    assert client.get("/api/v1/dashboard/overview", headers=staff).json()["outstanding_credit"] is None
    assert client.get("/api/v1/dashboard/overview", headers=headers).json()["outstanding_credit"] == "0.00"
    assert client.get("/api/v1/dashboard/insights", params={"type": "MADE_UP"}, headers=headers).status_code == 422
    inv_write = client.put(f"/api/v1/inventory/{uuid4()}/low-stock-threshold", json={"low_stock_threshold": "1"},
                           headers=staff)
    assert inv_write.status_code == 403


def test_dashboard_tenant_isolation(client, session, headers, other_headers, did, shop):
    add_order(session, did, shop.sharma, S.CONFIRMED, datetime.now(UTC), [(shop.cola, 3, "40.00")])
    ledger(session, did, shop.sharma, TT.CREDIT, "120.00", datetime.now(UTC))
    mine = client.get("/api/v1/dashboard/overview", headers=headers).json()
    theirs = client.get("/api/v1/dashboard/overview", headers=other_headers).json()
    assert mine["sales_today"] == "120.00" and mine["outstanding_credit"] == "120.00"
    assert theirs["sales_today"] == "0.00" and theirs["outstanding_credit"] == "0.00"
    assert theirs["active_retailers"] == 0 and theirs["active_products"] == 0
    # Another tenant's ids are not usable as filters, and a distributor id in the query is ignored.
    assert client.get("/api/v1/dashboard/sales", params={"retailer_id": str(shop.sharma)},
                      headers=other_headers).status_code == 404
    spoofed = client.get("/api/v1/dashboard/overview", params={"distributor_id": str(did)}, headers=other_headers)
    assert spoofed.json()["sales_today"] == "0.00"
    assert client.get("/api/v1/dashboard/credit", headers=other_headers).json()["exposure"]["items"] == []
    inv = client.get("/api/v1/dashboard/retailers", headers=other_headers).json()
    assert inv["retailers"]["total"] == 0
    other_inv = client.get("/api/v1/inventory/", headers=headers).json()
    if other_inv:
        assert client.put(f"/api/v1/inventory/{other_inv[0]['id']}/low-stock-threshold",
                          json={"low_stock_threshold": "1"}, headers=other_headers).status_code == 404


def test_threshold_update_is_audited_and_resettable(client, session, headers, did):
    product = make_stocked_product(client, headers, "AUD", "1.00", "5")
    inv_id = client.get(f"/api/v1/inventory/product/{product['id']}", headers=headers).json()["id"]
    assert client.put(f"/api/v1/inventory/{inv_id}/low-stock-threshold", json={"low_stock_threshold": "2"},
                      headers=headers).json()["low_stock_threshold"] == "2.000"
    assert client.put(f"/api/v1/inventory/{inv_id}/low-stock-threshold", json={"low_stock_threshold": None},
                      headers=headers).json()["low_stock_threshold"] is None
    assert client.put(f"/api/v1/inventory/{inv_id}/low-stock-threshold", json={"low_stock_threshold": "-1"},
                      headers=headers).status_code == 422
    entries = session.exec(select(AuditLog).where(AuditLog.action == "inventory.threshold_updated",
                                                  AuditLog.entity_id == inv_id)).all()
    assert len(entries) == 2
    stock = client.get(f"/api/v1/inventory/{inv_id}", headers=headers).json()
    assert stock["available_quantity"] == "5.000"                         # stock untouched
