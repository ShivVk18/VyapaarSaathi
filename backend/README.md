# VyapaarSaathi backend

FastAPI, SQLModel and PostgreSQL. Schema changes go through Alembic.

## Setup

```bash
cd backend
docker compose up -d postgres            # PostgreSQL on localhost:5433
uv sync --no-install-project
cp .env.example .env                     # then set DATABASE_URL and JWT_SECRET_KEY
.venv/bin/alembic upgrade head
```

Never commit real secrets. `.env.example` lists the settings you are likely to
change; every other setting has a default in `src/core/config.py` and can be
added to `.env` by name.

## Processes

The API serves requests. Everything that happens after a request runs in
worker processes that coordinate through PostgreSQL row locks
(`FOR UPDATE SKIP LOCKED`). Run any number of each; a crashed worker's
claims are picked up again when its lease expires.

| Process | Command | Does |
|---|---|---|
| API | `.venv/bin/uvicorn src.main:app` | HTTP API under `/api/v1` |
| Outbox worker | `.venv/bin/python -m src.workers.outbox_worker` | Delivers domain events to handlers: schedules notification and reminder jobs, and sends queued WhatsApp messages |
| Job worker | `.venv/bin/python -m src.workers.job_worker` | Runs scheduled jobs: notifications and reminders |
| Kipps poller | `.venv/bin/python -m src.workers.kipps_poller` | Reads incoming WhatsApp messages from Kipps.AI for every connected distributor. Run one instance |
| Webhook worker | `.venv/bin/python -m src.webhooks.worker` | Retries stored webhook events and unprocessed inbound messages |

Every worker accepts `--once` (one sweep, then exit; suitable for cron).
Each stops gracefully on SIGTERM or SIGINT. The job worker finishes the
job in hand and returns the jobs it claimed but had not started, without
counting an attempt. Useful filters:

```bash
.venv/bin/python -m src.workers.job_worker --job-type notification.send   # repeatable
.venv/bin/python -m src.workers.outbox_worker --event-type message.outbound_queued
```

## Background jobs and notifications

```
business transaction ──records──> domain event + outbox row        (nothing is sent here)
outbox worker ──event handler──> background_jobs row               (idempotency key from the event id)
job worker ──job handler──> NotificationService
     ├─ retailer: conversation message + OutboundDelivery ──outbox worker──> WhatsApp provider
     └─ staff:    in-app notification (GET /api/v1/notifications)
```

| Event | Notification | Reminder scheduled |
|---|---|---|
| `order.confirmed` | retailer ORDER_CONFIRMED | staff: order still CONFIRMED after `processing_reminder_hours`; `payment.due` if payment terms are set |
| `order.status_changed` (PROCESSING, DISPATCHED, DELIVERED), `order.cancelled` (once confirmed) | retailer ORDER_STATUS_UPDATED | none |
| `order.rejected` | retailer ORDER_REJECTED | none |
| `approval.requested` | staff APPROVAL_REQUIRED or CREDIT_LIMIT_EXCEEDED | staff: still pending after `approval_reminder_minutes` |
| `conversation.escalated_to_human` | staff STAFF_HANDOFF_REQUIRED | staff: still NEEDS_HUMAN after `exception_followup_minutes` |
| `inventory.stock_exception` | staff STOCK_EXCEPTION (once per draft) | none |
| `payment.due` | none | retailer PAYMENT_REMINDER: `payment_reminder_days_before` the due date, then every `overdue_reminder_interval_days` (at most `overdue_reminder_max`) |

Delivery rules:

- **Reminders check the record when they run.** They do nothing for a
  decided approval, an order that moved on or was cancelled or rejected, a
  conversation a person has taken, or a balance that has been paid.
- **Reminders only notify.** They never write to the credit ledger,
  orders or approvals.
- **Who gets skipped.** Retailers who opted out (`PATCH
  /api/v1/retailers/{id}` with `{"notifications_opt_out": true}`) and
  inactive retailers get a SKIPPED notification instead of a message.
- **Quiet hours.** Payment reminders wait until quiet hours end, in the
  distributor's timezone.
- **Language.** Texts come in English, Hindi and Hinglish
  (`src/notifications/templates.py`). Each retailer gets their
  `preferred_language`, or else the distributor's default.

Failed jobs retry with exponential backoff until `max_attempts`, then stay
FAILED (the dead letter queue) until an owner retries them.

### Tenant settings

`GET` / `PUT /api/v1/notification-settings/` (PUT is owner-only) control
the following:

