from uuid import uuid4

import pytest
from fastapi.testclient import TestClient


URL = "/api/v1/products/"
CATEGORIES_URL = "/api/v1/categories/"


def make_category(client: TestClient, headers: dict, name: str = "Beverages") -> str:
    response = client.post(CATEGORIES_URL, json={"name": name}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture()
def category_id(client, headers) -> str:
    return make_category(client, headers)


def payload(category_id: str, **overrides) -> dict:
    return {
        "category_id": category_id,
        "name": "Cola 750ml",
        "sku": "COLA-750",
        "brand": "FizzCo",
        "unit": "bottle",
        "base_price": "38.50",
        **overrides,
    }


def create(client: TestClient, headers: dict, category_id: str, **overrides) -> dict:
    response = client.post(URL, json=payload(category_id, **overrides), headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_create_product(client, headers, category_id):
    body = create(client, headers, category_id)

    assert body["category_id"] == category_id
    assert body["distributor_id"] == headers["X-Distributor-ID"]
    assert body["sku"] == "COLA-750"
    assert body["base_price"] == "38.50"  # Decimal, serialized as string
    assert body["is_active"] is True
    assert {"id", "created_at", "updated_at"} <= body.keys()


def test_create_rejects_client_distributor_id(client, headers, category_id):
    response = client.post(
        URL, json=payload(category_id, distributor_id=str(uuid4())), headers=headers
    )
    assert response.status_code == 422


@pytest.mark.parametrize("price", ["-0.01", "-100", "1.234", "10000000000.00"])
def test_create_rejects_invalid_price(client, headers, category_id, price):
    response = client.post(URL, json=payload(category_id, base_price=price), headers=headers)
    assert response.status_code == 422


def test_create_accepts_zero_price(client, headers, category_id):
    assert create(client, headers, category_id, base_price="0")["base_price"] == "0.00"


def test_create_rejects_missing_required_fields(client, headers, category_id):
    body = payload(category_id)
    del body["base_price"]
    assert client.post(URL, json=body, headers=headers).status_code == 422


def test_duplicate_sku_same_distributor_conflicts(client, headers, category_id):
    create(client, headers, category_id)
    response = client.post(
        URL, json=payload(category_id, name="Other"), headers=headers
    )
    assert response.status_code == 409


def test_same_sku_allowed_for_different_distributor(client, headers, other_headers, category_id):
    create(client, headers, category_id)
    create(client, other_headers, make_category(client, other_headers))


def test_create_with_other_tenants_category_rejected(client, headers, other_headers):
    foreign_category = make_category(client, other_headers)
    response = client.post(URL, json=payload(foreign_category), headers=headers)
    assert response.status_code == 422
    assert response.json()["detail"] == "Category not found"


def test_create_with_nonexistent_category_rejected(client, headers):
    response = client.post(URL, json=payload(str(uuid4())), headers=headers)
    assert response.status_code == 422
    assert response.json()["detail"] == "Category not found"


def test_create_in_inactive_category_rejected(client, headers, category_id):
    client.delete(f"{CATEGORIES_URL}{category_id}", headers=headers)
    response = client.post(URL, json=payload(category_id), headers=headers)
    assert response.status_code == 422
    assert response.json()["detail"] == "Category is inactive"


def test_list_products_paginated_scoped_and_filtered(client, headers, other_headers, category_id):
    snacks = make_category(client, headers, "Snacks")
    for i in range(3):
        create(client, headers, category_id, sku=f"BEV-{i}", name=f"Drink {i}")
    create(client, headers, snacks, sku="SNK-1", name="Chips")
    create(client, other_headers, make_category(client, other_headers))

    page1 = client.get(URL, params={"skip": 0, "limit": 2}, headers=headers).json()
    page2 = client.get(URL, params={"skip": 2, "limit": 2}, headers=headers).json()
    assert [p["name"] for p in page1] == ["Drink 0", "Drink 1"]
    assert [p["name"] for p in page2] == ["Drink 2", "Chips"]

    only_snacks = client.get(URL, params={"category_id": snacks}, headers=headers).json()
    assert [p["name"] for p in only_snacks] == ["Chips"]


def test_get_product(client, headers, category_id):
    created = create(client, headers, category_id)
    response = client.get(f"{URL}{created['id']}", headers=headers)
    assert response.status_code == 200
    assert response.json() == created


def test_get_nonexistent_product(client, headers):
    assert client.get(f"{URL}{uuid4()}", headers=headers).status_code == 404


def test_get_other_tenants_product_is_404(client, headers, other_headers, category_id):
    created = create(client, headers, category_id)
    assert client.get(f"{URL}{created['id']}", headers=other_headers).status_code == 404


def test_update_product(client, headers, category_id):
    created = create(client, headers, category_id)
    response = client.patch(
        f"{URL}{created['id']}",
        json={"base_price": "40", "brand": None},
        headers=headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["base_price"] == "40.00"
    assert body["brand"] is None  # nullable field can be cleared
    assert body["sku"] == "COLA-750"  # untouched
    assert body["updated_at"] > created["updated_at"]


def test_update_rejects_protected_fields_negative_price_and_nulls(client, headers, category_id):
    url = f"{URL}{create(client, headers, category_id)['id']}"
    for body in ({"distributor_id": str(uuid4())}, {"is_active": False},
                 {"base_price": "-1"}, {"sku": None}, {"category_id": None}):
        assert client.patch(url, json=body, headers=headers).status_code == 422


def test_update_duplicate_sku_conflicts(client, headers, category_id):
    create(client, headers, category_id)
    second = create(client, headers, category_id, sku="COLA-1L")
    response = client.patch(
        f"{URL}{second['id']}", json={"sku": "COLA-750"}, headers=headers
    )
    assert response.status_code == 409


def test_update_move_to_another_category(client, headers, category_id):
    created = create(client, headers, category_id)
    snacks = make_category(client, headers, "Snacks")
    response = client.patch(
        f"{URL}{created['id']}", json={"category_id": snacks}, headers=headers
    )
    assert response.status_code == 200
    assert response.json()["category_id"] == snacks


def test_update_move_to_inactive_or_foreign_category_rejected(
    client, headers, other_headers, category_id
):
    url = f"{URL}{create(client, headers, category_id)['id']}"

    inactive = make_category(client, headers, "Old")
    client.delete(f"{CATEGORIES_URL}{inactive}", headers=headers)
    assert client.patch(url, json={"category_id": inactive}, headers=headers).status_code == 422

    foreign = make_category(client, other_headers)
    assert client.patch(url, json={"category_id": foreign}, headers=headers).status_code == 422


def test_existing_product_editable_after_category_deactivated(client, headers, category_id):
    created = create(client, headers, category_id)
    client.delete(f"{CATEGORIES_URL}{category_id}", headers=headers)
    response = client.patch(
        f"{URL}{created['id']}", json={"base_price": "39"}, headers=headers
    )
    assert response.status_code == 200


def test_soft_delete(client, headers, category_id):
    created = create(client, headers, category_id)
    url = f"{URL}{created['id']}"

    assert client.delete(url, headers=headers).status_code == 204

    assert client.get(url, headers=headers).json()["is_active"] is False
    assert client.get(URL, headers=headers).json() == []
    assert len(client.get(URL, params={"include_inactive": True}, headers=headers).json()) == 1


def test_delete_other_tenants_product_is_404(client, headers, other_headers, category_id):
    created = create(client, headers, category_id)
    assert client.delete(f"{URL}{created['id']}", headers=other_headers).status_code == 404
    assert client.get(f"{URL}{created['id']}", headers=headers).json()["is_active"] is True
