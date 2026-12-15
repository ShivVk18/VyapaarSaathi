from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from src.models.inventory import Inventory
from src.models.stock_movement import StockMovement
from tests.conftest import make_product


URL = "/api/v1/inventory/"


@pytest.fixture()
def product(client, headers) -> dict:
    return make_product(client, headers)


def create(client: TestClient, headers: dict, product_id: str, qty: str = "100") -> dict:
    response = client.post(
        URL,
        json={"product_id": product_id, "available_quantity": qty},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


def adjust(client, headers, inventory_id, delta, reason="Test"):
    return client.post(
        f"{URL}{inventory_id}/adjust",
        json={"quantity_delta": delta, "reason": reason},
        headers=headers,
    )


def ledger(session, inventory_id: str) -> list[tuple[str, Decimal, str]]:
    """Stock movements for the inventory row's product, oldest first."""
    product_id = session.get(Inventory, UUID(inventory_id)).product_id
    rows = session.exec(
        select(StockMovement)
        .where(StockMovement.product_id == product_id)
        .order_by(StockMovement.created_at)
    ).all()
    return [(r.movement_type.value, r.quantity, r.reason) for r in rows]


# --- creation -----------------------------------------------------------------

def test_create_inventory(client, session, headers, product):
    body = create(client, headers, product["id"], "100.5")

    assert body["product_id"] == product["id"]
    assert body["distributor_id"] == headers["X-Distributor-ID"]
    assert body["available_quantity"] == "100.500"  # Decimal, Numeric(14, 3)
    assert body["reserved_quantity"] == "0.000"
    assert ledger(session, body["id"]) == [
        ("STOCK_IN", Decimal("100.500"), "Initial stock")
    ]


def test_create_with_zero_stock_has_no_ledger_entry(client, session, headers, product):
    body = create(client, headers, product["id"], "0")
    assert body["available_quantity"] == "0.000"
    assert ledger(session, body["id"]) == []


def test_create_rejects_reserved_and_distributor_fields(client, headers, product):
    for extra in ({"reserved_quantity": "5"}, {"distributor_id": str(uuid4())}):
        response = client.post(
            URL, json={"product_id": product["id"], **extra}, headers=headers
        )
        assert response.status_code == 422


@pytest.mark.parametrize("qty", ["-1", "0.0001"])
def test_create_rejects_invalid_quantity(client, headers, product, qty):
    response = client.post(
        URL, json={"product_id": product["id"], "available_quantity": qty}, headers=headers
    )
    assert response.status_code == 422


def test_duplicate_inventory_conflicts(client, headers, product):
    create(client, headers, product["id"])
    response = client.post(URL, json={"product_id": product["id"]}, headers=headers)
    assert response.status_code == 409


def test_create_with_other_tenants_product_rejected(client, headers, other_headers):
    foreign = make_product(client, other_headers)
    response = client.post(URL, json={"product_id": foreign["id"]}, headers=headers)
    assert response.status_code == 422
    assert response.json()["detail"] == "Product not found"


def test_create_with_nonexistent_product_rejected(client, headers):
    response = client.post(URL, json={"product_id": str(uuid4())}, headers=headers)
    assert response.status_code == 422


def test_create_for_inactive_product_rejected(client, headers, product):
    client.delete(f"/api/v1/products/{product['id']}", headers=headers)
    response = client.post(URL, json={"product_id": product["id"]}, headers=headers)
    assert response.status_code == 422
    assert response.json()["detail"] == "Product is inactive"


# --- adjustments --------------------------------------------------------------

def test_stock_increase_and_decrease(client, session, headers, product):
    inv = create(client, headers, product["id"], "100")

    up = client.post(
        f"{URL}{inv['id']}/adjust",
        json={"quantity_delta": "25.250", "reason": "Received shipment",
              "movement_type": "STOCK_IN"},
        headers=headers,
    )
    assert up.status_code == 200
    assert up.json()["available_quantity"] == "125.250"

    down = adjust(client, headers, inv["id"], "-125.25", "Damaged in storage")
    assert down.status_code == 200
    assert down.json()["available_quantity"] == "0.000"  # exactly zero is allowed

    assert ledger(session, inv["id"]) == [
        ("STOCK_IN", Decimal("100.000"), "Initial stock"),
        ("STOCK_IN", Decimal("25.250"), "Received shipment"),
        ("ADJUSTMENT", Decimal("-125.250"), "Damaged in storage"),
    ]


def test_negative_stock_prevented(client, session, headers, product):
    inv = create(client, headers, product["id"], "10")

    response = adjust(client, headers, inv["id"], "-10.001")
    assert response.status_code == 409
    assert "Insufficient stock" in response.json()["detail"]

    # Nothing changed, and nothing was recorded.
    current = client.get(f"{URL}{inv['id']}", headers=headers).json()
    assert current["available_quantity"] == "10.000"
    assert len(ledger(session, inv["id"])) == 1


@pytest.mark.parametrize(
    "body",
    [
        {"quantity_delta": "0", "reason": "x"},
        {"quantity_delta": "5", "reason": "   "},
        {"quantity_delta": "5"},
        {"quantity_delta": "1.0001", "reason": "x"},
        {"quantity_delta": "5", "reason": "x", "reserved_quantity": "1"},
        {"quantity_delta": "-5", "reason": "x", "movement_type": "STOCK_IN"},
        {"quantity_delta": "5", "reason": "x", "movement_type": "RESERVED"},
    ],
)
def test_adjust_rejects_invalid_input(client, headers, product, body):
    inv = create(client, headers, product["id"])
    response = client.post(f"{URL}{inv['id']}/adjust", json=body, headers=headers)
    assert response.status_code == 422


def test_adjust_other_tenants_inventory_is_404(client, headers, other_headers, product):
    inv = create(client, headers, product["id"])
    assert adjust(client, other_headers, inv["id"], "-1").status_code == 404
    assert adjust(client, headers, str(uuid4()), "1").status_code == 404


# --- PATCH (absolute stock count) ---------------------------------------------

def test_patch_sets_stock_count_and_records_difference(client, session, headers, product):
    inv = create(client, headers, product["id"], "100")

    response = client.patch(
        f"{URL}{inv['id']}",
        json={"available_quantity": "93", "reason": "Stock-take"},
        headers=headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["available_quantity"] == "93.000"
    assert body["updated_at"] > inv["updated_at"]
    assert ledger(session, inv["id"])[-1] == (
        "ADJUSTMENT", Decimal("-7.000"), "Stock-take"
    )


def test_patch_same_value_is_noop(client, session, headers, product):
    inv = create(client, headers, product["id"], "100")
    response = client.patch(
        f"{URL}{inv['id']}",
        json={"available_quantity": "100", "reason": "Stock-take"},
        headers=headers,
    )
    assert response.status_code == 200
    assert len(ledger(session, inv["id"])) == 1


@pytest.mark.parametrize(
    "body",
    [
        {"reserved_quantity": "5", "reason": "x"},
        {"available_quantity": "5", "reserved_quantity": "1", "reason": "x"},
        {"available_quantity": "-1", "reason": "x"},
        {"available_quantity": "5"},
        {"product_id": str(uuid4()), "reason": "x"},
    ],
)
def test_patch_rejects_reserved_negative_and_missing_reason(client, headers, product, body):
    inv = create(client, headers, product["id"])
    assert client.patch(f"{URL}{inv['id']}", json=body, headers=headers).status_code == 422


# --- retrieval and pagination -------------------------------------------------

def test_get_inventory_by_id_and_by_product(client, headers, product):
    inv = create(client, headers, product["id"])

    by_id = client.get(f"{URL}{inv['id']}", headers=headers)
    by_product = client.get(f"{URL}product/{product['id']}", headers=headers)

    assert by_id.status_code == by_product.status_code == 200
    assert by_id.json() == by_product.json() == inv


def test_get_missing_inventory_is_404(client, headers, product):
    assert client.get(f"{URL}{uuid4()}", headers=headers).status_code == 404
    # Product exists but has no inventory yet.
    assert client.get(f"{URL}product/{product['id']}", headers=headers).status_code == 404


def test_get_other_tenants_inventory_is_404(client, headers, other_headers, product):
    inv = create(client, headers, product["id"])
    assert client.get(f"{URL}{inv['id']}", headers=other_headers).status_code == 404
    assert client.get(f"{URL}product/{product['id']}", headers=other_headers).status_code == 404


def test_list_inventory_paginated_and_scoped(client, headers, other_headers):
    ids = [create(client, headers, make_product(client, headers, f"SKU-{i}")["id"])["id"]
           for i in range(3)]
    create(client, other_headers, make_product(client, other_headers)["id"])

    page1 = client.get(URL, params={"skip": 0, "limit": 2}, headers=headers).json()
    page2 = client.get(URL, params={"skip": 2, "limit": 2}, headers=headers).json()

    assert [i["id"] for i in page1 + page2] == ids
    assert client.get(URL, params={"limit": 0}, headers=headers).status_code == 422
