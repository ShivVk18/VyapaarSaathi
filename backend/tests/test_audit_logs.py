from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlmodel import select

from src.models.audit_log import ActorType, AuditLog
from src.models.user import UserRole
from src.services import onboarding_service
from src.services.audit_service import REDACTED, changes, record_audit_event, sanitize
from tests.conftest import auth_headers, make_retailer, make_user


URL = "/api/v1/audit-logs/"


def logs(session, distributor_id, action=None) -> list[AuditLog]:
    statement = select(AuditLog).where(AuditLog.distributor_id == UUID(distributor_id))
    if action:
        statement = statement.where(AuditLog.action == action)
    return list(session.exec(statement.order_by(AuditLog.created_at)).all())


# --- creation -------------------------------------------------------------------

def test_retailer_creation_is_audited_with_actor_and_request_context(client, session, owner_headers):
    staff_headers = owner_headers  # credit_limit needs retailers:credit (OWNER)
    response = client.post("/api/v1/retailers/", json={
        "name": "Gupta General", "phone": "9876543210", "credit_limit": "5000"},
        headers={**staff_headers, "X-Correlation-ID": "req-abc-123"})
    assert response.status_code == 201
    assert response.headers["x-correlation-id"] == "req-abc-123"

    [entry] = logs(session, staff_headers["X-Distributor-ID"], "retailer.created")
    assert entry.actor_type == ActorType.USER
    assert str(entry.actor_user_id) == staff_headers["X-User-ID"]
    assert entry.entity_type == "retailer"
    assert entry.entity_id == response.json()["id"]
    assert entry.old_values is None
    assert entry.new_values["name"] == "Gupta General"
    assert entry.new_values["credit_limit"] == "5000"      # Decimal serialised as string
    assert entry.new_values["phone"] == "******3210"       # masked
    assert entry.correlation_id == "req-abc-123"
    assert entry.ip_address == "testclient"


def test_generated_correlation_id_and_invalid_header_replaced(client, session, headers):
    response = client.post("/api/v1/retailers/", json={"name": "A", "phone": "9000000001"},
                           headers={**headers, "X-Correlation-ID": "bad id with spaces"})
    generated = response.headers["x-correlation-id"]
    assert generated != "bad id with spaces" and len(generated) == 32
    [entry] = logs(session, headers["X-Distributor-ID"], "retailer.created")
    assert entry.correlation_id == generated


def test_actor_is_always_the_authenticated_user(client, session, headers):
    make_retailer(client, headers)
    [entry] = logs(session, headers["X-Distributor-ID"], "retailer.created")
    assert entry.actor_type == ActorType.USER
    assert str(entry.actor_user_id) == headers["X-User-ID"]

    unauthenticated = client.post("/api/v1/retailers/", json={"name": "B", "phone": "9000000002"})
    assert unauthenticated.status_code == 401


def test_update_records_only_changed_fields(client, session, owner_headers):
    staff_headers = owner_headers  # credit_limit needs retailers:credit (OWNER)
    retailer = make_retailer(client, staff_headers)
    client.patch(f"/api/v1/retailers/{retailer['id']}",
                 json={"name": retailer["name"], "credit_limit": "750"}, headers=staff_headers)
    client.patch(f"/api/v1/retailers/{retailer['id']}", json={"name": retailer["name"]},
                 headers=staff_headers)  # no real change: no entry

    [entry] = logs(session, staff_headers["X-Distributor-ID"], "retailer.updated")
    assert entry.old_values == {"credit_limit": "0.00"}
    assert entry.new_values == {"credit_limit": "750"}


