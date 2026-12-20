# n8n workflow: SAVE, ACTION, FOLLOW-UP

```
Quotation ready ─> SAVE: Kipps CMS ─> ACTION: Send quotation ─> Wait ─> Has the retailer answered?
                                                                  ▲            │
                                                                  ├── not yet ─┤
                                                                  │            └─ no ─> FOLLOW-UP: Send reminder
                                                                  └──────── quiet hours ────────┘
```

The backend reads the WhatsApp message, checks stock and price, and starts this workflow with the quotation's id. n8n decides when each step runs. The backend decides whether it may run, talks to Kipps.AI, and sends nothing twice. If n8n is down, the backend's workers send the quotation and the reminder themselves.

| File | What it is |
|---|---|
| `quotation-workflow.json` | The workflow |
| `error-workflow.json` | Records which step of a run failed |
| `docker-compose.yml` | n8n, on localhost only |
| `setup.sh` | Starts n8n, loads both workflows and both credentials, and publishes them |

No secret is stored in these files.

## Set up

1. In `backend/.env`, set the values under "n8n workflow" in `backend/.env.example`:
   `AUTOMATION_MODE=n8n`, `AUTOMATION_SERVICE_KEY`, `N8N_WEBHOOK_SECRET` and
   `N8N_WEBHOOK_URL=http://localhost:5678/webhook/quotation-ready`. The workflow then runs for every distributor;
   `AUTOMATION_DISTRIBUTOR_ID` limits it to one.
2. Start the API on port 8001, and the outbox, job and webhook workers and the Kipps poller (see `backend/README.md`).
3. Run `./setup.sh`, then open http://localhost:5678 and create the owner account. It exists only in this n8n.

`setup.sh` can be run again, for example after changing a secret. It overwrites both workflows, so export changes made in the editor first:

```
docker compose exec -T n8n n8n export:workflow --id=vyapaarQuotation --pretty
```

If the API runs on another port, set `BACKEND_URL`, for example `BACKEND_URL=http://host.docker.internal:8000 ./setup.sh`. On Linux the API must also listen on an address that Docker can reach.

## See it run

Send a price request on WhatsApp, such as "5 packet Tata Salt 1kg ka rate batao", and open the workflow's **Executions** tab. `QUOTATION_FOLLOWUP_DELAY_MINUTES=1` shortens the wait for a demo. Reminders are held back during quiet hours, 21:00 to 08:00 by default.

Stop n8n with `docker compose down`. Its data stays in a Docker volume.
