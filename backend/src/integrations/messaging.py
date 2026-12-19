"""
Provider-neutral messaging interfaces.

The order engine, conversations and delivery bookkeeping only see these
types. A WhatsApp provider is one adapter implementing MessagingProvider
(outbound) and, for inbound, one src.webhooks.base.WebhookProvider.

Errors say whether a retry can help:

    ProviderError(retryable=True)    timeout, connection error, 429, 5xx
    ProviderError(retryable=False)   authentication, validation, 4xx
    UnsupportedByProvider            the provider documents no way to do it
"""

from dataclasses import dataclass, field
from typing import Any, Protocol


class ProviderError(Exception):
    def __init__(self, code: str, message: str, *, retryable: bool, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status_code = status_code


class UnsupportedByProvider(Exception):
    """The provider has no documented operation for this request."""


@dataclass(frozen=True)
class SendResult:
    # The provider's id for the sent message, when its response documents one.
    external_message_id: str | None = None
    # A short provider status, if returned (never the full response body).
    provider_status: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


class MessagingProvider(Protocol):
    name: str
    # Free-form text within the WhatsApp 24-hour service window.
    supports_text: bool
    # Delivery/read receipts reported back to us.
    supports_delivery_status: bool

    def send_text(self, *, to_phone: str, text: str, idempotency_key: str) -> SendResult:
        """Raise UnsupportedByProvider or ProviderError on failure."""

    def send_template(self, *, to_phone: str, template_name: str, parameters: Any,
                      idempotency_key: str) -> SendResult:
        """Send a pre-approved WhatsApp template."""


class NoMessagingProvider:
    """No provider configured: replies are stored and marked NOT_SENT for staff."""

    name = "none"
    supports_text = False
    supports_delivery_status = False

    def send_text(self, *, to_phone: str, text: str, idempotency_key: str) -> SendResult:
        raise UnsupportedByProvider("no messaging provider is configured")

    def send_template(self, *, to_phone: str, template_name: str, parameters: Any,
                      idempotency_key: str) -> SendResult:
        raise UnsupportedByProvider("no messaging provider is configured")


class ConsoleMessagingProvider:
    """
    Local simulator (MESSAGING_PROVIDER=console) for demos and development:
    "sends" successfully without any network call. Deliveries record the
    provider name "console", so simulated messages are never mistaken for
    real ones; the text is in the conversation.
    """

    name = "console"
    supports_text = True
    supports_delivery_status = False

    def send_text(self, *, to_phone: str, text: str, idempotency_key: str) -> SendResult:
        return SendResult(external_message_id=f"console-{idempotency_key}", provider_status="simulated")

    def send_template(self, *, to_phone: str, template_name: str, parameters: Any,
                      idempotency_key: str) -> SendResult:
        return SendResult(external_message_id=f"console-{idempotency_key}", provider_status="simulated")


# --- voice notes ------------------------------------------------------------------

class TranscriptionUnavailable(Exception):
    """No transcription for this audio; the message goes to a person."""


class TranscriptionProvider(Protocol):
    name: str

    def transcribe(self, *, media_url: str, mime_type: str | None, language_hint: str | None) -> str:
        """Return the transcript or raise TranscriptionUnavailable."""


class NoTranscription:
    """
    Default. Kipps.AI transcribes voice notes only for its own agents
    ("Enable Voice notes support", AI tab) and documents no API that returns a
    transcript, so audio messages are routed to staff.
    """

    name = "none"

    def transcribe(self, *, media_url: str, mime_type: str | None, language_hint: str | None) -> str:
        raise TranscriptionUnavailable("no transcription provider is configured")
