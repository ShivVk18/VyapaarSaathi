# VyapaarSaathi: demo video script and test guide

For recording the hackathon video (under 5 minutes) and for testing the whole flow by hand.

---

## Part 1: Before you record (10 minutes)

### 1.1 Everything must be running

| What | Check |
|---|---|
| Postgres (Docker) | `docker ps` shows `vyapaar-postgres` |
| API on port 8001 | http://localhost:8001/health shows `ok` |
| Outbox worker, job worker, Kipps poller | running in the background |
| Dashboard | http://localhost:3000 (log in as `owner@demo.local`) |
| Tunnel (only for the voice part) | `https://lodging-hydrogen-advisor-generates.trycloudflare.com/health` shows `ok` |

If anything was restarted, ask Claude to start it again. The tunnel URL changes on every restart.

### 1.2 Kipps settings

- WhatsApp number ending 2593: **Manual Reply ON**, so Kipps' own agent does not answer "Oops! Something went wrong".
- Contacts page open in a browser tab (for the CMS part).

### 1.3 Make the follow-up come quickly (recording only)

The follow-up normally comes 2 hours after the quotation. For the video, add this line to `backend/.env` and restart the API and workers:

```
QUOTATION_FOLLOWUP_DELAY_MINUTES=1
```

Remove the line after recording.

### 1.4 Clean starting state

- No open quotation for your test retailer: on the dashboard, nothing in "sent" for "Shivansh (Test)". If there is one, send `cancel karo` on WhatsApp first.
- Retailer language: default (Hinglish).
- Phone screen mirrored or recorded (macOS: QuickTime → New Movie Recording → choose the iPhone; or WhatsApp Web).

### 1.5 Screens to have open

1. WhatsApp (phone mirror or WhatsApp Web) for the retailer side.
2. Dashboard: Conversations, Orders, Approvals.
3. Kipps: Contacts → your contact.
4. Terminal for the voice part (font size large).

---

## Part 2: Video script (about 4 minutes 30 seconds)

Speak slowly. **[Screen]** is what to show; the quoted lines are what to say.

### 0:00–0:25 The problem

**[Screen]** Title slide or the dashboard home.

> "In India, small shops order stock from FMCG distributors over WhatsApp: '2 carton Maggi bhejo, rate kya hai?'. Someone at the distributor reads every message, checks prices and stock, types a quotation, and follows up by hand. Orders get lost and replies are slow.
> VyapaarSaathi is a re-order agent for distributors, built on Kipps.AI's WhatsApp agent and CMS."

### 0:25–0:50 How it works

**[Screen]** README architecture diagram, or say it over the dashboard.

> "A retailer writes on WhatsApp to the distributor's Kipps number. Our backend reads the message from Kipps, understands the order, matches the products, prices them for this shop, and checks stock and credit. It answers with an approved WhatsApp template, saves the retailer as a Kipps contact with tags and fields, and follows up automatically."

### 0:50–1:40 SAVE and ACTION: a quotation in seconds

**[Screen]** WhatsApp. Type and send:

```
3 carton Maggi aur 4 Tata Salt ka rate batao
```

> "The shopkeeper asks for a rate in Hinglish, the way they normally write."

**[Screen]** Wait for the quotation template (about 10 seconds).

> "Within seconds a quotation arrives: each item with this shop's price, the total, a quotation number and how long it is valid. The price comes from the distributor's database, never from the AI's imagination."

**[Screen]** Kipps → Contacts → the contact. Show tags (`sales_inquiry`, `quotation_sent`) and the `vs_` fields.

> "At the same time the retailer is saved in Kipps CMS: tags show the stage, and custom fields hold the last inquiry, the quotation number, its total and status."

### 1:40–2:10 FOLLOW-UP: a reminder without anyone typing

**[Screen]** Wait about 1 minute (with the setting from 1.3). Show the follow-up template on WhatsApp.

> "If the shop does not answer, VyapaarSaathi follows up by itself: a reminder with the quotation, the total and the deadline. In production this is two hours later; I've shortened it for the demo."

### 2:10–2:50 The shop says "haan" and the stage changes

**[Screen]** WhatsApp. Send:

```
haan
```

**[Screen]** Dashboard → Orders: the new order appears, waiting for approval.

> "The shopkeeper just says 'haan'. The quotation becomes an order at the quoted prices. This shop is over its credit limit, so the order waits for staff approval: the AI never commits the distributor's money by itself."

**[Screen]** Kipps contact again: tag is now `order_converted`, field `vs_order_number` is set.

