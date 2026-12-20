# n8n integration plan

**Status:** the backend part (section 3) is built and tested, and off by default (`AUTOMATION_MODE=backend`). The n8n workflow (section 5) is built, in `workflow/`, and was run end to end with simulated WhatsApp sending. A run with real WhatsApp templates is still to do.

## 1. Recommendation

n8n runs the visible SAVE → ACTION → FOLLOW-UP sequence. The backend keeps every business rule and is the only system that talks to the database, to Kipps and to the AI model.

```mermaid
sequenceDiagram
    participant R as Retailer
    participant K as Kipps
    participant B as FastAPI backend
    participant N as n8n
    R->>K: "5 packet Tata Salt ka rate batao"
    B->>K: Poll for new messages
    B->>B: Read message, check stock and price, create quotation (DRAFT)
    B->>N: Start workflow (quotation id)
    N->>B: SAVE
    B->>K: Save contact, inquiry and quotation in the CMS
    N->>B: ACTION
    B->>K: Send quotation on WhatsApp
    K->>R: Quotation
    N->>N: Wait until the follow-up is due
    N->>B: Has the retailer answered?
    N->>B: FOLLOW-UP (only if not)
    B->>K: Send reminder on WhatsApp
    R->>K: "haan"
    B->>B: Accept quotation, create order, update CMS
```

### Why the backend receives the message, not n8n

The original diagram was Retailer → Kipps → n8n → FastAPI. Kipps documents no webhook for incoming messages, so in that design n8n would have to poll Kipps itself.

| | Backend receives (recommended) | n8n receives |
|---|---|---|
| Reading messages | Existing poller, tested live | Polling rebuilt in n8n |
| Duplicate, old and invalid messages | Already handled | Rebuilt in n8n, or sent on for the backend to reject |
| Kipps API key | Backend only | Also in n8n. This key can read the WhatsApp access token |
| If n8n is down | Retailer still gets a quotation | Messages are not read |
| What the n8n screen shows | SAVE, ACTION, FOLLOW-UP | The same, plus message intake |

The cost of the recommendation is that message intake is not visible in n8n.

### What stays in the backend

Understanding messages, clarifying questions, stock, price and credit checks, "haan" and rejections, negotiation, handover to staff, approvals, order creation, opt-out and quiet hours. n8n decides only *when* to call the next step.

## 2. What existed before

| Need | Already there |
|---|---|
| Read WhatsApp messages | `kipps_poller` |
| Create a checked, priced quotation | `services/ai/pipeline.py`, `quotation_service.issue_for_draft_in_tx` |
| Send a quotation through Kipps | `quotation_service.queue_in_tx` and the outbox worker |
| Save to the Kipps CMS | `quotation_jobs.sync_contact`, which locks the contact, so parallel calls are safe |
| One follow-up per quotation | `quotation_followups`, unique on `(quotation_id, sequence)` |
| Follow-up checks | `QuotationFollowUpJob` |
| Quotation → order | `AcceptedQuotationConverter` |

What was missing:

1. A login for a machine. Only people could sign in, with 15-minute tokens.
2. A signal that starts n8n.
3. A way to hold the quotation until n8n asks for it to be sent.
4. A way for n8n to request the follow-up.

## 3. Backend changes

No database migration is needed.

### 3.1 Starting the workflow

The pipeline emits a new event, `sales.quotation.ready`, at the point where it would otherwise queue the quotation. An outbox handler turns it into a job, `automation.start_workflow`, which calls the n8n webhook and is retried if that fails.

The existing events do not fit:

- `sales.inquiry.received` fires once per inquiry, on its first message. If that message needed a clarifying question, the event has passed before there is a quotation.
- `sales.quotation.created` also fires for quotations made by staff, and for those whose reply was replaced by a handover to staff. Neither should be sent automatically.

An inquiry that still needs clarification does not start n8n. The backend saves it to the CMS and asks the question, as before.

Two details of holding a quotation:

- If the retailer says "haan" before the held quotation was sent, nothing is accepted, because they have not seen the prices. The quotation is sent at once and needs its own yes.
- The backend's own CMS sync for a held quotation waits until the fallback time, and is skipped if SAVE already ran. Otherwise two slow syncs would delay the start of the workflow.

