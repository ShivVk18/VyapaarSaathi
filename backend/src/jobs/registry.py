"""
Background job handler registry.

A job handler runs a scheduled command for one tenant. It receives a
JobContext and a session whose transaction also marks the job SUCCEEDED,
so a handler's database effects commit exactly once per job. Handlers must:

  - scope every query to job.distributor_id (never trust ids in the payload
    to belong to the tenant);
  - make external effects idempotent: derive keys from the job (or the
    event that scheduled it), because a worker can crash after an external
    call and before its commit;
  - raise RetryableJobError (or any exception) to retry with backoff,
    PermanentJobError to fail at once (dead letter), DeferJob to run later
    without using up an attempt (e.g. quiet hours).

Register a handler class with @default_job_registry.register.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar, Protocol
from uuid import UUID

from sqlmodel import Session


@dataclass(frozen=True)
class JobContext:
    id: UUID
    distributor_id: UUID
    job_type: str
    payload: dict[str, Any]
    attempt: int
    max_attempts: int
    idempotency_key: str
    correlation_id: str
    run_at: datetime


class RetryableJobError(Exception):
    """A transient failure: retry with backoff while attempts remain."""


class PermanentJobError(Exception):
    """Retrying cannot help (bad payload, record gone): fail the job now."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


class DeferJob(Exception):
    """Run again at `run_at`; the attempt is not counted."""

    def __init__(self, run_at: datetime, reason: str) -> None:
        super().__init__(reason)
        self.run_at = run_at
        self.reason = reason


class JobHandler(Protocol):
    job_type: ClassVar[str]

    def handle(self, session: Session, job: JobContext) -> dict[str, Any] | None:
        """Return a small JSON-compatible outcome (logged)."""


class JobRegistry:
    def __init__(self) -> None:
        self._handlers: dict[str, JobHandler] = {}

    def register(self, handler_cls: type) -> type:
        """Class decorator: instantiate and register for its job_type."""
        handler = handler_cls()
        if handler.job_type in self._handlers:
            raise ValueError(f"Duplicate job handler for {handler.job_type}")
        self._handlers[handler.job_type] = handler
        return handler_cls

    def get(self, job_type: str) -> JobHandler | None:
        return self._handlers.get(job_type)

    def job_types(self) -> list[str]:
        return sorted(self._handlers)


default_job_registry = JobRegistry()
