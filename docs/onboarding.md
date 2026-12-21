# Accounts, setup and WhatsApp links

How a distributor gets an account, and how a WhatsApp message finds its way to the right distributor and shop.

## From sign-up to the first order

1. **Sign up** at `/signup`. This creates the distributor, its owner and its default settings in one transaction, and signs the owner in. The server chooses the distributor id, and nobody has to know it.
2. **Set up** at `/onboarding`: business profile, order settings, products, stock and prices, retailers, WhatsApp, finish. The step is saved, so the owner can stop and continue. Finishing needs one product, stock for it and one retailer. WhatsApp can wait.
3. **Request WhatsApp.** The owner gives the number shops write to. The status becomes *Waiting for administrator*, not *Connected*.
4. **An administrator links the number** to its Kipps agent:

   ```bash
   cd backend
   .venv/bin/python -m src.cli whatsapp-channels       # who is waiting, and their ids
   .venv/bin/python -m src.cli connect-whatsapp --distributor-id <id> --agent-uuid <Kipps agent id>
   ```

   The command first checks that the agent exists in our Kipps workspace. The running Kipps poller picks up the link by itself.
5. **A shop writes.** It gets a quotation, answers *"haan"*, and the order waits in the dashboard for confirmation.

Why not let the distributor enter the agent id? All distributors share one Kipps workspace, and Kipps documents no way for a distributor to prove which agent is theirs. Anyone could claim another distributor's number.

## Which distributor, which shop

| Question | Answered by |
|---|---|
| Who is signed in? | The user's own row, found through the access token. A distributor id from the browser is never used |
| Which distributor is a message for? | The Kipps agent it was read from, looked up in `whatsapp_channels` |
| Which shop sent it? | The sender's number, among the retailers of that distributor only |
| Which distributor is an n8n step for? | The quotation stored under the id n8n sends back |
| Which number does a reply leave from? | That distributor's own agent. Without one, nothing is sent |

Nothing is guessed. An agent without a link is not read. A number that is not a retailer creates no quotation and no order, and is listed under **Settings → WhatsApp**, where the owner can add it as a retailer.

`POST /api/v1/webhooks/generic/{distributor_id}` is for a trusted relay and the simulator. It takes the distributor from its address, and every request must be signed with `GENERIC_WEBHOOK_SECRET`. Keep that secret to systems you run.

## What was wrong before

- There was no sign-up. Distributors were created with a command, and had to type their id to sign in.
- One distributor and one agent were fixed in `.env`, so a second distributor could not receive WhatsApp messages, and its replies would have left from the first one's number.
- The n8n workflow ran for one distributor only.
- Messages from unknown numbers were stored but shown to nobody.

The demo distributor was created with the command line, and its products and shops through the API. `ORD-000013` is a real order: a WhatsApp message became quotation `QTN-000004`, and *"haan"* turned it into that order.

## Existing accounts

The migration `a7d3e5f10b42` only adds columns and one table. Distributors that existed before count as set up, and their logins keep working, now without the id. If one email and password fit several businesses, sign-in asks which one.

`KIPPS_POLL_DISTRIBUTOR_ID` and `KIPPS_WHATSAPP_AGENT_UUID` still work as one link, until either of them appears in `whatsapp_channels`. To give that agent to another distributor, run `disconnect-whatsapp` for the old one first, then `connect-whatsapp` for the new one.

## API

| Request | Who | What |
|---|---|---|
| `POST /auth/register` | Anyone | Create an account. `REGISTRATION_ENABLED=false` closes it |
| `POST /auth/login` | Anyone | `distributor_id` is now optional |
| `GET`, `PATCH /distributors/me` | All, owner | Profile, now with address, city, state, GSTIN and default credit limit |
| `GET`, `PUT /distributors/me/onboarding` | All, owner | Progress, and the step to resume at |
| `POST /distributors/me/onboarding/complete` | Owner | Finish, or `409` with what is missing |
| `GET /distributors/me/whatsapp` | All | Connection status |
| `POST /distributors/me/whatsapp/request`, `/disconnect` | Owner | Ask for a connection, or switch it off |
| `GET /distributors/me/whatsapp/unknown-senders` | All | Numbers that wrote but are not retailers |

## Before real customers use it

- **Verify emails and phone numbers.** Nothing does this today: it needs an email provider and an SMS or WhatsApp OTP provider. Password reset by email needs the same.
- **Share the rate limits.** They are counted in each API process (`AUTH_RATE_LIMIT_PER_MINUTE`). With several processes, use a shared store or the load balancer.
- **Separate Kipps workspaces.** There is one contact per phone number in a workspace. If a shop buys from two distributors, its Kipps contact shows whichever was updated last. Prices, quotations and orders in VyapaarSaathi are not affected.
- **Shared numbers.** An administrator can let several distributors share one WhatsApp number (`connect-whatsapp --shared`). The retailer is then asked which distributor an order is for. See the backend README.
- **Approve templates for every number.** Each connected WhatsApp number needs the templates, under the same names.