> "In Kipps the contact moves to the next stage: 'order converted', with the order number."

### 2:50–3:20 Staff confirm, and the retailer is told

**[Screen]** Dashboard → Approvals → Approve (this confirms the order). Then WhatsApp: the order-confirmed template.

> "The distributor approves and confirms with one click, and the retailer gets a confirmation on WhatsApp. That's the second automatic message after the quotation reminder."

### 3:20–3:45 Any language

**[Screen]** Dashboard → Retailers → Shivansh (Test) → language English. Then WhatsApp:

```
Please send the price for 2 cartons Maggi and 3 Tata Salt
```

**[Screen]** The English quotation template.

> "Each shop gets messages in its own language: Hinglish, Hindi or English."

(Set the language back to default afterwards.)

### 3:45–4:10 Voice (bonus)

**[Screen]** Terminal. Run the command from Part 4 (price), then the accept command.

> "For shops that prefer to call, a Kipps voice agent can use the same backend. It sends what the caller said; we answer with a sentence to read aloud, with prices and a quotation number. When the caller says 'haan', the order lands on the dashboard, the same as WhatsApp."

### 4:10–4:30 Closing

**[Screen]** Dashboard → Orders (the orders created during the video), then Analytics.

> "Inquiry, quotation, follow-up, order: automatic, in the shop's language, with a person approving what matters. Built on Kipps.AI WhatsApp and CMS, with more than a thousand tests. Thank you."

### Tips

- Use exact product names (Maggi, Yippee, Tata Salt, Red Label Tea, Bru Coffee, Lifebuoy Soap). An unclear name makes the system ask a question, and questions cannot be sent through Kipps' API (they appear on the dashboard).
- Send "haan" only once.
- If a template is slow, cut the waiting time in editing.

---

## Part 3: Testing by hand

Send each message from the test retailer's phone (number ending 6583) to the WhatsApp number ending 2593. Wait for the result before the next step.

"No WhatsApp reply" is expected wherever it says so: Kipps' API only sends approved templates, so those answers are stored on the dashboard for staff.

### Test 1: Price request → quotation → order → confirmation

| Step | Do | Expect |
|---|---|---|
| 1 | Send `3 carton Maggi aur 4 Tata Salt ka rate batao` | WhatsApp: quotation template, total ₹1,840 |
| 2 | Kipps → Contacts | Tags `sales_inquiry`, `quotation_sent`; fields `vs_quotation_number`, `vs_quotation_total` |
| 3 | Send `haan` | No WhatsApp reply. Dashboard → Orders: new order, waiting for approval |
| 4 | Dashboard → Approvals → Approve (confirms the order) | WhatsApp: "aapka order … confirm ho gaya" |
| 5 | Kipps → Contacts | Tag `order_converted`, field `vs_order_number` |

### Test 2: Direct order → quotation → follow-up → no

| Step | Do | Expect |
|---|---|---|
| 1 | Send `2 carton Yippee aur 1 Red Label Tea bhejo` | WhatsApp: quotation template (a direct order is quoted too) |
| 2 | Wait for the follow-up (2 hours, or 1 minute with the setting from 1.3) | WhatsApp: follow-up template |
| 3 | Send `nahi chahiye` | No reply. Dashboard: quotation rejected |

### Test 3: Changing an order, and expiry

| Step | Do | Expect |
|---|---|---|
| 1 | Send `2 carton Maggi ka rate batao` | Quotation template |
| 2 | Send `aur 2 Lifebuoy Soap bhi add karo` | A new quotation with both items; the old one is replaced |
| 3 | `cancel karo` | No reply. Quotation rejected |

Expiry ("haan" after the validity has passed gives a fresh quotation) needs the quotation to expire, which takes 24 hours. It is covered by the automated tests.

### Test 4: Cases that go to staff

No WhatsApp reply for these; check the conversation on the dashboard.

| Send | Dashboard shows |
|---|---|
| `3 carton noodles ka rate batao` | Question: Maggi or Yippee? Then send `Maggi wala`: a quotation arrives on WhatsApp |
| `cancel karo` | Cleared |
| `5 packet Parle-G bhejo` | "Parle G hamari list mein nahi mila" |
| `cancel karo` | Cleared |
| `500 carton Maggi ka rate batao` | "Sirf … available hain" |
| `cancel karo` | Cleared |
| `rate thoda kam karo` (while a quotation is open) | Handed to a person. The AI stays silent until staff click "Resume AI" |

### Test 5: English and Hindi

