"""
Concurrency tests. Unlike the other tests, these commit real data and send
requests from parallel threads, each with its own database connection, so
row locks are genuinely contended. Each test creates its own distributor and
deletes everything it created afterwards.

Cleanup temporarily disables triggers (session_replication_role), because
the ledgers reject DELETE; that needs the superuser dev role from
docker-compose.yml.
"""

from collections import Counter
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session

from src.core.database import engine
from src.main import app
from src.models.distributor import Distributor
from src.models.user import User, UserRole
from src.services.auth_service import start_session


TABLES_BY_DISTRIBUTOR = (
    "outbox_handler_receipts", "outbox_events", "domain_events", "audit_logs", "refresh_sessions",
    "approvals", "credit_ledger", "stock_movements", "orders",
    "retailer_pricing", "inventory", "products", "categories", "retailers", "users",
)


@pytest.fixture()
def live() -> Generator[tuple[TestClient, dict], None, None]:
    """A committed distributor and a client using real per-request sessions."""
    with Session(engine) as session:
        distributor = Distributor(
            name="Concurrency", business_name="Concurrency",
            phone=f"+92{uuid4().int % 10**10:010d}",
        )
        session.add(distributor)
        session.commit()
        distributor_id = distributor.id
        owner = User(distributor_id=distributor_id, name="Owner", email="owner@example.com",
                     password_hash="unused", role=UserRole.OWNER)
        session.add(owner)
        session.commit()
        tokens = start_session(session, owner)

    headers = {"Authorization": f"Bearer {tokens.access_token}", "X-Distributor-ID": str(distributor_id)}
    try:
        with TestClient(app) as client:
            yield client, headers
    finally:
        with Session(engine) as session:
            session.execute(text("SET LOCAL session_replication_role = replica"))
            params = {"d": distributor_id}
            session.execute(text(
                "DELETE FROM order_items WHERE order_id IN "
                "(SELECT id FROM orders WHERE distributor_id = :d)"), params)
            for table in TABLES_BY_DISTRIBUTOR:
                session.execute(text(f"DELETE FROM {table} WHERE distributor_id = :d"), params)
            session.execute(text("DELETE FROM distributors WHERE id = :d"), params)
            session.commit()


def run_parallel(n: int, fn: Callable[[int], object]) -> list:
    """Run fn(0..n-1) in n threads released at the same moment."""
    barrier = Barrier(n)

    def task(i: int):
        barrier.wait()
        return fn(i)

    with ThreadPoolExecutor(max_workers=n) as pool:
        return list(pool.map(task, range(n)))


def setup_product(client, headers, sku: str, price: str, stock: str) -> dict:
    category = client.post("/api/v1/categories/", json={"name": f"C-{sku}"}, headers=headers).json()
    product = client.post("/api/v1/products/", json={
        "category_id": category["id"], "name": sku, "sku": sku,
        "unit": "box", "base_price": price}, headers=headers).json()
    client.post("/api/v1/inventory/", json={
        "product_id": product["id"], "available_quantity": stock}, headers=headers)
    return product


def setup_retailer(client, headers, phone: str, credit_limit: str) -> dict:
    return client.post("/api/v1/retailers/", json={
        "name": f"R{phone}", "phone": phone, "credit_limit": credit_limit}, headers=headers).json()