- timezone (default `Asia/Kolkata`)
- quiet hours (default 21:00–08:00)
- default language
- whether retailers get WhatsApp notifications at all
- reminder delays: `null` turns a reminder off
- payment terms in days. The default is none, which means no payment
  reminders, because the ledger has no due dates.

### APIs

| Route | Who |
|---|---|
| `GET /api/v1/jobs` (filters: status, job_type, correlation_id, dates; skip/limit), `GET /jobs/{id}`, `POST /jobs/{id}/retry` (FAILED), `POST /jobs/{id}/cancel` (PENDING) | owner |
| `GET /api/v1/reminders` (scheduled reminders) | owner, staff |
| `GET /api/v1/notifications` (with WhatsApp delivery status), `GET /notifications/{id}`, `POST /notifications/{id}/read` | owner, staff |

### Configuration (env)

| Setting | Default | Meaning |
|---|---|---|
| `JOB_MAX_ATTEMPTS` | 5 | attempts before a job is FAILED |
| `JOB_BACKOFF_BASE_SECONDS` / `JOB_BACKOFF_MAX_SECONDS` | 10 / 3600 | exponential backoff with jitter |
| `JOB_LEASE_SECONDS` | 300 | a claimed job not finished in this time goes back to the queue |
| `JOB_BATCH_SIZE` | 20 | jobs claimed per sweep |
| `JOB_POLL_INTERVAL_SECONDS` | 2 | wait when the queue is empty |
| `MESSAGING_PROVIDER` | none | `none` stores messages as NOT_SENT; `kipps` sends through Kipps.AI; `console` simulates sending |

Kipps.AI documents template sends only. With `MESSAGING_PROVIDER=kipps`,
free-text notifications are stored and marked UNSUPPORTED, so staff can
see they were not delivered (see `src/integrations/kipps/adapter.py`).
Kipps.AI documents no delivery-status webhook either.
`notification_service.record_provider_status()` is the hook a future
provider's receipt route would call.

## Sales conversion: inquiry, quotation, follow-up, order

```
WhatsApp message ──> SalesInquiry ──> quotation (DRAFT) ──> SENT ──> ACCEPTED ──> CONVERTED (order RECEIVED)
                        │                                    │
                        └─> Kipps CMS contact, fields, tags  └─> one follow-up, if there is no answer
```

| Step | What happens | Code |
|---|---|---|
| SAVE | The message is stored as a `sales_inquiries` row. A `crm.sync_contact` job then creates or updates the Kipps CMS contact, its `vs_*` fields and tags | `sales_inquiry_service.py`, `quotation_jobs.py`, `integrations/kipps/cms_service.py` |
| ACTION | Products are resolved, unclear ones asked about, stock checked, retailer prices applied. The quotation is stored and queued for WhatsApp | `ai/quote_request.py`, `ai/pipeline.py`, `quotation_service.py` |
| FOLLOW-UP | One reminder after the delay, only if the quotation is still SENT and valid, the retailer has not opted out, the distributor allows it, and no person has the conversation | `quotation_jobs.py` |
| ORDER | On acceptance the outbox worker places the order at the quoted prices. Staff confirm it as usual; credit approval is unchanged | `events/sales_handlers.py` |

Rules:

- Prices, totals and stock come from the database only, never from the message or a model.
- A quotation reserves no stock. Stock and credit are checked again at conversion, and once more at confirmation.
- A quotation is SENT only when the messaging provider accepted it. If it was not delivered it stays DRAFT with a `status_reason`, and staff are notified.
- "haan" accepts exactly the quotation that was sent. If it expired or changed, a new quotation is sent and needs its own yes.
- A request for a lower rate goes to a person.
- CMS writes are separate jobs with retries: an outage never blocks or changes a quotation.

### APIs

`/api/v1/quotations/` (`quotations:read`, `quotations:write`; OWNER and STAFF)

| | |
|---|---|
| `POST /` `GET /` | create a draft; list (`status`, `retailer_id`, `created_from`, `created_to`, `skip`, `limit`) |
| `GET /{id}` `PATCH /{id}` | detail; edit an unsent staff draft |
| `POST /{id}/send` | queue for WhatsApp, or `{"mark_as_sent": true}` if staff gave it directly |
| `POST /{id}/accept` `POST /{id}/reject` | record an answer given to staff |
| `POST /{id}/convert` | place the order (idempotent). A SENT quotation needs `{"retailer_confirmed_out_of_band": true}` |
| `GET /{id}/follow-ups` `GET /follow-ups/` | history; all follow-ups by status (default: pending) |

