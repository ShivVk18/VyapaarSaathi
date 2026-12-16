"""
Provider-neutral webhook interface.

A provider adapter turns one HTTP delivery into a ParsedEvent:

    verify_signature(headers, body)  authenticate the raw bytes, or raise
    parse(body)                      validate and normalise, or raise

Everything after that (deduplication, storage, processing) is shared and
knows nothing about the provider. Adding a provider means writing one
adapter and registering it in src.webhooks.registry.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import Field

from src.schemas.message import MessageContent
from src.schemas.retailer import PhoneNumber


# The one event type the processor acts on. Other types are stored as IGNORED.
MESSAGE_RECEIVED = "message.received"


class NormalizedInboundMessage(MessageContent):
    """An inbound retailer message in our internal format."""

    external_message_id: str = Field(min_length=1, max_length=255)
    from_phone: PhoneNumber
    external_conversation_id: str | None = Field(default=None, min_length=1, max_length=255)


@dataclass(frozen=True)
class ParsedEvent:
    external_event_id: str
    event_type: str
    # Set when event_type == MESSAGE_RECEIVED.
    message: NormalizedInboundMessage | None
    # The decoded body, stored for audit and reprocessing.
    payload: dict[str, Any]


class WebhookError(Exception):
    """Rejects a delivery. The router maps it to `status_code`."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class WebhookProvider(Protocol):
    name: str

    def verify_signature(self, headers: Mapping[str, str], body: bytes) -> None:
        """Raise WebhookError (401, or 503 if unconfigured) unless authentic."""

    def parse(self, body: bytes) -> ParsedEvent:
        """Raise WebhookError (422) if the body is not a valid event."""
