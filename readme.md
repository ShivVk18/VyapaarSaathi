# VyapaarSaathi

**A WhatsApp sales assistant for Indian FMCG distributors, built on Kipps.AI.**

Kirana shops ask their distributor for rates on WhatsApp all day: *"5 packet Tata Salt 1kg ka rate batao"*. Someone has to look up the price, check the stock, type a reply, remember to follow up, and write down the order. Messages get missed, and so do sales.

VyapaarSaathi does that work. It understands the Hinglish message, sends a quotation from the distributor's own prices and stock, records the lead in the Kipps CMS, follows up once if there is no answer, and creates the order when the shop replies *"haan"*. The distributor confirms the order.

Built for the Kipps.AI Developer Hackathon, Season 2 (Sales track, idea #05: Stockist Re-order Agent, FMCG).

| | |
|---|---|
| **Demo video** | **[Watch the demo](https://drive.google.com/file/d/18bvXEzEjHSzmL14CddrbSEJfzkK2fMSK/view?usp=sharing)** |
| **Repository** | https://github.com/ShivVk18/VyapaarSaathi |
| **How we use Kipps.AI** | [Jump to the section](#how-we-use-kippsai) |
| **Workflow** | [Diagrams](#workflow) |

![VyapaarSaathi landing page](docs/images/landing.png)

## SAVE, ACTION, FOLLOW-UP

| Step | What happens |
|---|---|
| **SAVE** | The shop, what it asked for and its quotation are saved to its contact in the **Kipps CMS** |
| **ACTION** | Products are matched, stock and prices checked, and a quotation is sent through the **Kipps WhatsApp agent** |
| **FOLLOW-UP** | If there is no answer, one reminder is sent. Not after a reply or an opt-out, and not during quiet hours |
| **Result** | *"haan"* turns the quotation into an order, and the Kipps contact is tagged `order_converted` |

An example conversation:

> **Shop:** 4 carton Maggi aur 4 Tata Salt ka rate batao
>
> **Kipps agent (instantly):** Aapki request mil gayi hai, quotation 1 minute mein aa raha hai.
>
> **VyapaarSaathi (template):** Namaste Gupta Kirana Store, aapki quotation QTN-000025: 4 carton Maggi Masala Noodles Carton, 4 packet Tata Salt 1kg. Total ₹2,416. 24-12-2026 05:23 PM tak valid hai. Order karne ke liye 'haan' likhein.
>
> *(no reply)*
>
> **VyapaarSaathi (follow-up template):** a reminder about QTN-000025
>
> **Shop:** haan
>
> *(the order appears on the dashboard; the owner confirms it)*
>
> **VyapaarSaathi (template):** Namaste Gupta Kirana Store, aapka order ORD-000012 confirm ho gaya hai. Dhanyavaad!

The same flow runs in English and in Hindi (Devanagari), in the retailer's own language.

The real chat from a live test on the demo number (quotation, "haan", confirmation by the distributor):

<img src="docs/images/whatsapp-flow.png" alt="Live WhatsApp chat: price request, instant acknowledgement, quotation QTN-000029, haan, order ORD-000024 confirmed" width="720">

## How it works

<a id="workflow"></a>

### Architecture

```mermaid
flowchart LR
    R[Retailer on WhatsApp] <--> K[Kipps.AI WhatsApp agent]
    K -- instant acknowledgement --> R
    K -- new messages, read every 2 s --> B[VyapaarSaathi backend]
    B -- approved templates: quotation, follow-up, confirmation --> K
    B -- contact, custom fields, tags --> C[Kipps.AI CMS]
    B <--> P[(PostgreSQL)]
    D[Distributor dashboard] <--> B
    B -. optional .-> N[n8n workflow]
    N -. save, send, follow up .-> B
```

### One re-order, step by step

```mermaid
sequenceDiagram
    autonumber
    actor Shop as Kirana shop
    participant K as Kipps.AI (WhatsApp + CMS)
    participant B as VyapaarSaathi backend
    actor Owner as Distributor (dashboard)

    Shop->>K: "4 carton Maggi aur 4 Tata Salt ka rate batao"
    K-->>Shop: "Aapki request mil gayi hai..." (Kipps agent)
    B->>K: read new messages
    B->>B: match products, check stock, price and credit
    B->>K: send quotation template, update CMS contact (quotation_sent)
    K-->>Shop: Quotation QTN-000025, total, valid till
    Note over B: no reply in time
    B->>K: send follow-up template
    K-->>Shop: reminder
    Shop->>K: "haan"
    B->>K: read "haan"
    B->>B: quotation becomes order ORD-000012 (Received)
    B->>K: CMS tag order_converted
    Owner->>B: Confirm (one-step approval if over the credit limit)
    B->>B: reserve stock, record credit
    B->>K: send order-confirmed template
    K-->>Shop: "aapka order ORD-000012 confirm ho gaya hai"
```

1. The backend reads new customer messages from the Kipps WhatsApp agent.
2. It works out the products and quantities. If something is unclear, it prepares a question instead of guessing.
3. It checks stock and the shop's own price, and creates the quotation.
4. It sends the quotation as an approved WhatsApp template, saves the lead to the Kipps CMS and schedules the follow-up. (An optional n8n workflow can run these steps instead.)
5. *"haan"* creates the order. Staff confirm it in the dashboard, which reserves the stock.

**n8n decides when a step runs. The backend decides whether it may.** Prices, stock, credit, opt-outs and duplicate checks all stay in the backend. If n8n is down, the backend sends the quotation and the reminder itself.

## How we use Kipps.AI

| Kipps feature | What we use it for | Kipps API |
|---|---|---|
| **WhatsApp agent** | Receives customers' messages on the distributor's number | `GET /integrations/whatsapp-conversation-by-number/` |
| **WhatsApp templates** | Sends the quotation and the reminder | `GET /integrations/external/whatsapp/template-fields/`<br>`POST /integrations/whatsapp-agent/send-template/` |
| **CMS contacts** | One contact for each shop, found by phone number | `GET`, `POST /api/v1/contacts/contacts/`<br>`GET`, `PATCH /api/v1/contacts/contacts/{id}/` |
| **CMS custom fields** | Last inquiry, quotation number, total, status, follow-up and order number | `GET`, `POST /api/v1/contacts/custom-fields/` |
| **AI agent and knowledge base** | Replies instantly ("request received") while the backend prepares the quotation; the product list is its knowledge base | Configured in the Kipps dashboard |
| **CMS tags** | Sales stage: `sales_inquiry`, `quotation_sent`, `quotation_accepted`, `quotation_rejected`, `quotation_expired`, `order_converted` | `GET`, `POST /api/v1/contacts/tags/` |

So the distributor can open Kipps and see where every shop stands, for example:

```
vs_last_inquiry       5 packet Tata Salt 1kg
vs_quotation_number   QTN-000004
vs_quotation_total    140.00
vs_quotation_status   CONVERTED
vs_followup_status    SENT
vs_order_number       ORD-000013
tags                  sales_inquiry, order_converted
```

Approved templates on the live number (Hinglish, English and Hindi): `vyapaar_quotation`, `vyapaar_quotation_en`, `vyapaar_quotation_hi`, `vyapaar_followup`, `vyapaar_order_confirmed_hinglish`, `vyapaar_order_confirmed_en`, `vyapaar_order_confirmed_hi` and `vyapaar_payment_reminder`. The retailer's preferred language picks the template.

The Kipps agent replies to customers itself only with an acknowledgement. Its instructions tell it never to state prices, stock or order status: those come only from the backend.

The Kipps code is in [`backend/src/integrations/kipps/`](backend/src/integrations/kipps/).

## Built to be trusted with orders

- **Prices never come from the AI or the customer.** They are read from the database. *"Rate kam karo"* goes to a person.
- **No duplicates.** Repeated or simultaneous requests still give one quotation, one reminder and one order.
- **People stay in charge.** Staff confirm every order, and orders above a shop's credit limit need approval.
- **Distributors are separated.** Every record belongs to one distributor, and access is checked on the server. A message belongs to the distributor whose WhatsApp agent received it, so one shop can buy from two distributors.
- **Works without an LLM.** A rule engine handles Hinglish orders by default. An OpenAI-compatible or Ollama model is optional, and its output is checked before use.

## What is in this repository

| Folder | Contents |
|---|---|
| [`backend/`](backend/) | FastAPI, SQLModel and PostgreSQL: API, AI order engine, Kipps integration and workers |
| [`dashboard/`](dashboard/) | Next.js dashboard: orders, approvals, retailers, products, inventory, conversations, credit and analytics |
| [`workflow/`](workflow/) | The n8n workflow and its one-command setup |
| [`docs/`](docs/) | Design of the n8n integration, and how accounts and WhatsApp numbers are linked |

## Run it

You need Docker, [uv](https://docs.astral.sh/uv/) and Node.js 20.9 or later. A Kipps account is not needed to try it: messages can be simulated.

### 1. Backend

```bash
cd backend
docker compose up -d --wait postgres
uv sync --no-install-project
cp .env.example .env
```

In `backend/.env`, fill in `JWT_SECRET_KEY` and `GENERIC_WEBHOOK_SECRET` (generate each with `python3 -c "import secrets; print(secrets.token_urlsafe(64))"`) and set `MESSAGING_PROVIDER=console` to try it without Kipps. For real WhatsApp, set `MESSAGING_PROVIDER=kipps`, `CRM_PROVIDER=kipps`, `KIPPS_API_KEY` and the two `KIPPS_*` ids; the template names are already filled in.

`console` only simulates sending. Create the tables with `.venv/bin/alembic upgrade head`.

Start each of these in its own terminal, in `backend/`:

```bash
.venv/bin/uvicorn src.main:app --port 8001
.venv/bin/python -m src.workers.outbox_worker
.venv/bin/python -m src.workers.job_worker
.venv/bin/python -m src.webhooks.worker
.venv/bin/python -m src.workers.kipps_poller   # only with a connected Kipps number
```

### 2. Dashboard and a distributor account

```bash
cd dashboard
cp .env.example .env.local      # set API_BASE_URL=http://localhost:8001/api/v1
npm install
npm run dev                     # http://localhost:3000
```

Open http://localhost:3000/signup and create an account. A seven-step setup then asks for the business profile, order settings, products, stock, retailers and WhatsApp. Or fill the new account with demo data, including the shop and product used below:

```bash
API_BASE_URL=http://localhost:8001/api/v1 DEMO_EMAIL=<your email> DEMO_PASSWORD=<your password> \
  node scripts/seed-demo.mjs
```

### 3. Send a message

`whatsapp-channels` lists every distributor with its id. People never need this id; only the simulator does.

```bash
cd backend
.venv/bin/python -m src.cli whatsapp-channels
.venv/bin/python -m src.cli simulate-inbound --base-url http://localhost:8001 \
  --distributor-id <distributor_id> --from +919876500001 --text "5 packet Tata Salt 1kg ka rate batao"
```

Open **Conversations** in the dashboard to see the quotation. Send `haan` the same way, and the order appears under **Orders**.

### 4. Add n8n

Set the values under "n8n workflow" in `backend/.env`, restart the backend programs and run:

```bash
cd workflow && ./setup.sh       # http://localhost:5678
```

See [workflow/README.md](workflow/README.md).

### 5. Connect Kipps and real WhatsApp

Connect a WhatsApp number to a Kipps agent, create the two message templates, add the `KIPPS_*` settings, link the agent to the distributor, and run the Kipps poller. Every step is in [Connecting Kipps.AI](backend/README.md#connecting-kippsai).

## Tests

```bash
cd backend
.venv/bin/python -m pytest tests -q -m "not model_eval"
```

More than 1,000 tests cover the sales flow, the n8n API, duplicate and simultaneous requests, permissions and failures of Kipps or n8n. They use stand-ins and never contact Kipps or WhatsApp.

## Current limits

- **Tested live (23 Dec 2026, on a real WhatsApp number):** receiving messages through Kipps; the quotation, follow-up and order-confirmed templates in Hinglish, English and Hindi; "haan" turning a quotation into an order; staff approval and confirmation; Kipps contact tags and fields; the voice agent endpoints. The n8n workflow was tested live earlier and is optional.
- **Voice:** the voice endpoints (`/api/v1/voice/quote` and `/voice/accept`) were tested live over a public HTTPS address: they price an order for the caller's shop, check stock, issue a quotation and turn the caller's "haan" into an order for staff approval. Connecting a Kipps.AI voice agent to them is still in progress: in our test calls the agent did not call its API functions. Setup: [docs/voice-agent.md](docs/voice-agent.md).
- Kipps documents no webhook for incoming messages, so the backend checks for new ones (every 2 seconds in the demo). A quotation reaches the shop about 5 to 8 seconds after Kipps receives the message; most of that is Kipps' API.
- **Kipps sends only approved templates through its API; it documents no way to send free text.** So every complete order or price request is answered with the quotation template, and the retailer's "haan" places the order. Replies that are not templates do not reach WhatsApp: questions about an unclear or unknown product, stock shortages, requests for a lower rate (handed to a person), and acknowledgements such as "order cancelled". They are stored in the conversation on the dashboard, and staff answer them from the Kipps inbox. A repeat of a recent order is quoted again instead of asking "send it again?". A help template for unclear messages is already in the code (`KIPPS_HELP_TEMPLATE`) and starts working once Meta approves it.
- A distributor can sign up alone, but an administrator links its WhatsApp number, because Kipps has no API for a distributor to prove it owns an agent. Email addresses and phone numbers are not verified, and there is no password reset by email yet.
- The shop must already be a registered retailer. Other numbers are listed in Settings, so the distributor can add them. Voice notes and images go to a person.
- Quotations appear in the conversation, the API and Kipps, but have no page of their own in the dashboard yet.

## Kipps.AI limitations we worked around

| Limitation | How VyapaarSaathi handles it |
|---|---|
| The API sends only Meta-approved templates, no free text | Every complete order or price request is answered with the quotation template; other replies go to staff in the Kipps inbox |
| Templates are approved per WhatsApp number | Our first number did not complete verification, so we moved to a new number and created and approved all templates again from the start. The help, "order received" and "team will contact you" templates are designed and waiting for approval |
| No webhook for incoming messages | A poller reads new messages every 2 seconds, idempotently, so nothing is processed twice |
| Sending takes 3 to 5 seconds per message | One API call per message; the Kipps agent's instant acknowledgement covers the wait |
| The documented `external/whatsapp/send-template` endpoint rejects API keys | We use `POST /integrations/whatsapp-agent/send-template/` |
| Kipps' own AI agent replies too, and shows "Oops! Something went wrong" when it fails | It only acknowledges; it can be switched off with Manual Reply without affecting our flow |
| No knowledge base API | The product list is uploaded in the Kipps dashboard |
| Voice agent functions did not reach our API in testing | The voice endpoints work and are tested; connecting the Kipps voice agent is future work |

## What is next

- Kipps webhooks instead of polling, about 2 seconds faster per message
- Free-text replies when Kipps supports them, so clarifications reach WhatsApp directly
- Ordering by phone through the voice endpoints that are already built
- Syncing the product list to the Kipps knowledge base automatically
- Testing payment reminders live (built, with the approved `vyapaar_payment_reminder` template, but not yet tried on WhatsApp)

## More documentation

- [Backend: processes, quotations, Kipps setup, analytics](backend/README.md)
- [Dashboard](dashboard/README.md)
- [Accounts, setup and WhatsApp links](docs/onboarding.md)
- [n8n workflow](workflow/README.md) and its [design](docs/n8n-integration-plan.md)
- [AI evaluation](backend/evaluation/README.md)
- [Demo video script and manual tests](docs/demo-video-and-testing.md)
- [Voice agent](docs/voice-agent.md)
