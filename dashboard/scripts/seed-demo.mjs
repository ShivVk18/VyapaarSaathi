#!/usr/bin/env node
/**
 * DEMO DATA SEEDER: for local development only.
 *
 * Creates a small, clearly-labelled demo dataset through the real VyapaarSaathi
 * API (so every row passes the backend's own validation, pricing, stock and
 * credit rules). It never writes to the database directly and the dashboard
 * has no mock mode: what you see afterwards is real API data.
 *
 * Prerequisite: a distributor + owner created with the backend CLI:
 *   cd backend && VYAPAAR_NEW_USER_PASSWORD=... python -m src.cli create-distributor ...
 *
 * Usage:
 *   API_BASE_URL=http://localhost:8000/api/v1 \
 *   DEMO_DISTRIBUTOR_ID=<uuid> DEMO_EMAIL=<owner email> DEMO_PASSWORD=<password> \
 *   node scripts/seed-demo.mjs [--with-conversation]
 *
 * --with-conversation posts one simulated inbound WhatsApp text and runs it
 * through the backend AI pipeline, so the Conversations page has something
 * to show without a WhatsApp integration. It is marked "[DEMO]".
 */

const base = (process.env.API_BASE_URL ?? "http://localhost:8000/api/v1").replace(/\/+$/, "")
const { DEMO_DISTRIBUTOR_ID, DEMO_EMAIL, DEMO_PASSWORD } = process.env
if (!DEMO_DISTRIBUTOR_ID || !DEMO_EMAIL || !DEMO_PASSWORD) {
  console.error("Set DEMO_DISTRIBUTOR_ID, DEMO_EMAIL and DEMO_PASSWORD (see the header of this file).")
  process.exit(1)
}
const withConversation = process.argv.includes("--with-conversation")

