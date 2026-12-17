"""
Background job infrastructure: enqueue, claim, run, retry, dead letter,
lease recovery, shutdown and manual recovery. Most tests run inside the
rolled-back test transaction with a private JobRegistry and a job type
unique to the test. The concurrency tests at the end commit real rows and
use separate connections.
"""

import json
import logging
from collections import Counter
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Lock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlmodel import Session, select

from src.core.config import settings
from src.core.database import engine
from src.core.request_context import SYSTEM_ACTOR
from src.jobs.registry import DeferJob, JobRegistry, PermanentJobError, RetryableJobError
from src.models.audit_log import AuditLog
from src.models.background_job import BackgroundJob, JobStatus as J
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.models.domain_event import DomainEvent
from src.services import job_service
from src.services.event_service import record_domain_event
from src.services.exceptions import ConflictError, NotFoundError
from src.workers.job_worker import JobWorker
from tests.conftest import auth_headers, make_user
from src.models.user import UserRole


W = "worker-a"


@pytest.fixture()
def distributor_id(headers) -> UUID:
    return UUID(headers["X-Distributor-ID"])


@pytest.fixture()
def job_type() -> str:
    return f"test.job.{uuid4().hex[:8]}"


class Calls:
    """Handler factory recording runs; can fail the first N runs."""

    def __init__(self) -> None:
        self.counter: Counter = Counter()
        self.lock = Lock()

    def handler(self, job_type, fail_times=0, error=None, action=None):
        calls = self

        class _Handler:
            def handle(self, session, job):
                with calls.lock:
                    calls.counter[job.id] += 1
                    n = calls.counter[job.id]
                if n <= fail_times:
                    raise error or RuntimeError("provider timeout for retailer +919876543210")
                if action:
                    action(session, job)
                return {"outcome": "ok"}

        _Handler.job_type = job_type
        return _Handler


def registry_with(*handlers) -> JobRegistry:
    registry = JobRegistry()
    for handler in handlers:
        registry.register(handler)
    return registry


def add_job(session, distributor_id, job_type, *, key=None, run_at=None, max_attempts=None, **payload):
    job = job_service.enqueue(session, distributor_id, job_type, payload or {"n": 1},
                              idempotency_key=key or uuid4().hex, run_at=run_at, max_attempts=max_attempts)
    session.commit()
    return job.id


def job(session, job_id) -> BackgroundJob:
    session.expire_all()
    return session.get(BackgroundJob, job_id)


def run(session, job_type, registry, *, now=None, worker=W) -> list:
    claimed = job_service.claim_batch(session, worker, limit=100, now=now, job_types=[job_type])
    return [job_service.run_claimed(session, j, worker, registry=registry) for j in claimed]


# --- enqueue ------------------------------------------------------------------

def test_enqueue_is_idempotent_per_tenant(session, distributor_id, other_headers, job_type):
    first = add_job(session, distributor_id, job_type, key="reminder:x")
    again = job_service.enqueue(session, distributor_id, job_type, {"other": True}, idempotency_key="reminder:x")
    other = job_service.enqueue(session, UUID(other_headers["X-Distributor-ID"]), job_type, {},
                                idempotency_key="reminder:x")
    session.commit()
    assert again.id == first and again.payload == {"n": 1}     # unchanged
    assert other.id != first                                    # keys are per tenant


def test_enqueue_stores_references_as_json_and_needs_aware_time(session, distributor_id, job_type):
    order_id = uuid4()
    job_id = add_job(session, distributor_id, job_type, order_id=order_id)
    assert job(session, job_id).payload == {"order_id": str(order_id)}
    assert job(session, job_id).max_attempts == settings.JOB_MAX_ATTEMPTS
    with pytest.raises(ValueError):
        job_service.enqueue(session, distributor_id, job_type, {}, idempotency_key="naive",
                            run_at=utc_now().replace(tzinfo=None))


def test_enqueue_inherits_correlation_id(session, distributor_id, job_type):
    from src.core.request_context import correlation_id_var
    token = correlation_id_var.set("corr-123")
    try:
        job_id = add_job(session, distributor_id, job_type)
    finally:
        correlation_id_var.reset(token)
    assert job(session, job_id).correlation_id == "corr-123"


# --- claim and run ------------------------------------------------------------------

def test_only_due_jobs_are_claimed_and_claim_sets_a_lease(session, distributor_id, job_type):
    due = add_job(session, distributor_id, job_type)
    later = add_job(session, distributor_id, job_type, run_at=utc_now() + timedelta(hours=1))
    claimed = job_service.claim_batch(session, W, limit=10, job_types=[job_type])
    assert claimed == [due]
    row = job(session, due)
    assert row.status == J.PROCESSING and row.attempt_count == 1 and row.locked_by == W
    assert row.locked_until > utc_now()
    assert job(session, later).status == J.PENDING


