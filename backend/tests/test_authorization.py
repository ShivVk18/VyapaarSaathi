import re
from uuid import uuid4

import pytest

from src.core.permissions import Permission, ROLE_PERMISSIONS, has_permission, permissions_for
from src.core.tokens import create_access_token
from src.main import app
from src.models.user import UserRole
from tests.conftest import make_retailer


API = "/api/v1"
PUBLIC_ROUTES = {
    ("POST", f"{API}/auth/login"),
    ("POST", f"{API}/auth/register"),
    ("POST", f"{API}/auth/refresh"),
    ("POST", f"{API}/auth/logout"),
}


def code(response) -> str:
    return response.json()["detail"]["code"]


# --- every protected route requires a token (fail-closed guard) ------------------------

def _protected_routes():
    # The OpenAPI schema lists every exposed endpoint (this FastAPI version
    # nests included routers, so app.routes is not flat).
    for path, operations in app.openapi()["paths"].items():
        if not path.startswith(API) or path.startswith(f"{API}/webhooks"):
            continue  # webhooks use provider signatures, tested separately
        for method in operations:
            if method.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE"} and (method.upper(), path) not in PUBLIC_ROUTES:
                yield method.upper(), path


def test_route_inventory_is_complete():
    routes = list(_protected_routes())
    assert len(routes) > 70  # sanity: the guard below sees the whole API


@pytest.mark.parametrize("method,path", sorted(_protected_routes()))
def test_every_protected_route_requires_authentication(client, method, path):
    url = re.sub(r"\{[^}]+\}", str(uuid4()), path)
    response = client.request(method, url, json={})
    assert response.status_code == 401, (method, path, response.status_code)


# --- permission matrix ----------------------------------------------------------------

def test_owner_has_every_permission_and_staff_lacks_sensitive_ones():
    assert ROLE_PERMISSIONS[UserRole.OWNER] == frozenset(Permission)
    staff = permissions_for(UserRole.STAFF)
    for sensitive in (Permission.USERS_MANAGE, Permission.DISTRIBUTOR_MANAGE, Permission.APPROVALS_DECIDE,
                      Permission.CREDIT_WRITE, Permission.CREDIT_READ, Permission.AUDIT_READ,
                      Permission.RETAILERS_CREDIT, Permission.OUTBOX_MANAGE):
        assert sensitive not in staff


def test_unknown_roles_get_no_permissions():
    assert permissions_for("ADMIN") == frozenset()
    assert permissions_for("") == frozenset()

    class Fake:
        role = "SUPERUSER"
    assert not has_permission(Fake(), Permission.RETAILERS_READ)


def _id():
    return str(uuid4())


STAFF_FORBIDDEN = [
    ("POST", "/categories/", {"name": "Drinks"}),
    ("POST", "/products/", {}),
    ("PATCH", f"/products/{_id()}", {"name": "x"}),
    ("POST", "/inventory/", {}),
    ("POST", f"/inventory/{_id()}/adjust", {"quantity_delta": "1", "reason": "x"}),
    ("POST", "/retailer-pricing/", {}),
    ("DELETE", f"/retailers/{_id()}", None),
    ("POST", "/credit-ledger/", {}),
    ("GET", f"/credit-ledger/retailer/{_id()}/balance", None),
    ("POST", f"/approvals/{_id()}/approve", None),
    ("POST", f"/approvals/{_id()}/reject", None),
    ("GET", "/audit-logs/", None),
    ("GET", "/outbox/", None),
    ("POST", f"/outbox/{_id()}/retry", None),
    ("PATCH", "/distributors/me", {"name": "Hijacked"}),
]


@pytest.mark.parametrize("method,path,body", STAFF_FORBIDDEN)
def test_staff_cannot_perform_sensitive_operations(client, staff_headers, method, path, body):
    response = client.request(method, f"{API}{path}", json=body, headers=staff_headers)
    assert response.status_code == 403, (method, path, response.text)
    assert code(response) == "PERMISSION_DENIED"
    assert response.json()["detail"]["required_permissions"]


