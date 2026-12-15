from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError


URL = "/api/v1/stock-movements/"


@pytest.fixture()
def confirmed_order(client, headers, world) -> dict:
    order = client.post("/api/v1/orders/", json={
        "retailer_id": world.retailer["id"],
        "items": [{"product_id": world.cola["id"], "quantity": "10"}],
    }, headers=headers).json()
    assert client.post(f"/api/v1/orders/{order['id']}/confirm", headers=headers).status_code == 200
    return order


def test_list_and_filter_movements(client, headers, world, confirmed_order):
    # Two initial STOCK_IN rows (cola, chips) plus one RESERVED for the order.
    all_rows = client.get(URL, headers=headers).json()
    assert sorted(m["movement_type"] for m in all_rows) == ["RESERVED", "STOCK_IN", "STOCK_IN"]

    cola = client.get(URL, params={"product_id": world.cola["id"]}, headers=headers).json()
    assert [m["movement_type"] for m in cola] == ["STOCK_IN", "RESERVED"]

    reserved = client.get(URL, params={"movement_type": "RESERVED"}, headers=headers).json()
    assert len(reserved) == 1
    assert reserved[0]["order_id"] == confirmed_order["id"]
    assert reserved[0]["quantity"] == "10.000"
    assert "Order ORD-000001" in reserved[0]["reason"]

    both = client.get(URL, params={"product_id": world.chips["id"], "movement_type": "RESERVED"},
                      headers=headers).json()
    assert both == []

    page = client.get(URL, params={"skip": 2, "limit": 2}, headers=headers).json()
    assert len(page) == 1
    assert client.get(URL, params={"movement_type": "BOGUS"}, headers=headers).status_code == 422


def test_get_movement(client, headers, confirmed_order):
    movement = client.get(URL, params={"movement_type": "RESERVED"}, headers=headers).json()[0]
    response = client.get(f"{URL}{movement['id']}", headers=headers)
    assert response.status_code == 200
    assert response.json() == movement


def test_movements_scoped_to_tenant(client, headers, other_headers, confirmed_order):
    movement = client.get(URL, headers=headers).json()[0]
    assert client.get(URL, headers=other_headers).json() == []
    assert client.get(f"{URL}{movement['id']}", headers=other_headers).status_code == 404
    assert client.get(f"{URL}{uuid4()}", headers=headers).status_code == 404


def test_movements_are_read_only_via_api(client, headers, confirmed_order):
    movement = client.get(URL, headers=headers).json()[0]
    assert client.post(URL, json={}, headers=headers).status_code == 405
    for method in ("patch", "put", "delete"):
        response = getattr(client, method)(f"{URL}{movement['id']}", headers=headers)
        assert response.status_code == 405


@pytest.mark.parametrize("statement", [
    "UPDATE stock_movements SET quantity = 1 WHERE id = :id",
    "DELETE FROM stock_movements WHERE id = :id",
])
def test_database_rejects_movement_modification(client, session, headers, confirmed_order, statement):
    movement = client.get(URL, headers=headers).json()[0]
    with pytest.raises(DBAPIError, match="immutable"):
        with session.begin_nested():
            session.execute(text(statement), {"id": UUID(movement["id"])})
