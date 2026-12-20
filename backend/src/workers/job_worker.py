"""
Background job worker: runs scheduled jobs (notifications, reminders).
Safe to run as many instances as you like; they coordinate through
PostgreSQL row locks (see services.job_service). Run it next to the outbox
worker, which turns domain events into jobs and sends WhatsApp messages.

    cd backend
    .venv/bin/python -m src.workers.job_worker              # run until SIGINT/SIGTERM
    .venv/bin/python -m src.workers.job_worker --once       # one sweep, then exit (cron)
    .venv/bin/python -m src.workers.job_worker --job-type notification.send

On SIGTERM/SIGINT the worker finishes the job in hand, gives back the jobs
it claimed but has not started (without counting an attempt) and exits.

Settings (env): JOB_BATCH_SIZE, JOB_POLL_INTERVAL_SECONDS, JOB_LEASE_SECONDS,
JOB_MAX_ATTEMPTS, JOB_BACKOFF_BASE_SECONDS, JOB_BACKOFF_MAX_SECONDS.
"""

import argparse
import logging
import signal
import threading

from sqlmodel import Session

import src.events.handlers  # noqa: F401  (registers event handlers, which enqueue jobs)
import src.services.automation_service  # noqa: F401  (registers the n8n workflow jobs)
import src.services.notification_jobs  # noqa: F401  (registers the job handlers)
import src.services.quotation_jobs  # noqa: F401  (registers the quotation and CMS jobs)
from src.core.config import settings
from src.core.database import session_scope
from src.jobs.registry import JobRegistry, default_job_registry
from src.services import job_service
from src.workers.outbox_worker import new_worker_id


logger = logging.getLogger("job-worker")


class JobWorker:
    def __init__(
        self,
        *,
        worker_id: str | None = None,
        batch_size: int | None = None,
        registry: JobRegistry = default_job_registry,
        job_types: list[str] | None = None,
    ) -> None:
        self.worker_id = worker_id or new_worker_id()
        self.job_types = job_types  # None = every job type
        self.batch_size = batch_size or settings.JOB_BATCH_SIZE
        self.registry = registry
        self._stop = threading.Event()

    def run_once(self, session: Session) -> int:
        """Recover expired leases, claim a batch and run it. Returns jobs claimed."""
        job_service.recover_expired(session)
        claimed = job_service.claim_batch(session, self.worker_id, limit=self.batch_size,
                                          job_types=self.job_types)
        for index, job_id in enumerate(claimed):
            if self._stop.is_set():
                released = job_service.release_claims(session, claimed[index:], self.worker_id)
                logger.info("Stopping: released %d claimed job(s)", released)
                break
            job_service.run_claimed(session, job_id, self.worker_id, registry=self.registry)
        return len(claimed)

    def run_forever(self, poll_interval: float | None = None) -> None:
        interval = settings.JOB_POLL_INTERVAL_SECONDS if poll_interval is None else poll_interval
        logger.info("Job worker %s started (types: %s)", self.worker_id, self.job_types or "all")
        while not self._stop.is_set():
            try:
                with session_scope() as session:
                    handled = self.run_once(session)
            except Exception:  # noqa: BLE001 - e.g. database unavailable; keep running
                logger.exception("Job sweep failed")
                handled = 0
            if handled < self.batch_size:  # queue drained: wait before polling again
                self._stop.wait(interval)
        logger.info("Job worker %s stopped", self.worker_id)

    def stop(self, *_args) -> None:
        self._stop.set()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run scheduled background jobs.")
    parser.add_argument("--once", action="store_true", help="run one batch and exit")
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--poll-interval", type=float, default=None)
    parser.add_argument("--job-type", action="append", dest="job_types",
                        help="only run this job type (repeatable)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

    worker = JobWorker(batch_size=args.batch_size, job_types=args.job_types)
    if args.once:
        with session_scope() as session:
            handled = worker.run_once(session)
        logger.info("Ran %d job(s)", handled)
        return

    signal.signal(signal.SIGTERM, worker.stop)
    signal.signal(signal.SIGINT, worker.stop)
    worker.run_forever(args.poll_interval)


if __name__ == "__main__":
    main()