def test_staff_cannot_set_credit_limits(client, staff_headers, owner_headers):
    denied = client.post(f"{API}/retailers/", json={"name": "A", "phone": "9000000001", "credit_limit": "500"},
                         headers=staff_headers)
    assert denied.status_code == 403
    assert denied.json()["detail"]["required_permissions"] == ["retailers:credit"]

    retailer = client.post(f"{API}/retailers/", json={"name": "A", "phone": "9000000001"},
                           headers=staff_headers)
    assert retailer.status_code == 201  # non-financial details are fine
    rid = retailer.json()["id"]
    assert client.patch(f"{API}/retailers/{rid}", json={"address": "MG Road"}, headers=staff_headers).status_code == 200
    assert client.patch(f"{API}/retailers/{rid}", json={"credit_limit": "9"}, headers=staff_headers).status_code == 403
    assert client.patch(f"{API}/retailers/{rid}", json={"credit_limit": "9"}, headers=owner_headers).status_code == 200


def test_staff_can_do_day_to_day_work(client, staff_headers, world):
    for path in ("/retailers/", "/products/", "/categories/", "/inventory/", "/retailer-pricing/",
                 "/orders/", "/approvals/", "/events/", "/conversations/", "/stock-movements/",
                 "/distributors/me"):
        assert client.get(f"{API}{path}", headers=staff_headers).status_code == 200, path

    order = client.post(f"{API}/orders/", json={
        "retailer_id": world.retailer["id"],
        "items": [{"product_id": world.chips["id"], "quantity": "1"}]}, headers=staff_headers)
    assert order.status_code == 201
    assert client.post(f"{API}/orders/{order.json()['id']}/confirm", headers=staff_headers).status_code == 200

    conv = client.post(f"{API}/conversations/", json={"retailer_id": world.retailer["id"]}, headers=staff_headers)
    assert conv.status_code == 201
    handoff = client.post(f"{API}/conversations/{conv.json()['id']}/handoff",
                          json={"reason": "Wants to talk to a person"}, headers=staff_headers)
    assert handoff.status_code == 200


def test_owner_can_perform_sensitive_operations(client, owner_headers, world):
    assert client.get(f"{API}/audit-logs/", headers=owner_headers).status_code == 200
    assert client.get(f"{API}/outbox/", headers=owner_headers).status_code == 200
    assert client.get(f"{API}/credit-ledger/retailer/{world.retailer['id']}/balance",
                      headers=owner_headers).status_code == 200
    updated = client.patch(f"{API}/distributors/me", json={"business_name": "Renamed Traders"},
                           headers=owner_headers)
    assert updated.status_code == 200 and updated.json()["business_name"] == "Renamed Traders"