def test_business_actions_are_audited(client, session, owner_headers, staff_headers, world):
    d = owner_headers["X-Distributor-ID"]
    order = client.post("/api/v1/orders/", json={
        "retailer_id": world.retailer["id"],
        "items": [{"product_id": world.cola["id"], "quantity": "2"}]}, headers=staff_headers).json()
    client.post(f"/api/v1/orders/{order['id']}/confirm", headers=staff_headers)
    client.post(f"/api/v1/orders/{order['id']}/cancel", json={"reason": "Shop closed"}, headers=owner_headers)

    inv = client.get(f"/api/v1/inventory/product/{world.chips['id']}", headers=staff_headers).json()
    client.post(f"/api/v1/inventory/{inv['id']}/adjust",
                json={"quantity_delta": "-3", "reason": "Damaged"}, headers=owner_headers)

    conv = client.post("/api/v1/conversations/", json={"retailer_id": world.retailer["id"]},
                       headers=staff_headers).json()
    client.post(f"/api/v1/conversations/{conv['id']}/assign",
                json={"user_id": staff_headers["X-User-ID"]}, headers=owner_headers)
    client.post(f"/api/v1/conversations/{conv['id']}/handoff", json={"reason": "Wants discount"},
                headers=staff_headers)

    actions = [e.action for e in logs(session, d)]
    for expected in ("retailer.created", "product.created", "inventory.adjusted", "order.created",
                     "order.confirmed", "order.cancelled", "conversation.assigned",
                     "conversation.handoff_initiated"):
        assert expected in actions, expected

    cancelled = logs(session, d, "order.cancelled")[0]
    assert cancelled.old_values == {"status": "CONFIRMED"}
    assert cancelled.description == "Shop closed"
    assert str(cancelled.actor_user_id) == owner_headers["X-User-ID"]

    adjusted = [e for e in logs(session, d, "inventory.adjusted") if e.description == "Damaged"][0]
    assert adjusted.old_values == {"available_quantity": "50.000"}
    assert adjusted.new_values["available_quantity"] == "47.000"


def test_approval_decisions_are_audited(client, session, owner_headers, staff_headers, world):
    client.post("/api/v1/credit-ledger/", json={
        "retailer_id": world.retailer["id"], "transaction_type": "CREDIT",
        "amount": "9990", "description": "Opening"}, headers=staff_headers)
    order = client.post("/api/v1/orders/", json={
        "retailer_id": world.retailer["id"],
        "items": [{"product_id": world.cola["id"], "quantity": "10"}]}, headers=staff_headers).json()
    approval = client.post("/api/v1/approvals/", json={"order_id": order["id"], "reason": "Trusted"},
                           headers=staff_headers).json()
    client.post(f"/api/v1/approvals/{approval['id']}/approve", headers=owner_headers)

    d = owner_headers["X-Distributor-ID"]
    [requested] = logs(session, d, "approval.requested")
    [approved] = logs(session, d, "approval.approved")
    assert str(requested.actor_user_id) == staff_headers["X-User-ID"]
    assert str(approved.actor_user_id) == owner_headers["X-User-ID"]
    assert approved.new_values == {"status": "APPROVED", "order_id": order["id"]}
    [confirmed] = logs(session, d, "order.confirmed")
    assert confirmed.description == "Confirmed (approval)"


def test_distributor_onboarding_is_audited_as_system(client, session):
    # Public creation was removed; onboarding is an operator action (src/cli.py).
    assert client.post("/api/v1/distributors/", json={"name": "x"}).status_code == 405
    distributor, owner = onboarding_service.create_distributor_with_owner(
        session, name="New D", business_name="New D Pvt", phone="+919812345678",
        email="owner@newd.in", owner_name="Neha Verma", owner_email="neha@newd.in",
        owner_password="Correct-Horse-42!",
    )
    [entry] = logs(session, str(distributor.id), "distributor.created")
    assert entry.actor_type == ActorType.SYSTEM
    assert entry.new_values["phone"] == "*********5678"
    assert entry.new_values["email"] == "o***@newd.in"
    [created] = logs(session, str(distributor.id), "user.created")
    assert created.entity_id == str(owner.id) and "password_hash" not in created.new_values


# --- immutability ---------------------------------------------------------------

def test_audit_logs_are_immutable(client, session, headers):
    make_retailer(client, headers)
    for statement in ("UPDATE audit_logs SET action = 'x'", "DELETE FROM audit_logs"):
        with pytest.raises(DBAPIError, match="immutable"):
            with session.begin_nested():
                session.execute(text(statement))


def test_no_write_routes_for_audit_logs(client, session, owner_headers):
    make_retailer(client, owner_headers)
    [entry] = logs(session, owner_headers["X-Distributor-ID"], "retailer.created")
    for method in ("put", "patch", "delete"):
        assert getattr(client, method)(f"{URL}{entry.id}", headers=owner_headers).status_code == 405
    assert client.post(URL, json={}, headers=owner_headers).status_code == 405


# --- redaction --------------------------------------------------------------------

class Colour(str, Enum):
    RED = "RED"