def test_successful_job_commits_effects_and_succeeds(session, distributor_id, job_type):
    def effect(s, ctx):
        record_domain_event(s, ctx.distributor_id, "test.effect", "job", ctx.id, {"job": ctx.id})

    calls = Calls()
    job_id = add_job(session, distributor_id, job_type)
    assert run(session, job_type, registry_with(calls.handler(job_type, action=effect))) == [J.SUCCEEDED]
    row = job(session, job_id)
    assert row.status == J.SUCCEEDED and row.completed_at is not None and row.locked_by is None
    event = session.exec(select(DomainEvent).where(DomainEvent.aggregate_id == str(job_id))).one()
    assert event.correlation_id == row.correlation_id            # handler inherits the job's correlation
    assert run(session, job_type, registry_with(calls.handler(job_type))) == []   # never runs again


def test_failure_retries_with_backoff_and_masked_error(session, distributor_id, job_type):
    calls = Calls()
    job_id = add_job(session, distributor_id, job_type)
    registry = registry_with(calls.handler(job_type, fail_times=1))
    before = utc_now()
    assert run(session, job_type, registry) == [J.PENDING]
    row = job(session, job_id)
    assert row.attempt_count == 1 and row.locked_by is None
    assert row.run_at >= before + timedelta(seconds=settings.JOB_BACKOFF_BASE_SECONDS / 2)
    assert "9876543210" not in row.last_error and "******3210" in row.last_error
    assert run(session, job_type, registry, now=row.run_at) == [J.SUCCEEDED]
    assert job(session, job_id).last_error is None


def test_exhausted_attempts_dead_letter_then_manual_retry(session, distributor_id, job_type, headers):
    calls = Calls()
    job_id = add_job(session, distributor_id, job_type, max_attempts=2)
    registry = registry_with(calls.handler(job_type, fail_times=5, error=RetryableJobError("429 from provider")))
    far = utc_now() + timedelta(days=1)
    assert run(session, job_type, registry, now=far) == [J.PENDING]
    assert run(session, job_type, registry, now=far) == [J.FAILED]
    row = job(session, job_id)
    assert row.attempt_count == 2 and row.completed_at is not None and "429" in row.last_error
    assert run(session, job_type, registry, now=far + timedelta(days=30)) == []    # dead: never claimed

    owner = make_user(session, headers["X-Distributor-ID"], UserRole.OWNER)
    from src.core.request_context import Actor
    retried = job_service.retry_job(session, distributor_id, job_id, actor=Actor.user(owner))
    assert retried.status == J.PENDING and retried.attempt_count == 0 and retried.completed_at is None
    assert session.exec(select(AuditLog).where(AuditLog.action == "job.retried",
                                               AuditLog.entity_id == str(job_id))).one()
    with pytest.raises(ConflictError):
        job_service.retry_job(session, distributor_id, job_id, actor=Actor.user(owner))


def test_permanent_error_fails_at_once(session, distributor_id, job_type):
    calls = Calls()
    job_id = add_job(session, distributor_id, job_type)
    registry = registry_with(calls.handler(job_type, fail_times=1, error=PermanentJobError("ORDER_NOT_FOUND")))
    assert run(session, job_type, registry) == [J.FAILED]
    assert job(session, job_id).attempt_count == 1 and job(session, job_id).last_error.startswith(
        "PermanentJobError: ORDER_NOT_FOUND")


def test_defer_reschedules_without_using_an_attempt(session, distributor_id, job_type):
    later = utc_now() + timedelta(hours=8)

    class Quiet:
        def handle(self, s, ctx):
            raise DeferJob(later, "QUIET_HOURS")

    Quiet.job_type = job_type
    job_id = add_job(session, distributor_id, job_type)
    assert run(session, job_type, registry_with(Quiet)) == [J.PENDING]
    row = job(session, job_id)
    assert row.attempt_count == 0 and row.run_at == later and row.last_error is None


def test_handler_effects_roll_back_on_failure(session, distributor_id, job_type):
    def effect_then_fail(s, ctx):
        record_domain_event(s, ctx.distributor_id, "test.effect", "job", ctx.id, {})
        raise RuntimeError("boom")

    job_id = add_job(session, distributor_id, job_type)
    assert run(session, job_type, registry_with(Calls().handler(job_type, action=effect_then_fail))) == [J.PENDING]
    assert session.exec(select(DomainEvent).where(DomainEvent.aggregate_id == str(job_id))).first() is None


def test_unknown_job_type_is_dead_lettered(session, distributor_id, job_type):
    job_id = add_job(session, distributor_id, job_type)
    assert run(session, job_type, JobRegistry()) == [J.FAILED]
    assert job(session, job_id).last_error.startswith("UNKNOWN_JOB_TYPE")


# --- crashes, leases and shutdown ----------------------------------------------------------