| Step | Do | Expect |
|---|---|---|
| 1 | Dashboard → Retailers → Shivansh (Test) → language English | |
| 2 | Send `Please send the price for 2 cartons Maggi and 3 Tata Salt` | English quotation template |
| 3 | Send `yes`, then approve on the dashboard | English "your order … is confirmed" |
| 4 | Language Hindi; send `2 carton Maggi ka rate batao`, `haan`, confirm | Hindi templates (confirmation in Devanagari) |
| 5 | Language back to default | |

### Test 6: Automated tests

```
cd backend
.venv/bin/python -m pytest -q -m "not model_eval"
```

Expect: about 1,025 passed. They use stand-ins and never contact Kipps or WhatsApp.

---

## Part 4: Voice commands

The key is in `~/.vyapaar-voice-key`, so it does not appear on screen. If the tunnel was restarted, replace the address.

Price (what the voice agent sends after the caller speaks):

```bash
curl -s https://lodging-hydrogen-advisor-generates.trycloudflare.com/api/v1/voice/quote \
  -H @"$HOME/.vyapaar-voice-key" -H "Content-Type: application/json" \
  -d '{"phone": "9876500001", "order": "2 carton Maggi aur 3 Tata Salt"}' | jq
```

Expect `"status": "QUOTED"` and a `say` sentence with the total and a quotation number.

Place the order (use the `quotation_number` from the answer above):

```bash
curl -s https://lodging-hydrogen-advisor-generates.trycloudflare.com/api/v1/voice/accept \
  -H @"$HOME/.vyapaar-voice-key" -H "Content-Type: application/json" \
  -d '{"phone": "9876500001", "quotation_number": "QTN-0000XX"}' | jq
```

Expect `"status": "ACCEPTED"`, and the order on the dashboard for "Gupta Kirana Store".

Without the key the server refuses (prints `401`):

```bash
curl -s -o /dev/null -w "%{http_code}\n" https://lodging-hydrogen-advisor-generates.trycloudflare.com/api/v1/voice/quote \
  -H "Content-Type: application/json" -d '{"phone": "9876500001", "order": "2 carton Maggi"}'
```

---

## Part 5: How the video covers the hackathon checklist

| Requirement | Where in the video |
|---|---|
| Kipps WhatsApp agent + Kipps CMS | Whole flow; Kipps contact at 1:40 and 2:50 |
| SAVE | Contact created and updated in Kipps (1:40) |
| ACTION | Quotation sent as a WhatsApp template (0:50) |
| FOLLOW-UP | Quotation reminder (1:40) and order confirmation (2:50) |
| Contact with tags and fields | Kipps contact (1:40, 2:50) |
| AI action | Understanding the Hinglish order and matching products (0:50) |
| Stage change | `quotation_sent` → `order_converted` (2:50) |
| Voice (bonus) | Voice endpoints (3:45) |

---

## Part 6: Live demo for the judges (about 6 minutes + questions)

A live demo differs from the video: things can be slow, and the judges ask questions. Keep the flow short, talk while you wait, and have a backup.

### 6.1 Thirty minutes before

1. Everything running (Part 1.1). Send one test message and check that the quotation arrives.
2. Kipps Manual Reply **ON** on the number ending 2593.
3. Follow-up delay 1 minute (Part 1.3).
4. No open quotation for "Shivansh (Test)" (send `cancel karo` if needed).
5. Browser tabs in this order: Dashboard → Orders; Dashboard → Approvals; Kipps → Contacts → your contact; Terminal with the voice command typed but not run.
6. Phone screen shared (WhatsApp Web is easiest to show).
7. **Backup:** the recorded video, ready to play, in case WhatsApp or Kipps is slow.

### 6.2 Script

**1. Hook (30 s)**

> "Every day, thousands of kirana shops order stock from distributors over WhatsApp, in Hinglish: '3 carton Maggi aur 4 Tata Salt ka rate batao'. A person at the distributor answers each one by hand: looks up the price, checks stock, types a quotation, chases the shop for an answer. VyapaarSaathi automates that, on Kipps.AI's WhatsApp agent and CMS."

**2. Live quotation (1 min 15 s)**

Send from WhatsApp Web:

```
3 carton Maggi aur 4 Tata Salt ka rate batao
```

While waiting (about 10 seconds), say:

> "The message goes to the distributor's Kipps WhatsApp number. Our backend picks it up from Kipps, understands the order, matches 'Maggi' to the catalog, takes this shop's price from the database, checks stock and the shop's credit, and sends an approved WhatsApp template."

When it arrives:

