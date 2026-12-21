# Kipps.AI voice agent

A retailer phones the distributor's Kipps.AI voice agent and says what they need. The agent asks our backend for the prices, reads them out and, when the retailer agrees, places the order. Staff confirm it in the dashboard, as for WhatsApp orders.

The backend decides everything that matters: which distributor (from the key), which retailer (from the phone number), the products, prices and stock. The agent only talks.

## What happens on a call

1. **Retailer:** "10 peti Coke aur 5 peti Thums Up chahiye."
2. The agent calls `POST /api/v1/voice/quote` with the caller's number and the order.
3. The backend matches the products, prices them for this retailer and issues a quotation. The answer has a `say` sentence:
   > 10 peti Coca-Cola 250ml, 230 rupaye per peti; 5 peti Thums Up 250ml, 250 rupaye per peti. Total 3550 rupaye. Quotation number 12. Order confirm karein?
4. **Retailer:** "Haan."
5. The agent calls `POST /api/v1/voice/accept` with the number and quotation number 12, and says:
   > Dhanyavaad! Aapka order 12 note ho gaya hai. Hamari team jaldi confirm karegi.
6. The order appears in the dashboard as RECEIVED. Staff confirm it, which reserves stock and checks credit, and the retailer gets the WhatsApp order confirmation.

If something is missing, the answer says what to ask, for example "Sprite mein kaunsa chahiye: Sprite 1L, Sprite 2L?" or "Coca-Cola 250ml abhi sirf 100 peti hai." Nothing is issued until the order is complete.

A quotation made on a call behaves like one sent on WhatsApp: it expires after the usual validity, the retailer gets the WhatsApp follow-up if they don't answer, and a "haan" on WhatsApp also accepts it.

## Setup

### 1. Issue the key

```
cd backend
.venv/bin/python -m src.cli voice-key --distributor-id <distributor uuid>
```

It prints `X-Voice-Key: vsv_…` once. Running it again replaces the key; `--revoke` removes it. Each distributor has its own key and its own voice agent.

### 2. Make the backend reachable

Kipps must reach the API over HTTPS, for example with `cloudflared tunnel --url http://localhost:8000` or `ngrok http 8000`. Below, `https://<your-host>` is that address.

### 3. Create the voice agent in Kipps.AI

Create a Voice Agent, choose a Hindi/Hinglish voice, and use these instructions (change the business name):

```
You take orders on the phone for Sharma Traders, a distributor. Speak in the caller's language: Hinglish, Hindi or English.

1. Ask what products and how much they need.
2. Call get_quote with the caller's phone number and the order. Write every quantity as digits, for example "10 coke, 5 thums up".
3. Say the `say` field of the answer exactly as it is. Never make up a price, total, stock level or product.
4. If `ok` is false, ask what `say` asks, then call get_quote again with the full order.
5. If the caller agrees to the quotation, call place_order with the phone number and the quotation_number from get_quote, and say its `say` field.
6. If they want changes, call get_quote again with the new full order.
Never confirm an order yourself. Never promise delivery times or discounts; say the team will call back.
```

### 4. Add the two API Functions

Under **Functions → API Function**, add:

**get_quote**
- Description: Get prices for what the caller wants to order. Call it with the complete order every time.
- Method: `POST`
- URL: `https://<your-host>/api/v1/voice/quote`
- Header: `X-Voice-Key: vsv_…`
- Parameters:
  - `phone` (string, required): the caller's phone number
  - `order` (string, required): products and quantities with digits, e.g. "10 coke, 5 thums up"

**place_order**
- Description: Place the order after the caller has agreed to the quotation.
- Method: `POST`
- URL: `https://<your-host>/api/v1/voice/accept`
- Header: `X-Voice-Key: vsv_…`
- Parameters:
  - `phone` (string, required): the caller's phone number
  - `quotation_number` (string, required): the quotation_number from get_quote

### 5. Test

Use **Web Call** in Kipps. On a phone call the agent has the caller's number; in a Web Call it doesn't, so give the number of a test retailer when the agent asks.

## The answer

Both endpoints answer `200` with:

```json
{
  "ok": true,
  "status": "QUOTED",
  "say": "…",
  "quotation_number": "QTN-000012",
  "total_amount": "3550.00",
  "items": [{"product": "Coca-Cola 250ml", "quantity": "10", "unit": "peti", "unit_price": "230.00", "line_total": "2300.00"}]
}
```

| status | Meaning |
|---|---|
| `QUOTED` | Quotation issued; ask the caller to confirm |
| `NEEDS_DETAILS` | A product or quantity is missing or unclear; `say` asks for it |
| `OUT_OF_STOCK` | Not enough stock; `say` gives what is available |
| `CANNOT_QUOTE` | Something else stops a price (for example an inactive product); the team will call |
| `UNKNOWN_CALLER` | The number is not this distributor's retailer |
| `ACCEPTED` | Order placed for staff to confirm (also when said twice) |
| `QUOTATION_NOT_FOUND` / `QUOTATION_EXPIRED` / `QUOTATION_CLOSED` | Not accepted; `say` offers a fresh price |

Only a missing or wrong key is an error (`401`). Calls are limited to `VOICE_RATE_LIMIT_PER_MINUTE` (120) per client address.

## Limits

- The phone number is given by the agent. On a phone call that is the caller's real number. In a Web Call it is whatever the caller says, so anyone could ask in a retailer's name. Staff confirmation is the safeguard: nothing is reserved or charged until staff confirm.
- Numbers must be digits in `order` ("das" is not read as 10); the instructions above tell the agent to write them so.
- The answer must arrive within the agent's time limit (15 s). With `AI_LLM_PROVIDER=none` it takes well under a second; with an LLM it takes as long as the model.

Code: `backend/src/services/voice_service.py`, `backend/src/api/v1/voice.py`. Tests: `backend/tests/test_voice.py`.
