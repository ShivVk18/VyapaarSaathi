"""
Outbox worker tests. Most run inside the rolled-back test transaction and
claim only their own event types (unique per test), so they never touch
other rows. The concurrency tests at the end commit real rows and use
separate connections.
"""

from collections import Counter
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Lock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.core.config import settings
from src.core.database import engine
from src.events.registry import HandlerRegistry, default_registry
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.models.domain_event import DomainEvent
from src.models.outbox_event import OutboxEvent, OutboxHandlerReceipt, OutboxStatus as O
from src.services import outbox_service
from src.services.event_service import record_domain_event
from src.services.outbox_service import backoff_delay, describe_error
from src.workers.outbox_worker import OutboxWorker


WORKER = "worker-a"


@pytest.fixture()
def distributor_id(headers) -> UUID:
    return UUID(headers["X-Distributor-ID"])


@pytest.fixture()
def event_type() -> str:
    return f"test.happened.{uuid4().hex[:8]}"


def make_event(session, distributor_id, event_type, **payload) -> UUID:
    event = record_domain_event(session, distributor_id, event_type, "thing", uuid4(), payload or {"n": 1})
    session.commit()
    return event.id


def outbox(session, event_id) -> OutboxEvent:
    session.expire_all()
    return session.get(OutboxEvent, event_id)


def receipts(session, event_id) -> list[OutboxHandlerReceipt]:
    return list(session.exec(select(OutboxHandlerReceipt).where(OutboxHandlerReceipt.event_id == event_id)).all())


class Calls:
    """Handler factory recording invocations; can fail the first N calls."""

    def __init__(self) -> None:
        self.counter: Counter = Counter()
        self.lock = Lock()

    def handler(self, name, event_type, fail_times=0, action=None):
        calls = self

        class _Handler:
            def handle(self, session, event):
                with calls.lock:
                    calls.counter[(name, event.id)] += 1
                    n = calls.counter[(name, event.id)]
                if n <= fail_times:
                    raise RuntimeError(f"{name} failed for retailer +919876543210")
                if action:
                    action(session, event)
                return {"handled_by": name}

        _Handler.name = name
        _Handler.event_types = (event_type,)
        return _Handler


def run(session, worker_id, event_type, registry, now=None) -> list:
    claimed = outbox_service.claim_batch(session, worker_id, limit=100, now=now, event_types=[event_type])
    return [outbox_service.process_claimed(session, e, worker_id, registry=registry) for e in claimed]


# --- publishing ---------------------------------------------------------------------

def test_successful_publish(session, distributor_id, event_type):
    calls, registry = Calls(), HandlerRegistry()
    registry.register(calls.handler("first", event_type))
    registry.register(calls.handler("second", event_type))
    event_id = make_event(session, distributor_id, event_type)

    assert run(session, WORKER, event_type, registry) == [O.PUBLISHED]

    row = outbox(session, event_id)
    assert row.status == O.PUBLISHED and row.attempts == 1
    assert row.published_at is not None and row.locked_at is None and row.locked_by is None
    assert {r.handler_name: r.result for r in receipts(session, event_id)} == {
        "first": {"handled_by": "first"}, "second": {"handled_by": "second"}}


def test_event_without_handlers_is_published(session, distributor_id, event_type):
    event_id = make_event(session, distributor_id, event_type)
    assert run(session, WORKER, event_type, HandlerRegistry()) == [O.PUBLISHED]
    assert receipts(session, event_id) == []


def test_default_handlers_process_real_order_events(client, session, headers, world):
    order = client.post("/api/v1/orders/", json={
        "retailer_id": world.retailer["id"],
        "items": [{"product_id": world.cola["id"], "quantity": "1"}]}, headers=headers).json()
    client.post(f"/api/v1/orders/{order['id']}/confirm", headers=headers)

    import src.events.handlers  # noqa: F401  (registers default handlers)
    types = ["order.created", "order.confirmed", "inventory.adjusted"]
    ids = session.exec(select(DomainEvent.id).where(
        DomainEvent.distributor_id == UUID(headers["X-Distributor-ID"]),
        DomainEvent.event_type.in_(types))).all()
    claimed = outbox_service.claim_batch(session, WORKER, limit=1000, event_types=types)
    for event_id in ids:
        assert event_id in claimed
        assert outbox_service.process_claimed(session, event_id, WORKER, registry=default_registry) == O.PUBLISHED

    handled = {r.handler_name for event_id in ids for r in receipts(session, event_id)}
    assert handled == {"order_created_logger", "order_confirmed_logger", "inventory_adjusted_logger",
                       "order_confirmed_notifier", "payment_due_recorder"}