def place(client, headers, retailer_id, items: list[tuple[str, str]]) -> dict:
    response = client.post("/api/v1/orders/", json={
        "retailer_id": retailer_id,
        "items": [{"product_id": p, "quantity": q} for p, q in items]}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def outcome(response) -> str:
    if response.status_code == 200:
        return "OK"
    return response.json()["detail"]["code"]


def stock(client, headers, product_id) -> tuple[str, str]:
    body = client.get(f"/api/v1/inventory/product/{product_id}", headers=headers).json()
    return body["available_quantity"], body["reserved_quantity"]


def test_concurrent_confirmations_never_oversell(live):
    client, headers = live
    product = setup_product(client, headers, "LIMITED", "10.00", "10")
    # A different retailer per order, so the retailer lock cannot serialise
    # them: only the inventory row lock prevents overselling here.
    orders = [
        place(client, headers, setup_retailer(client, headers, f"930000010{i}", "100000")["id"],
              [(product["id"], "3")])
        for i in range(6)
    ]

    results = run_parallel(6, lambda i: client.post(f"/api/v1/orders/{orders[i]['id']}/confirm", headers=headers))

    # 10 units, 3 per order: exactly three orders fit.
    assert Counter(outcome(r) for r in results) == {"OK": 3, "INSUFFICIENT_STOCK": 3}
    assert stock(client, headers, product["id"]) == ("1.000", "9.000")

    reserved = client.get("/api/v1/stock-movements/", params={
        "product_id": product["id"], "movement_type": "RESERVED"}, headers=headers).json()
    assert len(reserved) == 3


def test_concurrent_duplicate_confirmation_applies_once(live):
    client, headers = live
    product = setup_product(client, headers, "DUP", "10.00", "100")
    retailer = setup_retailer(client, headers, "9300000002", "100000")
    order = place(client, headers, retailer["id"], [(product["id"], "5")])

    results = run_parallel(5, lambda _: client.post(f"/api/v1/orders/{order['id']}/confirm", headers=headers))

    assert Counter(outcome(r) for r in results) == {"OK": 1, "ORDER_ALREADY_CONFIRMED": 4}
    assert stock(client, headers, product["id"]) == ("95.000", "5.000")
    ledger = client.get(f"/api/v1/credit-ledger/retailer/{retailer['id']}", headers=headers).json()
    assert [(e["transaction_type"], e["amount"]) for e in ledger] == [("CREDIT", "50.00")]


def test_concurrent_orders_cannot_jointly_exceed_credit_limit(live):
    client, headers = live
    retailer = setup_retailer(client, headers, "9300000003", "1000")
    # Each order is 600: any one fits, two together exceed 1,000. A different
    # product per order, so inventory locks cannot serialise them: only the
    # retailer row lock protects the credit check here.
    orders = [
        place(client, headers, retailer["id"],
              [(setup_product(client, headers, f"CREDIT{i}", "100.00", "1000")["id"], "6")])
        for i in range(4)
    ]

    results = run_parallel(4, lambda i: client.post(f"/api/v1/orders/{orders[i]['id']}/confirm", headers=headers))

    assert Counter(outcome(r) for r in results) == {"OK": 1, "CREDIT_LIMIT_EXCEEDED": 3}
    balance = client.get(f"/api/v1/credit-ledger/retailer/{retailer['id']}/balance", headers=headers).json()
    assert balance["outstanding_balance"] == "600.00"


def test_overlapping_products_in_opposite_order_do_not_deadlock(live):
    client, headers = live
    a = setup_product(client, headers, "A", "1.00", "1000")
    b = setup_product(client, headers, "B", "1.00", "1000")
    retailer = setup_retailer(client, headers, "9300000004", "100000")
    # Half list A then B, half B then A; locks are still taken in sorted order.
    orders = [
        place(client, headers, retailer["id"],
              [(a["id"], "1"), (b["id"], "1")] if i % 2 else [(b["id"], "1"), (a["id"], "1")])
        for i in range(8)
    ]

    results = run_parallel(8, lambda i: client.post(f"/api/v1/orders/{orders[i]['id']}/confirm", headers=headers))

    assert [outcome(r) for r in results] == ["OK"] * 8
    assert stock(client, headers, a["id"]) == ("992.000", "8.000")
    assert stock(client, headers, b["id"]) == ("992.000", "8.000")


def test_concurrent_cancel_and_confirm_stay_consistent(live):
    client, headers = live
    product = setup_product(client, headers, "RACE", "10.00", "10")
    retailer = setup_retailer(client, headers, "9300000005", "100000")
    order = place(client, headers, retailer["id"], [(product["id"], "4")])
    client.post(f"/api/v1/orders/{order['id']}/confirm", headers=headers)

    results = run_parallel(4, lambda i: client.post(
        f"/api/v1/orders/{order['id']}/cancel", headers=headers))

    assert Counter(outcome(r) for r in results) == {"OK": 1, "INVALID_STATUS_TRANSITION": 3}
    # Released exactly once.
    assert stock(client, headers, product["id"]) == ("10.000", "0.000")
    balance = client.get(f"/api/v1/credit-ledger/retailer/{retailer['id']}/balance", headers=headers).json()
    assert balance["outstanding_balance"] == "0.00"


def test_concurrent_idempotent_creation_creates_one_order(live):
    client, headers = live
    product = setup_product(client, headers, "IDEM", "10.00", "10")
    retailer = setup_retailer(client, headers, "9300000006", "100000")
    body = {"retailer_id": retailer["id"], "items": [{"product_id": product["id"], "quantity": "1"}]}
    keyed = {**headers, "Idempotency-Key": "whatsapp-msg-777"}

    results = run_parallel(6, lambda _: client.post("/api/v1/orders/", json=body, headers=keyed))

    assert sorted(r.status_code for r in results) == [200] * 5 + [201]
    assert len({r.json()["id"] for r in results}) == 1
    assert len(client.get("/api/v1/orders/", headers=headers).json()) == 1


def test_concurrent_creation_gives_unique_sequential_numbers(live):
    client, headers = live
    retailer = setup_retailer(client, headers, "9300000007", "0")

    results = run_parallel(8, lambda _: client.post(
        "/api/v1/orders/", json={"retailer_id": retailer["id"]}, headers=headers))

    assert all(r.status_code == 201 for r in results)
    numbers = sorted(r.json()["order_number"] for r in results)
    assert numbers == [f"ORD-{i:06d}" for i in range(1, 9)]
