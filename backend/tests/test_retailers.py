"""
Retailer API tests.

Run against the migrated dev Postgres (`alembic upgrade head` first). Each test
runs inside an outer transaction that is rolled back, so no data is persisted.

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


URL = "/api/v1/retailers/"
PAYLOAD = {
    "name": "Sharma Kirana Store",
    "phone": "9876543210",
    "address": "12 MG Road, Gwalior",
    "credit_limit": "25000.50",
}


def create(client: TestClient, headers: dict, **overrides) -> dict:
    response = client.post(URL, json={**PAYLOAD, **overrides}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_create_retailer(client, headers):
    body = create(client, headers)

    assert body["name"] == PAYLOAD["name"]
    assert body["distributor_id"] == headers["X-Distributor-ID"]
    assert body["credit_limit"] == "25000.50"  # Decimal, serialized as string
    assert body["is_active"] is True
    assert "id" in body and "created_at" in body


def test_create_ignores_client_distributor_id(client, headers):
    response = client.post(
        URL, json={**PAYLOAD, "distributor_id": str(uuid4())}, headers=headers
    )
    assert response.status_code == 422  # extra fields are forbidden


def test_create_requires_existing_distributor(client):
    response = client.post(URL, json=PAYLOAD, headers={"X-Distributor-ID": str(uuid4())})
    assert response.status_code == 404


def test_create_rejects_invalid_values(client, headers):
    assert client.post(URL, json={**PAYLOAD, "credit_limit": "-1"}, headers=headers).status_code == 422
    assert client.post(URL, json={**PAYLOAD, "credit_limit": "1.234"}, headers=headers).status_code == 422
    assert client.post(URL, json={**PAYLOAD, "phone": "abc"}, headers=headers).status_code == 422


def test_duplicate_phone_same_distributor_conflicts(client, headers):
    create(client, headers)
    response = client.post(URL, json={**PAYLOAD, "name": "Other"}, headers=headers)
    assert response.status_code == 409


def test_same_phone_allowed_for_different_distributor(client, session, headers):
    create(client, headers)
    other = {"X-Distributor-ID": str(make_distributor(session).id)}
    create(client, other)


def test_list_retailers_paginated_and_scoped(client, session, headers):
    for i in range(3):
        create(client, headers, phone=f"900000000{i}", name=f"Store {i}")
    create(client, {"X-Distributor-ID": str(make_distributor(session).id)})

    page1 = client.get(URL, params={"skip": 0, "limit": 2}, headers=headers).json()
    page2 = client.get(URL, params={"skip": 2, "limit": 2}, headers=headers).json()

    assert [r["name"] for r in page1] == ["Store 0", "Store 1"]
    assert [r["name"] for r in page2] == ["Store 2"]
    assert client.get(URL, params={"limit": 101}, headers=headers).status_code == 422


def test_get_retailer(client, headers):
    created = create(client, headers)
    response = client.get(f"{URL}{created['id']}", headers=headers)
    assert response.status_code == 200
    assert response.json() == created


def test_get_nonexistent_retailer(client, headers):
    assert client.get(f"{URL}{uuid4()}", headers=headers).status_code == 404


def test_get_other_tenants_retailer_is_404(client, session, headers):
    created = create(client, headers)
    other = {"X-Distributor-ID": str(make_distributor(session).id)}
    assert client.get(f"{URL}{created['id']}", headers=other).status_code == 404


def test_update_retailer(client, headers):
    created = create(client, headers)
    response = client.patch(
        f"{URL}{created['id']}",
        json={"name": "Sharma General Store", "credit_limit": "50000"},
        headers=headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "Sharma General Store"
    assert body["credit_limit"] == "50000.00"
    assert body["phone"] == PAYLOAD["phone"]  # untouched


def test_update_rejects_protected_fields_and_nulls(client, headers):
    created = create(client, headers)
    url = f"{URL}{created['id']}"
    for body in ({"distributor_id": str(uuid4())}, {"id": str(uuid4())},
                 {"is_active": False}, {"created_at": "2020-01-01T00:00:00Z"},
                 {"name": None}):
        assert client.patch(url, json=body, headers=headers).status_code == 422


def test_update_duplicate_phone_conflicts(client, headers):
    create(client, headers)
    second = create(client, headers, phone="9111111111")
    response = client.patch(
        f"{URL}{second['id']}", json={"phone": PAYLOAD["phone"]}, headers=headers
    )
    assert response.status_code == 409


def test_update_nonexistent_retailer(client, headers):
    assert client.patch(f"{URL}{uuid4()}", json={"name": "X"}, headers=headers).status_code == 404


def test_soft_delete(client, headers):
    created = create(client, headers)
    url = f"{URL}{created['id']}"

    assert client.delete(url, headers=headers).status_code == 204

    # Row still exists, now inactive.
    fetched = client.get(url, headers=headers).json()
    assert fetched["is_active"] is False

    # Hidden from the default list, visible with include_inactive.
    assert client.get(URL, headers=headers).json() == []
    assert len(client.get(URL, params={"include_inactive": True}, headers=headers).json()) == 1


def test_delete_nonexistent_retailer(client, headers):
    assert client.delete(f"{URL}{uuid4()}", headers=headers).status_code == 404
