from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlmodel import func, select

from src.models.audit_log import AuditLog
from src.models.domain_event import DomainEvent
from src.models.order import Order
from src.models.outbox_event import OutboxEvent, OutboxStatus
from src.models.user import UserRole
from src.services import event_service, order_service
from tests.conftest import make_user


ORDERS = "/api/v1/orders/"
EVENTS = "/api/v1/events/"
OUTBOX = "/api/v1/outbox/"


def events_of(session, distributor_id, event_type=None) -> list[DomainEvent]:
    session.expire_all()
    statement = select(DomainEvent).where(DomainEvent.distributor_id == UUID(distributor_id))
    if event_type:
        statement = statement.where(DomainEvent.event_type == event_type)
    return list(session.exec(statement.order_by(DomainEvent.occurred_at)).all())


def count(session, model, distributor_id) -> int:
    return session.exec(
        select(func.count()).select_from(model).where(model.distributor_id == UUID(distributor_id))
    ).one()


def new_order(client, headers, world, qty="2", **extra_headers):
    response = client.post(ORDERS, json={
        "retailer_id": world.retailer["id"],
        "items": [{"product_id": world.cola["id"], "quantity": qty}],
    }, headers={**headers, **extra_headers})
    assert response.status_code in (200, 201), response.text
    return response


# --- event + outbox creation ------------------------------------------------------

def test_order_created_event_and_outbox_in_one_write(client, session, headers, world):
    response = new_order(client, headers, world)
    order = response.json()

    [event] = events_of(session, headers["X-Distributor-ID"], "order.created")
    assert event.aggregate_type == "order" and event.aggregate_id == order["id"]
    assert event.payload["order_number"] == order["order_number"]
    assert event.payload["total_amount"] == "70.00"
    assert event.payload["items"] == [{"product_id": world.cola["id"], "quantity": "2"}]
    assert event.correlation_id == response.headers["x-correlation-id"]
    assert event.causation_id is None
    assert event.occurred_at.tzinfo is not None

    outbox = session.get(OutboxEvent, event.id)  # same stable id
    assert outbox.status == OutboxStatus.PENDING
    assert outbox.attempts == 0
    assert outbox.event_type == "order.created"
    assert outbox.payload == event.payload
    assert outbox.locked_at is None and outbox.published_at is None


def test_lifecycle_events(client, session, headers, staff_headers, owner_headers, world):
    d = headers["X-Distributor-ID"]
    order = new_order(client, headers, world).json()
    client.post(f"{ORDERS}{order['id']}/confirm", headers=headers)
    client.post(f"{ORDERS}{order['id']}/cancel", json={"reason": "Changed mind"}, headers=headers)

    conv = client.post("/api/v1/conversations/", json={"retailer_id": world.retailer["id"]},
                       headers=staff_headers).json()
    client.post(f"/api/v1/conversations/{conv['id']}/handoff", json={"reason": "Angry"},
                headers=staff_headers)

    types = [e.event_type for e in events_of(session, d)]
    assert types.count("retailer.created") == 1
    assert types.count("inventory.adjusted") == 2  # opening stock of the two products
    for expected in ("order.created", "order.confirmed", "order.cancelled",
                     "conversation.handoff_requested"):
        assert expected in types

    [cancelled] = events_of(session, d, "order.cancelled")
    assert cancelled.payload["previous_status"] == "CONFIRMED"
    assert cancelled.payload["stock_released"] is True
    [handoff] = events_of(session, d, "conversation.handoff_requested")
    assert handoff.payload["assigned_user_id"] == staff_headers["X-User-ID"]

    assert count(session, OutboxEvent, d) == len(types)  # one outbox row per event


def test_approval_paths_emit_facts(client, session, staff_headers, owner_headers, world):
    d = staff_headers["X-Distributor-ID"]
    client.post("/api/v1/credit-ledger/", json={
        "retailer_id": world.retailer["id"], "transaction_type": "CREDIT",
        "amount": "9990", "description": "Opening"}, headers=staff_headers)
    approved_order = new_order(client, staff_headers, world, qty="10").json()
    rejected_order = new_order(client, staff_headers, world, qty="11").json()
    for order, action in ((approved_order, "approve"), (rejected_order, "reject")):
        approval = client.post("/api/v1/approvals/", json={"order_id": order["id"], "reason": "x"},
                               headers=staff_headers).json()
        client.post(f"/api/v1/approvals/{approval['id']}/{action}", headers=owner_headers)

    [confirmed] = events_of(session, d, "order.confirmed")
    assert confirmed.aggregate_id == approved_order["id"]
    assert confirmed.payload["confirmed_via"] == "approval"
    [rejected] = events_of(session, d, "order.rejected")
    assert rejected.aggregate_id == rejected_order["id"]


def test_idempotent_replay_emits_no_second_event(client, session, headers, world):
    new_order(client, headers, world, **{"Idempotency-Key": "k-1"})
    replay = new_order(client, headers, world, **{"Idempotency-Key": "k-1"})
    assert replay.status_code == 200
    assert len(events_of(session, headers["X-Distributor-ID"], "order.created")) == 1


def test_domain_events_are_immutable(client, session, headers, world):
    new_order(client, headers, world)
    for statement in ("UPDATE domain_events SET event_type = 'x'", "DELETE FROM domain_events"):
        with pytest.raises(DBAPIError, match="immutable"):
            with session.begin_nested():
                session.execute(text(statement))


# --- rollback: no event without its business change, and vice versa ---------------

