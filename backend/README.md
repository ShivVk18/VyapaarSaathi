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

Never commit real secrets. `.env.example` lists every setting with a
safe default or an empty placeholder.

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
| `MESSAGING_PROVIDER` | none | `none` stores messages as NOT_SENT; `kipps` sends through Kipps.AI |

Kipps.AI documents template sends only. With `MESSAGING_PROVIDER=kipps`,
free-text notifications are stored and marked UNSUPPORTED, so staff can
see they were not delivered (see `src/integrations/kipps/adapter.py`).
Kipps.AI documents no delivery-status webhook either.
`notification_service.record_provider_status()` is the hook a future
provider's receipt route would call.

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
