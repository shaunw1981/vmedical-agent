# Lightspeed X‑Series (POS) Integration — Build Plan

> **STATUS: PAUSED (2026‑12‑11) — blocked on the Lightspeed plan.**
> Valley Medical is on the **Core** plan. Attempting to connect the OAuth app
> redirects to Lightspeed's "Upgrade your plan" page
> (`…/setup/connect/upgrade`), so **app/API connections require a plan upgrade**
> on this account. Personal tokens separately require the Plus plan.
>
> All of Phase 1 (OAuth connect flow, token handling, schema, sync client, admin
> page) is **built, tested and dormant** — it does nothing until an account
> connects, and there is no nav link to it. **To resume:** upgrade the Lightspeed
> plan to one that allows app connections, then open `/admin/lightspeed`, click
> **Connect**, run `sync_lightspeed.py --ping`, and continue to Phase 2.
> No further dev work is needed to get past the current blocker.



**Goal:** pull **client purchase history** from Valley Medical's Lightspeed X‑Series
point‑of‑sale into the dashboard, matched to patient records, so staff can see what a
patient has bought (compression garments, products, services) right on their record —
and so purchases can feed features we already have (e.g. the insurance claims register).

> Status: research + plan. No code written yet. A few details marked **(verify)**
> couldn't be confirmed because the docs host (`x-series-api.lightspeedhq.com`) isn't
> reachable from the cloud build session; confirm them from the live docs or by making a
> test call once the developer account's credentials are in hand.

---

## 1. What the X‑Series API gives us

Base URL (per‑retailer): `https://{DOMAIN_PREFIX}.retail.lightspeed.app/api/...`
where `DOMAIN_PREFIX` is VMedical's Lightspeed subdomain.

### Authentication (two options)
- **Personal token** — a single long‑lived token generated from the retailer's admin
  account, sent as `Authorization: Bearer <token>`. Intended for "headless scripts…
  to connect to that single retailer account." Available on the **Plus plan**
  **(verify VMedical's plan)**. **This is the recommended way to start** — VMedical is
  one retailer, we control the server, and it avoids the OAuth dance.
- **OAuth 2.0 (Authorization Code Grant)** — token endpoint
  `https://{DOMAIN_PREFIX}.retail.lightspeed.app/api/1.0/token`, with a refresh‑token
  flow (`grant_type=refresh_token`, `client_id`, `client_secret`, `refresh_token`).
  Needed only if we ever turn this into a multi‑retailer product. Requires registering
  an app and requesting scopes. **Defer to a later phase.**

Both send the token in the `Authorization` header. OAuth apps request **scopes** — the
ones we need are around **`customers:read`** and **`sales:read`** (plus `products:read`
for product names) **(verify exact scope strings)**.

### Endpoints we need
| Need | Endpoint | Notes |
|------|----------|-------|
| List/search customers | `GET /api/2.0/customers` | id, name, email, phone, custom fields. Used to match to patients by email/phone. |
| Single customer | `GET /api/2.0/customers/{id}` | |
| List sales | `GET /api/2.0/sales` | Returns sales with `customer_id`, `state`/status, invoice number, totals, `line_items[]`. |
| Single sale | `GET /api/2.0/sales/{id}` | Full line items. |
| Product details | `GET /api/2.0/products/{id}` | id, name, sku — to label line items. Cache these. |

A **sale** object carries: `customer_id`, `state` (e.g. CLOSED/LAYBY/…), invoice number,
timestamps, totals, and `line_items[]`. Each **line item** has: product reference,
`quantity`, unit price/cost, `discount`, unit `tax`, sequence. **(verify exact field
names against a live sale payload — names differ slightly across API versions.)**

**Open question (verify):** whether `GET /sales` can be filtered by `customer_id`
directly. The docs didn't confirm a customer filter. If not, we pull sales incrementally
(see below) and index them by `customer_id` on our side — which is what we want anyway.

### Incremental sync (the important part)
X‑Series is **version/cursor based**: every object has a monotonically increasing
`version`, and you page with `page_size` (max **200**) and an `after`/`version` cursor to
get **everything that changed since your last sync**. So after an initial backfill we
only ever pull deltas. We store the last `version` we've seen per entity (customers,
sales) and resume from it. **(verify the exact 2.0 cursor parameter — `after` vs
`version`.)**

### Webhooks (real‑time, phase 2)
- `sale.update` — fires when a sale is created or modified (once for normal sales;
  multiple times for layby/account sales).
- `customer.update` — fires when a customer is created/modified/deleted (incl. account
  balance changes).
- Registered via `POST /api/webhook` (OAuth apps) or the back‑office API setup page.
  3xx/4xx responses are **not** retried, so our endpoint must return 2xx fast and do work
  async.

### Rate limits
Per‑key limiting; on `429` the response carries a `Retry-After` header (HTTP‑date
format). Lightspeed recommends a **queue with back‑off**: on the first 429, defer further
calls until the reset. Numeric limits weren't in the docs we could read **(verify)** —
our client will just honor `Retry-After` and back off exponentially.

---

## 2. How it fits vmedical-agent

The dashboard app runs on the clinic Mac (launchd service, SQLite at `data/app.db`) with
full outbound internet, so it can reach `*.retail.lightspeed.app` directly — no cloud
proxy limits apply there. The public site `dashboard.vmedicalassist.ca` already terminates
HTTPS, which gives us a home for the webhook endpoint later.