def test_failed_business_transaction_leaves_no_event(client, session, headers, world):
    d = headers["X-Distributor-ID"]
    before = (count(session, DomainEvent, d), count(session, OutboxEvent, d), count(session, AuditLog, d))

    order = new_order(client, headers, world, qty="500").json()       # more than stock
    response = client.post(f"{ORDERS}{order['id']}/confirm", headers=headers)
    assert response.json()["detail"]["code"] == "INSUFFICIENT_STOCK"

    inv = client.get(f"/api/v1/inventory/product/{world.cola['id']}", headers=headers).json()
    over = client.post(f"/api/v1/inventory/{inv['id']}/adjust",
                       json={"quantity_delta": "-1000", "reason": "x"}, headers=headers)
    assert over.status_code == 409

    # Only the successful order.created exists; the failures left nothing behind.
    after = (count(session, DomainEvent, d), count(session, OutboxEvent, d), count(session, AuditLog, d))
    assert after == (before[0] + 1, before[1] + 1, before[2] + 1)
    assert events_of(session, d, "order.confirmed") == []


def test_error_after_event_recorded_rolls_back_everything(client, session, headers, world, monkeypatch):
    d = headers["X-Distributor-ID"]
    real = event_service.record_domain_event

    def record_then_fail(*args, **kwargs):
        real(*args, **kwargs)
        raise RuntimeError("crash after the event was added")

    monkeypatch.setattr(order_service, "record_domain_event", record_then_fail)
    before = (count(session, DomainEvent, d), count(session, OutboxEvent, d), count(session, AuditLog, d))

    with pytest.raises(RuntimeError):
        new_order(client, headers, world)

    session.rollback()
    assert count(session, Order, d) == 0
    assert (count(session, DomainEvent, d), count(session, OutboxEvent, d),
            count(session, AuditLog, d)) == before


# --- APIs -------------------------------------------------------------------------

def test_events_api_lists_filters_and_scopes(client, session, staff_headers, other_headers, world):
    order = new_order(client, staff_headers, world).json()

    listed = client.get(EVENTS, headers=staff_headers).json()
    assert listed[0]["event_type"] == "order.created"  # newest first

    by_aggregate = client.get(EVENTS, params={"aggregate_type": "order", "aggregate_id": order["id"]},
                              headers=staff_headers).json()
    assert [e["event_type"] for e in by_aggregate] == ["order.created"]
    by_type = client.get(EVENTS, params={"event_type": "inventory.adjusted", "limit": 1},
                         headers=staff_headers).json()
    assert len(by_type) == 1

    one = client.get(f"{EVENTS}{listed[0]['id']}", headers=staff_headers)
    assert one.status_code == 200 and one.json()["payload"]["order_number"] == order["order_number"]

    assert client.get(EVENTS, headers={"X-Distributor-ID": staff_headers["X-Distributor-ID"]}).status_code == 422

    other = make_user(session, other_headers["X-Distributor-ID"], UserRole.STAFF)
    foreign = {**other_headers, "X-User-ID": str(other.id)}
    assert client.get(EVENTS, headers=foreign).json() == []
    assert client.get(f"{EVENTS}{listed[0]['id']}", headers=foreign).status_code == 404


def test_event_payloads_are_sanitised(client, session, headers, world):
    [created] = events_of(session, headers["X-Distributor-ID"], "retailer.created")
    assert created.payload["phone"] == "******3210"


def test_outbox_api_is_owner_only_and_read_only(client, session, owner_headers, staff_headers, other_headers, world):
    new_order(client, owner_headers, world)
    assert client.get(OUTBOX, headers=staff_headers).status_code == 403

    listed = client.get(OUTBOX, params={"status": "PENDING"}, headers=owner_headers).json()
    assert listed and all(e["status"] == "PENDING" for e in listed)
    assert "locked_by" not in listed[0]
    event_id = listed[0]["id"]
    assert client.get(f"{OUTBOX}{event_id}", headers=owner_headers).status_code == 200
    for method in ("put", "patch", "delete"):
        assert getattr(client, method)(f"{OUTBOX}{event_id}", headers=owner_headers).status_code == 405

    other_owner = make_user(session, other_headers["X-Distributor-ID"], UserRole.OWNER)
    foreign = {**other_headers, "X-User-ID": str(other_owner.id)}
    assert client.get(OUTBOX, headers=foreign).json() == []
    assert client.get(f"{OUTBOX}{event_id}", headers=foreign).status_code == 404
    assert client.post(f"{OUTBOX}{event_id}/retry", headers=foreign).status_code == 404


def test_manual_retry_of_failed_event(client, session, owner_headers, staff_headers, world):
    new_order(client, owner_headers, world)
    [event] = events_of(session, owner_headers["X-Distributor-ID"], "order.created")
    outbox = session.get(OutboxEvent, event.id)

    not_failed = client.post(f"{OUTBOX}{event.id}/retry", headers=owner_headers)
    assert not_failed.status_code == 409

    outbox.status, outbox.attempts, outbox.last_error = OutboxStatus.FAILED, 8, "boom"
    session.add(outbox)
    session.commit()

    assert client.post(f"{OUTBOX}{event.id}/retry", headers=staff_headers).status_code == 403
    response = client.post(f"{OUTBOX}{event.id}/retry", headers=owner_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "PENDING" and body["attempts"] == 0
    assert body["last_error"] == "boom"  # kept for inspection

    [audit_entry] = session.exec(select(AuditLog).where(AuditLog.action == "outbox.retried",
                                                        AuditLog.entity_id == str(event.id))).all()
    assert audit_entry.old_values == {"status": "FAILED", "attempts": 8}