let token = ""
async function call(method, path, body) {
  const res = await fetch(`${base}${path}`, {
    method,
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await res.text()
  const data = text ? JSON.parse(text) : null
  if (!res.ok) throw new Error(`${method} ${path} -> ${res.status} ${text}`)
  return data
}

const login = await call("POST", "/auth/login", { distributor_id: DEMO_DISTRIBUTOR_ID, email: DEMO_EMAIL, password: DEMO_PASSWORD })
token = login.access_token

const existing = await call("GET", "/products/?limit=1&include_inactive=true")
if (existing.length) {
  console.log("This distributor already has products; not seeding again.")
  process.exit(0)
}

const cats = {}
for (const [name, description] of [
  ["Noodles & Pasta", "Instant noodles and pasta"],
  ["Staples", "Salt, atta, sugar, oil"],
  ["Beverages", "Tea, coffee, soft drinks"],
  ["Personal Care", "Soap, shampoo, toothpaste"],
]) {
  cats[name] = (await call("POST", "/categories/", { name, description })).id
}

const catalog = [
  ["Maggi Masala Noodles Carton", "DEMO-MAG-CTN", "Noodles & Pasta", "Nestle", "carton", "576.00", 120, null],
  ["Yippee Magic Masala Carton", "DEMO-YIP-CTN", "Noodles & Pasta", "ITC", "carton", "540.00", 8, "10"],
  ["Tata Salt 1kg", "DEMO-TATA-SALT", "Staples", "Tata", "packet", "28.00", 600, "100"],
  ["Aashirvaad Atta 10kg", "DEMO-AASH-10", "Staples", "ITC", "bag", "455.00", 0, "20"],
  ["Fortune Sunflower Oil 1L", "DEMO-FORT-1L", "Staples", "Adani Wilmar", "bottle", "155.00", 240, null],
  ["Red Label Tea 1kg", "DEMO-RL-1KG", "Beverages", "HUL", "packet", "520.00", 35, "40"],
  ["Bru Instant Coffee 200g", "DEMO-BRU-200", "Beverages", "HUL", "jar", "380.00", 60, null],
  ["Lifebuoy Soap 4x125g", "DEMO-LB-4PK", "Personal Care", "HUL", "pack", "152.00", 300, null],
  ["Colgate Strong Teeth 200g", "DEMO-COL-200", "Personal Care", "Colgate", "tube", "110.00", 5, "25"],
]
const products = {}
for (const [name, sku, cat, brand, unit, price, stock, threshold] of catalog) {
  const p = await call("POST", "/products/", { name, sku, category_id: cats[cat], brand, unit, base_price: price })
  products[sku] = p
  const inv = await call("POST", "/inventory/", { product_id: p.id, available_quantity: String(stock) })
  if (threshold) await call("PUT", `/inventory/${inv.id}/low-stock-threshold`, { low_stock_threshold: threshold })
}

const retailerRows = [
  ["[DEMO] Gupta Kirana Store", "+919876500001", "Shop 12, Lajpat Nagar, Delhi", "25000"],
  ["[DEMO] Shree Ganesh General Store", "+919876500002", "Main Bazaar, Karol Bagh, Delhi", "40000"],
  ["[DEMO] Patel Provision Mart", "+919876500003", "Sector 15, Noida", "5000"],
  ["[DEMO] New Balaji Traders", "+919876500004", "Rajouri Garden, Delhi", "15000"],
  ["[DEMO] Sai Supermart", "+919876500005", "DLF Phase 3, Gurugram", "0"],
]
const retailers = []
for (const [name, phone, address, credit_limit] of retailerRows) {
  retailers.push(await call("POST", "/retailers/", { name, phone, address, credit_limit }))
}

const order = (r, items, notes) =>
  call("POST", "/orders/", {
    retailer_id: retailers[r].id,
    notes: notes ?? "[DEMO] seeded order",
    items: items.map(([sku, quantity]) => ({ product_id: products[sku].id, quantity: String(quantity) })),
  })

// Confirmed and moved along the real state machine.
const o1 = await order(0, [["DEMO-MAG-CTN", 5], ["DEMO-TATA-SALT", 50]])
await call("POST", `/orders/${o1.id}/confirm`)
await call("POST", `/orders/${o1.id}/status`, { status: "DISPATCHED" })
await call("POST", `/orders/${o1.id}/status`, { status: "DELIVERED" })
const o2 = await order(1, [["DEMO-FORT-1L", 40], ["DEMO-RL-1KG", 10]])
await call("POST", `/orders/${o2.id}/confirm`)
await call("POST", `/orders/${o2.id}/status`, { status: "PROCESSING" })
const o3 = await order(3, [["DEMO-LB-4PK", 30], ["DEMO-BRU-200", 6]])
await call("POST", `/orders/${o3.id}/confirm`)

// Waiting for confirmation.
await order(0, [["DEMO-YIP-CTN", 3]])
await order(4, [["DEMO-COL-200", 4]])

// Exceeds the Patel limit (5,000): confirm is refused, so request approval.
const o6 = await order(2, [["DEMO-MAG-CTN", 12]])
try {
  await call("POST", `/orders/${o6.id}/confirm`)
} catch (e) {
  if (!String(e).includes("CREDIT_LIMIT_EXCEEDED")) throw e
  await call("POST", "/approvals/", { order_id: o6.id, reason: "[DEMO] Regular customer; payment promised this week" })
}

// A cancelled order and a payment.
const o7 = await order(1, [["DEMO-TATA-SALT", 20]])
await call("POST", `/orders/${o7.id}/cancel`, { reason: "[DEMO] Retailer changed mind" })
await call("POST", "/credit-ledger/", { retailer_id: retailers[0].id, transaction_type: "PAYMENT", amount: "2000", description: "[DEMO] UPI payment" })

if (withConversation) {
  const conv = await call("POST", "/conversations/", { retailer_id: retailers[3].id })
  const msg = await call("POST", `/conversations/${conv.id}/messages`, {
    direction: "INBOUND",
    sender_type: "RETAILER",
    message_type: "TEXT",
    content: "[DEMO] bhaiya 2 carton maggi aur 10 packet tata salt bhej do",
  })
  await call("POST", "/ai/process-message", { message_id: msg.id })
}

console.log(`Seeded demo data: ${catalog.length} products, ${retailers.length} retailers, 7 orders${withConversation ? ", 1 conversation" : ""}.`)