def test_expired_lease_is_recovered(session, distributor_id, job_type):
    job_id = add_job(session, distributor_id, job_type)
    job_service.claim_batch(session, W, limit=10, job_types=[job_type])   # worker "crashes" here
    assert job_service.recover_expired(session) == 0                      # lease still valid
    later = utc_now() + timedelta(seconds=settings.JOB_LEASE_SECONDS + 1)
    assert job_service.recover_expired(session, now=later) == 1
    row = job(session, job_id)
    assert row.status == J.PENDING and row.attempt_count == 1 and row.last_error.startswith("LEASE_EXPIRED")


def test_expired_lease_on_last_attempt_fails_the_job(session, distributor_id, job_type):
    job_id = add_job(session, distributor_id, job_type, max_attempts=1)
    job_service.claim_batch(session, W, limit=10, job_types=[job_type])
    job_service.recover_expired(session, now=utc_now() + timedelta(seconds=settings.JOB_LEASE_SECONDS + 1))
    assert job(session, job_id).status == J.FAILED


def test_worker_that_lost_its_lease_rolls_back(session, distributor_id, job_type):
    def effect(s, ctx):
        record_domain_event(s, ctx.distributor_id, "test.effect", "job", ctx.id, {})

    job_id = add_job(session, distributor_id, job_type)
    registry = registry_with(Calls().handler(job_type, action=effect))
    job_service.claim_batch(session, "slow", limit=10, job_types=[job_type])
    # The slow worker's lease expires; another worker reclaims the job.
    job_service.recover_expired(session, now=utc_now() + timedelta(seconds=settings.JOB_LEASE_SECONDS + 1))
    job_service.claim_batch(session, "fast", limit=10, now=utc_now() + timedelta(days=1), job_types=[job_type])

    assert job_service.run_claimed(session, job_id, "slow", registry=registry) is None
    assert session.exec(select(DomainEvent).where(DomainEvent.aggregate_id == str(job_id))).first() is None
    assert job_service.run_claimed(session, job_id, "fast", registry=registry) == J.SUCCEEDED
    assert len(session.exec(select(DomainEvent).where(DomainEvent.aggregate_id == str(job_id))).all()) == 1


def test_graceful_shutdown_releases_unstarted_claims(session, distributor_id, job_type):
    worker = JobWorker(worker_id=W, batch_size=10, job_types=[job_type])
    ids = [add_job(session, distributor_id, job_type, run_at=utc_now() - timedelta(seconds=10 - i))
           for i in range(3)]
    worker.registry = registry_with(Calls().handler(job_type, action=lambda s, ctx: worker.stop()))

    assert worker.run_once(session) == 3
    statuses = [(job(session, i).status, job(session, i).attempt_count) for i in ids]
    assert statuses == [(J.SUCCEEDED, 1), (J.PENDING, 0), (J.PENDING, 0)]


# --- cancel -------------------------------------------------------------------------------

def test_cancel_only_pending_jobs(session, distributor_id, other_headers, job_type):
    job_id = add_job(session, distributor_id, job_type, run_at=utc_now() + timedelta(hours=1))
    with pytest.raises(NotFoundError):     # another tenant cannot see it
        job_service.cancel_job(session, UUID(other_headers["X-Distributor-ID"]), job_id, actor=SYSTEM_ACTOR)
    cancelled = job_service.cancel_job(session, distributor_id, job_id, actor=SYSTEM_ACTOR)
    assert cancelled.status == J.CANCELLED and cancelled.completed_at is not None
    assert run(session, job_type, JobRegistry(), now=utc_now() + timedelta(days=1)) == []
    with pytest.raises(ConflictError):
        job_service.cancel_job(session, distributor_id, job_id, actor=SYSTEM_ACTOR)


# --- logs ------------------------------------------------------------------------------------

def test_job_logs_are_structured_and_carry_no_payload(session, distributor_id, job_type, caplog):
    job_id = add_job(session, distributor_id, job_type, secret_text="kal 5 cola bhejna +919876543210")
    with caplog.at_level(logging.INFO, logger="vyapaar.ai.trace"):
        run(session, job_type, registry_with(Calls().handler(job_type)))
    records = [json.loads(r.getMessage()) for r in caplog.records if r.name == "vyapaar.ai.trace"]
    entry = next(r for r in records if r["event"] == "background_job")
    assert entry["job_id"] == str(job_id) and entry["status"] == "SUCCEEDED"
    assert entry["correlation_id"] == job(session, job_id).correlation_id and "duration_ms" in entry
    assert "cola" not in caplog.text and "9876543210" not in caplog.text


# --- API ---------------------------------------------------------------------------------------