> "Items, this shop's prices, total, a quotation number and the validity. No number in it comes from a language model."

**3. Kipps CMS: SAVE (45 s)**

Open the Kipps contact, refresh.

> "The shop is saved in Kipps CMS. Tags show where it is in the sales funnel, and our fields hold the last inquiry, the quotation and its status. The distributor's sales team sees the same data in Kipps."

**4. FOLLOW-UP (1 min)**

By now about a minute has passed: show the follow-up on WhatsApp.

> "If the shop doesn't answer, it follows up by itself. In production that is after two hours; I've set it to one minute for this demo."

**5. "haan" → order → stage change (1 min)**

Send:

```
haan
```

Show Dashboard → Orders (refresh), then the Kipps contact.

> "The shopkeeper says 'haan'. The quotation becomes an order at the quoted prices. This shop is over its credit limit, so it waits for approval: the AI never commits the distributor's money by itself. In Kipps the contact has moved to 'order converted'."

**6. Approve → confirmation (45 s)**

Approvals → Approve (approving confirms the order). Show WhatsApp.

> "One click by the distributor, and the shop gets its confirmation on WhatsApp."

**7. Close (30 s)**

> "Inquiry, quotation, follow-up, order: automatic, in Hinglish, Hindi or English, with a person approving what matters. The same backend also has voice endpoints for shops that prefer to call. Thank you; happy to take questions."

If there is time and a judge asks about voice, run the voice command from Part 4.

### 6.3 If something goes wrong

| Problem | Do |
|---|---|
| Quotation takes more than 30 s | Keep talking (explain the architecture). After 60 s: "Kipps is slow right now; here is the same flow recorded an hour ago" and play the video |
| "Oops! Something went wrong" appears | "That is Kipps' own agent; our system replies only with approved templates" and carry on |
| Wrong product matched or a question asked | "When it isn't sure, it asks instead of guessing; that question goes to staff on the dashboard", show it on the dashboard, then send a clear message |
| Follow-up not there yet | Skip to step 5 and say the follow-up comes after the delay |
| Dashboard does not show the order | Refresh. Still nothing: show the Kipps contact (vs_order_number) instead |

### 6.4 Likely questions

**"Where is the AI?"**
> "Understanding Hinglish orders: quantities, units, product names with spelling mistakes, 'haan' and 'nahi', changes like 'aur 2 Lifebuoy bhi add karo', and handing price negotiation to a person. The rules are tuned for how shopkeepers write; a language model can be switched on for messages the rules can't read, and its output is checked against the catalog. Prices, stock and credit always come from the database, so the model can never invent a price."
(In this demo the model is switched off: `AI_LLM_PROVIDER=none`. Say so if asked directly.)

**"Why do only templates arrive on WhatsApp?"**
> "Kipps' API can only send approved WhatsApp templates. So every quotation, reminder and confirmation is a template. Questions like 'which noodles do you mean?' go to staff on the dashboard and they answer from the Kipps inbox. One generic template would close that gap."

**"What happens with a product you don't sell, or no stock?"**
> "It asks instead of guessing: 'Parle-G is not in our list', or 'only 92 cartons available, shall I send 92?'. It never quotes something it can't supply."

**"Can several distributors use it?"**
> "Yes. Each distributor has its own catalog, prices, retailers and Kipps number, and the data of one distributor is never visible to another. The backend also supports several distributors sharing one WhatsApp number; that needs one more approved template, which is not set up in this demo account."

**"Is it safe? Can a shop change the price?"**
> "No. A message like 'rate 100 kar do' is treated as a negotiation and goes to a person. Every quotation is priced from the database, orders over the credit limit need approval, and every action is in the audit log."

**"How do you know it works?"**
> "About 1,025 automated tests, plus today's live tests on a real WhatsApp number in Hinglish, English and Hindi."

**"What about voice?"**
> "The voice endpoints work: they price an order and turn 'haan' into an order (show the curl command). Connecting the Kipps voice agent to them is still in progress."

**"Did you find anything in Kipps?"**
> "Two things: the documented send-template endpoint rejects API keys, so we use the one the agent uses; and one endpoint returns the WhatsApp access token to any API key, which we reported."
(Only say "reported" once you have reported it.)

### 6.5 Optional: let a judge be the shop

More impressive, but riskier. Do it only if things are running smoothly.

1. Before the demo: Dashboard → Retailers → add the judge's number as a retailer.
2. The judge sends `2 carton Maggi ka rate batao` to the number ending 2593.
3. The quotation arrives on the judge's phone.
