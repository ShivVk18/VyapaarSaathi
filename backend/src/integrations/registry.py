"""The configured messaging, CRM and transcription providers."""

from functools import lru_cache

from src.core.config import settings
from src.integrations.crm import CrmProvider
from src.integrations.messaging import (
    ConsoleMessagingProvider,
    MessagingProvider,
    NoMessagingProvider,
    NoTranscription,
    TranscriptionProvider,
)


@lru_cache(maxsize=1)
def get_messaging_provider() -> MessagingProvider:
    if settings.MESSAGING_PROVIDER == "kipps":
        from src.integrations.kipps.adapter import KippsMessagingProvider
        return KippsMessagingProvider()
    if settings.MESSAGING_PROVIDER == "console":
        return ConsoleMessagingProvider()
    return NoMessagingProvider()


@lru_cache(maxsize=1)
def get_crm_provider() -> CrmProvider | None:
    """None when no CMS is configured: sales data then stays in our database only."""
    if settings.CRM_PROVIDER == "kipps":
        from src.integrations.kipps.cms_service import KippsCmsService
        return KippsCmsService()
    return None


def get_transcription_provider() -> TranscriptionProvider:
    return NoTranscription()