### Data model (new)
```
patients.lightspeed_customer_id   TEXT   -- new column, mirrors ghl_contact_id

lightspeed_sales
  id (Lightspeed sale id, PK)     TEXT
  patient_id                      INTEGER   -- matched record, nullable
  ls_customer_id                  TEXT
  sale_date                       TEXT
  status                          TEXT
  invoice_number                  TEXT
  total_price                     REAL
  total_tax                       REAL
  note                            TEXT
  version                         INTEGER   -- for delta sync / idempotency
  raw_json                        TEXT      -- full payload, so we never lose data
  created_at / updated_at         TEXT

lightspeed_sale_lines
  id                              INTEGER PK
  sale_id                         TEXT  -> lightspeed_sales.id
  product_id                      TEXT
  product_name                    TEXT
  sku                             TEXT
  quantity                        REAL
  price                           REAL
  discount                        REAL
  tax                             REAL
  total                           REAL

lightspeed_products   (cache so we don't refetch names)
  id TEXT PK, name TEXT, sku TEXT, updated_at TEXT

lightspeed_sync_state
  entity TEXT PK ('customers'|'sales'), cursor TEXT/INTEGER, last_sync_at TEXT
```

### Matching customers → patients
1. Exact email match (case‑insensitive) → link.
2. Else phone match (normalized digits).
3. Else first+last name match (reuse `find_patient_by_name`).
4. Unmatched sales are still stored (with `patient_id` NULL) and surfaced on an
   admin "unmatched purchases" screen for a one‑click manual link. Staff can also set a
   patient's Lightspeed customer from the record (like the GHL id field) — **never auto
   merge on a weak match.**

Store `lightspeed_customer_id` on the patient once linked; future syncs attach by id.

### Config / secrets (on the Mac `.env`, never in the repo)
```
LIGHTSPEED_DOMAIN_PREFIX=valleymedical           # their subdomain
LIGHTSPEED_PERSONAL_TOKEN=xxxxxxxx               # phase 1
# (phase 3, OAuth) LIGHTSPEED_CLIENT_ID / _SECRET / stored refresh token
LIGHTSPEED_WEBHOOK_SECRET=xxxx                    # phase 2, to verify webhook calls
```

---

## 3. Surfacing it in the app
- **Patient record** → a new **"Purchase history"** card: date, items (name × qty),
  total, invoice #. Collapsible, newest first. Pulls from `lightspeed_sales`/`_lines`.
- **Fitting → insurance tie‑in (high value):** when a sale contains compression‑garment
  products, offer to pre‑fill the Total on a compression fitting / insurance claim from
  the real POS amount, instead of typing it. (Maps straight onto the Total / Co‑Pay / PC
  work we just shipped.)
- **Dashboard widget:** "Recent purchases" and/or "Unmatched POS sales (N)" so staff can
  reconcile.
- **Admin → Lightspeed:** connection status, "Sync now" button, last‑sync time, unmatched
  list, and the product cache.

---

## 4. Build phases (incremental, each shippable)

**Phase 0 — Credentials & spike (½ day)**
Confirm plan/personal‑token availability, generate a personal token, confirm
`DOMAIN_PREFIX`, and make 3 live calls (`/customers?page_size=1`, `/sales?page_size=1`,
one `/products/{id}`) to capture real payloads and settle the **(verify)** items.

**Phase 1 — Client + schema + backfill (1–2 days)**
`lightspeed.py` API client (auth header, `page_size`/cursor pagination, `Retry-After`
back‑off, typed helpers: `iter_customers`, `iter_sales`, `get_product`). Add the tables +
`patients.lightspeed_customer_id` (migration). A `sync_lightspeed.py` script: backfill
customers → match → link; backfill sales → store + lines; cache products. Preview‑first,
idempotent (keyed by Lightspeed id + `version`), like our other import tools.

**Phase 2 — Display (1 day)**
Purchase‑history card on the patient record; unmatched‑sales admin screen with one‑click
link; "Sync now" button that runs an incremental sync.

**Phase 3 — Scheduled incremental sync (½ day)**
A periodic delta sync (launchd timer, or an in‑app background task) using the stored
version cursors, every N minutes. Manual button reuses the same code.

**Phase 4 — Webhooks / real‑time (1 day, optional)**
`POST /webhook/lightspeed` on the public site; verify signature/secret; enqueue and
upsert on `sale.update` / `customer.update`. Register webhooks via the API. Return 2xx
immediately.

**Phase 5 — Tie‑ins (as desired)**
Pre‑fill fitting Total / insurance claim from matching POS sales; dashboard purchase
widgets; optional product‑category rules (e.g. only surface compression/skincare SKUs).

---

## 5. Risks & open questions to confirm in Phase 0
1. **Plan** — are personal tokens available on VMedical's Lightspeed plan? If not, we go
   straight to OAuth (adds ~1 day).
2. **Scope strings** and whether `/sales` accepts a `customer_id` filter.
3. **Exact 2.0 field names** on sale/line‑item payloads, and the cursor param (`after` vs
   `version`).
4. **Numeric rate limits** — size the sync batch/back‑off accordingly.
5. **PII / scope of data** — we'll pull only what we need (customer identity + sale
   totals + line items). Store raw payloads locally only; nothing leaves the Mac. Confirm
   with the clinic what purchase detail they want shown on the record.
6. **Matching precision** — decide the auto‑link threshold; default to email/phone exact,
   everything else manual.

---

## 6. Recommendation
Start with **Phase 0 + 1 + 2 using a personal token**: it's the fastest path to real
value (purchase history on the record) with the least moving parts, and it's reversible.
Add scheduled sync (Phase 3) once the backfill looks right, then webhooks (Phase 4) only
if staff want near‑real‑time. OAuth is only worth it if this becomes a product for other
clinics.

_Sources: Lightspeed X‑Series API docs — Authorization, Scopes, Sales 101, Webhooks,
Rate Limiting, Pagination (x-series-api.lightspeedhq.com)._
