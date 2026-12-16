"""
Outbox worker: delivers domain events to registered handlers, outside the
request path. Safe to run as many instances as you like; they coordinate
through PostgreSQL row locks (see services.outbox_service).

    cd backend
    .venv/bin/python -m src.workers.outbox_worker              # run until SIGINT/SIGTERM
    .venv/bin/python -m src.workers.outbox_worker --once       # one sweep, then exit (cron)

Settings (env): OUTBOX_BATCH_SIZE, OUTBOX_POLL_INTERVAL_SECONDS,
OUTBOX_LEASE_SECONDS, OUTBOX_MAX_ATTEMPTS, OUTBOX_BACKOFF_BASE_SECONDS,
OUTBOX_BACKOFF_MAX_SECONDS.
"""

import argparse
import logging
import os
import signal
import socket
import threading
from uuid import uuid4

from sqlmodel import Session

import src.events.handlers  # noqa: F401  (registers the default handlers)
from src.core.config import settings
from src.core.database import session_scope
from src.events.registry import HandlerRegistry, default_registry
from src.services import outbox_service


logger = logging.getLogger("outbox-worker")


def new_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:8]}"[:100]


class OutboxWorker:
    def __init__(
        self,
        *,
        worker_id: str | None = None,
        batch_size: int | None = None,
        registry: HandlerRegistry = default_registry,
        event_types: list[str] | None = None,
    ) -> None:
        self.worker_id = worker_id or new_worker_id()
        # None = all event types; set to run dedicated workers per type.
        self.event_types = event_types
        self.batch_size = batch_size or settings.OUTBOX_BATCH_SIZE
        self.registry = registry
        self._stop = threading.Event()

    def run_once(self, session: Session) -> int:
        """Recover expired leases, claim a batch and process it. Returns events handled."""
        outbox_service.recover_stale(session)
        claimed = outbox_service.claim_batch(
            session, self.worker_id, limit=self.batch_size, event_types=self.event_types
        )
        for event_id in claimed:
            if self._stop.is_set():
                # Unprocessed claims are recovered after the lease expires.
                break
            outbox_service.process_claimed(session, event_id, self.worker_id, registry=self.registry)
        return len(claimed)

    def run_forever(self, poll_interval: float | None = None) -> None:
        interval = settings.OUTBOX_POLL_INTERVAL_SECONDS if poll_interval is None else poll_interval
        logger.info("Outbox worker %s started", self.worker_id)
        while not self._stop.is_set():
            try:
                with session_scope() as session:
                    handled = self.run_once(session)
            except Exception:  # noqa: BLE001 - e.g. database unavailable; keep running
                logger.exception("Outbox sweep failed")
                handled = 0
            if handled < self.batch_size:  # queue drained: wait before polling again
                self._stop.wait(interval)
        logger.info("Outbox worker %s stopped", self.worker_id)

    def stop(self, *_args) -> None:
        self._stop.set()


def main() -> None:
    parser = argparse.ArgumentParser(description="Deliver outbox events to handlers.")
    parser.add_argument("--once", action="store_true", help="process one batch and exit")
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--poll-interval", type=float, default=None)
    parser.add_argument("--event-type", action="append", dest="event_types",
                        help="only deliver this event type (repeatable)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # The shared engine logs every SQL statement (echo=True); too noisy here.
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

    worker = OutboxWorker(batch_size=args.batch_size, event_types=args.event_types)
    if args.once:
        with session_scope() as session:
            handled = worker.run_once(session)
        logger.info("Processed %d outbox events", handled)
        return

    signal.signal(signal.SIGTERM, worker.stop)
    signal.signal(signal.SIGINT, worker.stop)
    worker.run_forever(args.poll_interval)


if __name__ == "__main__":
    main()
