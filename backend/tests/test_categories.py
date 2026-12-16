from uuid import uuid4

from fastapi.testclient import TestClient


URL = "/api/v1/categories/"
PAYLOAD = {"name": "Beverages", "description": "Soft drinks and juices"}


def create(client: TestClient, headers: dict, **overrides) -> dict:
    response = client.post(URL, json={**PAYLOAD, **overrides}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_create_category(client, headers):
    body = create(client, headers)

    assert body["name"] == "Beverages"
    assert body["description"] == "Soft drinks and juices"
    assert body["distributor_id"] == headers["X-Distributor-ID"]
    assert body["is_active"] is True
    assert {"id", "created_at", "updated_at"} <= body.keys()


def test_create_rejects_client_distributor_id(client, headers):
    response = client.post(
        URL, json={**PAYLOAD, "distributor_id": str(uuid4())}, headers=headers
    )
    assert response.status_code == 422


def test_create_requires_authentication(client):
    # A tenant header alone is no longer a credential.
    response = client.post(URL, json=PAYLOAD, headers={"X-Distributor-ID": str(uuid4())})
    assert response.status_code == 401


def test_create_rejects_blank_name(client, headers):
    assert client.post(URL, json={"name": "   "}, headers=headers).status_code == 422


def test_duplicate_name_same_distributor_conflicts(client, headers):
    create(client, headers)
    assert client.post(URL, json=PAYLOAD, headers=headers).status_code == 409


def test_same_name_allowed_for_different_distributor(client, headers, other_headers):
    create(client, headers)
    create(client, other_headers)


def test_list_categories_paginated_and_scoped(client, headers, other_headers):
    for i in range(3):
        create(client, headers, name=f"Cat {i}")
    create(client, other_headers)

    page1 = client.get(URL, params={"skip": 0, "limit": 2}, headers=headers).json()
    page2 = client.get(URL, params={"skip": 2, "limit": 2}, headers=headers).json()

    assert [c["name"] for c in page1] == ["Cat 0", "Cat 1"]
    assert [c["name"] for c in page2] == ["Cat 2"]
    assert client.get(URL, params={"skip": -1}, headers=headers).status_code == 422


def test_get_category(client, headers):
    created = create(client, headers)
    response = client.get(f"{URL}{created['id']}", headers=headers)
    assert response.status_code == 200
    assert response.json() == created


def test_get_nonexistent_category(client, headers):
    assert client.get(f"{URL}{uuid4()}", headers=headers).status_code == 404


def test_get_other_tenants_category_is_404(client, headers, other_headers):
    created = create(client, headers)
    assert client.get(f"{URL}{created['id']}", headers=other_headers).status_code == 404


def test_update_category(client, headers):
    created = create(client, headers)
    response = client.patch(
        f"{URL}{created['id']}", json={"description": "Cold drinks"}, headers=headers
    )
    assert response.status_code == 200
    body = response.json()
    assert body["description"] == "Cold drinks"
    assert body["name"] == "Beverages"  # untouched
    assert body["updated_at"] > created["updated_at"]


def test_update_rejects_protected_fields_and_nulls(client, headers):
    url = f"{URL}{create(client, headers)['id']}"
    for body in ({"distributor_id": str(uuid4())}, {"is_active": False}, {"name": None}):
        assert client.patch(url, json=body, headers=headers).status_code == 422


def test_update_duplicate_name_conflicts(client, headers):
    create(client, headers)
    second = create(client, headers, name="Snacks")
    response = client.patch(
        f"{URL}{second['id']}", json={"name": "Beverages"}, headers=headers
    )
    assert response.status_code == 409


def test_update_other_tenants_category_is_404(client, headers, other_headers):
    created = create(client, headers)
    response = client.patch(
        f"{URL}{created['id']}", json={"name": "Hijacked"}, headers=other_headers
    )
    assert response.status_code == 404


def test_soft_delete(client, headers):
    created = create(client, headers)
    url = f"{URL}{created['id']}"

    assert client.delete(url, headers=headers).status_code == 204
    assert client.delete(url, headers=headers).status_code == 204  # idempotent

    assert client.get(url, headers=headers).json()["is_active"] is False
    assert client.get(URL, headers=headers).json() == []
    assert len(client.get(URL, params={"include_inactive": True}, headers=headers).json()) == 1


def test_delete_nonexistent_category(client, headers):
    assert client.delete(f"{URL}{uuid4()}", headers=headers).status_code == 404
