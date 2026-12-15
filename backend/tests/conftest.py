"""
Shared fixtures. Tests run against the migrated dev Postgres
(`alembic upgrade head` first). Each test runs inside an outer transaction
that is rolled back, so no data is persisted.

    .venv/bin/python -m pytest tests -q
"""

from collections.abc import Generator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from src.core.database import engine, get_session
from src.main import app
from src.models.distributor import Distributor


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
