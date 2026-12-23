# VyapaarSaathi

**A WhatsApp sales assistant for Indian FMCG distributors, built on Kipps.AI.**

Kirana shops ask their distributor for rates on WhatsApp all day: *"5 packet Tata Salt 1kg ka rate batao"*. Someone has to look up the price, check the stock, type a reply, remember to follow up, and write down the order. Messages get missed, and so do sales.

VyapaarSaathi does that work. It understands the Hinglish message, sends a quotation from the distributor's own prices and stock, records the lead in the Kipps CMS, follows up once if there is no answer, and creates the order when the shop replies *"haan"*. The distributor confirms the order.

Built for the Kipps.AI Developer Hackathon, Season 2.

## SAVE, ACTION, FOLLOW-UP

| Step | What happens |
|---|---|
| **SAVE** | The shop, what it asked for and its quotation are saved to its contact in the **Kipps CMS** |
| **ACTION** | Products are matched, stock and prices checked, and a quotation is sent through the **Kipps WhatsApp agent** |
| **FOLLOW-UP** | If there is no answer, one reminder is sent. Not after a reply or an opt-out, and not during quiet hours |
| **Result** | *"haan"* turns the quotation into an order, and the Kipps contact is tagged `order_converted` |

An example conversation:

> **Shop:** 5 packet Tata Salt 1kg ka rate batao
>
> **VyapaarSaathi:** Aapki quotation QTN-000004:
> 1\. Tata Salt 1kg — 5 packet x ₹28 = ₹140
> Total: ₹140
> Ye rate 21-12-2026 01:02 PM tak valid hai.
> Order karne ke liye 'haan' likhein.
>
> **Shop:** haan
>
> **VyapaarSaathi:** Dhanyavaad! Aapka order approval ke liye bhej diya gaya hai.

## How it works

```mermaid
flowchart LR
    R[Retailer on WhatsApp] <--> K[Kipps WhatsApp agent]
    K -- new messages --> B[VyapaarSaathi backend]
    B -- quotation and reminder --> K
    B -- contact, inquiry, status, tags --> C[Kipps CMS]
    B -- quotation ready --> N[n8n workflow]
    N -- save, send, follow up --> B
    B <--> P[(PostgreSQL)]
    D[Distributor dashboard] <--> B
```

1. The backend reads new customer messages from the Kipps WhatsApp agent.
2. It works out the products and quantities. If something is unclear, it prepares a question instead of guessing.
3. It checks stock and the shop's own price, and creates the quotation.
4. It starts the n8n workflow, which runs SAVE, ACTION, the wait and FOLLOW-UP by calling the backend.
5. *"haan"* creates the order. Staff confirm it in the dashboard, which reserves the stock.

**n8n decides when a step runs. The backend decides whether it may.** Prices, stock, credit, opt-outs and duplicate checks all stay in the backend. If n8n is down, the backend sends the quotation and the reminder itself.

## How we use Kipps.AI

| Kipps feature | What we use it for | Kipps API |
|---|---|---|
| **WhatsApp agent** | Receives customers' messages on the distributor's number | `GET /integrations/whatsapp-conversation-by-number/` |
| **WhatsApp templates** | Sends the quotation and the reminder | `GET /integrations/external/whatsapp/template-fields/`<br>`POST /integrations/whatsapp-agent/send-template/` |
| **CMS contacts** | One contact for each shop, found by phone number | `GET`, `POST /api/v1/contacts/contacts/`<br>`GET`, `PATCH /api/v1/contacts/contacts/{id}/` |
| **CMS custom fields** | Last inquiry, quotation number, total, status, follow-up and order number | `GET`, `POST /api/v1/contacts/custom-fields/` |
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

The Kipps agent can also reply to customers itself. Its instructions tell it never to state prices, stock or order status: those come only from the backend.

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

Set these in `backend/.env`. Generate each secret with `python3 -c "import secrets; print(secrets.token_urlsafe(64))"`.

```
DATABASE_URL=postgresql+psycopg://vyapaar_user:local_dev_password@localhost:5433/vyapaar_db
JWT_SECRET_KEY=<a secret>
GENERIC_WEBHOOK_SECRET=<another secret>
MESSAGING_PROVIDER=console
```

`console` only simulates sending. Create the tables with `.venv/bin/alembic upgrade head`.

Start each of these in its own terminal, in `backend/`:

```bash
.venv/bin/uvicorn src.main:app --port 8001
.venv/bin/python -m src.workers.outbox_worker
.venv/bin/python -m src.workers.job_worker
.venv/bin/python -m src.webhooks.worker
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

More than 900 tests cover the sales flow, the n8n API, duplicate and simultaneous requests, permissions and failures of Kipps or n8n. They use stand-ins and never contact Kipps or WhatsApp.

## Current limits

- **Tested live (23 Dec 2026, on a real WhatsApp number):** receiving messages through Kipps; the quotation, follow-up and order-confirmed templates in Hinglish, English and Hindi; "haan" turning a quotation into an order; staff approval and confirmation; Kipps contact tags and fields; the voice agent endpoints. The n8n workflow was tested live earlier and is optional.
- **Voice:** the voice endpoints (`/api/v1/voice/quote` and `/voice/accept`) were tested live over a public HTTPS address: they price an order for the caller's shop, check stock, issue a quotation and turn the caller's "haan" into an order for staff approval. Connecting a Kipps.AI voice agent to them is still in progress: in our test calls the agent did not call its API functions. Setup: [docs/voice-agent.md](docs/voice-agent.md).
- Kipps documents no webhook for incoming messages, so the backend checks for new ones every 5 seconds.
- **Kipps sends only approved templates through its API; it documents no way to send free text.** So every complete order or price request is answered with the quotation template, and the retailer's "haan" places the order. Replies that are not templates do not reach WhatsApp: questions about an unclear or unknown product, stock shortages, requests for a lower rate (handed to a person), and acknowledgements such as "order cancelled". They are stored in the conversation on the dashboard, and staff answer them from the Kipps inbox. A generic approved template carrying the reply text would close this gap.
- A distributor can sign up alone, but an administrator links its WhatsApp number, because Kipps has no API for a distributor to prove it owns an agent. Email addresses and phone numbers are not verified, and there is no password reset by email yet.
- The shop must already be a registered retailer. Other numbers are listed in Settings, so the distributor can add them. Voice notes and images go to a person.
- Quotations appear in the conversation, the API and Kipps, but have no page of their own in the dashboard yet.

## More documentation

- [Backend: processes, quotations, Kipps setup, analytics](backend/README.md)
- [Dashboard](dashboard/README.md)
- [Accounts, setup and WhatsApp links](docs/onboarding.md)
- [n8n workflow](workflow/README.md) and its [design](docs/n8n-integration-plan.md)
- [AI evaluation](backend/evaluation/README.md)