def test_role_comes_from_database_not_token(client, session, staff_headers):
    """A STAFF user's token claiming role=OWNER grants nothing extra."""
    import jwt as pyjwt
    real = staff_headers["Authorization"].split()[1]
    sid = pyjwt.decode(real, options={"verify_signature": False})["sid"]
    from uuid import UUID
    token, _ = create_access_token(
        user_id=UUID(staff_headers["X-User-ID"]), distributor_id=UUID(staff_headers["X-Distributor-ID"]),
        role="OWNER", session_family_id=UUID(sid),
    )
    response = client.get(f"{API}/audit-logs/", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403


# --- tenant isolation ----------------------------------------------------------------------

@pytest.fixture()
def tenant_a(client, owner_headers, world):
    """Records owned by distributor A (owner_headers)."""
    order = client.post(f"{API}/orders/", json={
        "retailer_id": world.retailer["id"],
        "items": [{"product_id": world.cola["id"], "quantity": "1"}]}, headers=owner_headers).json()
    inventory = client.get(f"{API}/inventory/product/{world.cola['id']}", headers=owner_headers).json()
    conversation = client.post(f"{API}/conversations/", json={"retailer_id": world.retailer["id"]},
                               headers=owner_headers).json()
    message = client.post(f"{API}/conversations/{conversation['id']}/messages", json={
        "direction": "INBOUND", "sender_type": "RETAILER", "content": "hello"}, headers=owner_headers).json()
    audit = client.get(f"{API}/audit-logs/", params={"action": "order.created"}, headers=owner_headers).json()[0]
    pricing = client.get(f"{API}/retailer-pricing/", headers=owner_headers).json()[0]
    return {"retailer": world.retailer, "product": world.cola, "order": order, "inventory": inventory,
            "conversation": conversation, "message": message, "audit": audit, "pricing": pricing}


def test_tenant_b_cannot_read_tenant_a_records(client, other_headers, tenant_a):
    b = other_headers
    a = tenant_a
    for path in (
        f"/retailers/{a['retailer']['id']}",
        f"/products/{a['product']['id']}",
        f"/orders/{a['order']['id']}",
        f"/orders/{a['order']['id']}/items",
        f"/inventory/{a['inventory']['id']}",
        f"/inventory/product/{a['product']['id']}",
        f"/retailer-pricing/{a['pricing']['id']}",
        f"/credit-ledger/retailer/{a['retailer']['id']}/balance",
        f"/conversations/{a['conversation']['id']}",
        f"/conversations/{a['conversation']['id']}/messages",
        f"/messages/{a['message']['id']}",
        f"/audit-logs/{a['audit']['id']}",
        f"/distributors/{a['order']['distributor_id']}",
    ):
        assert client.get(f"{API}{path}", headers=b).status_code == 404, path


def test_tenant_b_lists_contain_nothing_from_tenant_a(client, other_headers, tenant_a):
    a_distributor = tenant_a["order"]["distributor_id"]
    for path in ("/retailers/", "/products/", "/orders/", "/inventory/", "/retailer-pricing/",
                 "/conversations/", "/audit-logs/", "/events/", "/outbox/", "/distributors/"):
        items = client.get(f"{API}{path}", headers=other_headers).json()
        assert all(item.get("distributor_id", item.get("id")) != a_distributor for item in items), path
    [own] = client.get(f"{API}/distributors/", headers=other_headers).json()
    assert own["id"] == other_headers["X-Distributor-ID"]


def test_tenant_b_cannot_modify_tenant_a_records(client, other_headers, tenant_a):
    b, a = other_headers, tenant_a
    attempts = [
        ("PATCH", f"/retailers/{a['retailer']['id']}", {"name": "pwned"}),
        ("POST", f"/orders/{a['order']['id']}/confirm", None),
        ("POST", f"/orders/{a['order']['id']}/cancel", None),
        ("POST", f"/inventory/{a['inventory']['id']}/adjust", {"quantity_delta": "-1", "reason": "x"}),
        ("POST", f"/conversations/{a['conversation']['id']}/handoff", {"reason": "x"}),
        ("POST", f"/conversations/{a['conversation']['id']}/messages",
         {"direction": "OUTBOUND", "sender_type": "STAFF", "content": "hi"}),
    ]
    for method, path, body in attempts:
        response = client.request(method, f"{API}{path}", json=body, headers=b)
        assert response.status_code == 404, (method, path, response.status_code)


def test_cross_tenant_references_rejected(client, other_headers, tenant_a):
    """B cannot point its own records at A's retailer or product."""
    order = client.post(f"{API}/orders/", json={
        "retailer_id": tenant_a["retailer"]["id"], "items": []}, headers=other_headers)
    assert order.status_code == 422 and code(order) == "RETAILER_NOT_FOUND"

    b_retailer = make_retailer(client, other_headers, phone="9111111111")
    with_a_product = client.post(f"{API}/orders/", json={
        "retailer_id": b_retailer["id"],
        "items": [{"product_id": tenant_a["product"]["id"], "quantity": "1"}]}, headers=other_headers)
    assert with_a_product.status_code == 422 and code(with_a_product) == "PRODUCT_NOT_FOUND"

    pricing = client.post(f"{API}/retailer-pricing/", json={
        "retailer_id": b_retailer["id"], "product_id": tenant_a["product"]["id"], "price": "1.00"},
        headers=other_headers)
    assert pricing.status_code in (404, 422)

    conv = client.post(f"{API}/conversations/", json={"retailer_id": tenant_a["retailer"]["id"]},
                       headers=other_headers)
    assert conv.status_code == 422


# --- webhooks are not dashboard-authenticated ---------------------------------------------------

def test_dashboard_token_does_not_authenticate_webhooks(client, monkeypatch, owner_headers):
    from src.core.config import settings
    monkeypatch.setattr(settings, "GENERIC_WEBHOOK_SECRET", "webhook-secret")
    response = client.post(
        f"{API}/webhooks/generic/{owner_headers['X-Distributor-ID']}",
        json={"event_id": "e1", "event_type": "message.received"},
        headers={"Authorization": owner_headers["Authorization"]},
    )
    assert response.status_code == 401
    assert code(response) == "INVALID_SIGNATURE"