Also `GET /api/v1/sales-inquiries/` and `GET /api/v1/dashboard/conversions`.

### Connecting Kipps.AI

API reference: https://backend.kipps.ai/api/docs/. Operations used:

| Purpose | Operation |
|---|---|
| Find, read, create, update a contact | `GET`, `POST /api/v1/contacts/contacts/`; `GET`, `PATCH /api/v1/contacts/contacts/{id}/` |
| Set up fields and tags (CLI only) | `GET`, `POST /api/v1/contacts/custom-fields/` and `/api/v1/contacts/tags/` |
| Receive messages | `GET /integrations/whatsapp-conversation-by-number/` |
| Send a quotation or follow-up | `GET /integrations/external/whatsapp/template-fields/`, `POST /integrations/whatsapp-agent/send-template/` |

1. In Kipps.AI, connect a WhatsApp number to an agent.
2. Create two UTILITY templates with the five variables and texts in `src/services/quotation_texts.py`, and wait for approval.
   Optional: a third one with two variables, retailer name and order number, named in `KIPPS_ORDER_CONFIRMED_TEMPLATE`. It is sent when staff confirm an order. `order_confirmed` in Meta's Template library fits.
   Optional: payment reminders, with four variables (retailer name, order number, amount, due date), named in `KIPPS_PAYMENT_REMINDER_TEMPLATE`.
   A template has one fixed language. To send each retailer their own message language, create one template per language and name it in the same setting with `_EN`, `_HI` or `_HINGLISH` added, once approved. A language without its own template uses the setting without a suffix.
3. In `.env` set `KIPPS_API_KEY`, `KIPPS_WHATSAPP_AGENT_UUID`, `KIPPS_QUOTATION_TEMPLATE`, `KIPPS_FOLLOWUP_TEMPLATE`, `CRM_PROVIDER=kipps` and `MESSAGING_PROVIDER=kipps`.
4. `.venv/bin/python -m src.cli kipps-setup` shows what the workspace lacks; `--apply` creates the missing fields and tags.
5. Link the agent to its distributor: `.venv/bin/python -m src.cli connect-whatsapp --distributor-id <id> --agent-uuid <agent id>`. `whatsapp-channels` lists the ids. Each distributor can have its own agent (see [docs/onboarding.md](../docs/onboarding.md)).
   **One number for several distributors:** connect each of them to the same agent with `--shared`, and set `KIPPS_CHOOSE_DISTRIBUTOR_TEMPLATE` (three variables: retailer name, what was asked for, numbered distributors). If several of a retailer's distributors sell the item, the retailer is asked which one and the message is held until the answer (24 hours). The rules are in `src/services/shared_number_service.py`. Messages from numbers that are nobody's retailer are only recorded in `shared_number_messages`; no distributor sees them.
6. To receive messages, run the Kipps poller next to the other workers. `--once` does a single check.

The poller passes each new customer message to the same inbox as the webhook, so duplicates, unknown senders and retries behave the same. The sender must already be a retailer of that distributor. Messages older than `KIPPS_POLL_MAX_AGE_MINUTES` (60) when first seen are stored in `webhook_events` as IGNORED and not acted on, so old chats do not become orders on the first start.

The Kipps agent answers customers itself. Its instructions must tell it never to state prices, stock or order status.

Settings: `QUOTATION_VALIDITY_HOURS`, `QUOTATION_FOLLOWUP_ENABLED`, `QUOTATION_FOLLOWUP_DELAY_MINUTES` (see `.env.example`). A distributor overrides them with `quotation_validity_hours`, `quotation_followup_enabled` and `quotation_followup_delay_minutes` in `PUT /api/v1/notification-settings/`.

### Voice agent (Kipps.AI)

A retailer can also phone the distributor's Kipps.AI voice agent. The agent calls `POST /api/v1/voice/quote` and `POST /api/v1/voice/accept` with the `X-Voice-Key` header (`python -m src.cli voice-key --distributor-id <uuid>`) and reads out the `say` field of the answer. The key decides the distributor and the caller's number the retailer. A quotation made on a call is SENT, gets the WhatsApp follow-up, and accepting it creates a RECEIVED order for staff to confirm. Setup and the agent's instructions: `docs/voice-agent.md`.

### n8n workflow (optional)

With `AUTOMATION_MODE=n8n`, an n8n workflow runs SAVE, ACTION and FOLLOW-UP for one distributor. The AI engine still checks and prices the quotation, then holds it and calls `N8N_WEBHOOK_URL` with the quotation's id. n8n calls back with the `X-Automation-Key` header:

