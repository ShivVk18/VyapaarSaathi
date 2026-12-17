# VyapaarSaathi Distributor Dashboard

The operations dashboard for distributors: orders, retailers, catalog, inventory,
approvals, WhatsApp conversations, credit and analytics. It is built on the
VyapaarSaathi API in `../backend`; all data comes from that API, and there is no
mock mode.

Stack: Next.js 16 (App Router, Cache Components), TypeScript, Tailwind CSS 4,
shadcn/ui (Radix), TanStack Query, React Hook Form + Zod, Recharts, lucide-react.

## Run locally

```bash
# 1. Backend (in ../backend). Needs Postgres and a JWT secret.
uv sync --no-install-project
PYTHONPATH=. .venv/bin/alembic upgrade head
JWT_SECRET_KEY=... .venv/bin/uvicorn src.main:app --port 8000

# 2. Create a distributor and its owner (prints the distributor ID used at sign-in)
VYAPAAR_NEW_USER_PASSWORD='choose-a-strong-one' PYTHONPATH=. .venv/bin/python -m src.cli \
  create-distributor --name "Your Name" --business-name "Your Business" \
  --phone "+9198XXXXXXXX" --owner-name "Owner" --owner-email owner@example.com

# 3. Dashboard (this folder)
cp .env.example .env.local          # set API_BASE_URL if the API isn't on :8000
npm install
npm run dev                         # http://localhost:3000
```

Optional demo data, created through the API and marked `[DEMO]`:

```bash
API_BASE_URL=http://localhost:8000/api/v1 DEMO_DISTRIBUTOR_ID=<uuid> \
DEMO_EMAIL=owner@example.com DEMO_PASSWORD=... node scripts/seed-demo.mjs [--with-conversation]
```

`--with-conversation` posts one simulated inbound WhatsApp text and runs it
through the backend's AI pipeline, so you can try Conversations without a
WhatsApp integration.

## Scripts

| Command | What it does |
|---|---|
| `npm run dev` | Development server |
| `npm run build` / `npm start` | Production build / serve |
| `npm run lint` | ESLint (Next core-web-vitals + TypeScript rules) |
| `npm run typecheck` | Generates route types, then runs `tsc --noEmit` |

## Environment

| Variable | Where it's used | Example |
|---|---|---|
| `API_BASE_URL` | Server-side only (route handlers) | `http://localhost:8000/api/v1` |

The browser never calls the API directly, so no `NEXT_PUBLIC_*` variable is needed.

## Authentication

The API returns bearer tokens in JSON and has no CORS configuration, so this
app acts as a backend-for-frontend:

- `POST /api/auth/login` calls `/auth/login` and stores the access and refresh
  tokens in **httpOnly**, `SameSite=Lax` cookies (`Secure` in production). Page
  JavaScript can't read them, and nothing is written to localStorage except the
  last distributor ID (an identifier, not a secret) and the sidebar preference.
- `/api/backend/<path>` forwards to `API_BASE_URL/<path>` with
  `Authorization: Bearer <access>`. When the access token is missing, or the API
  answers `401 NOT_AUTHENTICATED`, it refreshes once and retries. Refreshes are
  de-duplicated per refresh token, because the API revokes the whole session
  family if a rotated token is reused. Token-issuing paths (`auth/login|refresh|logout`)
  are blocked on this proxy.
- If the refresh fails, the cookies are cleared and the client is sent to
  `/login?expired=1`. Other 401s, such as a wrong current password, are shown
  as ordinary errors.
- `src/proxy.ts` redirects to `/login` when there is no session cookie. This is
  only a presence check: the API authorises every request. The UI hides actions
  the user's role can't perform (`/auth/me` permissions), but the backend still
  enforces them, and a 403 shows as "Not available for your role".
- `POST /api/auth/logout` revokes the refresh session on the API, then clears
  the cookies.

The refresh de-duplication is per server process. If you run several instances,
use sticky sessions or a shared lock.

## Structure

```
src/
  proxy.ts                      optimistic route guard
  app/
    login/                      sign-in page + form
    api/auth/{login,logout}/    BFF auth route handlers
    api/backend/[...path]/      authenticated API proxy
    dashboard/                  one folder per section; page.tsx is a server
                                shell, *-client.tsx holds the interactive UI
  components/
    common/                     DataTable, Pager, PageHeader, StatCard, StatusBadge,
                                SearchInput, FilterBar, EmptyState, ErrorState,
                                LoadingSkeleton, ConfirmDialog, FormDialog, Panel
    charts/                     Recharts wrappers (palette validated for colour-blind
                                separation; every chart has a table view)
    orders/                     order drawer + create-order dialog (shared)
    shell/                      sidebar, topbar, search, notifications, session hooks
    ui/                         shadcn/ui primitives
  lib/
    api/                        typed client + one module per area
    server/session.ts           cookie + refresh handling (server only)
    format.ts                   INR, quantity and date formatting (display only)
    order-rules.ts              mirror of the backend order state machine (UI only)
    validation.ts               Zod helpers (Indian phone numbers, money, quantity)
```

## Data rules

- Money and quantities stay as the API's decimal strings and are only formatted
  for display. Balances, totals and prices always come from the API.
- Inventory changes go through `/inventory/{id}/adjust` (the server applies the
  delta and records a movement). Nothing is edited in place.
- Order actions follow the backend state machine: confirm (`RECEIVED`),
  manual moves (`/status`), cancel (`/cancel`, not while approval is pending),
  approve or reject (owner, via approvals). The API re-validates every one.

## Known API limitations

- List endpoints return arrays with skip/limit only, with no totals or text
  search. Tables page with "has more" detection, and retailer and product search
  filters the full list in the browser. Order search covers only the loaded page.
- Orders, approvals and conversations reference retailers and products by ID,
  so names are joined from cached lists.
- Stock movements and ledger entries are listed oldest first. Their histories
  load per product or retailer and are shown newest first.
- Not available in the API yet: team/user management, WhatsApp connection
  status, reactivating a deactivated retailer or product, and sending a staff
  reply over WhatsApp. The UI says so instead of offering controls that do nothing.
