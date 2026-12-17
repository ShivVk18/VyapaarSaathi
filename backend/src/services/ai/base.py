"""
Provider-neutral LLM interface with structured, validated output.

A provider only turns chat messages into text (ideally JSON). Everything
else lives here, the same for every provider:
  - choose how JSON is requested (native schema, JSON mode, or prompt only),
  - extract and validate the JSON against a Pydantic model,
  - parse strictly: one JSON object (optionally in a single code fence);
    prose around it, missing fields, unexpected fields or out-of-range
    values are rejected, never guessed or patched,
  - retry only transient failures (timeouts, 429, 5xx) with exponential
    backoff and jitter; a malformed answer is re-asked only if
    AI_LLM_REPAIR_ATTEMPTS > 0 (default 0: rejected, deterministic fallback),
  - stop calling a failing provider (circuit breaker),
  - record each call (attempts, retries, latency, tokens, model version)
    and log it without keys, prompts or message text.

LLM calls are read-only and are never made inside a database transaction
(see ai_pipeline: context is read and committed first).
"""

import json
import random
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from src.services.ai.tracing import CallRecord, log_event, record_call

T = TypeVar("T", bound=BaseModel)

StructuredMode = Literal["json_schema", "json_object", "prompt"]


class LLMError(Exception):
    """Base class. Messages never contain credentials or retailer text."""


class LLMUnavailableError(LLMError):
    """Timeout, connection failure, rate limit or server error: worth retrying."""


class LLMRequestError(LLMError):
    """The provider rejected the request (bad model, unsupported option). Not retried."""


class LLMConfigurationError(LLMError):
    """Missing or rejected credentials or settings. Not retried."""


class LLMOutputError(LLMError):
    """The answer was not valid JSON for the expected schema."""


class LLMCircuitOpenError(LLMUnavailableError):
    """The provider failed repeatedly; calls are skipped until the breaker resets."""


@dataclass(frozen=True)
class ChatMessage:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class Completion:
    """A provider answer plus usage data, when the provider reports it."""
    text: str
    model_version: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


class LLMProvider(Protocol):
    name: str
    model: str

    def supported_modes(self) -> tuple[StructuredMode, ...]:
        """Structured-output modes this provider/model can use, best first."""

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        mode: StructuredMode,
        schema: dict[str, Any],
        schema_name: str,
        timeout: float,
        temperature: float,
    ) -> "Completion | str":
        """Return the model's answer. Raise LLMError subclasses on failure."""