| Endpoint (`/api/v1/automation/quotations/{id}`) | Step |
|---|---|
| `POST /save` | Save the contact, inquiry and quotation in the CMS |
| `POST /send` | Queue the quotation for WhatsApp |
| `GET` | `next`: `WAIT` until `check_again_at`, `FOLLOW_UP` or `DONE` |
| `POST /follow-up` | Send the one reminder, if it is due and still appropriate |

- The backend decides whether a step may run; n8n only decides when to ask. Repeated and parallel calls send nothing twice.
- If n8n does not ask, the job worker sends the quotation after `AUTOMATION_SEND_FALLBACK_SECONDS` (120) and the follow-up `AUTOMATION_FOLLOWUP_FALLBACK_MINUTES` (10) after it was due.
- Quotations made by staff are not part of the workflow.
- Code: `services/automation_service.py`. Design: `docs/n8n-integration-plan.md`. The workflow and its setup are in `workflow/`.

### Local demo without WhatsApp

Set `MESSAGING_PROVIDER=console` (sending is simulated) and `GENERIC_WEBHOOK_SECRET`, start the API, the outbox worker and the job worker, then:

```
.venv/bin/python -m src.cli simulate-inbound --distributor-id <uuid> --from +919811111111 \
    --text "10 peti Coca-Cola 250ml aur 5 peti Thums Up ka rate batao"
```

### Limits

- Kipps.AI documents no webhook that forwards incoming WhatsApp messages, so they are polled. The response shape is undocumented and was taken from a live response; entries that do not match it are skipped with a warning. A signed relay can still post to `POST /api/v1/webhooks/generic/{distributor_id}`.
- The poller covers one agent and one distributor. Images and voice notes go to a person.
- Kipps.AI sends approved templates only. Every complete order or price request is therefore answered with the quotation template (`outbound_message_service.sends_templates_only`), which "haan" accepts. Clarifying questions and other free-text replies are stored as UNSUPPORTED for staff.
- Kipps.AI documents no delivery receipts: SENT means Kipps.AI accepted the message, not that it was read.
- `send-template` does not document the shape of `parameters`. They are sent as `{field name: value}` using the documented template fields; check this with the first live send.
- There is one Kipps key per deployment, so all distributors on it share a workspace, and a shop that buys from two of them has one Kipps contact for both.
- No discount rule exists, so `discount_amount` is always 0.

## Dashboard analytics

These endpoints are read-only and scoped to the caller's distributor,
which comes from the access token. No route accepts a distributor id. All
of them are under `/api/v1/dashboard/` and need `dashboard:read` (owner and
staff). `credit` also needs `credit:read` (owner only). For staff, credit
figures in the other responses are `null`, and credit insights are left out.
Retailer phone numbers and addresses are never returned.

| Endpoint | Query parameters |
|---|---|
| `GET /overview` | `stale_hours` (24) |
| `GET /sales` | `start_date`, `end_date`, `group_by` (`day` / `week` / `month`), `basis` (`booked` / `delivered`), `retailer_id`, `product_id`, `category_id` |
| `GET /orders` | `start_date`, `end_date`, `group_by`, `top` (10), `stale_hours` (24) |
| `GET /retailers` | `start_date`, `end_date`, `top`, `inactive_days` (30), `sort_by` (sales / orders / name / last_order / outstanding), `skip`, `limit` |
| `GET /inventory` | `start_date`, `end_date`, `top`, `slow_moving_days` (30) |
| `GET /credit` | `start_date`, `end_date`, `group_by` (week), `top`, `approaching_pct` (80), `skip`, `limit` |
| `GET /insights` | `type` (repeatable), `window_days` (30), `approval_hours` (24), `clarification_hours` (24), `credit_pct` (80), `skip`, `limit` |

**Dates.** `start_date` and `end_date` are calendar dates in the
distributor's timezone, and both are inclusive. That timezone is the one
in notification settings, defaulting to `Asia/Kolkata`. Without dates, a
request covers the last 30 days.

**Range limits.** A request covers at most 731 days, or 366 with
`group_by=day`. Weeks start on Monday, and each series is zero-filled.

**Errors.** A bad range returns `422` with code `INVALID_DATE_RANGE` or
`DATE_RANGE_TOO_LONG`. A filter id that belongs to another distributor
returns `404`.

**Money and quantities.** Money is a decimal string in INR with 2 places,
computed with PostgreSQL `NUMERIC` and Python `Decimal`. Quantities have 3
places.

