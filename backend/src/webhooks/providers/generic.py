"""
The "generic" provider: VyapaarSaathi's own signed format.

This is NOT a Kipps.AI format. It is a documented, provider-neutral contract
for any sender we control: an internal relay, an adapter in front of a
provider whose format is not yet known, or tests.

Authentication (HMAC-SHA256 over timestamp and raw body):

    X-Webhook-Timestamp: <unix seconds>
    X-Webhook-Signature: sha256=<hex(HMAC_SHA256(secret, f"{timestamp}.".encode() + body))>

Requests older or newer than WEBHOOK_TIMESTAMP_TOLERANCE_SECONDS are refused.

Body:

    {
      "event_id": "evt-123",                 # unique per delivery source
      "event_type": "message.received",      # other types are stored and ignored
      "message": {                           # required for message.received
        "external_message_id": "wamid-1",
        "from_phone": "+919876543210",
        "message_type": "TEXT",              # TEXT | IMAGE | AUDIO | DOCUMENT | UNKNOWN
        "content": "2 crate Coca-Cola bhejo",
        "media_url": null,
        "external_conversation_id": null,
        "metadata": {"mime_type": "audio/ogg", "duration_seconds": 7.5}
      }
    }
"""

import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from typing import Any

from fastapi import status
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.core.config import settings
from src.webhooks.base import (
    MESSAGE_RECEIVED,
    NormalizedInboundMessage,
    ParsedEvent,
    WebhookError,
)


TIMESTAMP_HEADER = "x-webhook-timestamp"
SIGNATURE_HEADER = "x-webhook-signature"
SIGNATURE_PREFIX = "sha256="


def sign(secret: str, timestamp: str, body: bytes) -> str:
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return SIGNATURE_PREFIX + digest.hexdigest()


class _Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    event_id: str = Field(min_length=1, max_length=255)
    event_type: str = Field(min_length=1, max_length=100)
    message: dict[str, Any] | None = None


def _unauthorized(message: str) -> WebhookError:
    return WebhookError(status.HTTP_401_UNAUTHORIZED, "INVALID_SIGNATURE", message)


def _invalid(message: str) -> WebhookError:
    return WebhookError(status.HTTP_422_UNPROCESSABLE_CONTENT, "INVALID_PAYLOAD", message)


class GenericWebhookProvider:
    name = "generic"

    def verify_signature(self, headers: Mapping[str, str], body: bytes) -> None:
        secret = settings.GENERIC_WEBHOOK_SECRET
        if not secret:
            raise WebhookError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "WEBHOOK_NOT_CONFIGURED",
                "Webhook secret is not configured",
            )

        timestamp = headers.get(TIMESTAMP_HEADER)
        signature = headers.get(SIGNATURE_HEADER)
        if not timestamp or not signature:
            raise _unauthorized("Missing signature headers")

        try:
            sent_at = int(timestamp)
        except ValueError:
            raise _unauthorized("Invalid timestamp") from None
        if abs(time.time() - sent_at) > settings.WEBHOOK_TIMESTAMP_TOLERANCE_SECONDS:
            raise _unauthorized("Timestamp outside the allowed window")

        if not hmac.compare_digest(sign(secret, timestamp, body), signature):
            raise _unauthorized("Signature does not match")

    def parse(self, body: bytes) -> ParsedEvent:
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise _invalid("Body is not valid JSON") from None
        if not isinstance(payload, dict):
            raise _invalid("Body must be a JSON object")

        try:
            envelope = _Envelope.model_validate(payload)
        except ValidationError as exc:
            raise _invalid(_first_error(exc)) from None

        message = None
        if envelope.event_type == MESSAGE_RECEIVED:
            if envelope.message is None:
                raise _invalid("message.received requires a message")
            try:
                message = NormalizedInboundMessage.model_validate(envelope.message)
            except ValidationError as exc:
                raise _invalid(_first_error(exc)) from None

        return ParsedEvent(
            external_event_id=envelope.event_id,
            event_type=envelope.event_type,
            message=message,
            payload=payload,
        )


def _first_error(exc: ValidationError) -> str:
    error = exc.errors()[0]
    location = ".".join(str(part) for part in error["loc"]) or "body"
    return f"{location}: {error['msg']}"
