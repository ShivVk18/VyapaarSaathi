"""
Registered webhook providers, by the name used in the URL.

Kipps.AI is deliberately absent: its outbound message webhook (payload,
signature scheme, retry policy) is not publicly documented. See
src/integrations/kipps/webhook.py.
"""

from src.webhooks.base import WebhookProvider
from src.webhooks.providers.generic import GenericWebhookProvider


PROVIDERS: dict[str, WebhookProvider] = {
    provider.name: provider
    for provider in (GenericWebhookProvider(),)
}


def get_provider(name: str) -> WebhookProvider | None:
    return PROVIDERS.get(name)
