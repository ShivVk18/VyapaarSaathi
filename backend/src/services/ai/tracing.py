"""
Structured AI execution logs.

One JSON object per line on the "vyapaar.ai.trace" logger, so log
pipelines can index them. Only identifiers, stage names, timings,
counters and outcome codes are logged. Never message text, prompts,
model answers, credentials or tokens: fields with such names are dropped
by `safe_fields` even if a caller passes them by mistake.

Per-message traces are also stored on ai_message_analyses.trace, and
decisions go to the audit log (see pipeline).
"""

import json
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import UUID


logger = logging.getLogger("vyapaar.ai.trace")

_FORBIDDEN_KEYS = frozenset({
    "api_key", "authorization", "password", "secret", "token", "access_token", "refresh_token",
    "prompt", "system_prompt", "messages", "content", "text", "raw_text", "response", "body", "reply",
})


def safe_fields(fields: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in fields.items():
        if key.lower() in _FORBIDDEN_KEYS or any(word in key.lower() for word in ("password", "secret", "token")):
            continue
        if isinstance(value, UUID):
            value = str(value)
        elif isinstance(value, str):
            value = value[:200]
        out[key] = value
    return out


def log_event(event: str, **fields: Any) -> None:
    logger.info(json.dumps({"event": event, **safe_fields(fields)}, default=str, ensure_ascii=False))


# --- per-call records of LLM usage, collected for the current message -------------------

@dataclass
class CallRecord:
    task: str
    provider: str
    model: str
    mode: str
    outcome: str = "ok"            # ok | unavailable | invalid_output | request_error | configuration_error | circuit_open
    attempts: int = 0
    retries: int = 0
    invalid_outputs: int = 0
    latency_ms: int = 0
    model_version: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    error: str | None = None       # error class / validation reason, never model text

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


_calls: ContextVar[list[CallRecord] | None] = ContextVar("ai_llm_calls", default=None)


@contextmanager
def collect_calls() -> Iterator[list[CallRecord]]:
    """Collect the LLM calls made inside the block (per message analysis)."""
    calls: list[CallRecord] = []
    token = _calls.set(calls)
    try:
        yield calls
    finally:
        _calls.reset(token)


def record_call(record: CallRecord) -> None:
    calls = _calls.get()
    if calls is not None:
        calls.append(record)


# --- stage timings ---------------------------------------------------------------------

@dataclass
class Trace:
    stages: list[dict[str, Any]] = field(default_factory=list)

    @contextmanager
    def stage(self, name: str) -> Iterator[dict[str, Any]]:
        entry: dict[str, Any] = {"stage": name, "outcome": "ok"}
        started = time.monotonic()
        try:
            yield entry
        except Exception as exc:
            entry["outcome"] = "error"
            entry["error"] = type(exc).__name__
            raise
        finally:
            entry["duration_ms"] = int((time.monotonic() - started) * 1000)
            self.stages.append(entry)

    @property
    def total_ms(self) -> int:
        return sum(s.get("duration_ms", 0) for s in self.stages)


def summarize_calls(calls: list[CallRecord]) -> dict[str, Any]:
    """Aggregate LLM usage for one message (stored on the analysis row)."""
    tokens_in = [c.input_tokens for c in calls if c.input_tokens is not None]
    tokens_out = [c.output_tokens for c in calls if c.output_tokens is not None]
    return {
        "llm_calls": len(calls),
        "llm_attempts": sum(c.attempts for c in calls),
        "llm_retries": sum(c.retries for c in calls),
        "llm_invalid_outputs": sum(c.invalid_outputs for c in calls),
        "llm_failures": sum(1 for c in calls if c.outcome != "ok"),
        "llm_latency_ms": sum(c.latency_ms for c in calls),
        "input_tokens": sum(tokens_in) if tokens_in else None,
        "output_tokens": sum(tokens_out) if tokens_out else None,
        "model_version": next((c.model_version for c in calls if c.model_version), None),
        "calls": [c.as_dict() for c in calls],
    }