def inline_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Resolve $ref/$defs: some structured-output backends do not support references."""
    defs = schema.get("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(defs[node["$ref"].split("/")[-1]])
            return {k: resolve(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(schema)


_FENCE = re.compile(r"^```(?:json)?[ \t]*\n?(.*?)\n?```$", re.S | re.I)


def parse_json_object(text: str) -> dict[str, Any]:
    """
    Strict parse: the answer must be exactly one JSON object, optionally in
    a single code fence. Prose before or after it is rejected, not skipped.
    """
    text = text.strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMOutputError(f"Invalid JSON in model output: {exc.msg}") from None
    if not isinstance(value, dict):
        raise LLMOutputError("Model output is not a JSON object")
    return value


class CircuitBreaker:
    """
    closed -> open after `threshold` consecutive outages; open -> half-open
    after `reset_seconds`, when one trial call is let through; a success
    closes it, a failure re-opens it. Process-local and thread-safe.
    """

    def __init__(self, threshold: int = 5, reset_seconds: float = 60.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.threshold = threshold
        self.reset_seconds = reset_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_at: float | None = None
        self._trial_in_flight = False

    @property
    def state(self) -> str:
        with self._lock:
            return self._state()

    def _state(self) -> str:
        if self._opened_at is None:
            return "closed"
        if self._clock() - self._opened_at >= self.reset_seconds:
            return "half_open"
        return "open"

    def allow(self) -> bool:
        with self._lock:
            state = self._state()
            if state == "closed":
                return True
            if state == "half_open" and not self._trial_in_flight:
                self._trial_in_flight = True
                return True
            return False

    def record_success(self) -> None:
        with self._lock:
            self._failures, self._opened_at, self._trial_in_flight = 0, None, False

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._trial_in_flight or self._failures >= self.threshold:
                self._opened_at = self._clock()
            self._trial_in_flight = False


def _error_reason(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        err = exc.errors()[0]
        loc = ".".join(str(x) for x in err.get("loc", ()))
        return f"{err.get('type')} at {loc}"[:200]  # no input values: they may echo the message
    return str(exc)[:200]


class StructuredLLM:
    def __init__(
        self,
        provider: LLMProvider,
        *,
        mode: Literal["auto", "json_schema", "json_object", "prompt"] = "auto",
        timeout: float = 20.0,
        max_retries: int = 2,
        temperature: float = 0.0,
        repair_attempts: int = 0,
        breaker: CircuitBreaker | None = None,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self.provider = provider
        supported = provider.supported_modes()
        self.mode: StructuredMode = supported[0] if mode == "auto" else mode
        self.timeout = timeout
        self.max_retries = max_retries
        self.temperature = temperature
        self.repair_attempts = repair_attempts
        self.breaker = breaker or CircuitBreaker()
        self._sleep = sleep
        self._jitter = jitter

    @property
    def name(self) -> str:
        return self.provider.name

    @property
    def model(self) -> str:
        return self.provider.model

    def backoff(self, attempt: int) -> float:
        """Exponential backoff with jitter: ~0.5s, 1s, 2s ... capped at 4s."""
        base = min(0.5 * 2 ** (attempt - 1), 4.0)
        return base * (0.5 + self._jitter() / 2)

    def generate(self, output_type: type[T], *, system: str, user: str, task: str,
                 check: Callable[[T], None] | None = None) -> T:
        """
        `check` runs after schema validation and may raise LLMOutputError for
        answers that are well-formed but not acceptable (fabricated ids or
        amounts, content not in the message); they count as invalid output.
        """
        record = CallRecord(task=task, provider=self.provider.name, model=self.provider.model, mode=self.mode)
        started = time.monotonic()
        try:
            return self._generate(output_type, system, user, record, check)
        finally:
            record.latency_ms = int((time.monotonic() - started) * 1000)
            record_call(record)
            log_event("llm_call", **{k: v for k, v in record.as_dict().items()},
                      breaker=self.breaker.state)

    def _generate(self, output_type: type[T], system: str, user: str, record: CallRecord,
                  check: Callable[[T], None] | None) -> T:
        schema = inline_schema(output_type.model_json_schema())
        system_full = system
        if self.mode != "json_schema":
            # Without native schema support the schema must be in the prompt.
            system_full += (
                "\n\nRespond with one JSON object only, no prose, matching this JSON schema:\n"
                + json.dumps(schema, separators=(",", ":"))
            )
        messages = [ChatMessage("system", system_full), ChatMessage("user", user)]
        repairs_left = self.repair_attempts
        while True:
            if not self.breaker.allow():
                record.outcome, record.error = "circuit_open", "LLMCircuitOpenError"
                raise LLMCircuitOpenError("LLM skipped: circuit breaker open after repeated provider failures")
            record.attempts += 1
            try:
                answer = self.provider.complete(
                    messages, mode=self.mode, schema=schema, schema_name=output_type.__name__,
                    timeout=self.timeout, temperature=self.temperature,
                )
            except LLMUnavailableError as exc:
                self.breaker.record_failure()
                record.outcome, record.error = "unavailable", str(exc)[:200]
                if record.attempts > self.max_retries:
                    raise
                record.retries += 1
                self._sleep(self.backoff(record.attempts))
                continue
            except LLMConfigurationError as exc:
                record.outcome, record.error = "configuration_error", type(exc).__name__
                raise
            except LLMError as exc:
                record.outcome, record.error = "request_error", type(exc).__name__
                raise

            self.breaker.record_success()  # the provider answered; output quality is separate
            completion = answer if isinstance(answer, Completion) else Completion(text=answer)
            record.model_version = completion.model_version or record.model_version
            if completion.input_tokens is not None:
                record.input_tokens = (record.input_tokens or 0) + completion.input_tokens
            if completion.output_tokens is not None:
                record.output_tokens = (record.output_tokens or 0) + completion.output_tokens
            try:
                result = output_type.model_validate(parse_json_object(completion.text))
                if check is not None:
                    check(result)
            except (LLMOutputError, ValidationError) as exc:
                record.invalid_outputs += 1
                reason = _error_reason(exc)
                record.outcome, record.error = "invalid_output", reason
                if repairs_left <= 0:
                    raise LLMOutputError(f"Model output failed validation: {reason}") from None
                repairs_left -= 1
                messages = [*messages, ChatMessage(
                    "user",
                    "Your previous answer was not valid for the schema "
                    f"({reason}). Reply again with only the corrected JSON object.",
                )]
                continue
            record.outcome, record.error = "ok", None
            return result