### 3.2 Endpoints

All are under `/api/v1/automation` and need the service key (section 6). The distributor comes from the key and is never accepted as input. A quotation belonging to another distributor returns 404.

| Endpoint | Stage | What it does |
|---|---|---|
| `POST /quotations/{id}/save` | SAVE | Runs `sync_contact` and waits for the result |
| `POST /quotations/{id}/send` | ACTION | Queues the prepared WhatsApp quotation |
| `GET /quotations/{id}` | FOLLOW-UP | Says what to do next, and when |
| `POST /quotations/{id}/follow-up` | FOLLOW-UP | Sends the reminder if it is still appropriate |

**Trigger: backend → n8n**

```json
{
  "event_id": "4b0e…",
  "event_type": "sales.quotation.ready",
  "quotation_id": "9d1c…",
  "occurred_at": "2026-12-20T10:15:02Z"
}
```

It carries no names, phone numbers or amounts.

**SAVE response**

```json
{ "result": "SAVED", "provider": "kipps", "contact_created": false,
  "inquiry": { "intent": "PRICE_ENQUIRY", "item_count": 2 } }
```

Other result: `SKIPPED` with `reason: CRM_NOT_CONFIGURED`. If Kipps fails: HTTP 502 with an error code.

**ACTION response**

```json
{
  "result": "QUEUED",
  "quotation": {
    "quotation_number": "QTN-000004", "status": "DRAFT", "total_amount": "1040.00",
    "valid_until": "2026-12-21T10:15:02Z",
    "items": [{ "product": "Tata Salt 1kg", "quantity": "5", "unit_price": "28.00", "subtotal": "140.00" }]
  },
  "check_again_at": "2026-12-20T10:15:20Z"
}
```

Values are illustrative. Other results:

- `ALREADY_QUEUED`: an earlier call, the fallback or staff already sent it.
- `SKIPPED`, with a reason: `SUPERSEDED`, `EXPIRED`, `ALREADY_ANSWERED` or `WITH_STAFF`.

Stock and price are checked when the quotation is created, seconds before this call. Before sending, the endpoint checks that the quotation is still current. Stock is checked again when the order is created.

**State response**

```json
{ "next": "WAIT", "reason": "FOLLOW_UP_NOT_DUE", "quotation_status": "SENT",
  "check_again_at": "2026-12-20T12:15:10Z" }
```

| `next` | When |
|---|---|
| `WAIT` | Delivery is not confirmed yet, or the follow-up is not due |
| `FOLLOW_UP` | Due, and the retailer has not answered |
| `DONE` | Answered, expired, delivery failed, follow-up already handled, or follow-ups turned off |

**FOLLOW-UP response**

```json
{ "result": "QUEUED", "reason": null, "check_again_at": null }
```

Other results:

- `ALREADY_QUEUED`: an earlier call or the fallback already sent it.
- `SKIPPED`, with the reason from the existing checks, such as `RETAILER_OPTED_OUT`, `QUOTATION_ACCEPTED` or `CONVERSATION_…`.
- `DEFERRED`, with `check_again_at`, when it is not due yet or it is quiet hours.

### 3.3 Reused code

- **Send** uses the reply the pipeline already stored (`suggested_reply`) and the same delivery key, `ai-reply:{message_id}`. The retailer gets the same text in both modes.
- **Follow-up** moves the body of `QuotationFollowUpJob` into one function, called by both the job and the endpoint. There is one set of rules.

### 3.4 Settings

