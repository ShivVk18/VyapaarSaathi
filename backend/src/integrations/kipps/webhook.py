"""
Kipps.AI inbound webhook adapter: intentionally not implemented.

Kipps.AI's public docs (docs.kipps.ai, checked 2026-12-16) describe only the
*inbound* "API / Webhook Trigger" (we POST to Kipps with
`Authorization: Api-Key <key>`). They do not document a webhook that Kipps
sends us when a WhatsApp message arrives. Missing before an adapter can be
written:

  - the delivery URL configuration and event types
  - the payload schema (event id, message id, sender phone, message type,
    text/media fields, conversation id, timestamps)
  - the signature header, algorithm and signed content (the marketing site
    claims "secure webhook delivery with signatures"; no spec is published)
  - retry policy, timeout, and whether event ids are stable across retries

Once known, implement src.webhooks.base.WebhookProvider here and register
it in src.webhooks.registry.PROVIDERS. Until then, the provider-neutral
"generic" provider (src/webhooks/providers/generic.py) can be fed by a relay.
"""