def test_sanitize_redacts_secrets_masks_contacts_and_serialises():
    when = datetime(2026, 12, 16, 10, 30, tzinfo=timezone.utc)
    ident = uuid4()
    cleaned = sanitize({
        "password": "hunter2", "password_hash": "$2b$...", "access_token": "abc",
        "API_KEY": "k", "Authorization": "Bearer x", "otp": "1234",
        "nested": {"client_secret": "s", "ok": 1, "items": [{"refresh_token": "r", "qty": Decimal("1.50")}]},
        "phone": "+919876543210", "retailer_email": "ravi@example.com",
        "amount": Decimal("10.00"), "id": ident, "at": when, "colour": Colour.RED,
        "shipping_note": "keep",
    })
    for key in ("password", "password_hash", "access_token", "API_KEY", "Authorization", "otp"):
        assert cleaned[key] == REDACTED, key
    assert cleaned["nested"]["client_secret"] == REDACTED
    assert cleaned["nested"]["ok"] == 1
    assert cleaned["nested"]["items"] == [{"refresh_token": REDACTED, "qty": "1.50"}]
    assert cleaned["phone"] == "*********3210"
    assert cleaned["retailer_email"] == "r***@example.com"
    assert cleaned["amount"] == "10.00" and cleaned["id"] == str(ident)
    assert cleaned["at"] == "2026-12-16T10:30:00+00:00" and cleaned["colour"] == "RED"
    assert cleaned["shipping_note"] == "keep"  # "pin" inside a word is not a secret


def test_record_audit_event_never_stores_secrets(session, headers):
    distributor_id = UUID(headers["X-Distributor-ID"])
    entry = record_audit_event(
        session, distributor_id, ActorType.SYSTEM, "user.password_changed", "user", "u-1",
        old_values={"password_hash": "old"}, new_values={"password_hash": "new", "api_token": "t"},
    )
    session.commit()
    session.refresh(entry)
    assert entry.old_values == {"password_hash": REDACTED}
    assert entry.new_values == {"password_hash": REDACTED, "api_token": REDACTED}


def test_changes_helper():
    assert changes({"a": 1, "b": Decimal("2.0")}, {"a": 1, "b": Decimal("3")}) == ({"b": Decimal("2.0")}, {"b": Decimal("3")})
    assert changes({"a": 1}, {"a": 1}) == ({}, {})


# --- API ----------------------------------------------------------------------------

def test_owner_lists_filters_and_paginates(client, owner_headers):
    first = make_retailer(client, owner_headers, phone="9000000001")
    make_retailer(client, owner_headers, phone="9000000002")
    client.patch(f"/api/v1/retailers/{first['id']}", json={"name": "Renamed"}, headers=owner_headers)

    listed = client.get(URL, params={"entity_type": "retailer"}, headers=owner_headers).json()
    assert [e["action"] for e in listed] == ["retailer.updated", "retailer.created", "retailer.created"]

    by_entity = client.get(URL, params={"entity_id": first["id"]}, headers=owner_headers).json()
    assert {e["action"] for e in by_entity} == {"retailer.created", "retailer.updated"}

    page = client.get(URL, params={"entity_type": "retailer", "skip": 1, "limit": 1}, headers=owner_headers).json()
    assert len(page) == 1 and page[0]["id"] == listed[1]["id"]

    by_actor = client.get(URL, params={"actor_user_id": owner_headers["X-User-ID"],
                                       "action": "retailer.updated"}, headers=owner_headers).json()
    assert len(by_actor) == 1

    one = client.get(f"{URL}{listed[0]['id']}", headers=owner_headers)
    assert one.status_code == 200 and one.json()["new_values"] == {"name": "Renamed"}


def test_audit_logs_require_owner(client, headers, staff_headers):
    assert client.get(URL).status_code == 401                            # no token
    assert client.get(URL, headers=staff_headers).status_code == 403


def test_audit_log_tenant_isolation(client, session, owner_headers, other_headers):
    make_retailer(client, owner_headers)
    [entry] = client.get(URL, params={"action": "retailer.created"}, headers=owner_headers).json()

    other_owner = make_user(session, other_headers["X-Distributor-ID"], UserRole.OWNER)
    foreign = auth_headers(session, other_owner)
    visible = client.get(URL, headers=foreign).json()
    assert visible and {e["distributor_id"] for e in visible} == {other_headers["X-Distributor-ID"]}
    assert entry["id"] not in {e["id"] for e in visible}
    assert client.get(f"{URL}{entry['id']}", headers=foreign).status_code == 404
