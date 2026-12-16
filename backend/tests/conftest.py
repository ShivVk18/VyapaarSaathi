"""
Shared fixtures. Tests run against the migrated dev Postgres
(`alembic upgrade head` first). Each test runs inside an outer transaction
that is rolled back, so no data is persisted.

    .venv/bin/python -m pytest tests -q
"""

from collections.abc import Generator
from contextlib import nullcontext
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from src.core.database import engine, get_session, get_session_factory
from src.main import app
from src.models.distributor import Distributor
from src.models.user import User, UserRole


@pytest.fixture()
def session() -> Generator[Session, None, None]:
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture()
def client(session: Session) -> Generator[TestClient, None, None]:
    app.dependency_overrides[get_session] = lambda: session
    # Background tasks (webhook processing) reuse the rolled-back test session.
    app.dependency_overrides[get_session_factory] = lambda: (lambda: nullcontext(session))
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def make_distributor(session: Session) -> Distributor:
    distributor = Distributor(
        name="Test Distributor",
        business_name="Test Traders",
        phone=f"+91{uuid4().int % 10**10:010d}",
    )
    session.add(distributor)
    session.commit()
    session.refresh(distributor)
    return distributor


@pytest.fixture()
def headers(session: Session) -> dict[str, str]:
    return {"X-Distributor-ID": str(make_distributor(session).id)}


@pytest.fixture()
def other_headers(session: Session) -> dict[str, str]:
    """A second, unrelated tenant."""
    return {"X-Distributor-ID": str(make_distributor(session).id)}


# --- API helpers for building related records -------------------------------

def make_product(
    client: TestClient,
    headers: dict,
    sku: str = "COLA-750",
    base_price: str = "38.50",
) -> dict:
    category = client.post(
        "/api/v1/categories/", json={"name": f"Category {sku}"}, headers=headers
    )
    assert category.status_code == 201, category.text
    product = client.post(
        "/api/v1/products/",
        json={
            "category_id": category.json()["id"],
            "name": f"Product {sku}",
            "sku": sku,
            "unit": "bottle",
            "base_price": base_price,
        },
        headers=headers,
    )
    assert product.status_code == 201, product.text
    return product.json()


def make_retailer(client: TestClient, headers: dict, phone: str = "9876543210") -> dict:
    retailer = client.post(
        "/api/v1/retailers/",
        json={"name": f"Store {phone}", "phone": phone},
        headers=headers,
    )
    assert retailer.status_code == 201, retailer.text
    return retailer.json()


# --- users and order fixtures -----------------------------------------------

def make_user(session: Session, distributor_id: str, role: "UserRole") -> User:
    user = User(
        distributor_id=UUID(distributor_id),
        name=f"{role.value.title()} User",
        email=f"{uuid4().hex[:12]}@example.com",
        password_hash="not-used-in-dev",
        role=role,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


@pytest.fixture()
def owner_headers(session: Session, headers: dict) -> dict[str, str]:
    user = make_user(session, headers["X-Distributor-ID"], UserRole.OWNER)
    return {**headers, "X-User-ID": str(user.id)}


@pytest.fixture()
def staff_headers(session: Session, headers: dict) -> dict[str, str]:
    user = make_user(session, headers["X-Distributor-ID"], UserRole.STAFF)
    return {**headers, "X-User-ID": str(user.id)}


def make_stocked_product(
    client: TestClient,
    headers: dict,
    sku: str,
    base_price: str,
    stock: str,
) -> dict:
    product = make_product(client, headers, sku=sku, base_price=base_price)
    if Decimal(stock) > 0:
        response = client.post(
            "/api/v1/inventory/",
            json={"product_id": product["id"], "available_quantity": stock},
            headers=headers,
        )
        assert response.status_code == 201, response.text
    return product


@pytest.fixture()
def world(client: TestClient, headers: dict) -> SimpleNamespace:
    """
    A retailer with credit_limit 10,000 and two stocked products:
      cola:  base 40.00, retailer-specific price 35.00, stock 100
      chips: base 20.00, no special price,               stock 50
    """
    retailer = client.post(
        "/api/v1/retailers/",
        json={"name": "Sharma Kirana", "phone": "9876543210", "credit_limit": "10000"},
        headers=headers,
    ).json()
    cola = make_stocked_product(client, headers, "COLA", "40.00", "100")
    chips = make_stocked_product(client, headers, "CHIPS", "20.00", "50")
    response = client.post(
        "/api/v1/retailer-pricing/",
        json={"retailer_id": retailer["id"], "product_id": cola["id"], "price": "35.00"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return SimpleNamespace(retailer=retailer, cola=cola, chips=chips)


def stock_of(client: TestClient, headers: dict, product_id: str) -> tuple[str, str]:
    """(available_quantity, reserved_quantity) for a product."""
    body = client.get(f"/api/v1/inventory/product/{product_id}", headers=headers).json()
    return body["available_quantity"], body["reserved_quantity"]


def balance_of(client: TestClient, headers: dict, retailer_id: str) -> str:
    return client.get(
        f"/api/v1/credit-ledger/retailer/{retailer_id}/balance", headers=headers
    ).json()["outstanding_balance"]
