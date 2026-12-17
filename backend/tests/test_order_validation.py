"""Deterministic business validation (no LLM involved)."""

from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from src.services.order_validation import IssueCode, LineInput, Severity, validate_order
from tests.ai_helpers import AI, build_catalog, code


@pytest.fixture()
def world(client, headers):
    return build_catalog(client, headers)


def did(headers) -> UUID:
    return UUID(headers["X-Distributor-ID"])


def line(product, quantity, unit=None, n="1"):
    return LineInput(line_id=n, product_id=UUID(product["id"]) if product else None,
                     quantity=Decimal(quantity) if quantity is not None else None, unit_mention=unit)


def check(session, headers, world, *lines, **kw):
    return validate_order(session, did(headers), UUID(world.retailer["id"]), list(lines), **kw)


def codes(report):
    return {i.code for i in report.all_issues}


def test_valid_order_is_priced_from_the_database(session, headers, world):
    p = world.products
    report = check(session, headers, world, line(p["MAG-CTN"], "2", "carton"), line(p["PG-100"], "10", n="2"))
    assert report.is_orderable
    assert [r.subtotal for r in report.lines] == [Decimal("2500.00"), Decimal("100.00")]
    assert report.total_amount == Decimal("2600.00")
    assert all(isinstance(r.unit_price, Decimal) for r in report.lines)
    assert IssueCode.UNIT_NOT_STATED in codes(report)  # informational only


def test_retailer_specific_price_wins_over_base_price(client, session, headers, world):
    client.post("/api/v1/retailer-pricing/", json={"retailer_id": world.retailer["id"],
                "product_id": world.products["PG-100"]["id"], "price": "9.25"}, headers=headers)
    report = check(session, headers, world, line(world.products["PG-100"], "3"), line(world.products["PG-250"], "1", n="2"))
    assert [(r.unit_price, r.price_source) for r in report.lines] == [
        (Decimal("9.25"), "retailer_pricing"), (Decimal("25.00"), "base_price")]
    assert report.total_amount == Decimal("52.75")


def test_insufficient_stock_is_reported_not_reduced(session, headers, world):
    report = check(session, headers, world, line(world.products["MAG-CTN"], "20", "carton"))
    issue = next(i for i in report.all_issues if i.code == IssueCode.INSUFFICIENT_STOCK)
    assert issue.details == {"product_id": world.products["MAG-CTN"]["id"], "requested": "20", "available": "12.000"}
    assert report.lines[0].quantity == Decimal("20")
    assert not report.is_orderable


def test_product_without_inventory(session, headers, world):
    report = check(session, headers, world, line(world.products["PG-FAM"], "1"))
    assert IssueCode.NO_INVENTORY in codes(report)


def test_unit_conversion_is_never_assumed(session, headers, world):
    report = check(session, headers, world, line(world.products["MAG-70"], "2", "carton"))
    issue = next(i for i in report.all_issues if i.code == IssueCode.UNIT_CONVERSION_UNDEFINED)
    assert issue.details["product_unit"] == "packet" and issue.severity == Severity.CLARIFY
    # Listed equivalent names are the same unit: a "dabba" of a product sold per tin.
    assert check(session, headers, world, line(world.products["FOR-SOY-15"], "5", "dabba")).is_orderable


@pytest.mark.parametrize("quantity, expected", [
    ("2.5", IssueCode.QUANTITY_NOT_WHOLE),      # packets come whole
    ("0.0001", IssueCode.QUANTITY_INVALID),     # more than 3 decimals
    ("-1", IssueCode.QUANTITY_INVALID),
    ("10001", IssueCode.QUANTITY_TOO_LARGE),
    (None, IssueCode.QUANTITY_MISSING),
])
def test_quantity_rules(session, headers, world, quantity, expected):
    assert expected in codes(check(session, headers, world, line(world.products["PG-100"], quantity)))


def test_inactive_and_foreign_products(client, session, headers, other_headers, world):
    client.delete(f"/api/v1/products/{world.products['TATA-SALT-1']['id']}", headers=headers)
    foreign = build_catalog(client, other_headers)
    report = check(session, headers, world, line(world.products["TATA-SALT-1"], "1"),
                   line(foreign.products["PG-100"], "1", n="2"), line({"id": str(uuid4())}, "1", n="3"))
    by_line = {r.line_id: {i.code for i in r.issues} for r in report.lines}
    assert IssueCode.PRODUCT_INACTIVE in by_line["1"]
    # Another distributor's product is indistinguishable from a non-existent one.
    assert by_line["2"] == by_line["3"] == {IssueCode.PRODUCT_NOT_FOUND}
    assert report.lines[1].product_name is None and report.lines[1].unit_price is None


def test_foreign_or_inactive_retailer(client, session, headers, other_headers, world):
    foreign = build_catalog(client, other_headers)
    report = validate_order(session, did(headers), UUID(foreign.retailer["id"]), [line(world.products["PG-100"], "1")])
    assert IssueCode.RETAILER_NOT_FOUND in codes(report)
    assert report.lines[0].unit_price is None  # no price computed for an unknown retailer
    client.delete(f"/api/v1/retailers/{world.retailer['id']}", headers=headers)
    assert IssueCode.RETAILER_INACTIVE in codes(check(session, headers, world, line(world.products["PG-100"], "1")))