| Variable | Purpose |
|---|---|
| `AUTOMATION_MODE` | `backend` (default, today's behaviour) or `n8n` |
| `AUTOMATION_DISTRIBUTOR_ID` | Optional: run the workflow for this distributor only. Unset: for all. Each step acts for the distributor of the stored quotation |
| `AUTOMATION_SERVICE_KEY` | n8n → backend secret, at least 32 characters |
| `N8N_WEBHOOK_URL` | Production URL of the workflow's webhook |
| `N8N_WEBHOOK_SECRET` | Backend → n8n secret |
| `N8N_TIMEOUT_SECONDS` | Default 10 |
| `AUTOMATION_SEND_FALLBACK_SECONDS` | Default 120 |
| `AUTOMATION_FOLLOWUP_FALLBACK_MINUTES` | Default 10 |

In `n8n` mode the app refuses to start if any required value is missing. With `AUTOMATION_DISTRIBUTOR_ID`, quotations for other distributors continue in `backend` mode.

## 4. Kipps APIs used

n8n calls none of these. The backend client already implements them all.

| Stage | Kipps API |
|---|---|
| Intake | `GET /integrations/whatsapp-conversation-by-number/?agent=` |
| SAVE | `GET`, `POST /api/v1/contacts/contacts/` and `PATCH …/{id}/` |
| ACTION and FOLLOW-UP | `POST /integrations/external/whatsapp/send-template/` |
| Setup check | `GET /integrations/get-whatsapp-templates/`, `GET …/template-fields/` |

**Not proven yet:** a real template send. `vyapaar_quotation` and `vyapaar_followup` were still waiting for Meta's approval at the last check, and Kipps does not document the format of `parameters`. Test one send before relying on it in the demo.

## 5. n8n workflow

| # | Node | Type | Configuration |
|---|---|---|---|
| 1 | Quotation ready | Webhook | POST, Header Auth, respond immediately |
| 2 | Settings | Edit Fields | API address and quotation id |
| 3 | SAVE: Kipps CMS | HTTP Request | `POST …/save`, timeout 30 s, 2 tries, on error: continue |
| 4 | ACTION: Send quotation | HTTP Request | `POST …/send`, timeout 15 s, 3 tries |
| 5 | Sent? | IF | `result` is `QUEUED` or `ALREADY_QUEUED`; otherwise end |
| 6 | Wait for the retailer | Wait | Until `check_again_at` |
| 7 | Has the retailer answered? | HTTP Request | `GET …/{id}`, timeout 15 s, 3 tries |
| 8 | What next? | Switch | `WAIT` → 6, `FOLLOW_UP` → 9, `DONE` → end |
| 9 | FOLLOW-UP: Send reminder | HTTP Request | `POST …/follow-up`, timeout 15 s, 3 tries |
| 10 | Deferred? | IF | `DEFERRED` → 6, otherwise end |

A second, small workflow uses the **Error Trigger** node to record the failed step and execution link.

- SAVE is allowed 30 s because live CMS saves took 5–13 s. The quotation therefore reaches the retailer that much later than today.
- The loop always ends, because an expired quotation returns `DONE`.
- `check_again_at` is always at least 5 s ahead, so the loop cannot spin.
- n8n stores long waits in its own database, so they survive a restart if its data volume is kept.

**Running it locally:** Docker image `n8nio/n8n:3.6.8`, port 5678 bound to `127.0.0.1`, volume `n8n_data`, `GENERIC_TIMEZONE=Asia/Kolkata`. n8n reaches the API at `http://host.docker.internal:8001`.

The workflow is exported to `workflow/` in the repository. Exports contain credential names and ids but not secret values; check the file before committing it.

## 6. Authentication and security

- **n8n → backend:** `X-Automation-Key` header, stored as an n8n Header Auth credential and compared in constant time. It opens only the four endpoints above. It cannot read customers, change prices, approve anything or create orders.
- **Backend → n8n:** a separate secret in the `X-VyapaarSaathi-Key` header, checked by the Webhook node.
- A forged trigger would gain little: it carries only an id, and the backend rechecks everything.
- n8n has no database access, no Kipps key and no AI key.
- Responses leave out names, phone numbers and message text, because n8n keeps execution data. Turn on execution pruning.
- Keys are not logged. Sends and follow-ups are written to the audit log.
- To change the key, update the environment variable and the n8n credential. A table of hashed keys per distributor is the next step when there is more than one distributor.

## 7. No duplicates

| What could repeat | What prevents it |
|---|---|
| Same WhatsApp message read twice | Existing message id check |
| Workflow started twice | Both runs call the same safe endpoints |
| SAVE called twice | Updates the same contact, under a lock |
| ACTION called twice, or together with the fallback | Quotation lock and one delivery key per message |
| FOLLOW-UP called twice, or together with the fallback | One follow-up row, which leaves `SCHEDULED` only once, under a lock |
| "haan" received twice | Existing acceptance and conversion checks |

n8n needs no memory of its own for this. One limit remains: if Kipps accepts a message and the connection drops before it replies, no design here can tell whether it was sent. The outbox's existing handling of that case is unchanged.

## 8. When something fails

| Failure | Result |
|---|---|
| n8n is down or not reachable | Start job is retried. After 120 s the backend sends the quotation itself |
| Kipps CMS fails during SAVE | Workflow continues to ACTION. The existing sync job saves the contact later |
| Backend is down during a call | n8n retries, then the fallback runs when the backend returns |
| WhatsApp delivery fails | State returns `DONE`, and staff are notified as today |
| Retailer changes the order before ACTION | `SKIPPED: SUPERSEDED`. The new quotation starts its own run |
| n8n stops during the wait | The backend sends the follow-up 10 minutes after it was due |
| Wrong or missing key | 401, the n8n run fails, and the fallback takes over |

The two fallback jobs are written in the same transaction as the quotation and follow-up they protect. They use the same locks, so they do nothing if n8n has already acted.

## 9. Follow-up rules

1. One follow-up per quotation.
2. It is due after the distributor's own delay, or `QUOTATION_FOLLOWUP_DELAY_MINUTES` (120).
3. It is not scheduled if the quotation would expire first.
4. It is skipped if the retailer answered, opted out or is inactive, if a staff member has taken over, or if follow-ups are turned off.
5. It is deferred during quiet hours, 21:00 to 08:00 by default.

n8n applies none of these rules. It asks, waits and calls.

## 10. Tests

Automated, with Kipps and n8n mocked:

- Key missing, wrong or valid; another distributor's quotation returns 404; the key is refused by every other endpoint.
- `backend` mode behaves exactly as now.
- `n8n` mode holds the quotation, starts one workflow and sends once.
- A quotation completed after a clarifying question starts the workflow.
- Staff quotations and handovers to staff do not start it.
- Parallel ACTION calls, parallel FOLLOW-UP calls, and each against its fallback, give one message.
- Every `SKIPPED`, `DEFERRED` and `DONE` reason.
- Fallback sends when n8n never calls.
- No phone number, name or key in responses or logs.

Then by hand: one run in console mode, one with n8n stopped, and one real run on WhatsApp.

## 11. Demo

One conversation shows all three stages. Set the follow-up delay to 1 minute, and record between 08:00 and 21:00 or the follow-up will be deferred.

| Step | On screen |
|---|---|
| Retailer asks for a rate on WhatsApp | Phone |
| **SAVE** turns green | n8n, then the contact with its inquiry in Kipps |
| **ACTION** turns green | n8n, then the quotation on the phone |
| Retailer does not answer | n8n paused on Wait |
| **FOLLOW-UP** turns green | n8n, then the reminder on the phone |
| Retailer replies "haan" | Order in the dashboard, and the contact tagged `order_converted` in Kipps |

Real runs appear in n8n's Executions tab. For live highlighting on the canvas, use the webhook's test URL while recording.

## 12. Build order

1. *Done:* service key, settings and the four endpoints, with tests.
2. *Done:* `sales.quotation.ready`, the start job and the two fallbacks, with tests.
3. *Done:* n8n in Docker, the workflow and its export.
4. *Done:* full run in console mode, including with n8n stopped, the CMS down and a wrong key.
5. After Meta approves the templates: one real send, then the full WhatsApp run.
6. README section and demo recording.

Steps 1 to 4 do not depend on Meta. If the templates are not approved in time, the three stages can still be shown in n8n and Kipps, but the WhatsApp quotation and reminder cannot.

## 13. Decisions for review

| Decision | Recommendation |
|---|---|
| Who receives WhatsApp messages | The backend |
| Order of SAVE and ACTION | SAVE first, as the hackathon describes it, at the cost of 5–13 s |
| If n8n is down | The backend takes over automatically |
| Service key storage | Environment variable now, database table when there is a second distributor |