### Metric definitions

The code is in `src/services/dashboard/common.py`.

| Term | Order statuses | Notes |
|---|---|---|
| Booked order / booked sales | CONFIRMED, PROCESSING, DISPATCHED, DELIVERED | Value is `orders.total_amount`, dated by when the order was placed. Stock is reserved and the receivable is posted at this point. |
| Delivered sales (`basis=delivered`) | DELIVERED | Dated by delivery. DELIVERED is terminal and `set_status` stamps `updated_at`. |
| Placed orders (volume, `orders_today`) | every status except CANCELLED and REJECTED | |
| Pending confirmation | RECEIVED, NEEDS_CLARIFICATION | |
| Awaiting approval | PENDING_APPROVAL | |
| In progress ("being processed") | CONFIRMED, PROCESSING, DISPATCHED | |
| Requiring attention | NEEDS_CLARIFICATION, PENDING_APPROVAL, and RECEIVED unchanged for `stale_hours` | The statuses don't overlap, so no order is counted twice. |
| Average order value | | Booked value ÷ booked orders, rounded half up. 0 when there are no orders. |

Every figure about money owed comes from the credit ledger, never from
order statuses:

- **Outstanding credit** is the sum of positive retailer balances. Each
  balance is `SUM(signed_amount())` over `credit_ledger`, using the same
  rule as `credit_service`.
- **Advances** are negative balances, reported separately.
- **Overdue** is reported only when payment terms are set. Payments are
  assumed to settle the oldest charges first, so overdue is
  `max(0, balance − CREDIT charges posted within the terms)`.

For inventory:

- **Low stock** means free (available) stock above 0 and at or below the
  product's `low_stock_threshold`. Set the threshold with `PUT
  /api/v1/inventory/{id}/low-stock-threshold`; when it isn't set,
  `LOW_STOCK_DEFAULT_THRESHOLD` (10) applies.
- **Out of stock** means free stock of 0. Active products with no
  inventory row count as out of stock, because order confirmation treats
  them that way.
- **Stock-outs** are rebuilt from the stock ledger: a movement that took
  free stock from above zero to zero.
- **Slow movers** are products with stock on hand and no booked demand in
  `slow_moving_days`. They are listed only once the distributor has that
  much order history.
- **Stock value** is stock valued at `base_price` (the selling price).
  There is no cost valuation, because products have no cost price.

Order **lead times** come from the audit log, since orders don't store
per-status timestamps. Bottleneck ages measure time since the order last
changed.

**Insights** are fixed rules applied to database records; no LLM is
involved (see `src/services/dashboard/insights.py`):

- `FREQUENT_STOCK_OUT`
- `DECLINING_RETAILER`
- `STALE_APPROVAL`
- `HIGH_CREDIT_EXPOSURE`
- `HIGH_DEMAND`
- `CONVERSATION_NEEDS_PERSON`
- `ORDER_NEEDS_CLARIFICATION`

Each insight returns its rule and the numbers behind it. Its `created_at`
is the time of the underlying record, so the same data always produces the
same insights.

### Performance

- **Aggregation stays in PostgreSQL.** Each endpoint runs a few
  aggregate queries with no per-row lookups. Analytics take no row locks,
  so they never block order processing.
- **Time limit.** Each analytics statement is capped by
  `DASHBOARD_STATEMENT_TIMEOUT_MS` (10 s).
- **Measurements.** On 300k orders across 5 tenants (60k for the tenant
  measured), every endpoint answered in 4–200 ms.
- **Indexes.** The one index added, `orders (distributor_id,
  created_at)`, cut 30-day sales from 20 ms to 4 ms. Other candidate
  indexes made no difference and were left out.
- **No caching.** There is no cache layer.

### Known limitations

- **Booked sales are dated by order placement, not confirmation.** An
  order placed late in the day and approved the next morning counts on
  the day it was placed.
- **Stock-out reconstruction scans the stock ledger.** It covers every
  stock movement the tenant has ever had, which took about 150 ms at 200k
  movements and grows linearly. A materialised history would fix this.
- **Overdue amounts are an estimate.** The ledger doesn't link payments
  to orders.
- **Bottleneck ages are approximate for unconfirmed orders.** For
  RECEIVED and NEEDS_CLARIFICATION orders, editing items also resets the
  age.

## Tests

```bash
.venv/bin/python -m pytest tests -q -m "not model_eval"
```

Tests use an isolated database whose name must end in `_test` (see
`tests/conftest.py`). No test calls a real WhatsApp or LLM provider.