def test_same_product_twice(session, headers, world):
    report = check(session, headers, world, line(world.products["PG-100"], "1"), line(world.products["PG-100"], "2", n="2"))
    assert IssueCode.DUPLICATE_PRODUCT in codes(report)


def test_credit_limit_uses_outstanding_balance(client, session, headers):
    world = build_catalog(client, headers, credit_limit="3000")
    p = world.products
    ok = check(session, headers, world, line(p["MAG-CTN"], "2", "carton"))  # 2500 <= 3000
    assert not ok.credit_limit_exceeded
    client.post("/api/v1/credit-ledger/", json={"retailer_id": world.retailer["id"], "transaction_type": "ADJUSTMENT",
                "amount": "600", "description": "opening balance"}, headers=headers)
    report = check(session, headers, world, line(p["MAG-CTN"], "2", "carton"))  # 600 + 2500 > 3000
    assert report.credit_limit_exceeded and IssueCode.CREDIT_LIMIT_EXCEEDED in codes(report)
    # Amounts are not exposed in the issue (balances need credit:read).
    issue = next(i for i in report.all_issues if i.code == IssueCode.CREDIT_LIMIT_EXCEEDED)
    assert issue.details == {}


def test_duplicate_recent_order_needs_acknowledgement(client, session, headers, world):
    p = world.products
    client.post("/api/v1/orders/", json={"retailer_id": world.retailer["id"],
                "items": [{"product_id": p["PG-100"]["id"], "quantity": "10"}]}, headers=headers)
    report = check(session, headers, world, line(p["PG-100"], "10"))
    dup = next(i for i in report.all_issues if i.code == IssueCode.DUPLICATE_ORDER)
    assert dup.severity == Severity.CLARIFY and dup.details["order_number"].startswith("ORD-")
    acknowledged = check(session, headers, world, line(p["PG-100"], "10"), acknowledged={dup.key})
    assert acknowledged.is_orderable
    assert not any(i.code == IssueCode.DUPLICATE_ORDER for i in check(
        session, headers, world, line(p["PG-100"], "11")).all_issues)


def test_previous_rate_request_reports_changes_but_uses_current_price(client, session, headers, world):
    p = world.products
    order = client.post("/api/v1/orders/", json={"retailer_id": world.retailer["id"],
                        "items": [{"product_id": p["PG-100"]["id"], "quantity": "5"}]}, headers=headers).json()
    client.post(f"/api/v1/orders/{order['id']}/cancel", json={}, headers=headers)
    client.post("/api/v1/orders/", json={"retailer_id": world.retailer["id"],
                "items": [{"product_id": p["PG-100"]["id"], "quantity": "6"}]}, headers=headers)
    client.patch(f"/api/v1/products/{p['PG-100']['id']}", json={"base_price": "11.00"}, headers=headers)
    report = check(session, headers, world, line(p["PG-100"], "10"), previous_rate_requested=True)
    issue = next(i for i in report.all_issues if i.code == IssueCode.PRICE_CHANGED_SINCE_LAST_ORDER)
    assert (issue.details["previous_price"], issue.details["current_price"]) == ("10.00", "11.00")
    assert report.lines[0].unit_price == Decimal("11.00")
    stated = check(session, headers, world, line(p["PG-100"], "1"), stated_price=Decimal("1"))
    assert stated.lines[0].unit_price == Decimal("11.00") and IssueCode.STATED_PRICE_IGNORED in codes(stated)


# --- the /ai/validate-order endpoint ----------------------------------------------

def test_validate_order_endpoint(client, headers, staff_headers, other_headers, world):
    body = {"retailer_id": world.retailer["id"],
            "items": [{"product_id": world.products["MAG-CTN"]["id"], "quantity": "20", "unit_mention": "carton"}]}
    r = client.post(f"{AI}/validate-order", json=body, headers=staff_headers)
    assert r.status_code == 200
    data = r.json()
    assert data["decision"] == "OUT_OF_STOCK" or data["decision"] == "ALTERNATIVE_AVAILABLE"
    assert "Sirf 12 available hain. Kya 12 bhej du?" in data["suggested_reply"]
    # Nothing was reserved or ordered by validating.
    assert client.get(f"/api/v1/inventory/product/{world.products['MAG-CTN']['id']}",
                      headers=headers).json()["reserved_quantity"] == "0.000"
    assert client.get("/api/v1/orders/", headers=headers).json() == []
    # Another tenant cannot validate against this retailer.
    foreign = client.post(f"{AI}/validate-order", json=body, headers=other_headers)
    assert foreign.status_code == 422 and code(foreign) == "RETAILER_NOT_FOUND"
    # Client-supplied prices or totals are rejected, not ignored silently.
    body["items"][0]["unit_price"] = "1"
    assert client.post(f"{AI}/validate-order", json=body, headers=headers).status_code == 422
