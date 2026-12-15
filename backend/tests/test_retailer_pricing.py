from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_product, make_retailer


URL = "/api/v1/retailer-pricing/"


@pytest.fixture()
def retailer(client, headers) -> dict:
    return make_retailer(client, headers)


@pytest.fixture()
def product(client, headers) -> dict:
    return make_product(client, headers, base_price="38.50")


def create(client: TestClient, headers: dict, retailer_id, product_id, price="35.00") -> dict:
    response = client.post(
        URL,
        json={"retailer_id": retailer_id, "product_id": product_id, "price": price},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


def effective(client, headers, retailer_id, product_id):
    return client.get(
        f"{URL}effective",
        params={"retailer_id": retailer_id, "product_id": product_id},
        headers=headers,
    )


# --- creation -----------------------------------------------------------------

def test_create_pricing(client, headers, retailer, product):
    body = create(client, headers, retailer["id"], product["id"], "35.5")

    assert body["retailer_id"] == retailer["id"]
    assert body["product_id"] == product["id"]
    assert body["distributor_id"] == headers["X-Distributor-ID"]
    assert body["price"] == "35.50"  # Decimal, serialized as string
    assert {"id", "created_at", "updated_at"} <= body.keys()


def test_create_accepts_zero_price(client, headers, retailer, product):
    assert create(client, headers, retailer["id"], product["id"], "0")["price"] == "0.00"


@pytest.mark.parametrize("price", ["-0.01", "1.234", "10000000000.00"])
def test_create_rejects_invalid_price(client, headers, retailer, product, price):
    response = client.post(
        URL,
        json={"retailer_id": retailer["id"], "product_id": product["id"], "price": price},
        headers=headers,
    )
    assert response.status_code == 422


def test_create_rejects_client_distributor_id(client, headers, retailer, product):
    response = client.post(
        URL,
        json={"retailer_id": retailer["id"], "product_id": product["id"],
              "price": "1", "distributor_id": str(uuid4())},
        headers=headers,
    )
    assert response.status_code == 422


def test_duplicate_pricing_conflicts_and_does_not_overwrite(client, headers, retailer, product):
    original = create(client, headers, retailer["id"], product["id"], "35.00")

    response = client.post(
        URL,
        json={"retailer_id": retailer["id"], "product_id": product["id"], "price": "1.00"},
        headers=headers,
    )
    assert response.status_code == 409

    still = client.get(f"{URL}{original['id']}", headers=headers).json()
    assert still["price"] == "35.00"


def test_same_product_different_retailers_allowed(client, headers, retailer, product):
    other_retailer = make_retailer(client, headers, phone="9111111111")
    create(client, headers, retailer["id"], product["id"])
    create(client, headers, other_retailer["id"], product["id"])


@pytest.mark.parametrize("which", ["retailer", "product"])
def test_create_with_other_tenants_records_rejected(client, headers, other_headers, retailer, product, which):
    foreign_retailer = make_retailer(client, other_headers)
    foreign_product = make_product(client, other_headers)
    body = {
        "retailer_id": foreign_retailer["id"] if which == "retailer" else retailer["id"],
        "product_id": foreign_product["id"] if which == "product" else product["id"],
        "price": "10",
    }
    response = client.post(URL, json=body, headers=headers)
    assert response.status_code == 422
    assert response.json()["detail"] == f"{which.capitalize()} not found"


def test_create_with_nonexistent_records_rejected(client, headers, retailer, product):
    for body in ({"retailer_id": str(uuid4()), "product_id": product["id"]},
                 {"retailer_id": retailer["id"], "product_id": str(uuid4())}):
        assert client.post(URL, json={**body, "price": "1"}, headers=headers).status_code == 422


def test_create_for_inactive_retailer_or_product_rejected(client, headers, retailer, product):
    client.delete(f"/api/v1/retailers/{retailer['id']}", headers=headers)
    response = client.post(
        URL,
        json={"retailer_id": retailer["id"], "product_id": product["id"], "price": "1"},
        headers=headers,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "Retailer is inactive"

    active_retailer = make_retailer(client, headers, phone="9222222222")
    client.delete(f"/api/v1/products/{product['id']}", headers=headers)
    response = client.post(
        URL,
        json={"retailer_id": active_retailer["id"], "product_id": product["id"], "price": "1"},
        headers=headers,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "Product is inactive"


# --- base-price fallback ------------------------------------------------------

def test_effective_price_falls_back_to_base_price(client, headers, retailer, product):
    response = effective(client, headers, retailer["id"], product["id"])
    assert response.status_code == 200
    assert response.json() == {
        "retailer_id": retailer["id"],
        "product_id": product["id"],
        "price": "38.50",
        "source": "base_price",
    }


def test_effective_price_uses_retailer_price_then_falls_back_after_delete(
    client, headers, retailer, product
):
    pricing = create(client, headers, retailer["id"], product["id"], "35.00")

    body = effective(client, headers, retailer["id"], product["id"]).json()
    assert (body["price"], body["source"]) == ("35.00", "retailer_pricing")

    assert client.delete(f"{URL}{pricing['id']}", headers=headers).status_code == 204

    body = effective(client, headers, retailer["id"], product["id"]).json()
    assert (body["price"], body["source"]) == ("38.50", "base_price")


def test_effective_price_ignores_other_retailers_price(client, headers, retailer, product):
    other_retailer = make_retailer(client, headers, phone="9111111111")
    create(client, headers, other_retailer["id"], product["id"], "1.00")

    body = effective(client, headers, retailer["id"], product["id"]).json()
    assert (body["price"], body["source"]) == ("38.50", "base_price")


def test_effective_price_scoped_to_tenant(client, headers, other_headers, retailer, product):
    assert effective(client, other_headers, retailer["id"], product["id"]).status_code == 404
    assert effective(client, headers, retailer["id"], str(uuid4())).status_code == 404


# --- retrieval, pagination, update, delete ------------------------------------

def test_get_pricing(client, headers, retailer, product):
    created = create(client, headers, retailer["id"], product["id"])
    response = client.get(f"{URL}{created['id']}", headers=headers)
    assert response.status_code == 200
    assert response.json() == created


def test_get_missing_or_other_tenants_pricing_is_404(client, headers, other_headers, retailer, product):
    created = create(client, headers, retailer["id"], product["id"])
    assert client.get(f"{URL}{uuid4()}", headers=headers).status_code == 404
    assert client.get(f"{URL}{created['id']}", headers=other_headers).status_code == 404


def test_list_pricing_paginated_scoped_and_filtered(client, headers, other_headers, retailer):
    products = [make_product(client, headers, f"SKU-{i}") for i in range(3)]
    ids = [create(client, headers, retailer["id"], p["id"])["id"] for p in products]
    create(client, other_headers, make_retailer(client, other_headers)["id"],
           make_product(client, other_headers)["id"])

    page1 = client.get(URL, params={"skip": 0, "limit": 2}, headers=headers).json()
    page2 = client.get(URL, params={"skip": 2, "limit": 2}, headers=headers).json()
    assert [p["id"] for p in page1 + page2] == ids

    by_product = client.get(URL, params={"product_id": products[1]["id"]}, headers=headers).json()
    assert [p["id"] for p in by_product] == [ids[1]]


def test_list_pricing_for_retailer(client, headers, other_headers, retailer, product):
    other_retailer = make_retailer(client, headers, phone="9111111111")
    mine = create(client, headers, retailer["id"], product["id"])
    create(client, headers, other_retailer["id"], product["id"])

    response = client.get(f"{URL}retailer/{retailer['id']}", headers=headers)
    assert response.status_code == 200
    assert [p["id"] for p in response.json()] == [mine["id"]]

    paged = client.get(f"{URL}retailer/{retailer['id']}", params={"skip": 1}, headers=headers)
    assert paged.json() == []

    assert client.get(f"{URL}retailer/{uuid4()}", headers=headers).status_code == 404
    assert client.get(f"{URL}retailer/{retailer['id']}", headers=other_headers).status_code == 404


def test_update_price(client, headers, retailer, product):
    created = create(client, headers, retailer["id"], product["id"], "35.00")
    response = client.patch(f"{URL}{created['id']}", json={"price": "33.75"}, headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["price"] == "33.75"
    assert body["updated_at"] > created["updated_at"]


@pytest.mark.parametrize(
    "body",
    [{"price": "-1"}, {}, {"price": "1", "retailer_id": str(uuid4())},
     {"price": "1", "product_id": str(uuid4())}, {"price": None}],
)
def test_update_rejects_invalid_or_protected_fields(client, headers, retailer, product, body):
    created = create(client, headers, retailer["id"], product["id"])
    assert client.patch(f"{URL}{created['id']}", json=body, headers=headers).status_code == 422


def test_update_other_tenants_pricing_is_404(client, headers, other_headers, retailer, product):
    created = create(client, headers, retailer["id"], product["id"])
    response = client.patch(f"{URL}{created['id']}", json={"price": "1"}, headers=other_headers)
    assert response.status_code == 404


def test_delete_pricing(client, headers, retailer, product):
    created = create(client, headers, retailer["id"], product["id"])
    url = f"{URL}{created['id']}"
    assert client.delete(url, headers=headers).status_code == 204
    assert client.get(url, headers=headers).status_code == 404
    assert client.delete(url, headers=headers).status_code == 404

    # The slot is free again: a new price can be created.
    create(client, headers, retailer["id"], product["id"])


def test_delete_other_tenants_pricing_is_404(client, headers, other_headers, retailer, product):
    created = create(client, headers, retailer["id"], product["id"])
    assert client.delete(f"{URL}{created['id']}", headers=other_headers).status_code == 404
    assert client.get(f"{URL}{created['id']}", headers=headers).status_code == 200