def test_jobs_api_lists_filters_retries_and_cancels(client, session, headers, distributor_id, job_type):
    pending = add_job(session, distributor_id, job_type, run_at=utc_now() + timedelta(hours=1))
    failed = add_job(session, distributor_id, job_type, max_attempts=1)
    run(session, job_type, registry_with(Calls().handler(job_type, fail_times=1)), now=utc_now())

    listed = client.get("/api/v1/jobs/", params={"job_type": job_type}, headers=headers).json()
    assert {j["id"] for j in listed} == {str(pending), str(failed)}
    assert "locked_by" not in listed[0] and "distributor_id" not in listed[0]
    page = client.get("/api/v1/jobs/", params={"job_type": job_type, "limit": 1, "skip": 1}, headers=headers)
    assert len(page.json()) == 1
    dead = client.get("/api/v1/jobs/", params={"job_type": job_type, "status": "FAILED"}, headers=headers).json()
    assert [j["id"] for j in dead] == [str(failed)] and "******3210" in dead[0]["last_error"]

    assert client.get(f"/api/v1/jobs/{failed}", headers=headers).json()["status"] == "FAILED"
    assert client.post(f"/api/v1/jobs/{pending}/retry", headers=headers).status_code == 409
    assert client.post(f"/api/v1/jobs/{failed}/retry", headers=headers).json()["status"] == "PENDING"
    assert client.post(f"/api/v1/jobs/{pending}/cancel", headers=headers).json()["status"] == "CANCELLED"
    assert client.post(f"/api/v1/jobs/{pending}/cancel", headers=headers).status_code == 409


def test_jobs_api_is_owner_only_and_tenant_scoped(client, session, headers, other_headers, distributor_id,
                                                  job_type):
    job_id = add_job(session, distributor_id, job_type)
    staff = auth_headers(session, make_user(session, headers["X-Distributor-ID"], UserRole.STAFF))
    assert client.get("/api/v1/jobs/", headers=staff).status_code == 403
    assert client.post(f"/api/v1/jobs/{job_id}/cancel", headers=staff).status_code == 403
    assert client.get(f"/api/v1/jobs/{job_id}", headers=other_headers).status_code == 404
    assert client.post(f"/api/v1/jobs/{job_id}/cancel", headers=other_headers).status_code == 404
    assert client.get("/api/v1/jobs/", params={"job_type": job_type}, headers=other_headers).json() == []
    assert client.get("/api/v1/jobs/").status_code == 401


# --- concurrency (committed data, separate connections) ----------------------------------------

@pytest.fixture()
def live_jobs() -> Generator[tuple[UUID, str, list[UUID]], None, None]:
    job_type = f"test.concurrent.{uuid4().hex[:8]}"
    with Session(engine) as session:
        distributor = Distributor(name="Jobs", business_name="Jobs", phone=f"+94{uuid4().int % 10**10:010d}")
        session.add(distributor)
        session.commit()
        distributor_id = distributor.id
        ids = [job_service.enqueue(session, distributor_id, job_type, {"i": i}, idempotency_key=f"k{i}").id
               for i in range(40)]
        session.commit()
    try:
        yield distributor_id, job_type, ids
    finally:
        with Session(engine) as session:
            session.execute(text("SET LOCAL session_replication_role = replica"))
            session.execute(text("DELETE FROM background_jobs WHERE distributor_id = :d"), {"d": distributor_id})
            session.execute(text("DELETE FROM distributors WHERE id = :d"), {"d": distributor_id})
            session.commit()


def test_skip_locked_claims_only_unlocked_jobs(live_jobs):
    _, job_type, ids = live_jobs
    locked = ids[:10]
    with Session(engine) as holder, Session(engine) as claimer:
        holder.exec(select(BackgroundJob).where(BackgroundJob.id.in_(locked)).with_for_update()).all()
        claimed = job_service.claim_batch(claimer, "claimer", limit=100, job_types=[job_type])
        assert set(claimed) == set(ids) - set(locked)
        holder.rollback()


def test_concurrent_workers_run_each_job_once(live_jobs):
    distributor_id, job_type, ids = live_jobs
    calls = Calls()
    registry = registry_with(calls.handler(job_type))
    workers = 4
    barrier = Barrier(workers)

    def work(n: int) -> int:
        worker = JobWorker(worker_id=f"concurrent-{n}", batch_size=3, registry=registry, job_types=[job_type])
        handled = 0
        barrier.wait()
        with Session(engine) as session:
            while claimed := worker.run_once(session):
                handled += claimed
        return handled

    with ThreadPoolExecutor(max_workers=workers) as pool:
        handled = list(pool.map(work, range(workers)))

    assert sum(handled) == len(ids)
    assert all(calls.counter[i] == 1 for i in ids)
    with Session(engine) as session:
        rows = session.exec(select(BackgroundJob).where(BackgroundJob.distributor_id == distributor_id)).all()
        assert {r.status for r in rows} == {J.SUCCEEDED} and {r.attempt_count for r in rows} == {1}