def test_worker_run_once(session, distributor_id, event_type):
    calls, registry = Calls(), HandlerRegistry()
    registry.register(calls.handler("h", event_type))
    ids = [make_event(session, distributor_id, event_type) for _ in range(3)]
    worker = OutboxWorker(worker_id=WORKER, batch_size=10, registry=registry, event_types=[event_type])
    assert worker.run_once(session) == 3
    assert {outbox(session, i).status for i in ids} == {O.PUBLISHED}
    assert worker.run_once(session) == 0


def test_handler_events_carry_correlation_and_causation(session, distributor_id, event_type):
    follow_up = f"{event_type}.followed"

    def emit(session, event):
        record_domain_event(session, event.distributor_id, follow_up, "thing", event.aggregate_id, {})

    registry = HandlerRegistry()
    registry.register(Calls().handler("emitter", event_type, action=emit))
    cause = make_event(session, distributor_id, event_type)
    run(session, WORKER, event_type, registry)

    original = session.get(DomainEvent, cause)
    [child] = session.exec(select(DomainEvent).where(DomainEvent.event_type == follow_up)).all()
    assert child.causation_id == cause
    assert child.correlation_id == original.correlation_id
    assert outbox(session, child.id).status == O.PENDING  # queued in the handler's transaction


# --- failure, retry, backoff ----------------------------------------------------------

def test_failed_handler_is_retried_with_backoff(session, distributor_id, event_type):
    calls, registry = Calls(), HandlerRegistry()
    registry.register(calls.handler("flaky", event_type, fail_times=1))
    event_id = make_event(session, distributor_id, event_type)

    before = utc_now()
    assert run(session, WORKER, event_type, registry) == [O.PENDING]
    row = outbox(session, event_id)
    assert row.attempts == 1 and row.locked_by is None
    assert row.last_error.startswith("flaky: RuntimeError: flaky failed")
    assert "+919876543210" not in row.last_error and "3210" in row.last_error  # digits masked
    base = settings.OUTBOX_BACKOFF_BASE_SECONDS
    assert before + timedelta(seconds=base / 2) <= row.available_at <= utc_now() + timedelta(seconds=base)

    assert run(session, WORKER, event_type, registry) == []          # not due yet
    later = row.available_at + timedelta(seconds=1)
    assert run(session, WORKER, event_type, registry, now=later) == [O.PUBLISHED]
    row = outbox(session, event_id)
    assert row.attempts == 2 and row.last_error is None


def test_exhausted_attempts_mark_failed_and_keep_error(session, distributor_id, event_type, monkeypatch):
    monkeypatch.setattr(settings, "OUTBOX_MAX_ATTEMPTS", 3)
    registry = HandlerRegistry()
    registry.register(Calls().handler("broken", event_type, fail_times=99))
    event_id = make_event(session, distributor_id, event_type)

    now = utc_now()
    statuses = []
    for _ in range(3):
        statuses += run(session, WORKER, event_type, registry, now=now)
        now += timedelta(hours=2)
    assert statuses == [O.PENDING, O.PENDING, O.FAILED]

    row = outbox(session, event_id)
    assert row.attempts == 3 and "broken" in row.last_error
    assert run(session, WORKER, event_type, registry, now=now + timedelta(days=1)) == []  # stays FAILED


def test_exponential_backoff_policy():
    low, high = (lambda: 0.0), (lambda: 1.0)
    for attempts, nominal in ((1, 5), (2, 10), (3, 20), (4, 40), (10, 2560)):
        assert backoff_delay(attempts, base=5, cap=3600, rng=low) == timedelta(seconds=nominal / 2)
        assert backoff_delay(attempts, base=5, cap=3600, rng=high) == timedelta(seconds=nominal)
    assert backoff_delay(30, base=5, cap=3600, rng=high) == timedelta(seconds=3600)  # capped
    assert backoff_delay(0, base=5, cap=3600, rng=high) == timedelta(seconds=5)


