"""
Kipps.AI inbound webhook: intentionally not implemented. Incoming messages are
polled instead (src/integrations/kipps/inbound.py).

Checked 2026-12-16 (docs.kipps.ai) and again 2026-12-17 against the full
OpenAPI document (https://backend.kipps.ai/api/schema/, 64 paths) and the
WhatsApp agent pages. Kipps.AI documents no webhook that it sends to an
external backend when a WhatsApp message arrives:

  - The only inbound webhooks in the spec go *to* Kipps
    (POST /campaign/webhook/{campaign_uuid}/inbound/, a campaign trigger).
  - The "webhook" in the WhatsApp pages is Meta -> Kipps.
  - The spec contains no signature, HMAC or timestamp scheme.
  - GET /integrations/whatsapp-conversation-by-number/ exists, but its
    response is an untyped object. The poller relies on the shape seen in a
    live response (2026-12-19) and skips anything that does not match it.

The documented way for Kipps to reach a backend is an "API Function"
(docs.kipps.ai/whatsapp-agents/whatsapp-ai-agent/function-call/api-function):
Kipps' own agent decides to call a REST URL, its LLM fills the payload
attributes, the call must answer within about 5 seconds, and the agent writes
the reply. It is not used here because (a) no documented field carries the
sender's phone number from the WhatsApp session, so an LLM-filled
attribute would be the only identity and a retailer could type another
retailer's number; and (b) Kipps' LLM would rewrite our validated replies.

Inbound messages therefore arrive through the poller, or through the
provider-neutral signed "generic" webhook (src/webhooks/providers/generic.py)
fed by a relay we control. When Kipps.AI documents its outbound webhook (delivery URL,
event types, payload, signature header and algorithm, retry policy, event-id
stability), implement src.webhooks.base.WebhookProvider here and register it
in src.webhooks.registry.PROVIDERS. Nothing else changes.
"""
