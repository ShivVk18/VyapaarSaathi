"""The configured messaging and transcription providers."""

from functools import lru_cache

from src.core.config import settings
from src.integrations.messaging import MessagingProvider, NoMessagingProvider, NoTranscription, TranscriptionProvider


@lru_cache(maxsize=1)
def get_messaging_provider() -> MessagingProvider:
    if settings.MESSAGING_PROVIDER == "kipps":
        from src.integrations.kipps.adapter import KippsMessagingProvider
        return KippsMessagingProvider()
    return NoMessagingProvider()


def get_transcription_provider() -> TranscriptionProvider:
    return NoTranscription()