def test_describe_error_is_single_line_and_bounded():
    text_ = describe_error(ValueError("line one\nline two " + "x" * 5000))
    assert "\n" not in text_ and len(text_) == 1000 and text_.startswith("ValueError: line one line two")


# --- crash recovery -------------------------------------------------------------------

def test_expired_lease_is_recovered_and_reprocessed(session, distributor_id, event_type):
    calls, registry = Calls(), HandlerRegistry()
    registry.register(calls.handler("h", event_type))
    event_id = make_event(session, distributor_id, event_type)

    claimed_at = utc_now()
    assert outbox_service.claim_batch(session, "crashed-worker", limit=10, now=claimed_at,
                                      event_types=[event_type]) == [event_id]
    # The worker dies here. Within the lease nothing is recovered:
    assert outbox_service.recover_stale(session, now=claimed_at + timedelta(seconds=10), lease_seconds=300) == 0
    assert outbox(session, event_id).status == O.PROCESSING

    after_lease = claimed_at + timedelta(seconds=301)
    assert outbox_service.recover_stale(session, now=after_lease, lease_seconds=300) >= 1
    row = outbox(session, event_id)
    assert row.status == O.PENDING and row.locked_by is None
    assert row.last_error.startswith("LEASE_EXPIRED: worker crashed-worker")

    assert run(session, "worker-b", event_type, registry, now=row.available_at) == [O.PUBLISHED]
    assert outbox(session, event_id).attempts == 2


def test_crash_on_last_attempt_marks_failed(session, distributor_id, event_type, monkeypatch):
    monkeypatch.setattr(settings, "OUTBOX_MAX_ATTEMPTS", 1)
    event_id = make_event(session, distributor_id, event_type)
    now = utc_now()
    outbox_service.claim_batch(session, "crashed-worker", limit=10, now=now, event_types=[event_type])
    outbox_service.recover_stale(session, now=now + timedelta(hours=1), lease_seconds=300)
    assert outbox(session, event_id).status == O.FAILED


def test_slow_worker_cannot_overwrite_after_losing_lease(session, distributor_id, event_type):
    event_id = make_event(session, distributor_id, event_type)
    now = utc_now()
    outbox_service.claim_batch(session, "slow", limit=10, now=now, event_types=[event_type])
    outbox_service.recover_stale(session, now=now + timedelta(seconds=301), lease_seconds=300)
    later = outbox(session, event_id).available_at
    outbox_service.claim_batch(session, "fast", limit=10, now=later, event_types=[event_type])

    # The slow worker finishes with an error: ignored, the row belongs to "fast".
    assert outbox_service.finalize(session, event_id, "slow", "late failure") is None
    assert outbox_service.process_claimed(session, event_id, "slow", registry=HandlerRegistry()) is None
    assert outbox_service.finalize(session, event_id, "fast", None) == O.PUBLISHED


# --- duplicate prevention --------------------------------------------------------------

def test_succeeded_handlers_are_not_rerun_on_retry(session, distributor_id, event_type):
    calls, registry = Calls(), HandlerRegistry()
    registry.register(calls.handler("good", event_type))
    registry.register(calls.handler("flaky", event_type, fail_times=1))
    event_id = make_event(session, distributor_id, event_type)

    run(session, WORKER, event_type, registry)
    run(session, WORKER, event_type, registry, now=outbox(session, event_id).available_at)

    assert outbox(session, event_id).status == O.PUBLISHED
    assert calls.counter[("good", event_id)] == 1     # receipt prevented a second run
    assert calls.counter[("flaky", event_id)] == 2
    assert len(receipts(session, event_id)) == 2


def test_failed_handler_effects_roll_back(session, distributor_id, event_type):
    side_effect_type = f"{event_type}.side"

    def write_then_fail(session, event):
        record_domain_event(session, event.distributor_id, side_effect_type, "thing", "x", {})
        raise RuntimeError("after writing")

    registry = HandlerRegistry()
    registry.register(Calls().handler("half", event_type, action=write_then_fail))
    make_event(session, distributor_id, event_type)
    run(session, WORKER, event_type, registry)
    assert session.exec(select(DomainEvent).where(DomainEvent.event_type == side_effect_type)).all() == []


def test_processed_event_is_not_processed_again(session, distributor_id, event_type):
    calls, registry = Calls(), HandlerRegistry()
    registry.register(calls.handler("h", event_type))
    event_id = make_event(session, distributor_id, event_type)
    run(session, WORKER, event_type, registry)

    assert outbox_service.process_claimed(session, event_id, WORKER, registry=registry) is None
    assert run(session, WORKER, event_type, registry) == []
    assert calls.counter[("h", event_id)] == 1


def test_event_id_cannot_be_queued_twice(session, distributor_id, event_type):
    event_id = make_event(session, distributor_id, event_type)
    session.add(OutboxEvent(id=event_id, distributor_id=distributor_id, event_type=event_type, payload={}))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_duplicate_handler_names_rejected(event_type):
    registry, calls = HandlerRegistry(), Calls()
    registry.register(calls.handler("same", event_type))
    with pytest.raises(ValueError):
        registry.register(calls.handler("same", event_type))


# --- concurrency (committed data, separate connections) ---------------------------------

@pytest.fixture()
def live_events() -> Generator[tuple[UUID, str, list[UUID]], None, None]:
    event_type = f"test.concurrent.{uuid4().hex[:8]}"
    with Session(engine) as session:
        distributor = Distributor(name="Outbox", business_name="Outbox",
                                  phone=f"+93{uuid4().int % 10**10:010d}")
        session.add(distributor)
        session.commit()
        distributor_id = distributor.id
        ids = [record_domain_event(session, distributor_id, event_type, "thing", uuid4(), {"i": i}).id
               for i in range(40)]
        session.commit()
    try:
        yield distributor_id, event_type, ids
    finally:
        with Session(engine) as session:
            session.execute(text("SET LOCAL session_replication_role = replica"))
            for table in ("outbox_handler_receipts", "outbox_events", "domain_events"):
                session.execute(text(f"DELETE FROM {table} WHERE distributor_id = :d"), {"d": distributor_id})
            session.execute(text("DELETE FROM distributors WHERE id = :d"), {"d": distributor_id})
            session.commit()


def test_skip_locked_claims_only_unlocked_rows(live_events):
    _, event_type, ids = live_events
    locked = ids[:10]
    with Session(engine) as holder, Session(engine) as claimer:
        # Another worker holds row locks on the first ten (transaction left open).
        holder.exec(select(OutboxEvent).where(OutboxEvent.id.in_(locked)).with_for_update()).all()

        claimed = outbox_service.claim_batch(claimer, "claimer", limit=100, event_types=[event_type])
        assert set(claimed) == set(ids) - set(locked)  # did not block, did not take locked rows
        holder.rollback()


def test_concurrent_workers_process_each_event_once(live_events):
    distributor_id, event_type, ids = live_events
    calls, registry = Calls(), HandlerRegistry()
    registry.register(calls.handler("counter", event_type))
    workers = 4
    barrier = Barrier(workers)

    def work(n: int) -> int:
        worker_id = f"concurrent-{n}"
        handled = 0
        barrier.wait()
        with Session(engine) as session:
            while claimed := outbox_service.claim_batch(session, worker_id, limit=3, event_types=[event_type]):
                for event_id in claimed:
                    outbox_service.process_claimed(session, event_id, worker_id, registry=registry)
                handled += len(claimed)
        return handled

    with ThreadPoolExecutor(max_workers=workers) as pool:
        handled = list(pool.map(work, range(workers)))

    assert sum(handled) == len(ids)                      # every event claimed exactly once
    assert all(calls.counter[("counter", i)] == 1 for i in ids)
    with Session(engine) as session:
        rows = session.exec(select(OutboxEvent).where(OutboxEvent.distributor_id == distributor_id)).all()
        assert {r.status for r in rows} == {O.PUBLISHED}
        assert {r.attempts for r in rows} == {1}
        receipts_ = session.exec(select(OutboxHandlerReceipt).where(
            OutboxHandlerReceipt.distributor_id == distributor_id)).all()
        assert len(receipts_) == len(ids)
