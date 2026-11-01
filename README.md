# Supply Chain Digital Twin

A multi-tenant supply chain control tower for mid-market and enterprise companies. Each company gets
an isolated workspace that tracks stock at every location (warehouses, distribution centres, stores,
factories), suppliers, demand history and purchase orders, and turns them into:

- **Network and location views**: every report runs for the whole network or for a single location,
  so a product that looks healthy in total but is running out at one site is flagged
- **Risk reports**: inventory coverage, stockout-before-replenishment and supplier risk, using thresholds each company can configure
- **Demand forecasts**: Holt-Winters with weekly seasonality and 95% intervals, fitted to each product's history
- **Replenishment plans**: safety stock, reorder point and recommended order quantity at a target service level, rounded to the supplier's MOQ and order multiple
- **Multi-sourcing**: several suppliers per product, each with its own cost, currency, lead time and order terms. Replenishment picks the supplier by a configurable rule (preferred, cheapest landed cost, fastest, or best score)
- **What-if simulation**: a day-by-day digital twin of a product with supplier delay, transport delay, supplier failure or demand-spike scenarios, plus Monte Carlo stockout probability
- **Alternative sourcing**: the other suppliers that actually offer a product, ranked by reliability, speed and landed cost, and whether each can deliver before stock runs out
- **Landed cost and tariffs** (3.6): unit cost + freight + insurance + duty + fees in the base currency from your own duty rates, a tariff what-if per SKU (margin, annual impact, cheaper alternative suppliers), and the "cheapest landed cost" supplier rule
- **ESG and Scope 3 emissions estimate** (3.7): estimated emissions of purchased goods (spend-based, from emission factors you are licensed to use) and inbound transport (tonne-km by mode) per supplier, product and period, with coverage and data gaps, a switch-supplier cost-versus-emissions comparison and CSV export. Always labelled as an estimate; no factor data is bundled
- **Supplier concentration**: share of spend and SKUs per supplier, single-sourced products and an HHI concentration index
- **Exact money, multi-currency and units of measure**: money and quantities are exact decimals (never floating point); every price and cost carries its ISO 4217 currency and is converted with the FX rate in effect on the relevant date; planning runs in each product's base unit while suppliers sell in their own units (1 case = 12 each)
- **Inventory value and working capital** at cost (not selling price), plus the value of open purchase orders
- **Auditable inventory ledger**: every stock change (receipt, shipment, adjustment with a reason, count, transfer between locations) is an append-only ledger row recording who, when, why and the resulting balance; stock on hand is the ledger's running total, with a reconcile command and CSV export
- **Lots and expiry (food, pharma)**: optional lot tracking per product with expiry dates and shelf life; shipments and transfers take the earliest-expiring lot first (FEFO), expired stock is left out of planning, an expiry-risk report shows what will expire before it is used, and the simulation counts expired stock as waste
- **Bills of materials (manufacturers)**: multi-level BOMs with scrap and validity dates, cycle-proof; finished-goods demand is exploded into component demand for every report, the simulation shows which component limits production, and a where-used view shows which finished products are at risk when a component or supplier is short
- **AI analyst**: natural-language questions answered from live company data, with optional LLM narration
  (local Ollama, Anthropic Claude or OpenAI), tool calling for multi-step questions, streaming, and a
  check that every number the LLM states comes from the computed facts
- **Subscription billing** (optional): plans with limits, a 14-day trial, Paddle (merchant of record) or Stripe
  checkout and customer portal, monthly usage metering, and a read-only mode (never data deletion) when a
  subscription ends. Off by default (`BILLING_PROVIDER=none`)
- **Supply network map**: suppliers and locations on a map coloured by risk, lanes sized by order volume with lead time and
  on-time share, and a disruption mode that closes a node for N days and simulates every affected product
- **Background jobs and alerts**: a worker takes a nightly risk snapshot of every company (trend charts),
  raises deduplicated alerts (stockout within N days, below reorder point, overdue purchase orders,
  supplier reliability, demand spikes, expiry risk) and sends them by email, Slack or Microsoft Teams,
  immediately or as a daily digest

```
Streamlit dashboard ──HTTP + JWT──► FastAPI ──► core/ (domain engine) ──► PostgreSQL
                                       │
                                       └─► ai/ (intent router → tenant-bound tools → optional LLM narration / tool calling → number check)
```

## Quick start (Windows, local PostgreSQL)

```powershell
py -m pip install -r requirements-dev.txt   # runtime + test/lint tools (production: requirements.txt)
copy .env.example .env            # set DATABASE_URL, JWT_SECRET_KEY and BACKUP_ENCRYPTION_KEY
py -m alembic upgrade head        # create or upgrade the schema
py scripts\seed_demo.py           # optional demo company; prints its login
py -m uvicorn main:app --reload   # API at http://127.0.0.1:8000/docs
py -m streamlit run streamlit_app.py   # dashboard at http://localhost:8501
py health_check.py                # verify everything
```

The API **refuses to start** if any of these is true:

- `JWT_SECRET_KEY` is missing, shorter than 32 bytes, or still the `.env.example` placeholder
- `JWT_ALGORITHM` is anything other than `HS256`, `HS384` or `HS512` (so `none` cannot be used)
- a token lifetime is outside its allowed range: 1–1440 minutes for access tokens, 1–90 days for
  refresh tokens

Generate the two keys with:

```powershell
py -c "import secrets; print(secrets.token_urlsafe(64))"                                  # JWT_SECRET_KEY
py -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"     # BACKUP_ENCRYPTION_KEY
```

### Docker

```bash
cp .env.example .env   # set JWT_SECRET_KEY and POSTGRES_PASSWORD
docker compose up --build
```

Migrations run automatically when the API container starts. Rate limits are stored in Redis, so they
hold across workers.

## Project layout

| Path | Purpose |
|---|---|
| `main.py` | FastAPI app: middleware, error handlers, router registration |
| `api/routers/` | HTTP endpoints, grouped by resource |
| `api/schemas.py` | Request and response models (the API contract) |
| `core/risk.py` | Risk rules, the only place risk labels are computed |
| `core/forecasting.py` | Holt-Winters / Holt / mean forecasting with intervals |
| `core/inventory_policy.py` | Safety stock, reorder point, order quantity |
| `core/sourcing.py` | Supplier offers, MOQ / multiple rounding, supplier selection rules, concentration |
| `core/ledger.py` | The inventory ledger: the only code that changes stock on hand; transfers; reconcile |
| `core/bom.py`, `core/bom_reports.py` | Bills of materials: structure rules (cycles, depth, validity), dependent demand, import; the tree and where-used reports |
| `core/lots.py`, `core/expiry.py` | Lots and per-lot stock, FEFO allocation and projection; the expiry-risk report |
| `core/money.py`, `core/fx.py` | Exact Decimal rounding; FX rates by date and conversion to the base currency |
| `core/currencies.py`, `core/units.py` | The accepted ISO 4217 currency codes and units of measure |
| `core/stock.py` | Locations and stock positions |
| `core/simulation.py` | Digital-twin simulation engine and Monte Carlo |
| `core/services.py` | Tenant-scoped data access and report composition |
| `core/billing.py` | Plans, trials, plan limits, read-only mode, usage metering, applying billing webhooks |
| `core/landed_cost.py`, `core/duty_rates.py`, `core/tariff_scenarios.py`, `core/countries.py` | 3.6: landed cost (unit cost + freight + insurance + duty + fees), the customer's duty rates, the tariff what-if, ISO country and HS code helpers |
| `core/emissions.py`, `core/emission_factors.py` | 3.7: the Scope 3 emissions estimate (spend-based goods, distance-based transport), coverage and data gaps, the switch-supplier comparison; the customer's emission factors and supplier lanes |
| `core/roi.py`, `core/roi_report.py`, `core/simple_pdf.py` | 3.8: the ROI metrics (stockouts predicted / avoided, revenue protected, working capital, excess, accuracy), the onboarding baseline and monthly cache; the one-page PDF and the monthly email job; a small dependency-free PDF writer |
| `signals/`, `core/external_signals.py` | 3.5: external risk signals: the provider interface, NWS / GDACS / RSS providers, safe XML; storage, caching, matching, alerts and the risk component |
| `core/jobs.py`, `core/snapshots.py`, `core/alerts.py`, `core/notify.py`, `worker.py` | Background jobs (idempotent runs), nightly risk snapshots, alert rules and lifecycle, email / Slack / Teams channels, the worker and its CLI |
| `core/sso.py`, `core/sso_oidc.py`, `core/sso_saml.py`, `core/mfa.py`, `core/scim.py` | 3.1: verified domains, IdP configs and enforcement; OIDC and SAML sign-in; TOTP MFA; SCIM 2.0 provisioning |
| `billing/` | Provider-agnostic billing layer: the `BillingProvider` interface and the Paddle, Stripe and "none" adapters |
| `ai/` | Assistant: intent detection, tools, optional LLM narration and tool calling (`analyst.py`), LLM provider adapters (`providers/`: Ollama, Anthropic, OpenAI), the number check (`factcheck.py`) and PII redaction (`redact.py`) |
| `security/` | JWT access and refresh tokens, passwords, roles, rate limiting, audit log, headers, CORS (`cors.py`) |
| `database/` | SQLAlchemy models and session |
| `migrations/` | Alembic migrations |
| `dashboard/`, `streamlit_app.py` | Streamlit UI (internal tool) |
| `web/` | 3.11: the customer web frontend (Next.js, BFF sign-in, typed API client); see [Web frontend](#web-frontend-311) |
| `scripts/` | `backup_db.py` (encrypted backups), `package_release.py` (clean release archives), `export_openapi.py` (OpenAPI document for the web client), `seed_demo.py`, `make_import_template.py` and `import_workbook.py` (the Excel onboarding workbook), `set_plan.py` (plans paid by invoice), `load_fx_rates.py` (global FX rates from the ECB or CSV), `reconcile_inventory.py` (stock vs ledger check), `demo_data/` (public-dataset demo builder and loader) |
| `tests/` | Pytest suite (domain engine, API, auth, tenant isolation, startup config, backups, packaging) |
| `SECURITY.md` | How to report a vulnerability |

Earlier prototypes are no longer part of the repo. They were moved to a sibling folder,
`supply_chain_digital_twin_archive/`, which is never committed or packaged.

## Locations and stock

Each company has one or more **locations** (`WAREHOUSE`, `DC`, `STORE` or `FACTORY`), each with a
code, city, ISO country, coordinates and IANA timezone. Every company starts with a default location,
**MAIN**. You can choose a different default in Administration; stock, orders and demand recorded
without a location go to the default.

- **Stock lives in `inventory_levels`**: one row per product per location, holding `on_hand`,
  `reserved` and an optional `safety_stock_override`. Risk is calculated on **available** stock
  (`on_hand − reserved`).
- **`products.inventory` is deprecated.** It is now a read-only network total, kept equal to the sum
  of `on_hand`. Writing it through the product API or the product import still works for products
  stocked only at the default location, where it sets that location's stock. For products stocked at
  more than one location the write is refused (409/422); use `/inventory-levels` instead. The field
  will be removed in a future release.
- **Demand per location** comes from that location's demand history, as the 28-day average. A
  location with stock but no history gets an *estimated* share of the product's network demand not
  already accounted for by other locations, split by on-hand stock and flagged `demand_estimated`.
- **Purchase orders** have a receiving location, and receiving one adds stock there. New orders cannot
  be sent to an inactive location (409); orders already open can still be received.
- **Network view** (no `location_id`): one row per product with stock summed over all locations. It
  also includes:
  - `locations_count` and `locations_at_risk`
  - `imbalance`: true when the network total looks fine but some location is HIGH risk
  - a `locations` breakdown, controlled by `breakdown`: `at_risk` (default) lists only locations that
    are not LOW risk or that need ordering, `all` lists every location, and `none` lists nothing
- **Location view** (`?location_id=X`): the same report for products stocked or sold at that location.
- **Protected locations:** a location holding stock, orders or demand history cannot be deleted, only
  deactivated. The default location cannot be deleted or deactivated.
- **Database-level isolation:** `inventory_levels`, and the location columns on `demand_history`,
  `purchase_orders` and `company_settings`, use **composite foreign keys**
  (`company_id, x_id` → `x(company_id, id)`). The database itself rejects a row that points at another
  company's product or location.

## Suppliers and sourcing

A product can be bought from several suppliers. Each **supplier offer** (`supplier_products`) records:

- the supplier's SKU
- the **purchase unit** the supplier sells in and its conversion factor (`purchase_uom`,
  `uom_factor`: 1 CS = 12 EA). It defaults to the product's base unit with a factor of 1.
- the unit cost and its currency, **per purchase unit**
- an optional lead time for this product, which overrides the supplier's default
- the minimum order quantity (MOQ) and order multiple, **in purchase units**
- a validity period (`valid_from` / `valid_to`; an empty end is open)

An offer is **active** when today falls inside its validity period. Periods for the same supplier and
product cannot overlap, which lets a price change be recorded as a new period.

**Preferred supplier.** `products.supplier_id` is the product's preferred supplier and is kept for
existing API clients. Offers mirror it:

- Every offer from the preferred supplier has `is_preferred = true`.
- Marking an offer preferred moves `products.supplier_id` to that supplier.
- Setting `products.supplier_id` the old way gives that supplier a basic offer if it has none.
- Deleting the last offer from the preferred supplier clears it.

**Order quantity.** Planning runs in the product's **base unit**. The supplier's terms are converted
into base units, and the quantity is rounded up to them:

- It is at least the MOQ, then rounded up to the next order multiple. The result is always a
  multiple, even when the MOQ itself is not one: MOQ 50 with multiple 12 orders 60.
- Orders are always **whole purchase units**. With 1 CS = 12 EA and MOQ 10 CS, a need of 125 EA
  orders 132 EA (11 CS).
- If nothing is needed, nothing is ordered.
- Each row returns the quantity actually needed (`unrounded_order_qty`), the rounded
  `recommended_order_qty` (base units), `recommended_purchase_qty` with `purchase_uom`, and a
  `rounding_reason`.

**Supplier selection.** Replenishment calculates a plan for every active offer, because safety
stock and the reorder point depend on that supplier's lead time and reliability. It then picks one
offer by rule:

| Rule | Picks |
|---|---|
| `PREFERRED` (default) | The preferred supplier's offer. If none is active, the best score. |
| `CHEAPEST` | The lowest landed cost: (unit cost + freight + insurance + duty + other fees, see [Landed cost and tariffs](#landed-cost-and-tariffs-36)) × the order quantity after that supplier's MOQ and multiple, converted to the base currency. With no freight, insurance, fees or duty recorded this is exactly the unit cost, as before 3.6. An MOQ that forces you to buy more counts against the offer. Offers without a cost, or in a currency without an exchange rate, cannot win. If no offer has a comparable cost, the preferred supplier is used. |
| `FASTEST` | The shortest lead time; ties go to the higher reliability. |
| `BEST_SCORE` | The highest 100 × (0.5 × reliability + 0.3 × speed + 0.2 × cost score). Speed is 1 − lead time ÷ the slowest offer. Cost score is the cheapest landed unit cost ÷ this offer's (0 if unknown). The weights are fixed. |

The company default is set in Administration → Sourcing (`supplier_selection_rule`), and
`GET /replenishment?rule=` overrides it for one request. Each row (and each location in the
breakdown) includes:

- the supplier chosen, `selection_rule` and `selection_reason`
- `suppliers_considered`
- `unit_cost` per purchase unit in the offer currency, and `unit_cost_base` per base unit in the base
  currency
- `estimated_order_cost` (exact, base currency), with `order_cost_basis` set to `supplier_cost`, or
  to the product's own cost basis when the offer has no cost

Purchase orders created from the Replenishment page go to the chosen supplier. Their expected date
uses that offer's lead time, and they record the agreed cost per base unit and its currency (see
below).

**Risk reports** use the lead time of the offer the product is bought from: the preferred active
offer, otherwise the fastest active offer. **Simulation** uses the supplier that replenishment would
choose.

**Alternative sourcing** (`POST /find-alternative-suppliers`) lists only suppliers with an active
offer for the product, never the company's other suppliers. Each comes with its terms, landed unit
cost, the difference from the current supplier, and its score. A product with no other offer
returns an empty list and a message explaining how to add one.

**Concentration risk** (`GET /supplier-concentration`, plus fields on `/supplier-risk` and a summary
in `/business-intelligence`) measures how much depends on single suppliers:

- Spend per product is daily demand × 365 × the cost per base unit of the offer it is bought from,
  in the base currency. Without an offer cost, the product's standard cost is used, else its price,
  and the product is counted as estimated.
- Each supplier gets its share of spend and of SKUs, and the number of products for which it is the
  only supplier.
- A supplier is **HIGH** when either share reaches `concentration_high_share` (default 50%) and
  **MEDIUM** from `concentration_medium_share` (30%).
- The summary adds the top supplier's share, the HHI index (0–10,000, sum of squared spend
  shares), and the share of spend on single-sourced products.

## Inventory ledger

Stock on hand is never overwritten. Every change is a row in `inventory_transactions`, written in the
**same database transaction** as the new `on_hand`, while that stock row is locked. So at every
commit:

```
inventory_levels.on_hand = SUM(inventory_transactions.quantity) for that product and location
```

| Type | Sign | Created by |
|---|---|---|
| `RECEIPT` | + | Receiving a purchase order (reference: the order) |
| `SHIPMENT` | − | `POST /inventory-adjustments` with `type: SHIPMENT` (e.g. reference a sales order) |
| `ADJUSTMENT` | ± | A manual change, with a **mandatory reason**: `POST /inventory-adjustments`, `PUT /inventory-levels` with `on_hand`, and opening stock or the deprecated `products.inventory` |
| `COUNT` | ± | A physical count, recorded as the difference to the counted quantity: `POST /inventory-adjustments` with `counted_quantity`, or the stock-levels import |
| `TRANSFER_OUT` / `TRANSFER_IN` | − / + | `POST /transfers`: always posted together, with the same quantity and the same transfer order as reference |

**What every row records:**

- the product, location, type and signed quantity (in the product's base unit)
- `balance_after`, the on-hand right after the row was posted
- the reason
- what caused it (`reference_type` and `reference_id`)
- an optional lot or batch code (`lot_id`)
- when it happened (`occurred_at`, which may be in the past, from the year 2000, but not the
  future) and when it was recorded. Times are stored in UTC: a time sent with an offset
  (`2026-07-01T09:30:00+02:00`) is converted, and a time without one is taken as UTC.
- the user, taken from the login (never from the request)
- a note

**Rules:**

- **Reasons.** `DAMAGE`, `LOSS`, `THEFT`, `FOUND`, `CORRECTION`, `RETURN`, `SAMPLE`, `EXPIRY`,
  `OPENING` and `OTHER`. A reason is required for adjustments and counts, and `OTHER` also needs a
  note.
- **No negative stock.** A movement that would take stock below zero is refused (409) and writes
  nothing.
- **References.** Clients may send their own `reference_type` (letters, digits and `_`, such as
  `SALES_ORDER`). `PURCHASE_ORDER`, `TRANSFER_ORDER`, `IMPORT` and `MIGRATION` are set only by the
  system, so a manual movement cannot pass for a receipt, transfer, import or opening balance.
- **Concurrency.** Two movements for the same stock, such as two receipts or opposite transfers,
  are applied one after the other, never lost. The very first movement for a product at a location
  creates its stock row safely even when two requests race. Everything that locks several stock rows
  (transfers, imports, reconcile) locks them in stock-row id order, so they cannot deadlock each
  other. If PostgreSQL still aborts a transaction as a deadlock or serialization failure, the client
  gets 409 "Please retry" and nothing was written. All of this is tested against PostgreSQL.
- **Back-dated movements.** `balance_after` is the balance at the moment the row was posted. A
  movement dated in the past is listed by its `occurred_at`, so in that list its `balance_after` is
  not a running total of the rows around it. `on_hand` and reconcile are not affected.
- **Append-only.** There are no edit or delete endpoints; fix a mistake with a new adjustment.
  Products and locations with ledger history cannot be deleted (409), so the trail cannot be erased.
  Reservations and the safety-stock override are settings, not stock, so they are not in the ledger.
- **Imports.** The stock-levels import is a count: each changed product and location gets a `COUNT`
  row (reason `CORRECTION` unless the request names another). Rows that do not change write nothing.
- **Transfers** happen immediately. The source location may be inactive, so you can empty it; the
  destination must be active.

**Reading the ledger:**

- `GET /inventory-transactions` filters by product, location, type (repeatable), reference, user,
  lot and date range (`date_from`/`date_to`, inclusive). It returns newest first, with paging and
  `X-Total-Count`.
- `GET /inventory-transactions/export.csv` takes the same filters and is capped at 1,000,000 rows.
  The file is written in full first, in memory up to 8 MB and then in a temporary file. The database
  connection is released before sending, so a slow download never holds one of the shared
  connections.
- Text cells that a spreadsheet would run as a formula (`=`, `+`, `-`, `@`) are prefixed with `'`.
- User emails are shown only to owners and admins; viewers see user ids.

**Reconcile:**

```powershell
py scripts\reconcile_inventory.py                # report differences for every company
py scripts\reconcile_inventory.py --company 7    # one company
py scripts\reconcile_inventory.py --fix          # set on_hand to the ledger sum (the ledger is the truth)
```

It exits with code 1 when differences exist, so it can run daily as a monitor. Differences can
only appear if someone writes to `inventory_levels` directly in the database.

It is safe while the API is running. Differences are found in a single statement, so a movement
committing at the same moment cannot show up as a false difference. With `--fix`, each stock row is
locked and its ledger sum is read again before it is written, so a movement posted between the check
and the fix is kept. It also checks every lot's balance against its ledger rows, and that no
product's lots add up to more than its on-hand.

## Lots and expiry

Turn on `track_lots` for a product (food, pharma, chemicals) to hold its stock in **lots** with
expiry dates. `shelf_life_days` sets the expiry of a new lot received without one. Products that do
not track lots behave exactly as before; for them a `lot_code` stays a free-text tag.

**Rules for lot-tracked products:**

- **Stock coming in names its lot.** This covers receiving a purchase order (`lot_code`, optional
  `expiry_date`), a positive adjustment, a count, and a stock-levels import row. A new lot is created
  on its first receipt. Its expiry comes from the request, or from the shelf life counted from the
  receipt day. A receipt that contradicts a lot's recorded expiry is refused (409); correct the lot
  with `PATCH /lots/{id}`.
- **Stock going out** names its lot, or is taken **FEFO** (first expiring, first out). A
  `SHIPMENT` without `lot_code` writes one ledger row per lot used, earliest expiry first, and never
  takes expired lots. The response is the last row, and `X-Transaction-Ids` lists them all.
  Transfers work the same way, and a lot keeps its expiry date at the destination.
- **Counts** of a lot-tracked product name the lot counted. `on_hand` / `counted_quantity` is then
  that lot's quantity at the location.
- **Expired lots** are written off with an `ADJUSTMENT`, reason `EXPIRY`, naming the lot.
- **Stock from before tracking.** When tracking is switched on for a product that already has stock,
  that stock has no lot and no expiry. It can still go out (FEFO takes it after the lots), but new
  stock must come in with a lot. The deprecated `products.inventory` field and the Inventory column
  of the product import are refused for lot-tracked products.
- `lot_levels` holds each lot's stock per location. It is updated in the same transaction as
  the ledger row, under the same stock-row lock, so it cannot drift. It is also reconciled.

**Planning:**

- **Expired lots are not available.** They stay in `on_hand` until written off, but risk,
  replenishment and the simulation use `available` stock without them. Report rows show them as
  `expired`.
- **Expiry risk** (`GET /expiry-risk?days=30&location_id=`; dashboard page *Expiry Risk*). For
  each product and location, unexpired lots are consumed earliest expiry first at the location's
  planning demand (the daily demand the risk reports use). What a lot still holds on its expiry date
  is at risk, valued at unit cost. Lots already expired are listed too.
- **Simulation.** Lots are consumed FEFO and receipts expire after the shelf life. Stock left after
  its last usable day is removed and reported as `waste` (deterministic), `expected_waste` (Monte
  Carlo) and `impact.waste_cost`.

**Endpoints:**

- `GET /lots` (filters: product, location, `expiring_within_days`, `in_stock`)
- `GET /lots/{id}`
- `POST /lots` (register a lot ahead of its receipt)
- `PATCH /lots/{id}` (correct its expiry or supplier)
- `GET /inventory-transactions?lot_id=&lot_code=`

## Bills of materials (manufacturers)

Products have a **type** (`product_type`):

| Type | Meaning |
|---|---|
| `RAW` | Raw material, bought |
| `COMPONENT` | A part or sub-assembly; may have its own bill of materials |
| `FINISHED` | A finished good, made from components |
| `RESALE` | Bought and sold as is (the default, and every product from before 2.6) |

Only `FINISHED` and `COMPONENT` products can have a bill of materials. A product that has one cannot
be changed to `RAW` or `RESALE` (409) until its lines are deleted.

**Lines** (`boms`): one line says that one base unit of the parent needs `quantity_per` base units of
the component, in the component's own base unit. Scrap is added on top:

```
gross quantity = quantity_per / (1 − scrap_rate)          0 ≤ scrap_rate < 1
```

For example, 2 tubes with 20% scrap = 2.5 tubes per frame. A line is valid from `valid_from` to
`valid_to` (inclusive; an empty end is open). Lines for the same parent and component must not
overlap in time, so a recipe change is recorded as a new line.

**Rules** (for single lines and imports alike):

- **No cycles.** A product can never need itself, directly or through sub-assemblies. The check runs
  against **every** line of the company, whatever its validity window. A structure that would be
  cyclic for some combination of dates is refused too. That is stricter than strictly necessary, but
  simple and safe. The error names the loop: `FRAME -> BIKE -> FRAME`.
- **At most 20 levels** below a top-level product.
- **Concurrency.** Every BOM write takes a company-wide lock first (a PostgreSQL transaction advisory
  lock). Two requests adding A → B and B → A at the same moment are applied one after the other, so
  the second sees the first and is refused. Tested against PostgreSQL.
- Deleting a product deletes its own BOM. A product still used as a component cannot be deleted
  (409), and the database refuses it too. Its base unit is locked once it is on any BOM line, like
  stock and demand.
- The database enforces positive quantities, scrap in [0, 1), parent ≠ component, ordered validity
  dates and composite tenant foreign keys to products. Overlaps and cycles are enforced by the
  application under the lock.

**Dependent demand.** Planning uses the lines valid **today**. A component's daily demand is its own
(independent) demand plus, for every parent, the parent's total daily demand × the gross quantity,
through every level. Parents are always planned before their components. The parent's planning
demand (`daily_demand`, the 28-day average) is what is exploded.

- Risk, stockout, replenishment, simulation and expiry risk all use the total. Report rows show the
  split: `daily_demand` (total) = `independent_demand` + `dependent_demand`.
- Products that are on no BOM are unchanged: `dependent_demand` is 0.
- The explosion is at **network** level. At a location, a component's dependent demand is split over
  the locations that stock it, by on-hand share (equally if all are empty). A component stocked
  nowhere gets it at the default location, so it shows up as short there.
- Forecasts (`/products/{id}/forecast`) stay the product's own demand.
- Cost: one extra query per report. The explosion runs in memory over the BOM products only.

**Simulation of a made product.** For a product with a BOM, replenishment orders in the simulation
are **production orders**. Their lead time is the product's supplier offer: set up your plant or
contract manufacturer as a supplier, with the production lead time. On the day an order is placed,
it can only be as large as the components on hand allow. That is the smallest component stock ÷
gross quantity, the **bottleneck**. The components are then used up, and their open purchase orders
due within the horizon top them up. The response's `bom` block shows:

- per direct component: stock, inbound, the share allocated to this product, and the units it allows
- `buildable_units` now and with inbound, and `bottleneck` / `bottlenecks`
- `produced`, `production_capped`, `first_capped_day` and `binding_component` (the component that
  stopped production first)
- `lost_sales_from_components`: lost sales compared with the same scenario with unlimited components

A component that is shared with other products, or also sold on its own, is **allocated** by its
share of the component's total demand, so the same stock is not counted twice. Sub-assemblies count
their own stock only. Simulating a component adds its dependent demand to its own forecast.

**Where used** (`GET /boms/where-used`):

- `?component_id=` lists every product that needs the component, at any level. Each row has the
  `level`, up to 10 `paths` (`BIKE → FRAME → TUBE`) and `quantity_per_unit` (summed over all paths).
  It also has `component_buildable_units`, the units the component's stock alone covers, the
  product's own `risk` and coverage, and `component_risk`.
- `?supplier_id=` lists the components bought from that supplier (an active offer, or the preferred
  supplier), whether each is **single-sourced**, and every product that needs them (`via`).
- A row is `at_risk` when the component may run out (risk HIGH or MEDIUM) or the product itself is
  HIGH risk. For a single-sourced component, the supplier's own risk counts too.
- `finished_only=true` keeps only `FINISHED` products. This report loads the whole company's
  planning context (about 1 s for 10,000 products).

**Tree** (`GET /products/{id}/bom?quantity=&on=&location_id=`): every level depth first, with the
gross and extended quantity of each line. `requirements` totals each component over the tree
against its available stock (gross requirements: sub-assembly stock is not netted off).
`buildable_units` and `bottlenecks` are from the direct components.

**Endpoints:**

- `GET /boms?parent_id=&component_id=&active_only=`, `POST /boms`, `GET/PATCH/DELETE /boms/{id}`
  (PATCH changes quantity, scrap and validity; parent and component never change)
- `POST /boms/bulk` (atomic import by product code)
- `GET /boms/where-used`, `GET /products/{id}/bom`
- `GET /products?product_type=`

Admins write, viewers read. The dashboard page **Bill of Materials** has the tree, the where-used
view (by component or supplier) and the lines.

## Money, currencies and units

**Exact numbers.** Money and quantities are never floating point:

| What | Database | API |
|---|---|---|
| Money (prices, costs, values) and quantities (stock, demand, orders, plans) | `NUMERIC(18,4)` | Decimal string, e.g. `"1234.5000"` |
| UoM conversion factors | `NUMERIC(18,6)` | Decimal string |
| FX rates | `NUMERIC(20,10)` | Decimal string |
| Days, ratios, scores, percentages, forecasts, simulation statistics | float | JSON number |

- Requests may send these values as JSON numbers or strings. They are stored with 4 decimals, using
  commercial rounding (`ROUND_HALF_UP`: 2.34565 → 2.3457).
- Money totals are summed exactly, so 0.1 + 0.2 = 0.3.
- Statistics (forecasting, standard deviations, safety-stock maths, Monte Carlo) run in float, and
  their results are rounded back to exact quantities.

**Currencies.** Every price and cost stores its ISO 4217 currency: products have `price_currency`
and `cost_currency`, supplier offers and purchase orders have `currency`. Unknown codes are rejected,
and imports name the row. The company's `base_currency` (Administration → Sourcing) is what reports
are in. It can be changed at any time; reports then convert into the new base.

**FX rates by date** (`fx_rates`). A rate says 1 `from_currency` = `rate` `to_currency`, from
`effective_date` until the next rate for the same pair. Reports use the rate in effect on the
relevant date:

| Value | Converted at the rate on |
|---|---|
| Stock value, offer cost comparison, spend, order cost estimates | today |
| Open purchase orders (working capital) | the order date |

Lookup order:

1. the company's own rate, direct (A→B), then inverse (B→A, 1/rate)
2. the **global** rate, direct then inverse
3. a cross rate through EUR (A→EUR × EUR→B)

With no rate at all, the value is flagged (`value_basis: "no_rate"`, `order_cost_basis: "no_rate"`)
and never guessed. `GET /fx-rates/lookup?from_currency=EUR&on=2026-03-01` shows which rate a report
would use and where it came from.

- **Company rates** come from Administration → Sourcing (add, delete, CSV import) or
  `POST /fx-rates/bulk`.
- **Global rates** have `company_id` NULL. Every company can read them; no company can write or
  delete them, and that is tested. The operator loads them with:

  ```powershell
  py scripts\load_fx_rates.py --ecb daily     # today's ECB euro reference rates (~30 currencies)
  py scripts\load_fx_rates.py --ecb hist      # full history since 1999
  py scripts\load_fx_rates.py --csv rates.csv # from_currency,to_currency,rate,effective_date
  ```

  The script only fetches the fixed HTTPS ECB URLs, with a 20 MB size limit and a timeout. It refuses
  XML containing a DOCTYPE or entity declaration, validates every row, and writes all or nothing.
  Schedule `--ecb daily` once a day (Windows Task Scheduler or cron) if you want global rates. The
  ECB publishes reference rates free of charge; check the ECB's terms of use for your use case.

**Units of measure.** Each product has a `base_uom` (default `EA`) from a fixed list: count units
(EA, PR, DZ, PK, BX, CS, CT, BG, BT, CN, RL, ST, KT, PL, DR, TO), mass, volume, length, area and time.

- Stock, demand, purchase orders and all planning are in the base unit.
- A supplier offer can be in another `purchase_uom` with a `uom_factor`.
- Changing a product's base unit is refused (409) once it has stock, demand or orders, because every
  stored quantity would silently change meaning.
- Changing an offer's purchase unit requires restating its factor.

**Unit cost, inventory value and working capital.** Products have a `unit_cost` (standard cost per
base unit, in `cost_currency`), separate from the selling `price`. Stock is valued at **cost**, using
per base unit, in base currency, at today's rate, the first of:

1. the product's standard cost (`value_basis: "standard_cost"`)
2. the current supplier offer's cost (`"supplier_cost"`)
3. the selling price, as an estimate (`"price"`)

Reports and business intelligence return:

- `inventory_value` at cost, and `inventory_value_at_price`
- `open_order_value`: open purchase orders, each at the rate on its order date; orders without a
  recorded cost are valued at the product's cost basis and counted in `open_orders_cost_estimated`
- `working_capital`: stock at cost plus open orders
- counts of products valued at price or without any value

**Purchase order cost.** New orders record `unit_cost` per base unit and its `currency`. If not given,
they are taken from the supplier's active offer (cost ÷ factor). Orders placed before this release
have no cost.

## Security model

- **Global FX rates are the one shared table.** Rows in `fx_rates` with `company_id` NULL are
  readable by every company and writable only by the operator script, never through the API.
  Companies' own rates stay private.
- **Tenant isolation.** Every business table has `company_id`. The company always comes from the
  JWT, never from the request body, and every service function filters by it. The AI assistant's
  tools receive the same `company_id`, and the optional LLM only sees facts already computed for
  that company. `tests/test_tenant_isolation.py` checks every endpoint, including the assistant.
- **Authentication.** Access tokens last 30 minutes. Refresh tokens last 7 days, are stored
  server-side and rotate on every use. Reusing an old refresh token revokes all of that user's
  sessions. Logging out, changing a password or being deactivated revokes them too.
- **Roles.**
  - `OWNER`: everything. Only owners can add users, change roles or deactivate users, and manage
    billing (`/billing`), SSO / SCIM (`/sso`), and (3.2) the data export, retention and account deletion
    (`/privacy`; ADMIN may read the retention settings).
  - `ADMIN`: manage data and settings, and view the user list and audit log.
  - `BUYER` (3.9, 3.10): also creates, runs, shares and deletes its own saved scenarios; reads everything; writes only purchase orders (create, submit, send, record supplier
    confirmations, receive, close, cancel, drafts from recommendations). Never approves, never changes
    settings, rules or users. SSO / SCIM may grant it (never OWNER).
  - `VIEWER`: read only.
  Roles are read from the database on every request, so a change takes effect immediately.
  `tests/test_roles.py` finds every route automatically and fails if:
  - a write endpoint has no role check
  - a VIEWER can write anywhere, or a BUYER anywhere outside purchasing
  - a `/portal` route accepts anything but a supplier token (see [Supplier portal](#supplier-portal))
  - an ADMIN can reach user management or billing
  Apart from sign-up, sign-in and token refresh, the only route without a token is the billing
  webhook, which is authenticated by the provider's signature instead (3.1 adds the SSO sign-in
  routes under `/auth/sso`, the MFA step `/auth/mfa/verify` and SCIM `/scim/v2` with its own token;
  see [Single sign-on, MFA and SCIM](#single-sign-on-mfa-and-scim)).
- **API keys and webhooks.** Keys (`X-API-Key`) are stored as an HMAC with a server pepper and shown
  once. They map to VIEWER/ADMIN by scope, never OWNER, and never reach users, billing, SSO or key
  management. Webhooks are signed, SSRF-guarded and never follow redirects. See
  [Public API and webhooks](#public-api-and-webhooks).
- **Passwords.** Argon2 hashing; at least 10 characters with a letter and a number. Login timing does
  not reveal whether an account exists, and registration conflicts return one generic message.
- **Sign-in throttling and sessions (3.12, migration 0026).**
  - Per account: after 5 wrong passwords in a row, sign-in is refused for 1, 2, 4, 8 and then at most 15 minutes
    (`security/throttle.py`; the supplier portal uses the same rule). Tries while refused are not counted, so nobody
    can keep an account locked by guessing, the answer stays the generic "Invalid email or password", and a
    successful sign-in resets the count.
  - Every access and refresh token carries the user's `token_version`. Changing the password, turning MFA off,
    deactivating a user and "sign out everywhere" (`POST /auth/logout` without a refresh token) bump it, which ends
    every token issued before at once. Turning MFA **on** revokes all refresh tokens but lets access tokens run
    out (so the user can save the recovery codes). Tokens from before 3.12 count as version 0 and keep working.
  - `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` is now at most 60 (was 1440); startup fails above that.
  - A refresh token is claimed with one atomic update: two concurrent refreshes with the same token cannot both
    succeed (the loser is treated as reuse and every session of the user ends).
- **Email verification on self sign-up (3.12, migration 0027; `core/email_verification.py`).**
  - With `REQUIRE_EMAIL_VERIFICATION=true` (default) `POST /auth/register` creates the company and its OWNER
    unconfirmed and answers `202 {"verification_required": true, "email": ...}` without tokens. A link
    (`<WEB_APP_URL>/verify-email?token=...`) is emailed through the `SMTP_*` settings; the token is 256 random bits,
    only its SHA-256 is stored, it works once and expires after `EMAIL_VERIFICATION_HOURS` (default 24).
  - `POST /auth/verify-email {token}` confirms the address and signs in (the same answers and checks as
    `/auth/login`: SSO enforcement, data region, MFA). A used, unknown or expired link gets one generic 400.
  - `POST /auth/login` by an unconfirmed owner: the generic 401 for a wrong password (counted by the throttling),
    and only after the **correct** password `403 {"detail": ..., "code": "email_unverified"}`. Access tokens of an
    unconfirmed user are refused too (no sign-in path issues one; defence in depth).
  - `POST /auth/resend-verification {email}` always answers the same `202`, whether or not the address has an
    account waiting (no account discovery); 3 per minute and 10 per hour per IP, and at most one email per account
    per minute. A new link replaces the old one.
  - Without SMTP sign-up is refused with `503` (no account nobody could open); the API logs a warning at start-up
    when `ALLOW_REGISTRATION=true`, `REQUIRE_EMAIL_VERIFICATION=true` and `SMTP_HOST` is empty.
  - Users created any other way (SSO / SCIM, added by an owner, scripts) are verified at creation; existing users are
    verified by the migration. The worker deletes a self-registered company whose only user is still unconfirmed
    after 72 hours (`py worker.py run-once --job unverified_signups`; nightly in the loop); a company with any other
    user is never touched. Audit actions: `EMAIL_VERIFICATION_SENT`, `EMAIL_VERIFIED`, `LOGIN_EMAIL_UNVERIFIED`.
- **Password reset (3.12, migration 0028; `core/password_reset.py`).**
  - `POST /auth/forgot-password {email}` always answers the same `202` (no account discovery; 3 per minute and 10
    per hour per IP, one email per account per minute). An active password account gets a link
    (`<WEB_APP_URL>/reset-password?token=...`): 256 random bits, only the SHA-256 stored, single use, expires after
    `PASSWORD_RESET_MINUTES` (default 60, 10-1440); a newer link replaces the older one. SSO-only and deactivated
    accounts get nothing. Without SMTP it answers `503` (ask the owner instead).
  - `POST /auth/reset-password {token, new_password}` (password rule as at sign-up) sets the password, ends every
    session of the user, clears a sign-in lock and confirms the address. It does **not** sign in, so two-step
    sign-in still applies at the next sign-in. A used, unknown or expired link gets one generic 400.
  - An OWNER can help a member of their company: `POST /users/{id}/send-password-reset` emails the link (also a way
    to invite a user added with a placeholder password; 503 without SMTP), and `POST /users/{id}/temporary-password`
    returns a random temporary password once and signs the member out everywhere. Not for oneself (400), and 404
    for another company's user. In the web app: Administration → Users.
  - The operator can help an owner who is locked out: `py scripts/reset_password.py --email <address>` prints a
    temporary password once (check who is asking first).
  - Audit actions: `PASSWORD_RESET_REQUESTED`, `PASSWORD_RESET`, `PASSWORD_RESET_SENT_BY_OWNER`,
    `TEMPORARY_PASSWORD_SET` (the target user id, never a password or token).
- **Terms at sign-up (3.12, migration 0028).** `POST /auth/register` needs `"accept_terms": true` (422 otherwise);
  the time and `core.legal.TERMS_VERSION` are stored on the owner (`users.terms_accepted_at`, `terms_version`). The
  sign-up page has the checkbox with links to `/terms` and `/privacy`.
- **Other protections.**
  - Per-IP rate limits. The client address comes from (1) `X-SCDT-Client-IP`, only with the shared
    `CLIENT_IP_SECRET` (the web app sends both, so the limits see real users and not the web server, even though
    the API must stay public for SSO, SCIM, webhooks and `/v1`); (2) with `TRUST_PROXY_HEADERS=true`,
    `X-Forwarded-For` read from the **right** (`TRUSTED_PROXY_HOPS` entries were added by your own proxies;
    anything further left is written by the client and never trusted); (3) the connecting address. In production
    use `RATE_LIMIT_STORAGE_URI=redis://...` with more than one worker (startup warns about `memory://`).
  - Every request is written to the audit log with its user and company. Query values that are credentials or
    personal data (`code`, `state`, `hmac`, `token`, `login_hint`, `email`, SAML fields...) are stored as `[redacted]`.
  - `/docs`, `/redoc` and `/openapi.json` (every internal and admin route) are off when `APP_ENV=production`
    unless `API_DOCS_ENABLED=true`; the public API's `/v1/docs` stays on.
  - CSV exports (ledger, emissions and the privacy export) neutralise text a spreadsheet would run as a formula.
  - Security headers are set on every response; HSTS is controlled by `ENABLE_HSTS`.
  - Request bodies over `MAX_REQUEST_BODY_MB` (default 32) are refused with 413 before
    authentication or parsing, including chunked uploads without a `Content-Length`.
  - Validation errors never echo submitted values.
  - Positive values (order quantities, MOQs, unit factors, FX rates) must stay positive after
    rounding: `0.00001` is rejected instead of being stored as 0.
  - Numbers must be finite and within ±1,000,000,000,000. Python's JSON parser accepts `NaN` and
    `Infinity`. Once stored, they or huge values would overflow cost and value calculations and break
    reports for the whole company.
  - Offer writes, the offers bulk import and supplier changes made through products lock the
    affected product rows, so concurrent requests cannot create overlapping offers.
  - Two requests creating the same row at once (same location code, same stock level) get a
    generic 409 "please retry" instead of a 500; constraint names and values are not returned.
  - LLM failures are logged by error type only, never the provider's message.
  - Database errors are logged without their query parameters (`hide_parameters`), so emails,
    password hashes and customer data never reach the logs.
- **Secrets.** Secrets come only from environment variables, and startup fails on weak JWT keys.
  `.env`, backups, logs and keys are blocked by `.gitignore`, `.dockerignore`, a pre-commit hook and
  CI, and the release packager re-checks them. See [SECURITY.md](SECURITY.md) for reporting
  vulnerabilities.

## Single sign-on, MFA and SCIM

3.1 adds enterprise sign-in. Setup for Entra ID, Okta, Google Workspace and generic SAML, and SCIM for Entra / Okta:
[docs/security/sso.md](docs/security/sso.md). Dashboard: **Security** page (MFA for everyone, SSO for owners) and a
**Sign in with SSO** tab on the sign-in screen.

- **Verified domains.** The owner adds an email domain and publishes the TXT record
  `_scdt-verification.<domain>` = `scdt-verification=<token>`. A domain is verified by one company only; public
  mailbox domains are refused. SSO and SCIM only sign in or create users in the company's verified domains, and a
  user of another company is never linked.
- **OIDC** (Authlib / joserfc): authorization code + PKCE, state and nonce; the id_token is verified against the
  provider's JWKS (asymmetric algorithms only) with `iss`, `aud`/`azp`, `exp`/`iat`/`nbf` within
  `SSO_CLOCK_SKEW_SECONDS`, and the nonce is remembered so a token cannot be replayed.
- **SAML 2.0** (signxml + lxml, no hand-made crypto): signed Response or Assertion verified against the configured
  certificate only, exactly one Assertion per response (signature wrapping), no DTDs (XXE), SHA-256+ only, Audience,
  Destination / Recipient, NotBefore / NotOnOrAfter with skew, InResponseTo of our own request (no unsolicited
  responses), single-use RelayState and assertion ids remembered until they expire.
- **Tokens.** After the IdP, the web app gets a one-time 60-second code (`?sso_code=`) and exchanges it with
  `POST /auth/sso/exchange` for the usual access + refresh tokens. No token is ever put in a URL. Since 3.12 the
  code is always bound to the browser that started the sign-in: `/start` requires `exchange_challenge` (S256 of a
  random verifier the web app keeps in a short-lived cookie) and the exchange requires the verifier, so a code from
  someone else's sign-in cannot be planted on a victim (login CSRF). The Streamlit dashboard therefore offers
  password sign-in only; SSO users sign in on the web app.
- **Enforcement.** The owner can make SSO the only way in. Break-glass owners (password + TOTP MFA) keep password
  sign-in; enforcement needs one, and the last one cannot be removed while it is on.
- **TOTP MFA** for password users (pyotp): enrol, activate, 10 single-use recovery codes, two-step sign-in
  (`mfa_token` then `POST /auth/mfa/verify`), a code is never accepted twice, per-user lock after
  `MFA_MAX_FAILURES` wrong codes in 15 minutes.
- **SCIM 2.0** (`/scim/v2`): Users and Groups with filter and paging, per-company bearer tokens (hashed, shown
  once). Deactivation revokes refresh tokens and the user's access tokens fail on the next request. IdP groups map
  to VIEWER / ADMIN, never OWNER; owner accounts are read-only through SCIM.
- **Secrets.** OIDC client secrets and TOTP secrets are encrypted with `SSO_ENCRYPTION_KEY` (bound to their row),
  never returned or logged; recovery codes and SCIM tokens are stored as SHA-256 digests. None of it is backed up.

| Endpoint | Who | What |
|---|---|---|
| `POST /auth/sso/discover` | public | `{email}` -> `{sso, start_url}` (depends on the verified domain only) |
| `GET /auth/sso/{config_id}/start` | public | redirect to the IdP (`login_hint` optional, `exchange_challenge` required) |
| `GET /auth/sso/oidc/callback`, `POST /auth/sso/saml/acs` | IdP (browser) | validate, then redirect to the dashboard with `sso_code` / `sso_error` |
| `GET /auth/sso/saml/{config_id}/metadata` | public | our SP metadata |
| `POST /auth/sso/exchange` | public | `{code, code_verifier?}` -> tokens |
| `GET /auth/mfa`, `POST /auth/mfa/enroll`, `/activate`, `/disable`, `/recovery-codes` | signed-in user | own MFA |
| `POST /auth/mfa/verify` | public | `{mfa_token, code \| recovery_code}` -> tokens |
| `GET/POST /sso/configs`, `GET/PATCH/DELETE /sso/configs/{id}` | OWNER | identity providers |
| `GET/POST /sso/domains`, `POST /sso/domains/{id}/verify`, `DELETE /sso/domains/{id}` | OWNER | verified domains |
| `GET/PUT /sso/enforcement`, `PUT /sso/break-glass/{user_id}` | OWNER | SSO-only sign-in |
| `GET/POST /sso/scim-tokens`, `POST /sso/scim-tokens/{id}/rotate`, `DELETE /sso/scim-tokens/{id}` | OWNER | SCIM tokens |
| `GET /sso/scim-groups`, `PATCH /sso/scim-groups/{id}` | OWNER | group -> role mapping |
| `/scim/v2/Users`, `/Users/{id}`, `/Groups`, `/Groups/{id}`, `/ServiceProviderConfig`, `/ResourceTypes`, `/Schemas` | SCIM token | provisioning |

None of these accept an API key.

## Privacy, GDPR and data residency

3.2 adds what EU, UK and Canadian customers ask for. Dashboard: **Privacy** page (owners). Operator guides:
[docs/deployment.md](docs/deployment.md) (regional stacks), [docs/privacy/data-map.md](docs/privacy/data-map.md)
(every personal-data column, cookies), [docs/legal/](docs/legal/) (subprocessor list and DPA **templates** for a
lawyer to review).

- **Data residency.** One independent stack per region (own database, backups, keys, providers), set by
  `DEPLOYMENT_REGION` (`eu`, `na`, `uk`, `ca`...). Companies are stamped with the region they register in; a stack
  refuses (403) sign-in, MFA, SSO, token refresh, access tokens, API keys and SCIM for another region's company, and
  its jobs skip it. No cross-region calls or replication exist.
- **Export.** `POST /privacy/export` (OWNER, signed in) returns a ZIP with `json/<table>.json`, `csv/<table>.csv`
  and `manifest.json` for every table that references the company, found through the SQLAlchemy metadata (new tables
  are included automatically). Columns named like a credential (password, secret, token, hash, API key, credential,
  encrypted) and Slack / Teams webhook URLs are never read: they come out as `"[redacted]"`. Short-lived SSO /
  Shopify bookkeeping tables are listed with their counts but not exported. Built table by table in a temporary
  file (deleted after sending; stale ones removed nightly), 3 per hour, audited (`PRIVACY_EXPORT`, counts only).
- **Account deletion.** `POST /privacy/delete-account` needs the owner's password, the MFA code when MFA is on, and
  the phrase `DELETE <company name>`. The company is locked at once: only owners can sign in, read, export and
  cancel (`POST /privacy/delete-account/cancel`); other users, API keys and SCIM get 403, and the nightly risk job
  and scheduled syncs skip it. After `DELETION_GRACE_DAYS` (30) the nightly privacy job cancels the provider
  subscription (best effort; otherwise the deletion log says `MANUAL` with the provider reference), deletes every
  row of every company table children-first (order derived from the metadata), removes references to the company's
  users from rows of no company, deletes the users and the company, and writes a `company_deletion_log` row (former
  id, region, timestamps, row counts; no personal data). Integration credentials are deleted with their rows; revoke
  the app / API user on the ERP side too. Backups holding the company rotate out after `BACKUP_RETENTION_DAYS`
  (stated in the response as `backups_expire_at`).
- **Retention.** Per company (`GET /privacy/settings` OWNER and ADMIN, `PUT` OWNER): audit-log, demand-history and
  resolved-alert retention in days (empty: keep forever, the default; minimums 90, 180 and 30 days so security
  reviews and forecasting keep working) and `ip_mask_after_days` (default 30): older audit IPs become `/24` (IPv4)
  or `/48` (IPv6) and user agents are removed. Audit rows of no company (failed sign-ins) follow
  `SYSTEM_AUDIT_LOG_RETENTION_DAYS` and `PRIVACY_IP_MASK_DAYS`, and lose their details (the typed email).
- **The privacy job** runs with the nightly job in `worker.py` (one `job_runs` row per day, batched deletes, counts
  recorded, retried up to `JOB_MAX_ATTEMPTS`), or `py worker.py run-once --job privacy`.
- **Cookies.** No analytics or tracking anywhere; Streamlit's usage statistics are switched off
  (`.streamlit/config.toml`). A future web frontend must ask for consent before any analytics (see the data map).

| Endpoint | Who | What |
|---|---|---|
| `GET /privacy/settings` | OWNER, ADMIN | retention settings, the company's region, the minimums |
| `PUT /privacy/settings` | OWNER | change retention / IP masking (422 below a minimum) |
| `POST /privacy/export` | OWNER | the ZIP (`application/zip`) |
| `GET /privacy/delete-account` | OWNER | deletion status, grace and backup dates, the confirmation phrase |
| `POST /privacy/delete-account` | OWNER | `{password, code? \| recovery_code?, confirmation}` -> 202, scheduled |
| `POST /privacy/delete-account/cancel` | OWNER | cancel during the grace period |

None of these accept an API key, and none are blocked by billing read-only mode.

## Billing

Subscription billing is **off by default** (`BILLING_PROVIDER=none`): no plan limits, no trial expiry,
nothing read-only, no usage metering. Self-hosted installs and existing deployments behave exactly as
before. Turn it on with `BILLING_PROVIDER=paddle` (or `stripe`).

**Why Paddle first (selling from Pakistan).** Paddle is a *merchant of record*: Paddle sells to the
customer, collects and remits VAT / GST / US sales tax in every country, handles invoices and
chargebacks, and pays out to the seller. A seller based in Pakistan does not need to register for tax
in the USA, Canada or the EU, and Stripe accounts are not available to Pakistani businesses directly.
Stripe is kept as a second adapter behind the same interface. With Stripe the seller is the merchant
and handles tax itself (for example with Stripe Tax).

**Design.**

- `billing/` holds one `BillingProvider` interface (`billing/base.py`) with three adapters: `paddle.py`
  (Paddle Billing, the current API, not Paddle Classic), `stripe.py` and `manual.py` (`none`). Adapters
  only talk to the provider. Every outbound call goes over HTTPS, with a timeout, no redirects, a size
  cap and a JSON check. No SDK is needed (`requests` only). Logs carry the provider and HTTP status,
  never bodies, keys or customer emails.
- `core/billing.py` holds the rules: plans and limits, trials, read-only mode, metering and applying
  webhook events.

**Plans** (`plans` table, seeded by migration `0010`; `null` = unlimited):

| Plan | Products | Locations | Users | AI questions / month | Integrations |
|---|---|---|---|---|---|
| `STARTER` | 500 | 3 | 3 | 300 | no |
| `GROWTH` | 5,000 | 15 | 15 | 3,000 | yes |
| `ENTERPRISE` | unlimited | unlimited | unlimited | unlimited | yes |
| `UNLIMITED` (internal, never sold) | unlimited | unlimited | unlimited | unlimited | yes |

Edit limits in the `plans` table. Re-running the seed never overwrites them. Prices are not stored in
the database: each plan's price id comes from `PADDLE_PRICE_<PLAN>` / `STRIPE_PRICE_<PLAN>`. A plan
without a price id cannot be bought online (409). Paid seats (the subscription quantity) raise a
plan's included users.

**Lifecycle.**

- **Registration** starts a 14-day trial (`BILLING_TRIAL_DAYS`) with the limits of `BILLING_TRIAL_PLAN`
  (default `GROWTH`). With billing off, a new company gets the internal `UNLIMITED` plan instead, so
  switching billing on later never locks out companies that signed up while it was off.
- **Limits** are checked where data is created: products (including the bulk import), locations
  (including bulk), users (creating, or reactivating a deactivated user) and AI assistant questions
  per calendar month (UTC). Bulk imports are checked before anything is written. Inactive locations
  count; deactivated users do not. The check locks the company's subscription row, so two requests
  cannot both take the last slot.
- **Read-only mode** applies when our trial is over, a plan paid by invoice has passed its last paid
  day (see below), or the provider subscription is `paused`,
  `expired` (Stripe `unpaid`), or `canceled` and its paid period has ended. Every write (POST, PUT,
  PATCH, DELETE) of that company then returns **402**, except sign-in/out, password change, the
  `/billing` endpoints and the compute-only POSTs (`/forecast`, `/simulate-scenario`,
  `/find-alternative-suppliers`). Every read keeps working, and **nothing is ever deleted or hidden**.
  The check lives in `get_current_user`, so every route, including future ones, is covered.
  `past_due` keeps write access while the provider retries the payment.
- **All billing refusals are HTTP 402** ("Payment Required"), with a message that names the plan,
  the limit and how to upgrade. They never use 403, which stays for role checks.
- **Usage metering** (`usage_counters`): AI questions and authenticated API calls per company and
  month. Each count is one atomic `INSERT .. ON CONFLICT DO UPDATE` on PostgreSQL and SQLite. A
  refused AI question is not counted.

**Endpoints** (OWNER only, except the webhook):

| Endpoint | Purpose |
|---|---|
| `GET /billing` | Plan, status, trial end, period end, limits, this month's usage, purchasable plans |
| `POST /billing/checkout` `{"plan_code": "GROWTH", "seats": 1}` | Hosted checkout URL. With a running subscription, the plan is changed at the provider instead (prorated) and confirmed by its webhook |
| `GET /billing/portal` | Customer-portal URL (payment method, invoices, cancel) |
| `POST /billing/webhooks/{paddle\|stripe}` | Provider webhook (no JWT; signature-verified) |

**Plans paid by invoice (3.12).** Customers who pay by bank transfer against an invoice (common in
Pakistan, where many companies have no card for an online checkout) are put on a plan by the operator,
up to and including their last paid day (UTC). After that day the workspace is read-only, exactly like
an expired trial, until you extend it or the owner buys a plan online. Billing must be on
(`BILLING_PROVIDER=paddle` or `stripe`); with billing off nothing is limited, so there is nothing to set.

```bash
py scripts/set_plan.py --company "Acme Traders" --show
py scripts/set_plan.py --company "Acme Traders" --plan GROWTH --until 2027-01-31 --note "Invoice 2026-014, paid"
py scripts/set_plan.py --company 12 --plan STARTER --until 2027-10-31 --seats 5   # id or exact name
```

- Run it again with a later `--until` when the next invoice is paid. The owner sees the plan and the
  period end on the **Billing** page.
- Refused while the company has a running Paddle or Stripe subscription (its webhooks would overwrite
  the plan, and the customer would pay twice): change or cancel that one first.
- Every change is written to the audit log (`BILLING_MANUAL_PLAN`, with the plan and period before and
  after and your `--note`).

Provider errors return 502 with a generic message. The dashboard page **Billing** (owners only) shows
the plan, status, usage bars and **Choose plan** / **Manage billing** buttons, which open the
provider's hosted pages. Card details never pass through this app.

**Webhook security.**

- The signature is verified on the **raw body** with `hmac.compare_digest`. Paddle uses
  `Paddle-Signature: ts=..;h1=..`, an HMAC-SHA256 of `ts:body`. Stripe uses
  `Stripe-Signature: t=..,v1=..`, an HMAC-SHA256 of `t.body`. Missing or malformed headers, wrong
  signatures, tampered bodies and timestamps more than 5 minutes off are refused with 400.
  Several signatures (during secret rotation) are accepted if one matches.
- **Idempotent:** each `(provider, event_id)` is stored in `billing_events`, in the same transaction
  as its effect. A redelivered event returns `duplicate` and changes nothing.
- **Ordered:** an event older than the newest applied one for that subscription is recorded as
  `stale` and ignored.
- **Never trusts a company id from the payload.** An event is applied to the subscription that holds
  its provider subscription id. The **first** event of a new subscription must carry both our
  company id and the random single-use `checkout_ref` we put in the checkout's custom data /
  metadata. A mismatch with the stored customer id, or with the company, is ignored and logged
  without ids.
- Provider statuses map to `trialing`, `active`, `past_due`, `paused`, `canceled`, `expired`.
  Stripe `unpaid` becomes `expired`; `incomplete` changes nothing.

**Setting up Paddle.**

1. Create a Paddle account (start in the **sandbox**). Create a product with one price per plan
   (Starter, Growth, optionally Enterprise).
2. In *Developer tools → Authentication*, create an API key and set `PADDLE_API_KEY`.
3. In *Developer tools → Notifications*, add a destination
   `https://<your-api-host>/billing/webhooks/paddle` with the `subscription.*` events (created,
   updated, activated, canceled, past_due, paused, resumed, trialing). Copy its secret key to
   `PADDLE_WEBHOOK_SECRET`.
4. Set `PADDLE_PRICE_STARTER`, `PADDLE_PRICE_GROWTH` (and `PADDLE_PRICE_ENTERPRISE` if it is sold
   online), `PADDLE_ENVIRONMENT=sandbox` and `BILLING_PROVIDER=paddle`. Set a default payment link
   (your website's checkout page) in Paddle's *Checkout settings*; transaction checkout URLs use it.
5. Restart the API. It refuses to start if the key or secret is missing or still a placeholder.
6. Test a checkout with Paddle's test cards, then switch `PADDLE_ENVIRONMENT=production` with
   production keys.

For Stripe: set `STRIPE_API_KEY`, `STRIPE_WEBHOOK_SECRET` (endpoint
`https://<your-api-host>/billing/webhooks/stripe`, events `customer.subscription.*`),
`STRIPE_PRICE_<PLAN>`, `BILLING_RETURN_URL` and `BILLING_PROVIDER=stripe`. Configure the customer
portal in the Stripe dashboard.

**Environment variables:** `BILLING_PROVIDER`, `BILLING_TRIAL_DAYS`, `BILLING_TRIAL_PLAN`,
`BILLING_RETURN_URL`, `PADDLE_ENVIRONMENT`, `PADDLE_API_KEY`, `PADDLE_WEBHOOK_SECRET`,
`PADDLE_PRICE_<PLAN>`, `STRIPE_API_KEY`, `STRIPE_WEBHOOK_SECRET`, `STRIPE_PRICE_<PLAN>`. See
`.env.example`.

**Manual changes** (operators). Move a grandfathered company to a paid plan by having its owner check
out. Or set it by hand, for example:
`UPDATE subscriptions SET plan_code = 'GROWTH', status = 'active' WHERE company_id = 42;`
New integrations should call `core.billing.require_feature(db, company_id)`, which checks
`integrations_allowed`.

## Jobs and alerts

A **background worker** (`worker.py`) runs a **nightly job for every company**:

1. recompute risk, replenishment and a short-term demand signal (one report context, the same numbers as
   `/inventory-risk` and `/replenishment` with `breakdown=all`)
2. store a **risk snapshot** for the day, so trends can be shown
3. evaluate the company's **alert rules** and raise, refresh or auto-resolve **alerts**
4. send **notifications** (email, Slack, Microsoft Teams)

**Running the worker.**

```powershell
py worker.py                                        # scheduler loop: nightly at NIGHTLY_JOB_HOUR_UTC (default 02:00 UTC)
py worker.py run-once --job nightly                 # every company, now (exit code 1 if a company failed)
py worker.py run-once --job nightly --company 7     # one company
py worker.py run-once --job nightly --force         # run again although today's run succeeded
```

- **Docker:** `docker compose up` starts a `worker` service next to the API (same image, `python worker.py`).
- **Windows without Docker:** either keep `py worker.py` running (e.g. as a service with NSSM), or let
  **Task Scheduler** run it once a night: *Create Task → Triggers: Daily 02:00 → Actions: Start a
  program* `py` with arguments `worker.py run-once --job nightly` and *Start in* the project folder.
  On Linux, the same command from cron works.
- The scheduler is a small dependency-free loop (no APScheduler, Celery or Redis needed): it wakes every
  `WORKER_POLL_SECONDS`, and once the nightly time has passed it runs the sweep and retries failed companies.

**Idempotent, tenant-aware runs.** Every run is a row in `job_runs`, unique per (company, job, date).
Claiming a run inserts that row, so the same night can never run twice at once, whether started by the
loop, a second worker, Task Scheduler or the API. A run that already succeeded is skipped (unless
forced), a failed one is retried (up to `JOB_MAX_ATTEMPTS` the same day), and a `RUNNING` row older than
`JOB_STALE_MINUTES` is treated as a crashed worker and taken over. Each company runs in its own
transaction and session: one company failing never stops the others. The sweep itself is recorded as a
row with no company. Errors are stored as the exception class only.

**Risk snapshots.** `risk_snapshots` holds, per company and day, one **network** row per product
(on hand, available, daily demand, last-7-days demand and its trend, coverage, risk, stockout risk,
safety stock, reorder point, recommended quantity, action, value) plus one row for each **location that
is not LOW risk or must reorder** (10,000 products × 20 locations stays at tens of thousands of rows a
night, not 200,000). Rows are bulk-inserted; re-running a day replaces it. `risk_snapshot_summaries`
holds one row per company and day (risk counts, reorders, sites at risk, stock value, open alerts). No
retention limit yet.

**Alert rules** (`/alert-rules`; ADMIN / OWNER write, everyone reads):

| Type | Fires when | `threshold` (default) | Severity CRITICAL when |
|---|---|---|---|
| `STOCKOUT_WITHIN_DAYS` | a product at a location has fewer days of cover than the threshold | days (7) | under half the threshold |
| `BELOW_REORDER_POINT` | a location's stock position is at or below its reorder point | — | nothing available |
| `PO_OVERDUE` | an open purchase order is past its expected date by more than the threshold | days of grace (0) | 7+ days late |
| `SUPPLIER_RELIABILITY_DROP` | a supplier's reliability is below the floor (the message shows the drop since the last snapshot) | 0–1 (the company's HIGH-risk reliability setting) | 10 points under the floor |
| `FORECAST_SPIKE` | the last 7 days' average demand is above the 28 days before by the threshold | relative rise (0.5 = +50%) | twice the threshold |
| `EXPIRY_RISK` | a lot will expire before it is used (FEFO), or has expired | look-ahead days (30) | already expired |

Each rule has one **channel**: `NONE` (in-app inbox only), `EMAIL` (`recipients`), `SLACK` or `TEAMS`
(`webhook_url`), and an optional **daily digest**.

**Recommended rules (3.12).** A self-registered company starts with one in-app rule of each type above,
with the default thresholds ("Stock-out within 7 days", "Below reorder point", "Purchase order overdue",
"Supplier reliability drop", "Demand spike (+50%)", "Stock expiring within 30 days"), so its first nightly
run already fills the inbox. They send nothing anywhere: email, Slack and Teams need a destination the
company chooses. `ALERT_RULES_ON_SIGNUP=false` turns this off. Companies created before 3.12 (or that
deleted rules) use **Add recommended rules** on the Rules tab (`POST /alert-rules/recommended`, ADMIN /
OWNER): it adds only the types the company has no rule of, so a rule it changed or switched off is never
duplicated, and returns the rules it added. The demo seeder (`scripts/seed_demo.py`) adds them too.

**Alert lifecycle.**

- An alert's subject (product + location, purchase order, supplier or lot) is its **dedupe key**. While
  an alert is `OPEN` or `ACKNOWLEDGED` there is never a second one for the same rule and key (a partial
  unique index): the nightly job only refreshes it (severity, message, last seen), and it is **not
  sent again**.
- When the condition clears, the alert is **resolved automatically** (`resolution: AUTO`).
- `POST /alerts/{id}/acknowledge`: known and being handled. It is not notified, stays live, and still
  resolves by itself. `POST /alerts/{id}/resolve`: closed by hand.
- Resolved alerts are never reopened. If the condition comes back (or still holds after a manual
  resolve), the next run raises a **new** alert, which is notified.
- Switching a rule off resolves its alerts (`RULE_DISABLED`); deleting it deletes them.

**Notifications.** Immediate rules send one message per rule per run listing its new alerts (50 lines,
then a count). Digest rules send **one message per destination per company per day** listing the new
alerts of all digest rules with that destination; a second run that day sends no second digest. Every
attempt is recorded in `alert_notifications` (`SENT` / `FAILED` / `SKIPPED`, a short error such as
`HTTP 500` or `ConnectionError`; the destination is stored as a hash). A failing channel never stops the
job; its alerts are retried on later runs, up to 3 attempts. `POST /alert-rules/{id}/test` sends a
test message.

- **Email:** SMTP from the environment (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`,
  `SMTP_FROM`, `SMTP_STARTTLS`, `SMTP_SSL`), so any provider's SMTP relay works. Without `SMTP_HOST`,
  email is skipped. Recipients (up to 20, sent as Bcc) must be **active users of the company or use the
  email domain of one** (e.g. `planning@yourcompany.com`), so alerts can never be used to mail strangers.
  They are re-checked at send time.
- **Slack / Teams:** an incoming-webhook URL per rule. It must be `https` on an allowed host
  (`hooks.slack.com/services/...`; Teams: `*.webhook.office.com`, `outlook.office.com`, or Teams
  Workflows on `*.logic.azure.com` / `*.api.powerplatform.com`, which get an Adaptive Card). It is
  **never returned by the API** (only `webhook_url_masked`, e.g. `https://hooks.slack.com/…a1b2`), never
  logged, and re-checked before every send. Posts have a 5 s / 10 s timeout and follow no redirects.
- **Billing** (when on): email, Slack and Teams channels need a plan with `integrations_allowed` (402
  otherwise; in-app rules are always allowed). Companies in read-only mode, or whose plan lost
  integrations, still get snapshots and inbox alerts, but nothing is sent.

**Endpoints:**

| Endpoint | Purpose |
|---|---|
| `GET/POST /alert-rules`, `GET/PATCH/DELETE /alert-rules/{id}`, `POST /alert-rules/{id}/test`, `POST /alert-rules/recommended` | Rules (writes: ADMIN / OWNER) |
| `GET /alerts?status=OPEN\|ACKNOWLEDGED\|RESOLVED\|LIVE&severity=&type=&rule_id=&product_id=&location_id=` | The inbox, newest first, `X-Total-Count` |
| `GET /alerts/{id}`, `POST /alerts/{id}/acknowledge`, `POST /alerts/{id}/resolve` | One alert; acting on it needs ADMIN / OWNER |
| `GET /risk-snapshots/summary?days=90` | Company trend: one row per night |
| `GET /risk-snapshots/products/{id}?days=&location_id=` | One product's history |
| `GET /risk-snapshots?snapshot_date=&overall_risk=&location_id=&network_only=` | One day's rows (default the latest) |
| `POST /jobs/run` | Run the nightly job now for **your company only** (ADMIN / OWNER; waits for it; 409 while running, 429 within `JOB_API_COOLDOWN_SECONDS`) |
| `GET /jobs/runs` | Your company's recent runs |

The dashboard page **Alerts** shows the risk trend chart, the inbox (acknowledge / resolve), the rules
editor with a test button, and **Run the nightly job now**. The AI analyst answers "what alerts are
open?".

**Environment variables:** `NIGHTLY_JOB_HOUR_UTC`, `NIGHTLY_JOB_MINUTE_UTC`, `WORKER_POLL_SECONDS`,
`JOB_STALE_MINUTES`, `JOB_MAX_ATTEMPTS`, `JOB_API_COOLDOWN_SECONDS`, `SMTP_*`. See `.env.example`. The
worker refuses to start with an out-of-range value.

## Public API and webhooks

Customers integrate their own systems (ERP, BI, iPaaS) with **API keys** and **outbound webhooks**.

### The public API (`/v1`)

- Every data endpoint is also served under `/v1` (same handlers, tenant filters and role checks).
  Customer docs: `/v1/docs`, and the OpenAPI document at `/v1/openapi.json`. They list only the public
  endpoints (no sign-in, users, billing, key management or AI assistant) with the `X-API-Key` scheme.
- `/v1` only changes in backward-compatible ways (new endpoints, new optional fields). A breaking
  change would ship as `/v2`, with `/v1` kept for at least 12 months.
- **Deprecation plan for unversioned paths:** they remain for the dashboard and are internal (they may
  change with any release). Integrations must use `/v1`. Once the dashboard calls `/v1`, the
  unversioned data paths will answer with a `Deprecation` header for one release and then be removed.

### API keys

| | |
|---|---|
| Created by | the **OWNER**, signed in (`POST /api-keys`). Admins and keys cannot create, list or revoke keys |
| Format | `scdt_live_<12 hex prefix>_<43-char secret>` (256 random bits), sent as `X-API-Key` |
| Shown | **once**, in the create response. Lists show name, prefix, scopes, status, last used and expiry |
| Stored | the prefix (unique index, the lookup) and `HMAC-SHA256(API_KEY_PEPPER, key)`, compared in constant time |
| Expiry | `expires_in_days`, default 365, maximum 730; revoke any time (`DELETE /api-keys/{id}`) |
| Last used | written at most once a minute per key, not on every request |

**Why HMAC with a pepper and not Argon2.** Argon2 protects low-entropy passwords by being slow. A key
has 256 random bits, so guessing it is infeasible at any hashing speed. A slow hash on every API call
would instead cost tens of milliseconds of CPU per request and make key checks a denial-of-service
lever. The pepper lives only in the environment, so a copy of the database alone does not even allow
testing a guessed key. Changing `API_KEY_PEPPER` invalidates every key.

**Scopes.** A key acts for its company with a role derived from its scope. It never has OWNER powers
and never more than its creator's *current* role:

| Scope | Role | Can |
|---|---|---|
| `read` | VIEWER | every read endpoint |
| `write` | ADMIN | also data changes (products, stock, orders, imports...). Not settings, alert rules, jobs, webhooks or the audit log |
| `admin` | ADMIN | also settings, alert rules, jobs, webhook endpoints and the audit log |

Never with a key, whatever its scope (403): `/auth/*`, `/users`, `/billing`, `/sso`, `/subscription`,
`/api-keys`. A key stops working (401) when it is revoked or expired, or when its creator is
deactivated. Sending both a key and a bearer token is refused (401).

**Limits, billing and audit.**

- Each key has an overall budget, `API_KEY_RATE_LIMIT` (default `600/minute`), and each endpoint's own
  limit is counted per key (not per IP).
- With billing on, key access needs a plan with `integrations_allowed` (402 otherwise). Read-only mode
  still blocks writes, and every call is metered as an API call.
- The audit log records the request with the creator's user id and `details.api_key_id`, never the key.

### Webhooks

Owners and admins (or an `admin`-scope key) register HTTPS endpoints (`/webhook-endpoints`). Each
endpoint subscribes to one or more events. The signing secret (`whsec_...`) is generated by the
server and shown once, at creation and on `POST /webhook-endpoints/{id}/rotate-secret`.

| Event | When | `data` |
|---|---|---|
| `alert.created` | the nightly job (or a manual run) raises a new alert | alert, rule, product and location ids and codes, type, severity, status |
| `purchase_order.received` | an order is received into stock | order, product, supplier and location ids and codes, quantity, received_at |
| `risk.changed` | a product's overall risk differs from the previous nightly snapshot | product id and code, previous and new risk, both dates |
| `import.completed` | a bulk import (products, suppliers, offers, locations, stock levels, demand, BOMs, FX rates) committed | import kind, created, updated |

Payloads are thin: ids, codes, statuses and counts of the company's own data, with no personal
data or free text. The receiver reads the details through `/v1`.

```json
{"company_id": 7, "created_at": "2026-10-17T02:00:05Z", "data": {"...": "..."}, "id": "evt_...", "type": "risk.changed"}
```

**Verifying a delivery.** Every POST carries `X-SCDT-Event`, `X-SCDT-Delivery` (unique per delivery)
and `X-SCDT-Signature: t=<unix seconds>,v1=<hex>`, where `v1 = HMAC-SHA256(secret, "<t>." + raw body)`.
Recompute it over the raw bytes, compare in constant time, and reject timestamps older than 5 minutes.
`core.webhooks.verify_signature` is the reference implementation. Delivery is at least once, so
de-duplicate on the event `id`.

**Delivery and retries.**

- Emitting an event inserts one `webhook_deliveries` row per endpoint, in the same transaction as the
  change (an outbox). A rolled-back import sends nothing, and a re-run of the nightly job does not
  send the same alert or risk change twice.
- Rows are sent right after the API request that caused them (best effort,
  `WEBHOOK_DELIVER_INLINE`), and by the worker every `WORKER_POLL_SECONDS`
  (`py worker.py deliver-webhooks` sends once).
- A non-2xx answer, a timeout or a connection error is retried with exponential backoff and ±10%
  jitter: 1, 3, 9, 27 and 81 minutes, then about 4 and 12 hours. That is `WEBHOOK_MAX_ATTEMPTS` = 8
  attempts over about 18 hours; then the delivery is `FAILED`.
- After `WEBHOOK_DISABLE_AFTER` (5) consecutive `FAILED` deliveries, the endpoint is switched off
  (`disabled_reason`). Its pending deliveries are cancelled. `PATCH ... {"is_active": true}` re-enables
  it and resets the count.
- The delivery log (`GET /webhook-endpoints/{id}/deliveries`) shows status, attempts, next attempt,
  last HTTP status and error (exception class or `HTTP <status>` only), and the payload's SHA-256
  and size. Finished rows older than `WEBHOOK_DELIVERY_RETENTION_DAYS` (30) are purged.

**SSRF protection.**

- URLs must be `https://` with a public host name and no user info. `http://localhost` /
  `127.0.0.1` are allowed only with `WEBHOOK_ALLOW_HTTP_LOCALHOST=true`, for development.
- At send time the host is resolved, and **every** address must be public. Private, loopback,
  link-local (cloud metadata), CGNAT, multicast and reserved ranges are refused.
- The connection goes to that checked address, while TLS still verifies the host name, so DNS cannot
  change between the check and the connection.
- Redirects are never followed (a 3xx is a failure), and timeouts are 5 s to connect and 10 s to
  read. Response bodies are never read or stored.

## Integrations (ERP connectors)

A generic framework for syncing an ERP or e-commerce system into the app. Connectors only read and
normalise records; the framework (`core/integration_sync.py`) validates them with the same rules as the
bulk imports, matches them on external ids, upserts idempotently, moves stock through the ledger, keeps
cursors and reports counts and errors. The CSV, Business Central, NetSuite and Shopify connectors plug into it
(`integrations/base.py` is the interface; `integrations/http.py` the shared, SSRF-safe HTTP client
with timeouts, retries on 429 / 5xx honouring `Retry-After`, same-host redirects only and a response
size cap).

| Item | Behaviour |
|---|---|
| Entities | locations, suppliers, products, inventory (stock levels), demand (sales orders / invoices), purchase orders, synced in that order. A connector declares which it supports. |
| Matching | By `(company, source, external_id)`; `source` is `<type>:<integration id>`. The first time, an existing row with the same code / name and no external id is adopted (linked), not duplicated. A row linked to another system is never taken over. |
| Idempotent | Only differing fields are written; a re-sync of unchanged data is all "unchanged" and posts nothing. |
| Stock | `on_hand` is set through the ledger: an `ADJUSTMENT` (reason `CORRECTION`, `reference_type` `INTEGRATION`) for the difference, only when the figure differs. Lot-tracked products need a lot code in the ERP row (that figure is the lot's quantity); without one the row is an error. `INTEGRATION` cannot be sent by API clients. |
| Demand | A record is the TOTAL for one product, location and day and REPLACES the stored quantity (never added), so re-syncs cannot double demand. The CSV connector adds up order lines per day itself. |
| Purchase orders | One product per order, so an ERP order line is one order (`external_id` names the line). Open orders follow the ERP until they leave OPEN here. "Received" in the ERP marks the order received without a stock posting (stock arrives with the inventory sync). |
| Incremental | Per entity a watermark (`since`) is stored after a complete read with no failed records; failed records are read again next run. A run that reaches its budget (`INTEGRATIONS_MAX_RECORDS_PER_RUN`, `INTEGRATIONS_MAX_RUN_SECONDS`) ends PARTIAL and the next run resumes where it stopped. |
| Failures | A bad record is reported (`entity`, `external_id`, `message`; the first 50, with `errors_total`) and the rest continue: status SUCCEEDED, PARTIAL or FAILED. Credentials never appear in errors (values are masked). |
| Concurrency | One RUNNING sync per integration (database index): a second manual sync gets 409; scheduled syncs skip. A RUNNING run older than `INTEGRATIONS_SYNC_STALE_MINUTES` (worker died) is marked FAILED and replaced. |
| Schedule | The worker syncs every ACTIVE integration whose `sync_interval_minutes` (default 1440; 0 = manual only) has passed: `py worker.py` (every poll) or `py worker.py run-once --job integrations [--company N] [--force]`. Companies whose plan lacks `integrations_allowed` (or whose subscription ended) are skipped. |
| Webhook | A sync that created or updated data emits `import.completed` with `import` = `integration:<type>`. |

### Credentials

Stored as a Fernet token (AES-128-CBC + HMAC-SHA256) bound to the company and integration it belongs to,
with the key from `INTEGRATIONS_ENCRYPTION_KEY`. Without the key credentials are refused (503). The API only
returns which credential fields are set (`credential_fields_set`); `PUT /integrations/{id}/credentials`
is write-only (empty value removes a field, fields not named are kept). Credentials are not logged, not in
sync-run errors and not in backups (`integrations` and `sync_runs` are excluded: re-create integrations
after a restore). **Key rotation:** set the new key as `INTEGRATIONS_ENCRYPTION_KEY` and the old one in
`INTEGRATIONS_ENCRYPTION_KEY_OLD` (comma separated), restart, run `py scripts\rotate_integration_keys.py`,
then remove the old key. Losing the key means re-entering the credentials.

### Settings and mappings

`settings` on an integration (validated against the connector, see `GET /integration-types`):
`entities` (which to sync), `mappings` (`{entity: {our field: source field}}`; unmapped fields use their own
name), `locations` (external location ids to include; empty = all), `sync_interval_minutes` and `options`
(the connector's plain settings). Changing mappings or options re-reads everything. Mappings can be edited in
the dashboard (Integrations page: create, credentials as password inputs that are never pre-filled, test,
sync now, pause, mappings, run history with errors).

### The CSV connector (`csv`)

Reads `locations.csv`, `suppliers.csv`, `products.csv`, `inventory.csv`, `demand.csv` and
`purchase_orders.csv` (UTF-8, header row; columns as listed by `GET /integration-types`, see
`tests/fixtures/integrations/acme`) from a folder on the server. An optional `updated_at` column makes the
sync incremental. **Safety:** disabled unless the operator sets `INTEGRATIONS_CSV_ROOT`. A company's files live
in `<root>/<company id>/<folder>`; the `folder` option is resolved (symbolic links followed) and must stay
inside that company directory: absolute paths, `..`, links leaving it and other companies' directories are
refused. Files are limited to 25 MB / 200,000 rows. An SFTP variant (same files over SFTP) is future work.

### The Business Central connector (`business_central`, 2.10)

Microsoft Dynamics 365 Business Central online through the standard **API v2.0**, OAuth 2.0 client credentials
from Microsoft Entra ID (checked against Microsoft Learn on 2026-10-18). Reads locations, vendors, inventory
items, item stock, posted sales invoices (demand, added up per item, location and day) and purchase orders;
incremental by `lastModifiedDateTime`, `@odata.nextLink` paging (never followed off the API host / company),
429 + `Retry-After` handling, token cached in memory only. Setup steps, the field mapping and the limitations
(notably: BC has no per-location stock figure in the standard API, so the item total is credited to the
`inventory_location` option) are in [docs/integrations/business_central.md](docs/integrations/business_central.md).

### The NetSuite connector (`netsuite`, 2.10)

Oracle NetSuite through SuiteTalk REST: SuiteQL (`/services/rest/query/v1/suiteql`, `limit` / `offset`,
`Prefer: transient`) for locations, vendors, items, inventory balances, invoiced sales and purchase orders;
incremental by `lastmodifieddate`. Authentication is chosen per integration: **token-based** (OAuth 1.0a,
HMAC-SHA256, each request signed again) or **OAuth 2.0 client credentials** (signed JWT assertion, PS256 /
RS256 / ES256, private key in the encrypted credentials). The account id is validated and turned into the
only host the client may call (`<account>.suitetalk.api.netsuite.com`). Details, mapping and limitations:
[docs/integrations/netsuite.md](docs/integrations/netsuite.md).

### The Shopify connector (`shopify`, 2.11)

A Shopify store through the **GraphQL Admin API version 2026-10** (checked against shopify.dev on 2026-10-18,
the latest stable version), installed as a public app with the **OAuth authorization code grant** (scopes
`read_products, read_inventory, read_orders, read_locations`; expiring offline tokens, refreshed and stored
encrypted automatically). Syncs locations, products (every variant is a product, **SKU = product code**),
inventory per location and daily demand from orders **net of cancelled orders and refunded / removed
quantities** (UTC days, one demand location). History and complete reads use **bulk operations** (JSONL result,
download host allowlisted); **cost-based throttling** waits `(cost - available) / restoreRate` using the
`throttleStatus` Shopify returns. **Webhooks** (`POST /shopify/webhooks`, public) verify the HMAC of the raw body,
map the shop to its one integration, drop repeated webhook ids and update inventory through the ledger or
re-add the affected day of orders (replacing, never adding); `app/uninstalled` wipes the token and pauses the
integration; the mandatory GDPR webhooks are acknowledged (no customer personal data is stored). The worker
runs one **full reconcile** per night (`INTEGRATIONS_RECONCILE_HOUR_UTC`; also `POST .../sync?full=true`).
Partner Dashboard setup, redirect and webhook URLs, mapping, rate-limit behaviour and limitations:
[docs/integrations/shopify.md](docs/integrations/shopify.md).

Install flow: create a `shopify` integration with the option `shop`, then `POST /integrations/{id}/shopify/install`
(ADMIN) returns the authorize URL; Shopify returns the browser to `GET /shopify/oauth/callback` (HMAC + single-use
state verified), which stores the token and redirects to `SHOPIFY_RETURN_URL?shopify=connected`.

Both ERP connectors are tested against recorded-style JSON fixtures (`tests/fixtures/integrations/business_central`,
`.../netsuite`; Shopify: `.../shopify`); no test calls a live ERP or shop. Run **Test connection** and one sync against a sandbox before
production: the NetSuite SuiteQL columns and status letters in particular depend on the account's features.

### Sending a purchase order to the ERP (optional)

`POST /integrations/{id}/push-purchase-order/{purchase_order_id}` (ADMIN, plan feature `integrations_allowed`)
creates ONE open purchase order in the ERP as a draft (Business Central: `purchaseOrders` + line; NetSuite:
`purchaseOrder` record upserted by an external key). Never automatic. The order's supplier and product must come
from the same integration; the order must be `OPEN` and not linked yet. On success the order is linked to the
ERP record (`source`, `external_id`), a second push is refused (409) and the next purchase order sync updates
the row. 404 for another company's order or integration, 422 when the connector cannot create orders or the
supplier / product are not from the integration, 502 when the ERP refuses (safe message).

| Method | Path | Notes |
|---|---|---|
| GET | `/integration-types` | connectors with credential, option and mappable fields |
| GET/POST | `/integrations` | list (VIEWER ok) / create (ADMIN; plan feature `integrations_allowed`, else 402) |
| GET/PATCH/DELETE | `/integrations/{id}` | DELETE keeps the synced records, unlinked from the ERP |
| PUT | `/integrations/{id}/credentials` | write-only |
| POST | `/integrations/{id}/test` | connection test (never raises; safe message) |
| POST | `/integrations/{id}/sync` | sync now: 202 with the RUNNING run, 409 if one runs; 6/minute; `?full=true` ignores the cursors (full reconcile) |
| POST | `/integrations/{id}/shopify/install` | Shopify: the authorize URL (ADMIN; 10/minute; 404 other company, 409 shop taken, 422 not a Shopify integration, 503 no app configured) |
| GET | `/shopify/oauth/callback` | Shopify's redirect, PUBLIC (no JWT): query HMAC + single-use state; always redirects to the dashboard |
| POST | `/shopify/webhooks` | Shopify webhooks, PUBLIC (no JWT): HMAC of the raw body, 401 bad signature, 404 unknown shop |
| GET | `/integrations/{id}/runs` | run history with counts, errors, duration |
| POST | `/integrations/{id}/push-purchase-order/{po_id}` | send one open order to the ERP as a draft (ADMIN; 409 if already pushed; 20/minute) |

With an API key, reading works with any scope; creating, changing, testing and syncing need the `admin` scope.

## Supply network map (3.4)

A visual digital twin of the supply network: suppliers and locations on a map, coloured by current risk,
joined by the lanes goods actually travel, with a "what if this node is closed?" mode. The Streamlit page is
**Supply Network** (pydeck on a free CARTO / OpenStreetMap vector basemap: no API key; attribution is shown).
The future web frontend uses MapLibre GL JS against the same `/network` API.

### The API

| Endpoint | Role | What it does |
|---|---|---|
| `GET /network?days=90` | any | Nodes and edges (below). `days` (7-365) is the window for lane volumes and transfers. |
| `GET /network/nodes/{supplier\|location}/{id}` | any | Products (with risk, for a location) and open purchase orders of one node, first 200 of each; another company's id is a 404. |
| `POST /network/geocode` | ADMIN | Look up coordinates for suppliers / locations that have an address but none yet (below). 6 per minute, at most 25 lookups per call. |
| `POST /network/disruption` | any (read-only) | `{node_type, node_id, days, max_products?, monte_carlo_runs?}`: closes the node for `days` days and simulates every affected product (below). 10 per minute. A VIEWER may run it, like `/simulate-scenario`: it computes and writes nothing, so it also works in read-only (ended subscription) mode. |

**Nodes** (`supplier:<id>`, `location:<id>`) carry `latitude` / `longitude` (null when unknown, and listed in
`unplaced_node_ids` so a UI can show them aside), `risk`, `risk_score`, `risk_reason` and a few `metrics`. A
supplier's risk is the supplier risk rule (reliability, lead time, your thresholds). A location's risk comes from the
products stocked there: HIGH when at least 20% of them are at high inventory / stockout risk, MEDIUM when any is or
25% are medium, LOW otherwise, UNKNOWN when nothing is stocked. Customers and regions are not modelled yet.

**Edges** (`kind`):

- `lane`, supplier to location, from the purchase orders placed in the window (cancelled ones left out; the receiving
  location, the default one when an order has none): `orders`, `quantity`, `value` (base currency), `received_orders`,
  `open_orders`, `overdue_open_orders`, `on_time_pct` (received on or before the expected date), and
  `lead_time_actual_days` against `lead_time_promised_days` (order to receipt, received orders only).
- `potential`, supplier to location with no order in the window but an active offer (or the preferred supplier) for a
  product stocked there: `products`, `lead_time_days`. Drawn thin and grey.
- `transfer`, location to location, from transfer orders in the window: `orders`, `quantity`, `products`.

The builder runs a fixed number of grouped queries plus one pass over the window's purchase orders (columns only,
capped at 200,000, flagged in `summary`); there is no query per node or edge, and it never calls a geocoder.

### Geocoding

Coordinates are normally entered: `latitude` and `longitude` (together, source `manual`) on suppliers and locations, who
also gained optional address fields (`address`, `city`, `postal_code`, `country` on suppliers; `address`, `postal_code` on
locations). `POST /network/geocode` fills in the missing ones from an address, with the provider chosen by `GEOCODER`:

| `GEOCODER` | Behaviour |
|---|---|
| `none` (default) | No provider; the endpoint answers 409. Nothing leaves the server. |
| `nominatim` | OpenStreetMap's Nominatim (or your own, `GEOCODER_NOMINATIM_URL`, https and publicly resolvable). Needs `GEOCODER_USER_AGENT` (a name and contact, as its usage policy requires; the server refuses to start without it). At most one request per second (throttled in the process), through the same safe HTTP client as the ERP connectors (https only, host allowlist, public addresses only, size cap). **The address text is sent to that service**: enable it only if that is acceptable under your privacy terms. |
| your own | `core.geocoding.register_provider("name", factory)`: an object with `name` and `geocode(query, country) -> (lat, lon) \| None`. This is the slot for a paid provider. |

Results are cached in `geocode_cache`, **per company** (addresses can be sensitive, so one company's lookups never
serve another) and keyed by the SHA-256 of the normalised address, so the address text itself is not stored; "not
found" is cached for a week. Cache rows go with the company on deletion and are in the privacy export. A
supplier / location whose address is edited loses coordinates that were geocoded (it is looked up again); `manual`
coordinates are never overwritten. A supplier with only the older free-text `location` ("Karachi") is geocoded from that.
The nightly job does not geocode (on demand only).

### Disruption mode

`POST /network/disruption` closes a node for N days starting today and runs the existing simulation
(`simulate_product`, with its forecast, reorder policy, open orders and Monte Carlo) for every affected product:

- **Supplier**: scenario `supplier_failure` (no orders can be placed and shipments due in the window are lost) for every
  product the supplier is the **current source** of (the offer inventory risk assumes: preferred, else fastest). Worst
  case: other suppliers with an offer are reported (`has_alternative`) but not assumed to cover.
- **Location**: scenario `location_closed` (new): the site serves no demand and places no orders for N days, and
  shipments due then wait and arrive on reopening. Affects every product stocked at, or with demand at, the location.

Products are simulated most exposed first (daily demand x price) up to `max_products` (default 200, at most 500); the
response says how many were affected, simulated and left out (`truncated`). It returns the per-product results
(stockout day and probability, additional lost units against the undisrupted baseline, **revenue at risk** = additional
lost units x selling price in the base currency, exact `Decimal`), the total, the impacted locations (a supplier's
products' stock sites, or a closed site and the locations it supplied by transfer) and the open purchase orders it blocks.
The start date is always today (the simulation has no later starting point), and a closure does not model
re-routing. The product simulations run one after another (a few queries each): 200 products take a few seconds.

### Configuration

| Variable | Default | |
|---|---|---|
| `GEOCODER` | `none` | `none`, `nominatim` or a registered provider |
| `GEOCODER_USER_AGENT` | empty | required for `nominatim`: your application name and a contact |
| `GEOCODER_NOMINATIM_URL` | the public service | a self-hosted Nominatim `/search` URL (https, public address) |

## External signals (3.5)

Outside-world events (severe weather, natural disasters, news about your suppliers) matched to your suppliers and
locations. They raise **alerts**, appear as **discs on the Supply Network map**, and add an **external risk component** to
each supplier's risk score, with a plain-language explanation of why the score changed ("Score rose from 20 to 35
because of GDACS red flood alert within 20 km, since 2026-10-18."). The Streamlit page is **External Signals**.

**Off by default**: set `SIGNALS_ENABLED=true` to let the server contact the public feeds (nothing about your companies
is ever sent to them: the feeds are global downloads, matching happens here).

### Sources, coverage and terms (checked 2026-10-19; re-check before going live)

| Provider | Feed | Covers | Terms and limits |
|---|---|---|---|
| `nws` | api.weather.gov alerts (GeoJSON), Extreme and Severe only | United States and territories | Open data, free for any purpose, no key. Every request needs a `User-Agent` with a contact (`NWS_USER_AGENT`; the server will not start with `nws` enabled without it). The rate limit is unpublished ("generous for typical use"): one national request per 15 minutes, conditional (ETag). Alerts without a polygon (zone-only) are skipped. |
| `gdacs` | gdacs.org/xml/rss.xml (RSS) | Worldwide: earthquakes, tropical cyclones, floods, volcanoes, droughts, wildfires | Free public feed of the EC Joint Research Centre / UN OCHA for the humanitarian and disaster-management community; "as is", not a substitute for official alerts, automated alerts are not human-reviewed. No rate limit, attribution or commercial-use terms are published: the feed refreshes about every 6 minutes, we poll every 15, show "Source: GDACS" with a link, and **the operator should confirm that commercial use is acceptable** (contact GDACS) before enabling it for paying customers. Red = critical, Orange = warning, Green = info. |
| `rss` | RSS 2.0 / Atom feeds that **each company configures** | wherever the feed does | The feed's own terms apply to whoever configures it. Only items naming one of the company's suppliers are stored. |

EU weather (MeteoAlarm) was left out: its per-country feeds carry national terms. The `Provider` interface
(`signals/base.py`) makes it, and paid feeds (port congestion, geopolitical risk), one more class registered in
`signals/__init__.py` and listed in `SIGNALS_PROVIDERS`; their API keys would be environment variables.

### Data model

- `external_events`: one row per event, unique per provider and external id. `company_id` NULL = a **global** event
  from a public feed (no customer data; visible to a company only through its matches); set = a **news item from that
  company's own feed**, stored only when it matched a supplier (so it is exported and deleted with the company). Fields:
  type (`WEATHER`, `DISASTER`, `NEWS`, reserved `PORT_CONGESTION`, `GEOPOLITICAL`), severity (`INFO`, `WARNING`,
  `CRITICAL`), a point with `radius_km` (polygons are simplified to the circle around their bounding box, capped at 500
  km) or a country, start / end, title, `source_url` (https only).
- `signal_matches`: per company, event x supplier **or** location (composite tenant keys), `RADIUS` (with
  `distance_km`), `COUNTRY` or `NAME`, and the alert raised. Unique per company, event and node, so a re-run never
  duplicates a match or an alert.
- `signal_fetch_state`: ETag / Last-Modified, last attempt, failure count of every feed (the response cache).
- `signal_settings`: per company (created on first use).

### How it runs

`py worker.py run-once --job signals` (the worker loop does the same on every poll; `--force` ignores intervals):

1. **Fetch**, once for all companies: each public provider at most every `SIGNALS_<NAME>_INTERVAL_MINUTES` (default
   15, never below the provider's minimum), with `If-None-Match` / `If-Modified-Since`; a failing feed backs off (x2 per
   failure, at most x8). Events the NWS no longer lists are ended.
2. **News**: each company's feeds (default every 60 minutes).
3. **Match** each company: haversine distance <= the event's own footprint + the company's radius for the type
   (weather 50 km, disaster 100 km by default; the edge counts as inside), or the same country for events with no
   point. News matches a supplier name as a **whole word, case-insensitively**; names under 4 characters are ignored.
4. **Alerts**: an alert type `EXTERNAL_EVENT` with its own in-app rule ("External risk events", created on first use;
   add Email / Slack rules of that type for notifications). One alert per active event and node at or above
   `alert_min_severity` (default `WARNING`), deduped like every alert type, **resolved automatically** when the event
   ends or stops matching. A rule an admin switched off stays off. The nightly job evaluates the same rule.

Events are active from their start until their end (unknown end: while the feed still lists them, at most 3 days);
events are purged `SIGNALS_EVENT_RETENTION_DAYS` (30) after they end.

### Supplier risk: the external component

`GET /supplier-risk` and the map's supplier nodes gain `risk_score` (0-100), `internal_risk` / `internal_risk_score`
(reliability and lead time: LOW 20, MEDIUM 50, HIGH 80), `external_risk_score`, `external_risk_weight`,
`external_events` (top 5, with text and source) and `explanation`. The external score is 0-100 from the supplier's
active matches (weight of INFO / WARNING / CRITICAL 0.25 / 0.6 / 1.0, times proximity, combined so several events add up,
fading linearly to 0 over 7 days after an event ends). It is blended as
`score = internal + weight x max(0, external - internal)`: events can only raise the score, by `external_risk_weight`
(default 0.2; **0 switches the component off**, leaving score and label exactly as before). `risk` follows the blended
score (LOW below 30, MEDIUM below 65, HIGH from 65), which with no events equals the old label.

### API

| Endpoint | Role | What it does |
|---|---|---|
| `GET /external-events?active=true&type=&severity=&limit=&offset=` | any | Events matched to your suppliers / locations, plus your own news items, with the nodes they touch. |
| `GET /external-events/{id}` | any | One event; 404 unless matched to your company or one of your news items. |
| `GET /signals/settings` | any | The settings and which providers the server runs (and their attribution lines). |
| `PUT /signals/settings` | ADMIN | `external_risk_weight` (0-1), `weather_radius_km`, `disaster_radius_km`, `alert_min_severity`, `news_feeds` (replaces the list), `enabled`. |
| `POST /signals/refresh` | ADMIN | Fetch what is due (3 per minute), match, update alerts. 409 when the server has `SIGNALS_ENABLED=false`. |
| `GET /network/events`, `GET /network` -> `events` | any | Active matched events with a point, for the map overlay (`radius_km`, `effective_radius_km`, `node_ids`). |

### News feed URLs are an SSRF risk

URLs are tenant input, so: https only, a host name (no IP literals, credentials, single-label or `.local` hosts, odd ports),
at most 10 per company, validated on save **and again on every fetch**; the fetch uses the same client as the ERP
connectors (public addresses only, redirects within the same host only, 3 MB cap, retries with backoff). XML is parsed with
DTDs and entities refused outright (no XXE, no entity expansion), and feed text is stripped of control characters.

### Configuration

| Variable | Default | |
|---|---|---|
| `SIGNALS_ENABLED` | `false` | allow outbound calls to the feeds |
| `SIGNALS_PROVIDERS` | `gdacs,nws,rss` | which providers run |
| `NWS_USER_AGENT` | empty | required with `nws`: application name and contact |
| `SIGNALS_NWS_INTERVAL_MINUTES`, `SIGNALS_GDACS_INTERVAL_MINUTES`, `SIGNALS_RSS_INTERVAL_MINUTES` | 15 / 15 / 60 | minutes between fetches (5-1440, never below the default) |
| `SIGNALS_EVENT_RETENTION_DAYS` | `30` | days an ended event is kept |

## Landed cost and tariffs (3.6)

What goods really cost once they are in the receiving country, and what a change in tariffs would do to cost, margin and
sourcing. The Streamlit page is **Landed Cost & Tariffs** (tariff scenario, landed cost breakdown, duty rates with CSV
import).

**No tariff rate is built in.** The customer enters the duty rates that apply to them (or imports them from CSV); an empty
table means no duty anywhere, so landed cost equals unit cost + freight + insurance + fees.

### Landed cost

`landed cost = unit cost + freight + insurance + duty + other fees`, per **base** unit, in the **base currency**, each part
converted with the FX rate in effect on the date (see [Money, currencies and units](#money-currencies-and-units)) and
rounded to 4 decimals (half up); the total is the sum of the rounded parts, so a breakdown always adds up.

| Part | Where it comes from |
|---|---|
| Unit cost | the supplier offer's `unit_cost` per purchase unit, divided by `uom_factor`. With no offer cost, the product's standard cost stands in (flag `standard_cost_used`) |
| Freight, other fees | the offer's `freight_per_unit` and `other_fees_per_unit`: per **purchase unit**, in the offer's `currency` (like `unit_cost`) |
| Insurance | the offer's `insurance_percent`: a percentage of unit cost + freight |
| Duty | `rate_percent` of the **customs value** x the matching duty rate. Customs value is **CIF** (unit cost + freight + insurance) by default; `PUT /settings {"duty_basis": "FOB"}` charges duty on the unit cost only |

**Duty rate matching.** A rule applies when its origin and destination country equal the goods' and its `hs_code_prefix` is a
prefix of the goods' HS code; the **longest prefix wins**, among the rules in force on the date. Origin and HS code are the
offer's own (`country_of_origin`, `hs_code`), else the product's. The destination is the receiving location's `country`, else the
company's `default_destination_country` (settings), else the default location's country. Goods whose origin is the destination
pay no duty. Missing data is **flagged, never guessed**: `unit_cost_missing`, `fx_rate_missing` (no total), `origin_country_missing`,
`hs_code_missing`, `destination_country_missing`, `duty_rule_not_found`, `standard_cost_used`.

Country codes are ISO 3166-1 alpha-2 (validated). HS codes are 4-10 digits; dots and spaces are removed (`8501.10` is stored
as `850110`); a duty rate's prefix may be 2-10 digits (a chapter, heading or line).

### Duty rates (`duty_rates`)

Company-scoped. Columns: `hs_code_prefix`, `origin_country`, `destination_country`, `rate_percent` (0-1000, 4 decimals),
`effective_from`, `effective_to` (empty = open), `note`. For one prefix, origin and destination the periods **may not overlap**
(409 on create / update; the import checks the table as it will be after the file). The import (CSV or Excel in Data Management
or `POST /duty-rates/bulk`) matches rows by prefix, origin, destination and `effective_from`, updates only the columns in the
file, and is atomic with row errors. Format the HS column as text so `8501.10` keeps its zero.

| Import | Columns |
|---|---|
| Duty rates | HS Code Prefix, Origin Country, Destination Country (2-letter ISO), Rate Percent, and optionally Effective From, Effective To, Note |
| Products *(3.6)* | Country of Origin, HS Code |
| Supplier offers *(3.6)* | Freight, Insurance (%), Other Fees, Country of Origin, HS Code |

### Tariff scenario

`POST /tariff-scenarios/simulate` answers "what if the duty on goods from country Y changes by X from date Z?" Read-only
(VIEWER may run it; 10 per minute; not blocked by a read-only subscription). Body:

| Field | |
|---|---|
| `origin_country` | the country whose goods are affected |
| `increase_percent_points` **or** `rate_multiplier` | exactly one. **+25 means +25 percentage points** on the duty rate (10% becomes 35%; goods with no rule go from 0% to 25%); a multiplier of 1.25 makes 10% into 12.5% and leaves 0% at 0%. A rate never goes below 0 |
| `effective_from` | default today; rates, FX and offers are those in force on that date |
| `destination_country`, `location_id` | where the goods are received (default as for landed cost) |
| `hs_code_prefix` | only goods whose HS code starts with it |
| `limit` | most SKU rows returned (default 200, max 1000), largest annual impact first; the totals cover all |

For every product the company buys from that country (the offer it buys from today: the preferred active offer, else the fastest)
the response gives landed cost before and after, the change, the duty rates, the **margin** before and after (selling price in the
base currency minus landed cost), the **annual cost impact** (change x average daily demand x 365), and the other offers for the
product with their landed costs: those cheaper than the current one after the change are **supplier switch suggestions**, flagged
`newly_cheaper` when the change is what made them cheaper. Check lead time and reliability before switching: only landed cost is
compared. The summary holds the totals (annual cost and margin before / after, SKUs affected, annual saving if switched).

### Assistant

"What if tariffs on China rise by 25%?" is answered from the same scenario: the country (name or ISO code), the change ("25%" or
"25 percentage points" = percentage points; "x1.25", "1.25 times" or "25% of the current rate" = multiplier; fall / cut / drop =
negative), an optional `HS 8501` and an ISO date. The answer lists the annual cost impact, the biggest SKUs and the cheaper
alternatives, and says how the change was read. The `tariff` tool offers the same to the LLM (tenant-bound like every tool).

### API

| Endpoint | Role | What it does |
|---|---|---|
| `GET /duty-rates?origin_country=&destination_country=&hs_code_prefix=&active_on=` | any | List (paged; `X-Total-Count`) |
| `POST /duty-rates`, `PATCH/DELETE /duty-rates/{id}` | ADMIN | Create / update / delete; overlaps are 409 |
| `POST /duty-rates/bulk` | ADMIN | Atomic import with row errors (10 per minute) |
| `GET /landed-cost?product_id=&supplier_id=&location_id=&on=` | any | Landed cost breakdown per active offer |
| `POST /tariff-scenarios/simulate` | any (read-only) | The what-if above |

`products` and `supplier_products` carry the new fields (`country_of_origin`, `hs_code`; offers also `freight_per_unit`,
`insurance_percent`, `other_fees_per_unit`). `GET/PUT /settings` gain `default_destination_country` and `duty_basis`. The
endpoints are also in the `/v1` public API.

## ESG and Scope 3 emissions (3.7)

An **estimate** of the greenhouse-gas emissions of what the company buys: purchased goods and inbound transport (GHG Protocol
Scope 3, categories 1 and 4), per supplier, product and period, plus a "switch supplier" comparison of landed cost against
emissions. The Streamlit page is **ESG & Emissions** (emissions with hotspots and trend, switch supplier, factors and lanes);
imports are under Data Management.

**Estimates only.** Every result carries `estimate: true`, a `method` block and, in the CSV, an `estimate` and `method` column on
every line. The figures come from spend-based and distance-based approximations and the factors the customer enters; they are
not audited and not a substitute for supplier-specific data or a verified inventory. Coverage and data gaps show how much of
the spend the number represents.

**No emission factor is bundled.** Published factor sets (EEIO, transport) have their own licences; the customer enters, or
imports from CSV, only the factors it is licensed to use, and records where each comes from in `source` (for example
`Customer licensed: <name>`). With no factors the estimate is 0 and every purchase is listed as a gap. The README, code, seeds
and tests contain no real factor.

### Method

For every non-cancelled purchase order dated in the period (attributed to the order date):

| Part | Calculation |
|---|---|
| Purchased goods (spend-based, EEIO-style) | `kgCO2e = spend x FX(order currency -> factor currency, order date) x spend factor`. Spend = quantity x the order's unit cost. The factor is the company's SPEND factor for the product's `category` (case-insensitive) and the supplier's `country`, else for any country, valid on the order date |
| Inbound transport (distance-based) | `kgCO2e = tonnes x km x transport factor`. Tonnes = quantity (base units) x weight per base unit (kg) / 1000. The factor is the TRANSPORT factor of the lane's mode, supplier country first, then any country, valid on the order date |

- **Weight** per base unit: the product's `weight_kg`; if empty and the base unit is a mass unit (`MG`, `G`, `KG`, `T`, `OZ`,
  `LB`) the unit itself (1 `T` = 1000 kg); otherwise unknown (`weight_missing`). An explicit `weight_kg` wins over the unit.
- **Distance** per supplier -> receiving location (a **lane**, below): the lane's `distance_km` if set; otherwise the
  great-circle (haversine) distance between the supplier's and the location's coordinates x a **detour factor**. The detour factor
  defaults to 1.25 (road, rail and sea routes are longer than the straight line); change it company-wide with
  `EMISSIONS_DETOUR_FACTOR` (1 to 3) or per request with `detour_factor`. Orders without a location go to the default location.
- **Matching**: the most specific factor wins (country given beats any country); validity dates select the factor in force on the
  order date; for one category (or mode) and country the validity periods may not overlap (409; the import checks the table as it
  will be after the file).
- **Units**: calculated in kgCO2e (rounded to 6 decimals per group of orders), reported in tCO2e (kg / 1000, 6 decimals, half up).
  Factors are stored in kg; a factor entered in `gCO2e` is converted. A spend factor is per unit of its own `currency`
  (`factor_year` records the price year); money is converted with the FX rate of the order date ([Money, currencies and
  units](#money-currencies-and-units)).
- **Nothing is guessed.** A missing category, spend factor, unit cost, FX rate, weight, lane, distance (no coordinates), mode factor or supplier leaves that part out of the figure and is
  reported: `category_missing`, `spend_factor_missing`, `cost_missing`, `fx_rate_missing`, `weight_missing`, `lane_missing`,
  `distance_missing`, `transport_factor_missing`, `supplier_missing`. **Coverage** is the share of the period's spend (base
  currency) for which the goods part, and separately the transport part, could be computed: the total understates the real
  figure by the uncovered share.

### Data

| Table / field | Meaning |
|---|---|
| `products.category`, `products.weight_kg` | Spend category that selects the factor; kg per base unit (6 decimals) |
| `emission_factors` | `kind` (`SPEND` or `TRANSPORT`), `category` (spend) or `mode` (`ROAD`, `RAIL`, `SEA`, `AIR`), `country` (empty = any), `unit` (`kgCO2e/<currency>` or `kgCO2e/tkm`), `currency` and `factor_year` (spend), `value`, `source`, `notes`, `valid_from`, `valid_to` |
| `supplier_lanes` | One lane per supplier and receiving location: `mode` and optional `distance_km`. Lanes (not columns on the offers) because a lane belongs to a supplier -> location pair, not to a product |

### Switch supplier

`GET /emissions/products/{id}/switch-options?location_id=&on=` lists each supplier with an offer valid on the date: its landed cost
([Landed cost and tariffs](#landed-cost-and-tariffs-36)) and estimated emissions **per base unit delivered to the location**
(spend-based on the purchase price, plus transport on that supplier's lane), the differences to the supplier bought from today
(the preferred active offer, else the fastest), and `cost_per_tco2e_avoided` = extra landed cost per tonne CO2e saved, given only
when an option costs more and emits less. `verdict`: `win_win` (not dearer, lower emissions), `pay_to_reduce`,
`save_but_emit_more`, `worse_on_both`, `same_emissions`, or `incomplete` (data missing; the flags say what). An option without
both parts is never given a total. Only cost and emissions are compared: check lead time and reliability.

### Imports

| Import | Columns |
|---|---|
| Emission factors | Kind (SPEND / TRANSPORT), Value, and for SPEND Category and Currency, for TRANSPORT Mode; optionally Country, Factor Year, Unit (`kgCO2e` or `gCO2e` per currency unit / tkm), Source, Notes, Valid From, Valid To. Matched by kind, category or mode, country and Valid From |
| Supplier lanes | Supplier Name, Location Code, Mode, and optionally Distance Km, Notes. Matched by supplier and location |
| Products | add Category and Weight (kg per base unit) |

Imports are atomic with row errors, like the others.

### API

| Endpoint | Role | What it does |
|---|---|---|
| `GET /emission-factors?kind=&mode=&country=&active_on=` | any | List (paged; `X-Total-Count`) |
| `POST /emission-factors`, `PATCH/DELETE /emission-factors/{id}` | ADMIN | Create / update / delete; overlaps are 409 |
| `POST /emission-factors/bulk` | ADMIN | Atomic import with row errors (10 per minute) |
| `GET /supplier-lanes?supplier_id=&location_id=`, `GET /supplier-lanes/{id}` | any | List / read |
| `POST /supplier-lanes`, `PATCH/DELETE /supplier-lanes/{id}`, `POST /supplier-lanes/bulk` | ADMIN | Manage lanes; the bulk takes supplier names / ids and location codes / ids |
| `GET /emissions?from=&to=&period=month\|quarter\|year&group_by=supplier\|product\|month&detour_factor=` | any | The estimate: totals, coverage, data gaps, rows (paged) and the trend by `period` (default: the last 12 months; 20 per minute) |
| `GET /emissions/export.csv` | any | The same as CSV (up to 100,000 rows; spreadsheet formulas neutralised; no personal data) |
| `GET /emissions/products/{id}/switch-options` | any | Cost versus emissions per supplier (above) |

All are also in the `/v1` public API. One query per table for any number of orders (no query per order or product).

### Assistant

"What are our biggest emission sources?" (also: carbon, CO2, footprint, Scope 3) is answered from the estimate of the last
12 months: total, the top suppliers and products, coverage and the main data gaps, labelled as an estimate. It does not call an LLM tool.

### Configuration

| Variable | |
|---|---|
| `EMISSIONS_DETOUR_FACTOR` | Default detour factor (1 to 3, default 1.25) for lanes without a distance |

## ROI dashboard (3.8)

Shows the customer the money value of the product, per calendar month, in the company's base currency: **stockouts predicted
and avoided, revenue protected, working capital and excess stock freed against the onboarding baseline, and forecast accuracy
gained**. The Streamlit page is **Executive ROI** (KPI tiles with a month selector and trend, each tile expands into the products,
alerts and orders behind it, PDF download, baseline and email settings).

**Honest labels.** Every metric is labelled `measured` (read straight from stored figures) or `estimate` (needs an assumption,
written in its `method`). Estimates are management estimates, not audited results; the page, the API and the PDF say so. A figure
that cannot be computed (no baseline, no snapshots for the month, a changed base currency) is `null` with a `note`, never zero.

### Definitions

| Metric | Label | How it is computed |
|---|---|---|
| Stockouts predicted | measured | A product whose nightly network `risk_snapshot` shows demand, at most `ROI_HORIZON_DAYS` (30) of cover and a HIGH or MEDIUM stockout risk (cover below supplier lead time + buffer). Once per product and month, at its first such snapshot (D0). The predicted stockout date is D0 + coverage days |
| Stockouts avoided | estimate | Of those: an inventory alert (`STOCKOUT_WITHIN_DAYS` / `BELOW_REORDER_POINT`) was raised from 7 days before D0 until the predicted stockout date, **and** a non-cancelled purchase order was placed (`order_date`) on or after the alert and before the predicted stockout date, **and** no network snapshot shows `on_hand <= 0` from D0 until that order was received (or its expected date while open). Snapshots are the ledger's nightly on-hand. Events whose check window is not yet covered by snapshots count but are flagged `provisional`. It credits the alert-then-order sequence, not causality |
| Revenue protected | estimate | Per avoided stockout: avoided days x daily demand x selling price. Avoided days = the placed order's lead time (`expected_date - order_date`, what you would have been out had you reacted only when stock ran out), **capped at `ROI_STOCKOUT_DAYS_CAP` (30)**. Price is converted to base currency at the predicted stockout date's FX rate; events whose price cannot be converted are left out and counted in the note. An upper bound on lost sales (customers may wait or substitute) |
| Working capital freed | estimate | Baseline inventory value (at cost) minus the value on the month's last snapshot day. **Negative when stock grew, and shown as is.** Not adjusted for sales growth or seasonality |
| Excess inventory reduced | estimate | Baseline excess minus the excess on that day. Excess = for each product with known demand, the cost of the units on hand above `reorder point + ROI_EXCESS_COVER_DAYS` (30) days of demand. Products without demand or cost count on neither side. The baseline stores the cover days it used, and both sides use it |
| Forecast accuracy change | measured | Baseline WMAPE minus the month's last 30-day network WMAPE, in percentage points (positive = better). If the baseline had no WMAPE yet, the first one measured afterwards is the reference (stated in the note) |

Months come from the nightly snapshots, so a month before the first snapshot has no figures. Money is `Decimal` (4 places on the
wire like every amount), the denominator of every ratio is stated, and the queries are grouped and bounded (10,000 products,
24 months per request).

### The baseline

`roi_baselines` holds one row per company: inventory value, excess value (with the cover days used), product counts, forecast WMAPE
when known, base currency, the day it describes and its `source`:

- `IMPORT`: captured automatically, inside the import's own transaction, after the **first bulk stock import** (`POST /inventory-levels/bulk`),
  the first **bulk demand import** once stock exists, or the first **ERP sync that brings data**. A company with no stock yet gets none
  until stock arrives. Never overwritten by the system and it never fails or rolls back the import (an error is logged by class only).
- `FIRST_SNAPSHOT`: the nightly job gives a company without a baseline one from its first risk snapshot. This is also how companies
  that existed before 3.8 get one (flagged by its source and day).
- `MANUAL`: **only an OWNER** can recapture (`POST /roi/baseline/recapture`, 5 per hour): it replaces the baseline with today's figures,
  moving the yardstick all improvement is measured against, so it is audited (`ROI_BASELINE_RECAPTURED`, with the previous key figures).
  Do it once the full stock and demand history are loaded: a baseline taken from a partial first import understates the starting position.

The baseline keeps its 100 largest excess products in `detail`, so it can be traced too.

### Traceability

`GET /roi/metrics/{metric}/details?month=` returns the rows behind a figure and the ids the summaries list for it
(`ids.products`, `ids.alerts`, `ids.purchase_orders`, `ids.snapshot_dates`; at most 500 per metric, `ids_truncated` says so). For
stockouts each row has the product, D0, coverage, predicted stockout date, alert id and date, purchase order id with its dates, the
outcome (`AVOIDED` or `NOT_AVOIDED` with a reason: `NO_ALERT`, `NO_PO_BEFORE_STOCKOUT`, `STOCKOUT_OCCURRED`), the avoided days, price and
revenue. For working capital and excess: the products at month end with on-hand, value and excess value, plus the baseline. For
accuracy: the products with the most absolute forecast error. The ids in a summary and the rows in its details always agree.

### The monthly summary email

The worker (`py worker.py`, or `py worker.py run-once --job roi_report`; `--force` sends again) emails **last month's one-page PDF** to the
company's active OWNER and ADMIN users in the first seven days of a month, after the nightly run:

- idempotent per company and month (`job_runs`, job `roi_report`, key `YYYY-MM`; a failed send is retried up to `JOB_MAX_ATTEMPTS`);
- uses the `SMTP_*` settings; **without `SMTP_HOST` it is skipped and nothing is claimed**, so it goes out once email is configured;
- skipped for companies that opted out (`PUT /roi/settings {"monthly_email": false}`, ADMIN or OWNER; default on), that have no baseline,
  or that have no active OWNER / ADMIN user;
- the PDF has the company name and aggregate figures only, no personal data. It is produced by `core/simple_pdf.py`, a small dependency-free
  writer (Helvetica, uncompressed), so no PDF library is needed.

The nightly job also records the baseline (when missing) and caches the current and previous month in `roi_monthly`, plus any closed
month since the baseline that has no cached figures yet. Closed months are served from the cache; the current and previous month are
always computed live.

### API

| Endpoint | Role | What it does |
|---|---|---|
| `GET /roi/summary?from=2026-01&to=2026-09` | any | Monthly metrics for a range (default: the last 12 months; at most 24), totals, baseline and each metric's label (30 per minute) |
| `GET /roi/months/{yyyy-mm}` | any | One month: the six metrics with value, label, method, note and ids |
| `GET /roi/metrics/{metric}/details?month=&limit=&offset=` | any | The records behind a metric (`stockouts_predicted`, `stockouts_avoided`, `revenue_protected`, `working_capital_freed`, `excess_reduced`, `forecast_accuracy_improvement`) |
| `GET /roi/baseline` | any | The baseline (404 until captured) |
| `POST /roi/baseline/recapture` | OWNER | Replace the baseline with today's figures (audited) |
| `GET /roi/report.pdf?month=` | any | The one-page PDF (default: last month) |
| `GET /roi/settings`, `PUT /roi/settings` | any / ADMIN | The monthly email on or off |

Not part of the `/v1` public API (an executive view for signed-in users).

### Configuration

| Variable | Default | Meaning |
|---|---|---|
| `ROI_HORIZON_DAYS` | 30 | Cover (days) within which a stockout counts as predicted |
| `ROI_EXCESS_COVER_DAYS` | 30 | Days of demand kept above the reorder point before stock counts as excess (stored in the baseline) |
| `ROI_STOCKOUT_DAYS_CAP` | 30 | Cap on the days credited per avoided stockout |

Changing these changes how past months are *recomputed* (live months at once, cached closed months only when recomputed); the baseline keeps its own cover days.

## Purchase order workflow and supplier portal (3.9)

Purchase orders now go through a lifecycle with approvals, are sent to the supplier as a PDF, and suppliers confirm, propose
changes and keep their ETA up to date in a separate **supplier portal**. The Streamlit page is **Purchasing** (orders with the
actions your role allows, history timeline, approval queue, drafts from recommendations, PDF, approval rules, supplier contacts).
Rules live in `core/po_workflow.py`, documents in `core/po_documents.py`, the portal in `core/supplier_portal.py`.

### Lifecycle

| From | To | How |
|---|---|---|
| DRAFT | PENDING_APPROVAL / APPROVED | `submit`: pending when an approval rule applies, else approved at once |
| PENDING_APPROVAL | APPROVED / DRAFT | `approve` / `reject` (back for changes) |
| APPROVED | SENT | `send`: emails the PDF to the supplier's active portal contacts |
| SENT | CONFIRMED | the supplier confirms (portal) or the company records it (`confirm`); accepting a proposal |
| SENT / CONFIRMED / PARTIALLY_RECEIVED | PARTIALLY_RECEIVED / RECEIVED | `receive` (part or the rest) |
| PARTIALLY_RECEIVED | RECEIVED | `close`: the remainder will not come |
| DRAFT ... CONFIRMED | CANCELLED | `cancel` (not once goods arrived) |

Every change locks the order row, writes a row to the append-only `purchase_order_events` (action, from / to status, actor type
USER / API_KEY / SUPPLIER / SYSTEM / INTEGRATION, note, data) and an `audit_logs` row (`PO_<ACTION>`). Anything else is **409**
naming the order's status. Quantity and cost change only on drafts; the expected date on any open order.

- **Receipts** post `RECEIPT` movements to the ledger for the quantity received (lot-tracked products need a lot, as before);
  `quantity_received` grows until the order is RECEIVED. **More than the open quantity is refused** (no tolerance). The
  `purchase_order.received` webhook fires once, on the final receipt (also when closed short; `quantity_received` is in the payload);
  partial receipts send none.
- **On order** (inventory position, simulation, network map, open order value, overdue alerts) = APPROVED, SENT, CONFIRMED and
  PARTIALLY_RECEIVED orders, for their **open** quantity. DRAFT and PENDING_APPROVAL are not on order yet.
- **Arrival date** used by the simulation and planning: the supplier's ETA, else the confirmed date, else the expected date.
- **On time** = final receipt on or before the confirmed date (else the expected date); the `PO_OVERDUE` alert uses the same date.
  After each final receipt the supplier's `reliability` becomes **on-time orders / orders received in the app in the last 365 days**,
  once at least 3 exist (before that the value entered by hand stays; `reliability_updated_at` / `reliability_basis_orders` say when
  and from how many).
- **ROI, emissions and network lanes** count placed orders only (APPROVED and later, not cancelled). Sending a draft whose order date is
  in the past moves the order date to the send day and keeps its lead time.
- **ERP push** (`/integrations/{id}/push-purchase-order/{po_id}`) takes APPROVED, SENT or CONFIRMED orders. **ERP sync** keeps the
  connectors' OPEN / RECEIVED / CANCELLED: OPEN is stored as SENT; only orders still on their way are updated.

### Approvals

`po_approval_rules` (OWNER manages them): orders whose value (quantity x unit cost, in the base currency at the order date's rate) is
at least `min_amount` need `required_role` (ADMIN: an ADMIN or the OWNER; OWNER: the OWNER). The strictest active rule that applies
wins; an order without a cost (or rate) needs the strictest role among all active rules. No rules: every submit approves at once.
**Segregation of duties** (on by default; `PUT /purchase-orders/approval-settings`, OWNER): the creator cannot approve their own order.
**API keys never approve or reject**, whatever their scope. Accepting a supplier proposal that raises the quantity above a threshold
also needs an approver.

### Drafts from replenishment

`POST /purchase-orders/from-recommendations {product_ids?, location_id?}` creates one DRAFT per product, location and recommended
supplier (REORDER_NOW only) with the recommended quantity (base unit) and the supplier's cost. It is idempotent: a product with a
DRAFT / PENDING_APPROVAL / APPROVED order for the same supplier and location is skipped (`OPEN_DRAFT_EXISTS`, with its id); the
products are locked while it runs, so a double click creates nothing twice.

### Supplier portal

- **Separate principal.** A supplier contact (`supplier_contacts`) is never a `users` row: it belongs to one supplier of one company
  and no role or user endpoint can reach it. ADMINs invite (`POST /supplier-contacts`), list, rename, deactivate, re-invite and erase
  contacts (an API key needs the admin scope).
- **Invitation.** A 256-bit token is emailed (link `SUPPLIER_PORTAL_URL/?invite=...`); only its SHA-256 is stored, it works **once**
  and expires after `SUPPLIER_INVITE_DAYS` (7). It is never returned by the API, so invitations need SMTP. Accepting sets a password
  (Argon2, the users' rules). A resend replaces the link (also how a contact resets a password).
- **Sign-in** `POST /portal/auth/login` (5 per minute): 5 failures lock the account for 15 minutes (still the generic 401). The same email
  at two customers gets a 409 listing the accounts; send `account_id`.
- **Tokens.** Access token (`SUPPLIER_ACCESS_TOKEN_MINUTES`, 30) of type `supplier`, audience `supplier-portal`, claims company, supplier,
  contact and session version; refresh token (`SUPPLIER_REFRESH_TOKEN_DAYS`, 7) rotated through `supplier_portal_sessions` (reuse ends
  every session). Company endpoints only accept user tokens without an audience, so **a supplier token opens no company endpoint**, and
  the portal refuses user tokens and API keys. **Deactivation** (or a new password) bumps the session version and revokes sessions: the
  next request already fails.
- **What a contact sees**: their supplier's orders in their company, SENT and later (never drafts or pending approvals); any other id is a
  404. Fields: product code / name / supplier SKU, unit, quantities, own unit cost and currency, dates, proposal, delivery location. Never
  internal notes, approvals, people, stock or other suppliers' data.
- **What a contact does**: confirm (date; a different quantity must be proposed), propose a date and / or quantity (the company accepts
  or rejects: `POST /purchase-orders/{id}/proposal/accept|reject`, OWNER / ADMIN / BUYER), update the ETA, download the PDF.
- Portal requests are audited with the company and the contact id (never a user id). `supplier_portal_app.py` is a minimal Streamlit app
  for suppliers (`streamlit run supplier_portal_app.py --server.port 8502`); the full API is under `/portal`.

### Endpoints

| Endpoint | Role | What it does |
|---|---|---|
| `GET /purchase-orders?status=&supplier_id=&product_id=&location_id=` | any | `status=OPEN` still means "on order" |
| `POST /purchase-orders` | OWNER / ADMIN / BUYER | `draft: true` creates a DRAFT; without it (as before 3.9) the order is submitted: SENT, or PENDING_APPROVAL when a rule applies |
| `PATCH /purchase-orders/{id}` | OWNER / ADMIN / BUYER | draft quantity / cost, expected date; `status` RECEIVED / CANCELLED as before |
| `POST /purchase-orders/{id}/submit\|send\|confirm\|eta\|receive\|close\|cancel` | OWNER / ADMIN / BUYER | workflow steps (`send` returns `emailed` and `warnings`) |
| `POST /purchase-orders/{id}/approve\|reject` | ADMIN / OWNER | plus the rule's role and segregation of duties; never an API key |
| `POST /purchase-orders/{id}/proposal/accept\|reject` | OWNER / ADMIN / BUYER | decide on the supplier's proposal |
| `GET /purchase-orders/{id}/events`, `/pdf` | any | history, PO PDF |
| `POST /purchase-orders/from-recommendations` | OWNER / ADMIN / BUYER | drafts from replenishment (10 per minute) |
| `GET/POST /purchase-orders/approval-rules`, `PATCH/DELETE .../{id}`, `GET/PUT /purchase-orders/approval-settings` | any / OWNER | rules and segregation of duties |
| `/supplier-contacts...` | ADMIN / OWNER | invite, list, update, deactivate, resend, erase |
| `/portal/...` | supplier contact | sign-in, orders, PDF, confirm, propose, ETA |

### Configuration

| Variable | Default | Meaning |
|---|---|---|
| `SUPPLIER_PORTAL_URL` | `http://localhost:8502` | Public address of the supplier portal app; invitation links point there (https in production) |
| `SUPPLIER_INVITE_DAYS` | 7 | Invitation link lifetime (1-30) |
| `SUPPLIER_ACCESS_TOKEN_MINUTES` | 30 | Portal access token lifetime (5-120) |
| `SUPPLIER_REFRESH_TOKEN_DAYS` | 7 | Portal refresh token lifetime (1-30) |

Emails (PO, invitations) use the `SMTP_*` settings.

## Saved scenarios (3.10)

Planners save a what-if, run it (in the background when it is large), compare up to four side by side, share it with the company and
export it. The Streamlit page is **Scenarios** (list with live progress, create form, detail, compare with charts, share, PDF / Excel).
Rules live in `core/scenarios.py`, exports in `core/scenario_export.py`, the queue in the worker (`py worker.py run-once --job scenarios`).

### Kinds and scopes

| Kind | Engine | Parameters (validated; unknown keys are refused) |
|---|---|---|
| `SIMULATION` | `core.services.simulate_product` for every product in the scope | `scenario` (`baseline`, `supplier_delay`, `transport_delay`, `supplier_failure`, `demand_spike`, `location_closed`), `disruption_days` (0-365; 0 = whole horizon), `demand_multiplier` (0.1-10), `horizon_days` (7-365), `monte_carlo_runs` (0-200), `replenish`, `use_forecast`, `holding_rate_percent` (annual, default 20) |
| `DISRUPTION` | a supplier or location closed for N days (as `POST /network/disruption`), the affected products most exposed first | `days` (1-365), `max_products` (1-500), `monte_carlo_runs`, `holding_rate_percent` |

Scope: `PRODUCT` (`product_id`, optional `location_id`), `LOCATION` (`location_id`: the products stocked there), `SUPPLIER` (`supplier_id`: the products
bought from it) or `NETWORK` (every product). A `DISRUPTION` needs scope `SUPPLIER` or `LOCATION` (the node that is closed). The tariff what-if of 3.6
keeps its own endpoint (it has no inventory path to compare). At most 2,000 products are simulated per scenario (the rest is reported as truncated)
and 500 scenarios are kept per company.

### Running and progress

A scope of up to `SCENARIO_INLINE_MAX_PRODUCTS` (default 10) products runs inside the request and the response carries the results. A larger one is
`QUEUED`: the worker claims it (`FOR UPDATE SKIP LOCKED`, so several workers never run one twice), updates `progress`, `processed_items` and
`total_items` every `SCENARIO_PROGRESS_EVERY` products (default 5) and stores the results at the end. Status: `DRAFT`, `QUEUED`, `RUNNING`,
`SUCCEEDED`, `FAILED` (`error` is the exception class only), `CANCELLED`. `POST /scenarios/{id}/cancel` cancels a queued scenario at once and a running
one at its next progress step. `POST /scenarios/{id}/run` runs it again with the saved parameters (new results replace the old; no history is kept).
A `RUNNING` scenario whose heartbeat is older than `SCENARIO_STALE_MINUTES` (default 30) is requeued, at most `SCENARIO_MAX_ATTEMPTS` (3) times, then
`FAILED` (`WorkerStopped`); the final write is a compare-and-swap on the attempt, so a run that was taken over cannot overwrite the newer one.

### Metrics (identical for every scenario, in the base currency, over the scenario's horizon)

Stockout probability (average and worst product), lost sales (expected units and their value at selling price), inventory value (average and at the
end of the horizon, at unit cost), cost (replenishment orders placed + holding cost at `holding_rate_percent` + expired stock) and emissions (tCO2e of
those replenishment orders with the 3.7 method; an **estimate**). Anything that cannot be computed (no price, no unit cost, no emission factors, weights
or lanes) is `null` and explained in `notes`, never guessed. `results` holds the totals over all simulated products plus the 200 most exposed product
rows (`products_truncated` says when more were simulated).

### Who can see and change what

| | Private scenario (default) | Shared with the company (`visibility: COMPANY`) |
|---|---|---|
| Create / run / cancel / edit / share / delete | creator (OWNER, ADMIN or BUYER) | creator; OWNER / ADMIN may change any scenario |
| Read, compare, export | creator, OWNER, ADMIN | every user of the company, VIEWER included (read-only) |
| Anyone else | 404 (as if it did not exist) | - |

Another company's scenarios, and any scenario the caller may not see, are 404; supplier-portal tokens are a different principal and get 401. API keys act with
their scope's role (a `read` key is a VIEWER). A BUYER may now also write scenarios (see Roles); a VIEWER may not.

### Compare, share, export

`GET /scenarios/compare?ids=1,2,3,4` takes 2-4 finished scenarios of the caller's company (404 if any is missing or invisible, 409 if unfinished, 422 for a
wrong count). The first is the baseline: each metric returns `values`, `delta` and `delta_percent` against it and whether lower is better.
`PATCH /scenarios/{id}` with `visibility: COMPANY` shares a scenario. `GET /scenarios/{id}/export.pdf` (summary, metrics, notes, top products; no PDF library,
`core/simple_pdf.py`) and `.xlsx` (openpyxl: sheets Summary, Parameters, Products; text starting with `=`, `+`, `-`, `@` is stored with a leading
apostrophe so it cannot run as a formula) work for finished scenarios.

### Assistant

"Run scenario Port closure", "summarise scenario Port closure" and "compare scenarios A and B" find the user's visible scenarios by name (another user's
private or another company's scenario is simply not found), run only what the user may run (VIEWER: no), summarise deterministically and **queue** a large
scope instead of running it inside the chat request. The same is available to the LLM as the `scenario` tool (it needs the signed-in user, so it is
unavailable to code that calls the tools without one).

### Endpoints

| Endpoint | Role | What it does |
|---|---|---|
| `POST /scenarios` | OWNER / ADMIN / BUYER | create and run (`run: false` saves a draft); 201 with the scenario (QUEUED when large) |
| `GET /scenarios?status=&limit=` | any | the scenarios the caller may see (metrics, no product rows) |
| `GET /scenarios/{id}` | any | parameters, progress, results |
| `PATCH /scenarios/{id}`, `DELETE /scenarios/{id}` | creator or OWNER / ADMIN | name, description, visibility; delete (not while running) |
| `POST /scenarios/{id}/run`, `/cancel` | creator or OWNER / ADMIN | run again / cancel |
| `GET /scenarios/compare?ids=` | any | 2-4 scenarios side by side |
| `GET /scenarios/{id}/export.pdf`, `/export.xlsx` | any | downloads (finished scenarios) |

### Configuration

| Variable | Default | Meaning |
|---|---|---|
| `SCENARIO_INLINE_MAX_PRODUCTS` | 10 | Scopes up to this many products run inside the request; larger ones are queued (0-200) |
| `SCENARIO_PROGRESS_EVERY` | 5 | Products between progress updates (1-100) |
| `SCENARIO_STALE_MINUTES` | 30 | A RUNNING scenario without a heartbeat for this long is requeued (5-1440) |
| `SCENARIO_MAX_ATTEMPTS` | 3 | Tries before a stalled scenario is FAILED (1-10) |

## Web frontend (3.11)

`web/` is the customer-facing frontend that replaces Streamlit for customers (the Streamlit dashboard stays as an internal tool).
Next.js (App Router) + TypeScript (strict) + Tailwind CSS + shadcn/ui-style components (Radix primitives, copied into
`web/components/ui`), TanStack Query for data, Recharts for charts, next-themes for dark / light mode.

### Brand and public website

The product is sold as **BeaconTwin**. The logo is `web/components/brand/logo.tsx` (mark + wordmark as real text); standalone
files for other uses (slides, email, social) are in `web/public/brand/` (`beacontwin-mark.svg`, `beacontwin-logo.svg`,
`beacontwin-logo-white.svg` for dark backgrounds) and the favicon is `web/app/icon.svg`. Brand colours are the tokens in
`web/app/globals.css` (primary `#2457f5`, navy `#0b1b3f`); the font is Plus Jakarta Sans, self-hosted at build time by `next/font`
(the browser never contacts Google, so the CSP stays `font-src 'self'`; `npm run build` needs internet access once to fetch it).

| Route | Who | What |
|---|---|---|
| `/` | everyone (signed-in users go to `/overview`) | Public home page: features, how it works, security, pricing |
| `/pk` | everyone | Pakistan page (3.12): prices in PKR (excluding sales tax), yearly price (10 months), the founding-customer offer, free data import, bank-transfer payment, WhatsApp and email contact |
| `/signup` | signed-out visitors | Self-service trial: company name, work email, password. Creates the company and its OWNER through `POST /api/auth/register` (BFF → `POST /auth/register`; tokens only in httpOnly cookies) and opens the app, or (3.12, `REQUIRE_EMAIL_VERIFICATION=true`) shows "Check your email" with a "Resend email" button. The API's `ALLOW_REGISTRATION=false` turns it off (the page then shows "Self-registration is disabled.") |
| `/verify-email` | everyone | The emailed confirmation link (3.12): removes the token from the address bar, confirms it through `POST /api/auth/verify-email` (sets the session cookies like sign-in) and opens `/overview` |
| `/forgot-password` | signed-out visitors | "Forgot password?" from the sign-in page (3.12): asks for a reset link (`POST /api/auth/forgot-password`); the answer never says whether the address has an account |
| `/reset-password` | everyone | The emailed reset link (3.12): removes the token from the address bar, sets the new password (`POST /api/auth/reset-password`) and opens sign-in |
| `/terms`, `/privacy` | everyone | Terms of Service and Privacy Policy (3.12), rendered from `web/content/legal/*.md`, which must equal `docs/legal/` (a test checks this). After changing a document: edit `docs/legal`, copy it to `web/content/legal`, and update the effective date and `core.legal.TERMS_VERSION` |
| `/pk/ur` | everyone | The Pakistan page in Urdu (3.12; Noto Nastaliq Urdu, right to left). Prices come from `web/lib/marketing.ts`; English text changes on `/pk` need the Urdu text updated in `web/app/(marketing)/pk/ur/page.tsx` |
| `/login` | signed-out visitors | Sign-in (password, MFA, SSO). An unconfirmed owner sees "Verify your email address first" and a "Resend email" button (`POST /api/auth/resend-verification`) |
| `/overview` and the app pages | signed-in users | The application (it used to live at `/`) |

The public pages and the sign-in pages always use the light theme; inside the app users choose light, dark or system.
Plan limits on the pricing section mirror the seeded plans. **Prices and contacts are set in `web/lib/marketing.ts`**:
`monthlyPrice` per plan and currency (`USD` for the main site, `PKR` for `/pk`; null shows "On request"), `priceFrom` for a
negotiated starting price, `ANNUAL_MONTHS_PAID`, `FOUNDING_OFFER`, `SALES_EMAIL`, `SALES_WHATSAPP` and `COMPANY_LOCATION`.
Each page shows only its own currency: the main site never shows PKR prices. USD prices are not published yet.
The Pakistan page offers payment by bank transfer against an invoice (many local companies have no card for an online
checkout): put such a company on its plan with `scripts/set_plan.py` (see Billing, "Plans paid by invoice").

### Pages

Overview (`/overview`), Alerts (`/alerts`: inbox, risk trend, rules; ADMIN acts), Inventory Risk, Supplier Risk, Expiry Risk (`/expiry-risk`),
Supply Network (`/network`: dependency-free SVG map, node details, disruption mode), External Signals (`/signals`), Forecast, Forecast Accuracy (`/forecast-accuracy`: WMAPE, bias, coverage, trend), Replenishment (creates purchase orders), Purchasing (`/purchasing`: PO workflow, approvals and rules, PDF, supplier portal contacts), Bill of Materials (`/bom`: tree, where used, lines), Simulator, Scenarios (`/scenarios`: saved what-ifs, background runs with live progress, compare, share, PDF/Excel export), Alternative Suppliers,
AI Analyst (streaming), Landed Cost & Tariffs (`/landed-cost`: tariff what-if, landed cost per offer, duty rates with CSV import), ESG & Emissions (`/esg`: estimated Scope 3 emissions, data gaps, switch-supplier trade-off, factors and lanes, CSV export), Executive ROI (`/roi`: monthly measured/estimated figures with their method and the records behind them, PDF, baseline), Data Management (CSV or Excel .xlsx import with a row-error table: the workbook is read in the browser, a Sheet picker appears for several sheets and defaults to the sheet named like the import type, the onboarding workbook's grey hint row is skipped and its headers are recognised; 10 MB and 50,000 rows per sheet), Integrations (`/integrations`: ERP connectors, write-only credentials, test, sync, mappings, run history; ADMIN manages, plan limits shown), Administration (settings including the base currency and the
company's exchange rates, users, audit log; ADMIN and OWNER), Billing (OWNER) and My account (`/account`, every user, also in the
user menu: two-step sign-in set-up with a QR code drawn in the page, recovery codes to copy or download, new codes, turning it
off, and password change; turning MFA on or off and changing the password sign out every session). Every page has loading skeletons, empty states, error states with retry, and role-aware
actions: VIEWER is read-only, BUYER can create purchase orders, ADMIN manages data and settings, OWNER also users and billing. The web app now covers every dashboard page; the Streamlit dashboard is kept only as an internal tool.
A banner appears on every page when the API answers `402` (subscription ended = read-only workspace, or a plan limit), and
for owners as soon as the subscription is read-only.

The top bar has a **location filter** and a **date range**, both kept in the URL (`?loc=3&from=2026-07-01&to=2026-09-30`) so a
view can be bookmarked or shared; a page only shows the filters it uses. Accessibility: WCAG 2.2 AA colour contrast in both themes
(tokens in `web/app/globals.css`), a skip link, landmarks, labelled form fields, keyboard-operable menus and tables, `aria-sort`,
live regions for results, risk levels never shown by colour alone (icon + text), charts with a text summary and a data table
behind "View data as a table", and reduced-motion support.

### Architecture: the browser never sees a token

```
Browser ──same origin──► Next.js (web/)  ──server-side──►  FastAPI (API_BASE_URL)
          httpOnly cookies    │  /api/auth/*     sign-in, MFA, SSO exchange, me, logout (BFF)
                              │  /api/backend/*  authenticated proxy to the API
```

- **Sign-in** (`/api/auth/login`, `/register`, `/mfa`, `/sso/discover`, `/sso/exchange`, `/me`, `/logout`, `/refresh`) calls the API from the
  Next.js server and stores the access and refresh tokens in **httpOnly** cookies (`scdt_at`, `scdt_rt`; `Secure` in production,
  `SameSite=Lax` or `Strict`). Nothing is stored in `localStorage` / `sessionStorage` or put in a URL, and responses to the browser
  contain the user, never a token. The two-step MFA token and the SSO PKCE verifier are kept in short-lived `Strict` cookies scoped
  to `/api/auth`.
- **Refresh rotation** happens on the server. A data request with an expired access token refreshes **once**, stores the rotated
  pair in the cookies and retries; when the API refuses the refresh token the cookies are cleared and the browser is sent to
  `/login`. Because the API revokes every session of a user when a revoked refresh token is replayed, concurrent requests share
  one refresh call (single flight) and a short in-memory grace cache serves requests that still carry the old cookie.
- **The proxy** (`/api/backend/<path>`) forwards `GET / POST / PUT / PATCH / DELETE` to the same path of the API with the
  `Authorization` header from the cookie. It forwards only `Accept`, `Accept-Language`, `Content-Type` and `X-Request-ID`
  (no cookies, no `Origin`/`Host`, never the refresh token), does not follow redirects, drops `Set-Cookie` and hop-by-hop headers
  from responses, sets `Cache-Control: no-store`, limits the body (`PROXY_MAX_BODY_MB`), validates the path (no `..`, encoded
  slashes or odd characters) and refuses the sign-in, machine-to-machine and docs routes (`/auth/login|refresh|logout|register|sso`,
  `/billing/webhooks`, `/scim`, `/portal`, `/metrics`, `/v1`, ...). Server-sent events (`/multi-agent/stream`) pass through
  unbuffered.
- **CSRF**: cookies are `SameSite`; every state-changing request must also come from the app's own origin (`Origin` equal to
  `APP_ORIGIN`, or to `Host` when unset; `Sec-Fetch-Site: same-origin` when there is no `Origin`) and carry `X-SCDT-CSRF: 1`, a
  header a cross-site page cannot add without a CORS preflight, which the app never answers.
- **Route guard**: `web/proxy.ts` (the Next.js 16 name for middleware) sends visitors without a session cookie to `/login?next=...` (`next` is restricted to
  same-origin paths). `/`, `/login`, `/signup`, `/sso/callback` and `/verify-email` are public; a signed-in user opening `/`, `/login` or
  `/signup` goes straight to `/overview`. The API validates the token on every call, so the guard is only a convenience.
- **Sign-up** (`/api/auth/register`) passes only a fixed set of messages back: the API's password rule text (checked against
  a strict pattern), fixed texts for a bad email or company name, and the API's own short refusal (duplicate email, sign-up
  disabled). Server errors become a generic 502. The password is never echoed.
- **Security headers** (`next.config.ts`, `proxy.ts`): a per-request **nonce-based CSP** on every page (`web/lib/csp.ts`:
  `script-src 'self' 'nonce-…' 'strict-dynamic'`, no inline script without the nonce; same-origin only; styles keep
  `'unsafe-inline'` because style attributes cannot carry a nonce). Every page is therefore rendered per request. BFF
  responses get `default-src 'none'`,
  `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy: no-referrer` (the one-time SSO code is in a URL), `Permissions-Policy`,
  COOP / CORP; HSTS with `ENABLE_HSTS=true` (terminate TLS in front of the app). No secret uses a `NEXT_PUBLIC_` variable.

### Typed API client

`scripts/export_openapi.py` writes the API's OpenAPI document to `web/openapi.json` (no server, no database, safe dummy settings);
`npm run gen:api` turns it into `web/lib/api/schema.d.ts` with `openapi-typescript`, and `web/lib/api/client.ts` is a thin
`openapi-fetch` client over the proxy. Several report endpoints return plain objects (no `response_model`), so their shapes are
declared by hand in `web/lib/api/types.ts`; turning them into response models would make them generated too.
**After any API change**: `py scripts/export_openapi.py` then `cd web && npm run gen:api`, and commit both files. CI fails when
either is stale (`py scripts/export_openapi.py --check`, `npm run check:api`).

### Environment

| Variable | Where | Meaning |
|---|---|---|
| `API_BASE_URL` | web (server only) | Where the Next.js server reaches the API, e.g. `http://api:8000`. Never sent to the browser |
| `APP_ORIGIN` | web | Public origin of the web app (CSRF check). Empty = compare `Origin` with `Host` |
| `SESSION_COOKIE_SECURE` | web | Default `true` in production builds; `false` only for plain-http testing (compose on localhost) |
| `SESSION_COOKIE_SAMESITE` | web | `lax` (default) or `strict` |
| `SESSION_REFRESH_MAX_AGE_DAYS` | web | Refresh-cookie lifetime if it cannot be read from the token (default 7 = `JWT_REFRESH_TOKEN_EXPIRE_DAYS`) |
| `PROXY_MAX_BODY_MB` | web | Largest proxied request body (default 32 = `MAX_REQUEST_BODY_MB`) |
| `TRUST_PROXY_HEADERS` | web | `true` only behind your own reverse proxy: the user's address is read from `X-Forwarded-For` (from the right, `TRUSTED_PROXY_HOPS` entries) and passed to the API |
| `CLIENT_IP_SECRET` | web + API (same value) | At least 32 random characters. The web app sends each user's address to the API with it (`X-SCDT-Client-IP`), so the API's per-IP limits (for example 5 sign-ins per minute) see real users. **Without it every web user shares the web server's address** and those limits apply to all users together |
| `ENABLE_HSTS` | web | `true` adds `Strict-Transport-Security` |
| `CORS_ALLOWED_ORIGINS` | API | Comma-separated exact origins allowed to call the API **directly** from a browser. Empty (default) = no CORS headers. `*` is refused at startup |
| `SSO_DASHBOARD_URL` | API | Set to the web app's public URL: the API redirects the browser to `<url>/?sso_code=...`, which the app trades for a session at `/sso/callback` |

`web/.env.example` lists the web variables. **CORS**: with the BFF the browser only talks to the Next.js origin, so the API needs no
CORS at all. `CORS_ALLOWED_ORIGINS` exists for browser apps that call the API directly (they send their own bearer token; the
API never uses cookies, and credentials are only allowed for the listed origins). Parsing and behaviour are covered by
`tests/test_cors.py`.

### Running it

```powershell
cd web
npm ci                      # installs the exact versions in package-lock.json (install scripts are disabled in .npmrc)
copy .env.example .env.local
npm run dev                 # http://localhost:3000   (the API must be running on API_BASE_URL)
npm run lint ; npm run typecheck ; npm test ; npm run build
npm run gen:api             # after py scripts/export_openapi.py
```

### Browser tests

`web/e2e/` holds Playwright tests that drive a real browser against a running web app and API: the public pages (nonce
CSP present, no browser errors, sign-up rules, signed-out redirect) and, signed in, every page in the sidebar (heading
shown, no error state, no console or CSP errors, a full-page screenshot in `web/test-results/`), plus sign-out. Run them
against a **scratch database** with demo data, never production:

```powershell
# 1. API on a scratch database with the demo company (seed_demo.py prints the sign-in)
$env:DATABASE_URL = "postgresql://user:pass@localhost:5432/scdt_e2e"   # an empty scratch database  # pragma: allowlist secret
py -m alembic upgrade head
py scripts/seed_demo.py --password "<a demo password>"
$env:RATE_LIMIT_ENABLED = "false"; py -m uvicorn main:app --port 8011
# 2. Web app pointing at it (second terminal)
cd web; npm run build; $env:API_BASE_URL = "http://localhost:8011"; $env:SESSION_COOKIE_SECURE = "false"; npx next start -p 3200
# 3. Tests (third terminal). E2E_BROWSER_CHANNEL=msedge uses the installed Edge; otherwise run `npx playwright install chromium` once
cd web; $env:E2E_BASE_URL = "http://localhost:3200"; $env:E2E_EMAIL = "demo@example.com"; $env:E2E_PASSWORD = "<the demo password>"; $env:E2E_BROWSER_CHANNEL = "msedge"; npm run e2e
```

Without `E2E_EMAIL` / `E2E_PASSWORD` only the public-page tests run.

Docker: `docker compose up --build` also builds and starts `web` on port 3000 (multi-stage `web/Dockerfile`, Next.js standalone
output, non-root user). The compose file sets `SESSION_COOKIE_SECURE=false` because localhost is plain http; behind HTTPS set
`WEB_COOKIE_SECURE=true` and `WEB_APP_ORIGIN=https://app.example.com`. CI has a `web` job: generated types current, lint, type-check,
tests, production build and `npm audit` (high severity). Release archives include `web/` source and lock file but never
`node_modules` or `.next` (`scripts/package_release.py`).
## Forecast accuracy

The nightly job (see Jobs and alerts) now also proves forecast quality:

1. **Publish.** For every product with at least 7 days of history it stores the forecast for the next
   `FORECAST_PUBLISH_DAYS` (default 7, max 14) days after the product's last recorded demand day in
   `published_forecasts` (company, product, location, `generated_at`, `target_date`, point, lower, upper,
   model). One network series per product, plus per-location series for the busiest product-location
   pairs of products sold at two or more locations (`FORECAST_MAX_LOCATION_SERIES`, default 1000).
   Rows are bulk-inserted; re-running a day replaces that day's rows. Only nightly forecasts are stored,
   not on-demand `GET /products/{id}/forecast` calls (that would let any request grow the table and
   would mix in forecasts nobody relied on). Rows older than `FORECAST_RETENTION_DAYS` (100) are deleted.
2. **Judge.** Each night, forecasts whose target day is in the past and covered by recorded demand are
   compared with the actual demand (all locations summed for the network, one location otherwise).
   A day inside the recorded range with no demand row counts as zero demand. One grouped query per window
   gives MAPE, WMAPE, bias and coverage per product, location and model over 7, 30 and 90 days, stored in
   `forecast_accuracy` (per-product rows kept 45 days) and, for the whole company, in
   `forecast_accuracy_summaries` (the trend; kept 400 days). Figures pool all horizons (1 to N days ahead).
3. **Choose a model.** Each night a bounded batch of products (`FORECAST_SELECT_PER_NIGHT`, default 200;
   never-chosen first, then choices older than `FORECAST_RESELECT_DAYS`, 30) is backtested. The best model by
   WMAPE is stored in `product_forecast_models` with the reason, and used by that product's nightly
   forecasts and by `GET /products/{id}/forecast` (the response carries `selected_model`). Products
   without a choice keep the automatic model (Holt-Winters from 14 days, Holt from 4, else mean).

| Metric | Definition |
|---|---|
| MAPE | mean of abs(forecast - actual) / actual over the days with actual > 0. **Zero-demand days are excluded**; empty when every day is zero. |
| WMAPE | sum of abs(error) / sum of actual demand over all days, so zero days count and nothing divides by zero; empty when total demand is zero. |
| Bias | sum of (forecast - actual) / sum of actual; positive = over-forecasting. |
| Coverage | share of days with lower <= actual <= upper (the interval promises about 95%). |

Ratios are fractions (0.12 = 12%). A step failure in the forecast part of the nightly job is recorded as
`forecast_error` (exception class) in the run's counts; alerts have already been sent and the run succeeds.

**Backtest.** `POST /forecast/backtest` (ADMIN) `{product_id, location_id?, horizon (1-14, default 7),
folds (1-6, default 3), apply (default false)}` runs a rolling-origin evaluation on the last 180 days:
each model (Holt-Winters, Holt, mean, seasonal naive) is fitted up to an origin and judged on the following
`horizon` days; origins step back from the end by `horizon` days (fewer folds if the history is short, at
least 14 days of training). The model with the lowest pooled WMAPE wins (ties go to the simpler model) and
the response gives every model's metrics and a plain-language `reason`. `apply: true` stores the choice
(network series only). Rate limit 10/minute.

| Endpoint | Purpose |
|---|---|
| `GET /forecast-accuracy?window_days=&location_id=&limit=` | latest metrics for 7/30/90 days, per model, and the worst products |
| `GET /forecast-accuracy/trend?window_days=&days=` | company WMAPE, MAPE, bias, coverage per day |
| `GET /forecast-accuracy/products/{id}?location_id=` | one product's metrics and chosen model |
| `GET /forecast-models` | the stored model choices with reasons |
| `POST /forecast/backtest` | backtest (ADMIN) |

The dashboard page **Forecast Accuracy** shows the metrics, the WMAPE trend, the least accurate products,
the by-model table and the chosen models; the AI analyst answers "how accurate are our forecasts?"
(also as the `forecast_accuracy` tool).

**Runtime and size (10,000 products).** A Holt-Winters fit on 180 days takes about 20 ms here, so a full
nightly publish with Holt-Winters for every product is roughly 3-4 minutes per company; products whose
chosen model is mean or seasonal naive are far cheaper. A backtest takes about 80 ms, so the default
200 per night adds about 15 s. Publishing stores products x days rows (70k a night at 7 days, about
7M rows at 100 days of retention); lower `FORECAST_PUBLISH_DAYS` or `FORECAST_RETENTION_DAYS` to
shrink it. Evaluation is six grouped queries a night.

## Backups

```powershell
py scripts\backup_db.py                                      # → backups\backup_<timestamp>.scdtbk
py scripts\backup_db.py decrypt backups\backup_X.scdtbk --out restore.jsonl
py scripts\backup_db.py seal-legacy backups\20261015_100650 --delete-plaintext
```

- **Complete.** Every business table is included: companies and settings, users, locations,
  suppliers, products, supplier offers, bills of materials, lots, FX rates, stock levels, demand history,
  purchase orders, the inventory ledger, transfers and the audit log. A test fails if a new table is neither backed up nor
  excluded on purpose. Backups made before 2.4 did not contain locations, stock levels, supplier
  offers or FX rates. Take a new one before upgrading.
- **Encrypted.** Each backup is one `.scdtbk` file. It needs `BACKUP_ENCRYPTION_KEY`; keep that
  key in a password manager or vault, not next to the backups. Without the key, the backups cannot
  be read.
- **Streams in constant memory.** Rows are read with a server-side cursor in chunks of 20,000, and
  each chunk is gzipped and Fernet-encrypted (AES with HMAC) separately. Large databases back up on
  a small machine; see "Performance" below.
- **Tamper-evident.** Every chunk carries a sequence number and a random per-backup ID, and a final
  footer records the chunk and row counts. A truncated, reordered or spliced file, or a wrong key,
  is rejected rather than half-restored. The file is written as `.partial` and renamed only once
  complete.
- **No credentials.** The `refresh_tokens` table is skipped. `users.password_hash`, and any column
  named like a password, token, secret, hash or key, is never even read from the database. The
  backup header lists what was left out. After a restore, users must be given new passwords.
- **Personal data.** Backups still contain personal data (user emails, and IP addresses and user
  agents in the audit log). Treat backup files and the key under your data-protection policy.
- **`decrypt`** streams to plaintext JSON Lines: a header line, one `{"table": ..., "row": ...}`
  line per row, then a footer line. Output is kept only if the whole backup checks out, and an
  existing file is never overwritten unless you pass `--overwrite`. Delete the plaintext once
  you've finished with it.
- **`seal-legacy`** converts old v1 plaintext backup folders into the encrypted, redacted format. It
  verifies the result before `--delete-plaintext` removes the folder.
- **Rotation (3.2).** `py scripts\backup_db.py prune` deletes backups older than `BACKUP_RETENTION_DAYS` (default
  35; `--days` overrides). Schedule it daily: deleted companies leave the backups this many days after their hard
  delete. Before letting anyone sign in after a restore, re-delete the companies in `company_deletion_log` deleted
  after the backup was taken. `privacy_settings` and `company_deletion_log` are backed up.

## Observability and operations (3.3)

Production operations and evidence for a SOC 2 audit. Policies: [docs/security/](docs/security/README.md); infrastructure
as code (AWS): [infra/terraform](infra/terraform/README.md). No migration, no new tables.

| Area | What you get |
|---|---|
| Logs | `LOG_FORMAT=json` (default when `APP_ENV=production`) or `text`. JSON lines carry `request_id`, `company_id`, `user_id`. A redaction filter masks bearer tokens, JWTs, API keys, `password=` / `token=` pairs, connection-string passwords and e-mail addresses (also in stack traces and library logs). Request bodies, headers and query strings are never logged. |
| Request id | `X-Request-ID` is accepted if it is 8-64 characters of `A-Za-z0-9._-`, else replaced; it is echoed in the response and on every log line of the request. |
| Metrics | `GET /metrics` (Prometheus): **404 unless** `METRICS_ENABLED=true`, then `Authorization: Bearer <METRICS_TOKEN>`. Request latency (histogram), requests and 5xx errors by method and **route template** (no ids, no company label), job duration, integration sync failures, webhook delivery failures. The worker exposes its own on `WORKER_METRICS_PORT`. |
| Tracing | Optional OpenTelemetry (`OTEL_ENABLED=true` + `OTEL_EXPORTER_OTLP_ENDPOINT`): FastAPI, SQLAlchemy, requests. |
| Errors | Optional Sentry (`SENTRY_DSN`): no default PII, no bodies, headers, cookies, users or local variables; secrets and e-mails masked. |
| Health | `GET /health/live` (process only), `GET /health/ready` (database, Redis if configured, worker heartbeat; 503 with component states, never hosts or messages). `GET /health` is unchanged. |
| Backups | Daily encrypted backup (AWS: scheduled task to S3; docker-compose: `backup` service), `scripts/restore_db.py` (verify / restore into an empty database with row-count check), CI `restore-test`. |
| CI | `pip-audit`, Trivy container scan, restore test, Dependabot (pip, npm, GitHub Actions, Docker, Terraform; monthly, grouped; majors of TypeScript, ESLint, @types/node and the AWS provider are upgraded by hand). |

### Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `APP_ENV` | (unset) | `production` makes `LOG_FORMAT` default to `json`; also the Sentry / OTEL environment name |
| `LOG_FORMAT` | `json` in production, else `text` | `json` or `text` (anything else stops the start-up) |
| `METRICS_ENABLED`, `METRICS_TOKEN` | `false`, empty | enabling needs a token of 24+ characters or the app refuses to start |
| `WORKER_METRICS_PORT`, `WORKER_METRICS_HOST` | empty, `127.0.0.1` | the worker's `/metrics` (same token); private network only |
| `PROMETHEUS_MULTIPROC_DIR` | empty | needed for correct `/metrics` with several uvicorn workers |
| `WORKER_HEARTBEAT_MAX_AGE_SECONDS`, `HEALTH_REQUIRE_WORKER` | `300`, `false` | when the heartbeat is "stale"; whether that fails `/health/ready` |
| `REDIS_URL` | `RATE_LIMIT_STORAGE_URI` if redis | what the readiness ping uses |
| `OTEL_ENABLED` + standard `OTEL_*` | `false` | tracing |
| `SENTRY_DSN`, `SENTRY_ENVIRONMENT`, `SENTRY_TRACES_SAMPLE_RATE` | empty | error reporting |
| `BACKUP_S3_BUCKET`, `BACKUP_S3_PREFIX` | empty, `backups/` | copy each backup to S3 (SSE-KMS) |

### Restoring a backup

```powershell
py scripts\restore_db.py verify backups\backup_X.scdtbk                 # validates file + key, prints row counts
py scripts\restore_db.py restore backups\backup_X.scdtbk --target-url postgresql://user:pw@host/newdb --upgrade-head  # pragma: allowlist secret
py scripts\restore_test.py --source-url <sample db> --target-url <empty db>   # the CI restore test
```

The target must be empty; the schema is created at the backup's revision, everything loads in one transaction and the
row counts are compared with the backup's footer (any mismatch rolls back). The logical backup holds no credentials, so
after a restore users reset their passwords and owners re-create API keys, webhooks, integrations and SSO settings;
for a full-fidelity disaster recovery use the database's point-in-time recovery. Targets: RPO 15 min (PITR) / 24 h
(logical), RTO 4 h ([docs/security/backup-dr.md](docs/security/backup-dr.md)).

Notes: the worker writes a heartbeat (one global row in `job_runs`, job `heartbeat`) every 30 seconds; `/health/ready`
reads it. The Terraform is written but **not validated** (no Terraform binary was available); run `terraform validate`
first. OpenTelemetry, Sentry and boto3 are imported only when used.
## Performance

Measured on an 8-thread laptop with 8 GB of RAM against PostgreSQL 18 (default settings), with two tenants:

- 10,000 products × 2 years of daily demand (7.3M rows)
- 5,000 products × 2 years (3.65M rows)

for 10.95M demand rows in total.

| Operation (10k-product tenant) | Time | SQL statements |
|---|---|---|
| Inventory risk report (all products) | 0.5–1.0 s | 3 |
| Replenishment report | 1.7 s | 5 |
| Business intelligence (overview) | 2.5–2.9 s | 12 |
| Forecast one product from 2 years of history | 0.2–0.5 s | 3 |
| Simulation with 200 Monte Carlo runs | 0.4–0.8 s | 6 |
| AI assistant question | 0.5–2.6 s | ≤ 6 |
| Daily-demand refresh after importing history for 10k products | 1.4 s | 3 |
| Encrypted backup of all 11M rows | 250 s, 106 MB file, **88 MB peak RAM** | streamed |

Some operations were measured again with the same tenant spread over **20 locations**
(200,000 stock rows):

| Operation | Time | SQL | Response |
|---|---|---|---|
| Inventory risk, network view (default `breakdown=at_risk`) | 4–5.3 s | 10 | 8.5 MB |
| Inventory risk, network view, `breakdown=all` | 5.6–6.9 s | 10 | 83 MB |
| Inventory risk, one location | 2.4–3.2 s | 10 | 5.9 MB |
| Replenishment, network view / one location | 6.7–6.9 s / 2.6–3.4 s | 10 | 9 MB / 6 MB |
| Business intelligence, network view | 7.9–9.9 s | 14 | 15 KB |
| Forecast / simulation / stockout check, one product at one location | 19–21 ms / 117–154 ms / 12–17 ms | ≤ 14 | small |
| Assistant: "stock of SKU-001235 at DC05" | 115–163 ms | 22 | 1 KB |
| `GET /locations` (20 locations) | 49 ms | 5 | 3 KB |
| `GET /inventory-levels`, first page of 500 / page at offset 150,000 | 95 ms / 1.1 s | 5 | 113 KB |
| `GET /inventory-levels?location_id=` (5,000 rows) | 238 ms | 6 | 1.1 MB |
| `PUT /inventory-levels` (one stock level) | 41 ms | 15 | – |
| `POST /inventory-levels/bulk`, 100,000 rows, every row changed | 26–29 s | 13 | – |
| Migration 0003 on the 11M-row database | 413–566 s | – | – |

Use `breakdown=none` or a `location_id` for very large networks. Whole-network reports at this size
are bound by computing 200,000 product-location rows in Python, not by queries. Precomputed snapshots
are listed under next steps.

**Multi-sourcing** was measured with the same tenant after giving 60% of products one or two extra
supplier offers (about 19,000 offers, with costs, MOQs and EUR/CAD prices). These runs were on
battery power, which slowed the CPU about 5×, so each time is shown relative to the inventory-risk
report from the same run:

| Operation | Relative to inventory risk | SQL |
|---|---|---|
| Replenishment, network, `PREFERRED` (default) | 1.11× (v2.1, single supplier: 1.26×) | 14 |
| Replenishment, network, `FASTEST` | 1.19× | 14 |
| Replenishment, network, `CHEAPEST` / `BEST_SCORE` | 2.5× / 2.65× (about 13–14 s plugged in) | 14 |
| Business intelligence, network | 2.2× | 25 |
| Supplier concentration / supplier risk | about 1 s plugged in | 6 / 10 |
| Alternative suppliers, one product | 60 ms | 14 |
| Offers bulk import, 18,978 rows (all updates) | about 6–8 s plugged in | 14 |
| Migration 0004 on the 11M-row database | 4.2 s up, 3.1 s down | – |

**Exact money (v2.3)** was measured on mains power, after migrating the 11M-row database. The
10k-product tenant had 20 locations, about 9,000 extra offers (30% bought in cases), standard costs
on half its products, and 12 months of FX history:

| Operation | Time | SQL |
|---|---|---|
| Migration 0005 (Float → NUMERIC, 11M demand rows) | 78 s | – |
| Inventory risk, network view | 7.8 s (5.3 s before exact money) | 15 |
| Replenishment, network, `PREFERRED` / `CHEAPEST` | 11.1 s / 16.4 s | 15 |
| Replenishment, one location | 4.9 s | 15 |
| Supplier concentration | 0.5 s | 7 |
| Business intelligence, network, including working capital | 21.8 s | 28 |

Exact Decimal values cost about 1.5× on whole-network reports. Every one of the roughly 200,000
product-location rows is rounded to exact values, at about 2 µs per value. Query counts did not change.

`PREFERRED` and `FASTEST` plan only the chosen offer. `CHEAPEST` and `BEST_SCORE` must plan every
offer at every location, because cost depends on each supplier's lead time, MOQ and multiple. For
very large networks use them per location, or with a `location_id`.

A stock import of the maximum 100,000 rows holds row locks on those stock levels until it commits
(about 26 s on this laptop), so other stock writes to the same rows wait for it. Most of that time is
the database rewriting 100,000 rows. Rows whose values do not change are not written, so a daily
full re-import only costs as much as the rows that actually changed. Split very large imports (for
example per location) if they must run during busy hours.

No request scales its query count with the number of products (no N+1 patterns).
`demand_history` has three indexes:

- `(company_id, date)` for per-company date ranges
- `(company_id, location_id)` for per-location filters
- `(product_id, location_id, date)` for per-product history, which is also the uniqueness rule

`inventory_levels` is indexed by `(company_id, product_id, location_id)` and
`(company_id, location_id)`. Every foreign key has an index whose leading columns are that key.

## Upgrading

Always back up first, then apply migrations:

```powershell
py scripts\backup_db.py
py -m alembic upgrade head
```

Migration `0002` builds its index with `CREATE INDEX CONCURRENTLY`, so the API can keep running while
it applies. It took 33 seconds on 11M demand rows. It is reversible with
`py -m alembic downgrade 0001`, which loses no data.

Migration `0003` (locations) does the following:

- creates a `MAIN` location for every company and makes it the default
- copies each product's `inventory` to `MAIN`
- assigns every existing demand-history row and purchase order to `MAIN`

The demand-history backfill commits in batches of 50,000 rows, so it never holds one huge
transaction. Its indexes and foreign keys are added without blocking writes. It then runs
`VACUUM (ANALYZE) demand_history`. Every step checks whether it already ran, so an interrupted
upgrade can simply be re-run. Measured times: 1.4 seconds on a copy of a 1,000-product database, and
413 seconds (about 7 minutes) on 11M demand rows. Plan it for a quiet period: the API keeps running, but each batch locks the rows it updates.

Downgrading with `py -m alembic downgrade 0002`:

- restores `products.inventory` from the sum of each product's stock levels
- merges demand recorded at several locations for the same product and day into one row (quantities
  are summed, so network totals are kept)
- drops the location tables and columns, so per-location detail is lost

Migration `0004` (supplier products) does the following:

- adds `UNIQUE (company_id, id)` to `suppliers`
- adds the sourcing settings with defaults (`PREFERRED`, `USD`, 0.50 and 0.30)
- creates `currency_rates` and `supplier_products`
- turns each product's current `supplier_id` into a **preferred offer** in the base currency, with no
  cost and the supplier's default lead time

Products that point at another company's supplier, which only legacy data written before tenant
checks could contain, get no offer. Their number is printed with a query to find them. Every step
checks whether it already ran.

After upgrading:

- **Nothing changes in behaviour until you add costs or extra offers**, because the default rule is
  `PREFERRED`.
- Until costs are entered, spend and order costs fall back to product prices and are labelled as
  estimates.
- Alternative sourcing shows no alternatives until other offers exist. Previously it listed every
  supplier.

`py -m alembic downgrade 0003` drops the new tables and columns. `products.supplier_id` still holds
the preferred supplier, but extra offers, costs and terms are lost.

Migration `0005` (exact money, FX, units of measure) does the following:

- **Pre-check:** first counts values that cannot be stored exactly (NaN, infinity, magnitude
  ≥ 10¹⁴, negative prices). If any exist it stops **before changing anything**, names each column
  and count, and asks you to fix those values and re-run.
- Converts money and quantity columns from Float to `NUMERIC(18,4)`. Each table runs in its own
  transaction.
- Adds products' `base_uom` (EA), `unit_cost` (empty), and `price_currency` and `cost_currency`
  (the company's base currency).
- Adds offers' `purchase_uom` (the product's base unit) and `uom_factor` (1), so existing offers mean
  exactly what they did.
- Adds `unit_cost` and `currency` to purchase orders (empty for existing orders).
- Moves `currency_rates` into the new `fx_rates` table, effective since 1900-01-01, so current
  reports do not change.

**Maintenance window.** `demand_history` is rewritten in full and is **locked against reads and
writes** while that happens. Measured: **78 seconds for 11M demand rows**, on the same laptop that
took 413–566 s for 0003. Stop imports and dashboards for that time, or schedule it out of hours.

`py -m alembic downgrade 0004` goes back to Float:

- Offers bought in another unit are converted back to cost, MOQ and multiple per base unit, their
  meaning before 0005.
- `currency_rates` is rebuilt from each company's latest rate to its base currency.
- Product base units, product standard costs, purchase-order costs, global rates and rate history
  are lost.

Migration `0006` (inventory ledger) does the following:

- creates `inventory_transactions` and `transfer_orders`
- writes one **opening balance** per stock level that is not zero: an `ADJUSTMENT` with reason
  `OPENING` and reference `MIGRATION`, so the ledger and `on_hand` agree from day one
  (`reconcile_inventory.py` reports nothing)

It is a single insert, so it is quick: one row per product and location. It only writes openings for
stock levels without ledger rows, so it can be re-run. `py -m alembic downgrade 0005` drops both
tables; `on_hand` keeps its current value, and the movement history is lost.

Migration `0007` (ledger review fixes) does the following:

- adds indexes for lookups by location: `ix_inventory_tx_company_location`,
  `ix_transfer_orders_company_from` and `ix_transfer_orders_company_to`. These serve the location
  filter, the delete check and the location foreign keys.
- converts the `0006` opening balances from the database server's local time to UTC, the time every
  other ledger row uses. `0006` stamped them with `CURRENT_TIMESTAMP`, the server's local time. On a
  server east of UTC they sorted after movements posted right after the upgrade. Nothing changes on a
  server running in UTC. Run `0007` against the same server as `0006`; one
  `alembic upgrade head` does both.

`py -m alembic downgrade 0006` drops the three indexes and converts the openings back.

**Behaviour changes in 2.4 for API clients:**

- `PUT /inventory-levels` with `on_hand` now needs a `reason_code` (422 without one).
- Deleting a product or location that has stock movements returns 409.
- `reference_type` values `PURCHASE_ORDER`, `TRANSFER_ORDER`, `IMPORT` and `MIGRATION` are refused
  on `POST /inventory-adjustments` (422). Client reference types are stored in upper case.
- `occurred_at` with a UTC offset is converted to UTC. Dates before 2000 are refused (422).

Migration `0008` (lots and expiry) does the following:

- adds `products.track_lots` (off for every existing product, so nothing changes) and
  `products.shelf_life_days`
- creates `lots` and `lot_levels`
- renames the ledger's free-text `lot_id` (2.4) to `lot_code`, and adds a new `lot_id` that links
  rows to lots. `transfer_orders.lot_id` becomes `lot_code` too. Existing lot texts are kept.

It is quick (no data is rewritten). `py -m alembic downgrade 0007` drops the lot tables and
columns and renames `lot_code` back, so every movement keeps its lot text. Expiry dates and per-lot
balances are lost.

**Behaviour changes in 2.5 for API clients:**

- Ledger rows and transfers return `lot_code` (text) and `lot_id` (the lot, or null). Requests
  still accept `lot_id` as the old name for `lot_code`.
- The filter `GET /inventory-transactions?lot_id=` now takes a lot id. Use `lot_code=` to filter by
  text.
- Report rows have a new `expired` field. `available` leaves out expired lots.

Migration `0009` (bills of materials) does the following:

- adds `products.product_type`. Every existing product becomes `RESALE`, so no report changes.
- creates `boms` with composite tenant foreign keys to products

It is quick (no data is rewritten). `py -m alembic downgrade 0008` drops `boms` and the product
type; bills of materials are lost, nothing else changes.

**Behaviour changes in 2.6 for API clients:**

- Products have `product_type` (default `RESALE`). Changing it away from `FINISHED` / `COMPONENT`
  while the product has a BOM returns 409.
- Report rows (inventory risk, replenishment, stockout, simulation) have `independent_demand` and
  `dependent_demand`. `daily_demand` now includes demand from bills of materials. Without BOMs nothing
  changes.
- Simulation responses have `bom` (null for products without a BOM) and `production`.
- Deleting a product used as a component returns 409. Its base unit is locked once it is on a BOM.

Migration `0010` (subscription billing) does the following:

- creates `plans` (seeded with `STARTER`, `GROWTH`, `ENTERPRISE` and the internal `UNLIMITED`;
  existing plan rows are never overwritten), `subscriptions`, `usage_counters` and `billing_events`
- gives **every existing company an `active` subscription on `UNLIMITED`** (provider `none`). Current
  customers are grandfathered: no limits, no trial clock, never locked out. Move them to paid plans
  through checkout, or by hand (see [Billing](#billing)).

It is quick (one row per company) and can be re-run. `py -m alembic downgrade 0009` drops the four
billing tables. Subscriptions, provider ids and usage counts are lost; business data is not touched.
Back up first if billing is live.

**Behaviour changes in 2.6 for API clients (billing):**

- With billing **off** (the default): none, except the new owner-only `GET /billing`.
- With billing **on**: creating products, locations or users and asking the assistant can return
  **402** when a plan limit is reached. Once a subscription has ended, every write returns 402
  (read-only mode) until the owner pays. Reads are unaffected. New registrations start a 14-day
  trial.

Migration `0011` (jobs and alerts) only creates tables: `job_runs`, `risk_snapshots`,
`risk_snapshot_summaries`, `alert_rules`, `alerts` and `alert_notifications`. No existing row changes,
and nothing is sent until a company creates a rule. It is instant and can be re-run.
`py -m alembic downgrade 0010` drops the six tables: snapshots, rules (with their webhook URLs), alerts
and job history are lost; business data is not touched.

After upgrading to 2.7: start the worker (`docker compose up` does; on Windows see
[Jobs and alerts](#jobs-and-alerts)), and set `SMTP_*` if email alerts are wanted. Trend charts fill up
from the first nightly run.

**Behaviour changes in 2.7 for API clients:** none for existing endpoints. New endpoints are listed under
[Jobs and alerts](#jobs-and-alerts). The assistant has a new `alerts` intent: questions containing
"alert" or "notification" now answer from the alert inbox.

Migration `0012` (AI analyst settings) adds three columns to `company_settings`: `ai_provider` (NULL
= follow `AI_PROVIDER`), `ai_narration_enabled` and `ai_tool_calling_enabled` (both true). Existing
companies keep exactly their current behaviour. It is instant and can be re-run.
`py -m alembic downgrade 0011` drops the three columns; every company then follows `AI_PROVIDER` again.

**Behaviour changes in 2.7 for API clients (hosted LLM providers):**

- With `AI_PROVIDER=none` (the default) and no company override: none. Answers are deterministic as
  before. `GET/PUT /settings` has new fields, and `POST /multi-agent/stream` is new.
- With an LLM: answers that state a number not in the computed facts now fall back to the rule-based
  text (before, the Ollama prose was shown unchecked). Results may carry an `llm` object, and with tool
  calling also extra entries in `results` / `agents_used`.
- The API **refuses to start** when `AI_PROVIDER` is `anthropic` or `openai` without its API key (and,
  for OpenAI, `OPENAI_MODEL`), or with an unknown provider.
- `ollama` is now called over its HTTP API (`OLLAMA_HOST/api/chat`) with `requests`; the `ollama`
  Python package is only used by `health_check.py`.

### Upgrading to 2.8 (migrations 0013 and 0014)

- Adds four tables (`published_forecasts`, `forecast_accuracy`, `forecast_accuracy_summaries`,
  `product_forecast_models`); no existing table or row changes. They are included in the backup.
- Behaviour: the nightly job now also publishes and judges forecasts, and backtests up to
  `FORECAST_SELECT_PER_NIGHT` products a night. Once a product has a stored model, its forecasts
  (`GET /products/{id}/forecast`, the simulator, the assistant) use that model instead of the automatic one;
  set `FORECAST_SELECT_PER_NIGHT=0` to keep the old behaviour. Accuracy figures appear a day or two after
  the first nightly run. New settings are in `.env.example`.
- Downgrade to 0012 drops the four tables (rebuilt by the nightly job).

Migration `0014` (public API keys and webhooks) creates `api_keys`, `webhook_endpoints` and
`webhook_deliveries`. No existing table or row changes, it is instant, and it can be re-run.
`py -m alembic downgrade 0013` drops the three tables: every key stops working, and endpoints and the
delivery log are lost. Business data is not touched.

**Behaviour changes in 2.8 for API clients (public API and webhooks):**

- Every data endpoint is also under `/v1`, with docs at `/v1/docs`. Unversioned paths keep working.
- `X-API-Key` is accepted wherever a bearer token is (subject to scopes). A request carrying both is
  refused with 401.
- Rate limits of requests made with a key are counted per key, not per IP.
- Audit rows of key requests carry `details.api_key_id`.
- The nightly job's `counts` has a new `risk_changed_events` field.
- To use keys, set `API_KEY_PEPPER` (at least 32 random bytes). The API refuses to start with a short
  or placeholder pepper; without one, keys are simply disabled.
- Backups do not include `api_keys`, `webhook_endpoints` or `webhook_deliveries` (credentials, like
  refresh tokens). After a restore, the owner creates new keys and endpoints.

### Upgrading to 2.9 (migration 0015)

- Adds nullable `external_id` and `source` columns to `suppliers`, `products`, `locations` and
  `purchase_orders` (with a partial unique index on `(company_id, source, external_id)` where set) and the
  tables `integrations` and `sync_runs`. Existing rows keep NULL in both columns; nothing changes until a
  company creates an integration. The migration is re-runnable. `py -m alembic downgrade 0014` drops the
  tables and columns (the link between synced rows and their ERP is lost; the rows stay).
- New settings in `.env.example`: `INTEGRATIONS_ENCRYPTION_KEY` (required to store credentials; the API
  refuses to start with a malformed key), `INTEGRATIONS_CSV_ROOT`, and the sync limits.
- `reference_type` `INTEGRATION` joins the system reference types clients cannot send.
- Backups exclude `integrations` and `sync_runs`.

### Upgrading to 3.12 (migrations 0026 and 0027)

- **Back up first**, then `py -m alembic upgrade head`. `users` gains `token_version`, `failed_login_count` (both
  `0`) and `locked_until` (empty); no backfill, nobody is signed out (tokens without a version count as 0).
  `py -m alembic downgrade 0025` drops the three columns.
- **Email verification on sign-up (0027).** `users` gains `email_verified_at`, `email_verification_token_hash`
  (unique index) and `email_verification_sent_at`; every existing user is marked verified (`created_at`), so nobody
  is locked out. `py -m alembic downgrade 0026` drops them (pending sign-ups become normal accounts).
  - **Before upgrading a stack with `ALLOW_REGISTRATION=true`:** configure SMTP (`SMTP_HOST`, `SMTP_FROM`, ...) and
    set `WEB_APP_URL` to the web app's public https address. Without SMTP every sign-up gets 503 until it is set (or
    set `REQUIRE_EMAIL_VERIFICATION=false` to keep the old behaviour). Send from a domain with SPF / DKIM / DMARC set
    up at your provider so the links reach inboxes.
  - `POST /auth/register` answers 202 without tokens when verification is on (clients that expected tokens: the web
    app, the Streamlit dashboard and `load_demo.py --register` handle it). Unconfirmed sign-ups older than 72 hours
    are deleted by the worker.
  - New settings: `REQUIRE_EMAIL_VERIFICATION` (default `true`), `EMAIL_VERIFICATION_HOURS` (1-168, default 24),
    `WEB_APP_URL` (default `http://localhost:3000`).
- **Python dependencies are locked** (`requirements.lock`, `requirements-dev.lock`, with hashes, for Python 3.12 on
  every platform). Install with `pip install --require-hashes -r requirements.lock` (the Dockerfile and CI do).
  After changing `requirements.txt` / `requirements-dev.txt` regenerate both:
  `uv pip compile requirements.txt --universal --python-version 3.12 --generate-hashes --no-header -o requirements.lock`
  (same for `-dev`). Security floors: Starlette 1.3.1+ (its test client uses `httpx2`), dnspython 2.9.0,
  certifi 2026.10.18+, Pillow 13+ (Streamlit 1.66+). SQLAlchemy stays below 2.1: 2.1 makes `postgresql://` load
  psycopg 3, and the app ships psycopg2 (the API would fail to start).
- **Behaviour changes**:
  - SSO sign-in requires `exchange_challenge` (the web app sends it); the Streamlit dashboard no longer offers SSO.
  - Per-account sign-in throttling (main app and supplier portal) and token versions, see [Security](#security).
  - `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` above 60 now stops startup.
  - `/docs`, `/redoc`, `/openapi.json` are off with `APP_ENV=production` (`API_DOCS_ENABLED=true` turns them on).
  - Audit log queries are stored with sensitive values redacted; the privacy export CSV neutralises formulas.
  - Shopify `shop/redact`, `customers/*` and `app/uninstalled` webhooks must name the same shop in the signed body
    as in `X-Shopify-Shop-Domain` (else 400 `shop_mismatch`).
  - `X-Forwarded-For` (with `TRUST_PROXY_HEADERS=true`) is read from the right; set `TRUSTED_PROXY_HOPS` if more
    than one of your proxies appends to it.
  - Backups keep `users.token_version` (not a credential), so access tokens revoked before a backup stay revoked
    after a restore.
  - The emissions report's default window ends on the UTC date, the same date purchase orders are stamped with
    (on a server west of UTC, today's orders were missed in the evening).
- **New settings**: `CLIENT_IP_SECRET` (API and web, same value, 32+ characters; recommended), `TRUSTED_PROXY_HOPS`
  (API and web, default 1), `API_DOCS_ENABLED` (API). The web app's refresh grace cache is 5 seconds and bound to
  the browser session.

### Upgrading to 3.11 (no migration)

- No database change. `py -m pytest` / `alembic` behave as before.
- **New, optional**: `CORS_ALLOWED_ORIGINS` (default empty = no CORS headers, exactly the old behaviour; the API refuses to start with `*` or a malformed
  origin). To use the web frontend: `docker compose up --build` (service `web`, port 3000), or `cd web && npm ci && npm run build && npm start`
  with `API_BASE_URL` pointing at the API; set `SSO_DASHBOARD_URL` to the web app's public URL if you use SSO from it.
  See [Web frontend](#web-frontend-311).
- `scripts/package_release.py` now packages `web/` (source and lock file only). The API image ignores `web/` (`.dockerignore`).
- The Streamlit dashboard is unchanged and keeps working side by side.
### Upgrading to 3.10 (migration 0025)

- Run `py -m alembic upgrade head`. One new, empty table `scenarios` (tenant-keyed to products, locations and suppliers; downgrade drops it).
  Nothing else changes, and no existing endpoint or calculation reads it.
- **Behaviour changes**: BUYER may also create, run, share and delete saved scenarios (their own); the worker loop now also runs queued scenarios
  every poll (no new process; `py worker.py run-once --job scenarios` runs them once); the assistant knows "run / summarise / compare scenario ..."
  (the keyword "scenario" alone still means the simulator).
- New env (optional): `SCENARIO_INLINE_MAX_PRODUCTS`, `SCENARIO_PROGRESS_EVERY`, `SCENARIO_STALE_MINUTES`, `SCENARIO_MAX_ATTEMPTS`. Backups add `scenarios`.
  See [Saved scenarios](#saved-scenarios-310).

### Upgrading to 3.9 (migration 0024)

- Run `py -m alembic upgrade head`. Purchase order statuses are mapped: **OPEN becomes SENT** (an open order was already placed with
  the supplier), RECEIVED (with `quantity_received` = quantity) and CANCELLED stay; any other status stops the migration before it changes
  anything (fix those rows to OPEN / RECEIVED / CANCELLED and run it again). New tables `purchase_order_events` (empty: older orders have
  no history), `po_approval_rules` (empty: nothing needs approval until the OWNER adds a rule), `supplier_contacts`,
  `supplier_portal_sessions`; new PO columns, `company_settings.po_approval_segregation` (on), `suppliers.reliability_updated_at /
  reliability_basis_orders`; SSO default role and SCIM group roles may be BUYER. The downgrade maps statuses back (open ones to OPEN with
  their open quantity, DRAFT / PENDING_APPROVAL to CANCELLED) and turns BUYER users into VIEWER.
- **Breaking changes**: purchase orders report `SENT` (or another 3.9 status) instead of `OPEN` (the `?status=OPEN` filter still works and
  means "on order"); a check constraint now rejects unknown statuses (scripts writing `OPEN` directly must write `SENT`); `PATCH` with
  `status: RECEIVED` / `CANCELLED` follows the workflow (receiving a DRAFT or PENDING_APPROVAL order is a 409); with approval rules, `POST
  /purchase-orders` may return PENDING_APPROVAL; purchase order writes accept BUYER; ERP push refuses drafts and pending orders.
- **Behaviour changes**: on-order quantities, the simulation and the network use the open quantity and the ETA / confirmed date;
  `PO_OVERDUE` uses the confirmed date when there is one; supplier reliability is recomputed after receipts once 3 orders were received in
  the app; ROI, emissions and lanes ignore drafts.
- New env (optional): `SUPPLIER_PORTAL_URL`, `SUPPLIER_INVITE_DAYS`, `SUPPLIER_ACCESS_TOKEN_MINUTES`, `SUPPLIER_REFRESH_TOKEN_DAYS`.
  Backups add `po_approval_rules`, `supplier_contacts` (no passwords: re-invite after a restore) and `purchase_order_events`, and exclude
  `supplier_portal_sessions`. See [Purchase order workflow](#purchase-order-workflow-and-supplier-portal-39).

### Upgrading to 3.8 (migration 0023)

- Run `py -m alembic upgrade head`. It adds the empty tables `roi_baselines` and `roi_monthly` and `company_settings.roi_email_enabled`
  (default on). Nothing is backfilled by the migration; the downgrade drops the tables and the column. Both tables are added to the
  backup (`scripts/backup_db.py`) and to the privacy export / deletion automatically.
- **Behaviour changes**: the first bulk stock / demand import (or ERP sync) of a company now also stores its onboarding baseline; the nightly
  job gives every company without a baseline one from its first risk snapshot (existing companies get theirs on the next nightly run,
  flagged `FIRST_SNAPSHOT`; recapture it as OWNER once your history is loaded) and caches the ROI months; the worker emails last month's ROI
  PDF to OWNER / ADMIN users in the first week of each month when SMTP is configured (opt out with `PUT /roi/settings`).
- Optional env: `ROI_HORIZON_DAYS`, `ROI_EXCESS_COVER_DAYS`, `ROI_STOCKOUT_DAYS_CAP`. No new package. See [ROI dashboard](#roi-dashboard-38).

### Upgrading to 3.7 (migration 0022)

- Run `py -m alembic upgrade head`. It adds nullable `category` and `weight_kg` to `products` and two empty tables,
  `emission_factors` and `supplier_lanes`. Existing rows are untouched; the downgrade drops the tables and the columns (the data
  entered since is lost). `emission_factors` and `supplier_lanes` are added to the backup (`scripts/backup_db.py`) and to the
  privacy export / deletion automatically.
- **No behaviour changes**: nothing in the existing reports reads the new data. The estimate stays at 0 with every purchase listed as a
  data gap until you enter emission factors, product categories / weights and supplier lanes.
- **No factor is bundled.** Enter or import only factors you are licensed to use, with their `source`. Optional:
  `EMISSIONS_DETOUR_FACTOR` in `.env` (default 1.25). See [ESG and Scope 3 emissions](#esg-and-scope-3-emissions-37).

### Upgrading to 3.6 (migration 0021)

- Run `py -m alembic upgrade head`. It adds nullable `country_of_origin` and `hs_code` to `products` and `supplier_products`,
  `freight_per_unit`, `insurance_percent` and `other_fees_per_unit` to `supplier_products`, `default_destination_country` and
  `duty_basis` (`CIF`) to `company_settings`, and an empty table `duty_rates`. Existing rows are untouched; the downgrade drops
  the table and the columns (customs data entered since is lost).
- **No behaviour changes until you enter data**: with no freight, insurance, fees or duty rates, landed cost equals the unit
  cost and the `CHEAPEST` supplier rule picks exactly what it did before. Once offers carry freight / fees or duty rates exist,
  `CHEAPEST` (and the cost part of the alternative-supplier score) compares landed cost.
- To use duty: set `country_of_origin` and `hs_code` on products (or offers), `default_destination_country` in the settings (or a
  country on each location), and enter or import your duty rates. See [Landed cost and tariffs](#landed-cost-and-tariffs-36).

### Upgrading to 3.5 (migration 0020)

- Run `py -m alembic upgrade head`. It adds `external_events`, `signal_matches`, `signal_fetch_state` and
  `signal_settings` (empty) and lets `alert_rules.type` be `EXTERNAL_EVENT`. Nothing existing changes and **nothing is
  fetched** until the operator sets `SIGNALS_ENABLED=true` (and `NWS_USER_AGENT` for the NWS); the downgrade drops the
  tables and deletes EXTERNAL_EVENT rules and alerts.
- Behaviour change once enabled: supplier risk scores and labels can rise when a matched event is near (weight 0.2 by
  default; `PUT /signals/settings {"external_risk_weight": 0}` restores the old values), `/supplier-risk` and `/network`
  gain fields, and a new in-app alert rule "External risk events" appears on first use. The worker loop runs the new
  `signals` job; `py worker.py run-once --job signals` runs it by hand.
- Read [External signals](#external-signals-35) for the sources' terms (GDACS publishes no commercial-use terms).

### Upgrading to 3.4 (migration 0019)

- Run `py -m alembic upgrade head`. It adds nullable address / position columns to `suppliers` (`address`, `city`,
  `postal_code`, `country`, `latitude`, `longitude`, `geocoded_at`, `geocode_source`) and `locations` (`address`,
  `postal_code`, `geocoded_at`, `geocode_source`) and a `geocode_cache` table. Nothing existing changes; the downgrade
  drops them (coordinates entered on suppliers are lost).
- New: the `/network` endpoints and the **Supply Network** dashboard page. `GEOCODER=none` by default: no outbound
  calls, coordinates are entered by hand. Set `GEOCODER=nominatim` and `GEOCODER_USER_AGENT` only after reading the
  privacy note in [Supply network map](#supply-network-map-34).
- `geocode_cache` is part of the backup; the supplier and location responses gained the new fields.

### Upgrading to 3.3 (no migration)

- Install the new requirements (`prometheus-client` is imported at start-up; OpenTelemetry, Sentry and boto3 only when
  used). No schema change; `alembic upgrade head` is a no-op.
- **Logging changes.** Lines are redacted (e-mail addresses and `password=` / `token=` style values are masked) and carry
  the request id; set `APP_ENV=production` (or `LOG_FORMAT=json`) for JSON lines. uvicorn's access log is replaced by one
  `METHOD route -> status` line without the query string.
- New unauthenticated endpoints `/health/live`, `/health/ready`; `/metrics` answers 404 until `METRICS_ENABLED=true` with a
  `METRICS_TOKEN`. Point load balancers at `/health/live`, monitoring at `/health/ready`.
- Start the worker to get a heartbeat (`/health/ready` reports the worker as `unknown` until then).
- docker-compose now has a daily `backup` service (needs `BACKUP_ENCRYPTION_KEY`); the Dockerfile has a `HEALTHCHECK`
  and sets `APP_ENV=production`, `LOG_FORMAT=json`.

### Upgrading to 3.2 (migration 0018)

- **Set `DEPLOYMENT_REGION` first** (`na` if unset): migration `0018` adds `companies.region` and backfills every
  existing company with it. A company whose region differs from the stack's is refused, so a wrong value locks
  everyone out (fix: set the right value, or `UPDATE companies SET region = '<region>'`). See
  [docs/deployment.md](docs/deployment.md).
- `0018` also adds `companies.deletion_requested_at` / `deletion_scheduled_for` (NULL: nothing pending) and the
  tables `privacy_settings` and `company_deletion_log`. Re-runnable; `py -m alembic downgrade 0017` drops them
  (pending deletions are forgotten, retention settings and the deletion log are lost).
- Behaviour changes: audit-log IPs older than 30 days are masked and their user agents removed by the first nightly
  privacy run (the default `ip_mask_after_days`); audit rows of no company older than 365 days are deleted and their
  details removed after 30 days. Nothing else is purged until an owner sets a retention. API keys can no longer
  reach `/privacy`; `/privacy` is exempt from billing read-only mode.
- New settings in `.env.example`: `DEPLOYMENT_REGION`, `DELETION_GRACE_DAYS`, `BACKUP_RETENTION_DAYS`,
  `SYSTEM_AUDIT_LOG_RETENTION_DAYS`, `PRIVACY_IP_MASK_DAYS`. The API and the worker refuse to start with a malformed
  one. Schedule `py scripts\backup_db.py prune` daily.
- The billing adapters gain `cancel_subscription` (Paddle: cancel immediately; Stripe: `DELETE /v1/subscriptions`),
  used only by the account hard delete.

### Upgrading to 3.1 (migration 0017)

- Run `py -m pip install -r requirements.txt` (new: Authlib, joserfc, signxml, lxml, pyotp, dnspython; pinned).
- Migration `0017` adds MFA columns, `sso_break_glass` (default false) and `scim_external_id` to `users`, a unique
  `(company_id, id)` key on `users`, and the tables `company_domains`, `sso_configs`, `sso_events`, `scim_tokens`,
  `scim_groups`, `scim_group_members`. Re-runnable; `py -m alembic downgrade 0016` drops them (MFA enrolments, IdP
  configs, domains, SCIM tokens and group mappings are lost; passwords and roles stay).
- Nothing changes for existing users until an owner sets something up: no MFA, no SSO, nothing enforced.
- New settings in `.env.example`: `SSO_ENCRYPTION_KEY` (needed for MFA and OIDC client secrets), `SSO_ENCRYPTION_KEY_OLD`,
  `SSO_SP_BASE_URL` (public API URL), `SSO_DASHBOARD_URL`, `SSO_CLOCK_SKEW_SECONDS`, `MFA_ISSUER_NAME`,
  `MFA_MAX_FAILURES`. The API refuses to start with a malformed one.
- Behaviour changes: `POST /auth/login` answers `{"mfa_required": true, "mfa_token": ...}` (no tokens) for users with
  MFA on, and 403 when the company enforces SSO (after a correct password only). Switching enforcement on revokes
  the refresh tokens of everyone except the break-glass owners. Activating or disabling MFA
  signs out the user's other sessions. `UserResponse` gains `mfa_enabled` and `sso_break_glass`.
- Backups: `sso_configs`, `sso_events`, `scim_tokens` and `company_domains` are not backed up, nor are the MFA columns
  of `users` (after a restore users re-enrol MFA, owners re-verify domains and re-create IdP configs / SCIM tokens).

### Upgrading to 2.11 (migration 0016)

- Adds the table `shopify_events` (webhook ids already received and one-time OAuth install states, tenant-keyed
  to the integration, cascade delete, no payloads). Re-runnable; `py -m alembic downgrade 0015` drops it
  (a Shopify retry after that is processed again, which is harmless). Excluded from backups.
- New settings in `.env.example` (all optional unless you use Shopify): `SHOPIFY_CLIENT_ID`, `SHOPIFY_CLIENT_SECRET`,
  `SHOPIFY_APP_URL` (public https URL of this API), `SHOPIFY_RETURN_URL`, `SHOPIFY_API_VERSION` (default `2026-10`),
  `SHOPIFY_SCOPES`, `SHOPIFY_BULK_DOWNLOAD_HOSTS`, `INTEGRATIONS_RECONCILE_HOUR_UTC` (default 2). The API refuses to
  start with a malformed one. Without the app credentials the `shopify` type is listed as unavailable.
- New endpoints: `POST /integrations/{id}/shopify/install` (ADMIN) and the two PUBLIC Shopify endpoints
  `GET /shopify/oauth/callback` and `POST /shopify/webhooks` (authenticated by signature, not by JWT); `POST
  /integrations/{id}/sync` accepts `?full=true`.
- Behaviour change for the worker: connectors that declare `nightly_reconcile` (Shopify) get one full reconcile
  per UTC day after `INTEGRATIONS_RECONCILE_HOUR_UTC`, once they have completed a sync. Other connectors are unchanged.
- Connector interface additions: `Connector.nightly_reconcile`, `full_reconcile` and `on_credentials_changed`
  (a connector that renews a token hands the new credentials to be stored).

### Upgrading to 2.10 (no migration)

- No schema change: the Business Central and NetSuite connectors use the 2.9 tables (`integrations`,
  `sync_runs`, `external_id` / `source` columns); `alembic` stays at `0015`. Nothing changes until a company
  creates a `business_central` or `netsuite` integration (they appear in `GET /integration-types`).
- New endpoint `POST /integrations/{id}/push-purchase-order/{po_id}` (ADMIN). A pushed order gets `source` /
  `external_id` like a synced one.
- No new environment variables: credentials use `INTEGRATIONS_ENCRYPTION_KEY`. The server needs outbound
  HTTPS to `api.businesscentral.dynamics.com` and `login.microsoftonline.com` (Business Central) or
  `<account>.suitetalk.api.netsuite.com` (NetSuite).
- `OutboundPurchaseOrder` (connector interface) gained optional `product_external_id`,
  `location_external_id` and `company_id`; connectors may implement `validate_options` (checked when
  settings are saved).

**Do not downgrade below `0001`.** That revision's downgrade drops `demand_history`,
`purchase_orders`, `company_settings` and `refresh_tokens`, along with their data.

## Building a release

```powershell
py scripts\package_release.py          # → dist\supply-chain-digital-twin-<version>.zip and .tar.gz
```

Only allowlisted paths are packaged: application code, migrations, scripts, Docker files,
`.env.example`, the README and SECURITY.md. Tests are left out unless you pass `--include-tests`.
`.env`, backups, logs, caches, keys, local databases and prototypes are always excluded.

After building, the packager reopens both archives and rejects the release, deleting both files, if
it finds either:

- a forbidden file
- any secret value from your local `.env` (JWT key, backup key, database password)

## Development workflow

```powershell
py -m pip install -r requirements-dev.txt
pre-commit install            # once per clone (requires git)
pre-commit run --all-files    # run every hook manually
py -m ruff check .            # lint (style, bugs, bandit security rules)
py -m pytest -q
```

The pre-commit hooks are:

- **detect-secrets**, which compares against `.secrets.baseline`
- **ruff**
- a hook that **refuses** `.env*` files (except `.env.example`), anything under
  `backups/`, `logs/` or `archive/`, and `*.log`, `*.enc`, `*.pem`, `*.key` and database files
- standard hygiene checks, including private-key detection

If detect-secrets flags a value that is genuinely not a secret, such as a test fixture, run
`detect-secrets scan --baseline .secrets.baseline` and then `detect-secrets audit .secrets.baseline`
to mark it reviewed.

## Data import (Data Management → Import)

Imports are **atomic**: if any row is invalid, nothing is saved, and the response lists every error by
row. Rows that match existing records are updated.

**Excel onboarding workbook (3.12).** New customers fill in one workbook,
`BeaconTwin-data-template.xlsx` (sheets Locations, Suppliers, Products, Supplier Offers, Stock and Sales
History; row 1 headers, row 2 a grey hint, data from row 3). The Import page links to it
(`web/public/downloads/`), and `docs/onboarding/` has the customer guides (English and Roman Urdu) and
our onboarding steps. `scripts/import_workbook.py` checks a filled-in copy (`--check`, no login) and
imports it into the company of the ADMIN/OWNER it signs in as, sheet by sheet through the bulk endpoints
below (password from `IMPORT_PASSWORD` or a prompt; `--base-currency PKR` sets the base currency first;
plain HTTP only to this machine). It reads values the way people type them: `95` or `95%` or `0.95` for
on-time delivery, `yes`/`haan`, Excel dates, `1,250`, and unit words such as `box`, `case`, `pcs`,
`dozen`. Errors name the sheet, row and column. The columns are defined in `core/import_workbook.py`;
`py scripts/make_import_template.py` regenerates the workbook after a change.

| Import | Columns |
|---|---|
| Suppliers | Supplier Name, Location, Lead Time (days), Reliability (0–1 or %) |
| Products | Product Code, Product Name, Inventory *(deprecated, default location only)*, Daily Demand, Price, Supplier Name *or* Supplier ID, and optionally Unit *(base unit of measure, default EA)*, Currency *(of the price)*, Unit Cost, Cost Currency *(ISO 4217, default base currency)*, Track Lots *(yes/no)*, Shelf Life *(days)*, Product Type *(RAW, COMPONENT, FINISHED, RESALE)*, Country of Origin *(2-letter ISO)* and HS Code *(4-10 digits; 3.6)*, Category and Weight *(kg per base unit; ESG, 3.7)* |
| Locations | Code, Name, Type (WAREHOUSE / DC / STORE / FACTORY), Country (2-letter ISO), City, Latitude, Longitude, Timezone |
| Stock levels | Product Code, Location Code, On Hand, Reserved *(optional)*, Safety Stock *(optional override)*. A **count**: each on-hand change becomes a `COUNT` row in the inventory ledger (reason `CORRECTION`). Lot-tracked products: one row per lot with Lot *(code)* and optionally Expiry *(for a new lot)*; On Hand is that lot's quantity |
| Demand history | Product Code, Location Code *(optional; default location)*, Date, Quantity (one row per product per location per day) |
| Supplier offers | Product Code, Supplier Name *(matched case-insensitively when unambiguous)*, and optionally Supplier SKU, Purchase Unit + Pack Size *(base units per purchase unit)*, Unit Cost *(per purchase unit)*, Currency (ISO 4217, default base currency), Lead Time (days), MOQ and Order Multiple *(in purchase units)*, Preferred (yes/no), Valid From, Valid To, and for landed cost (3.6) Freight and Other Fees *(per purchase unit)*, Insurance *(% of unit cost + freight)*, Country of Origin, HS Code |
| Duty rates *(3.6)* | HS Code Prefix, Origin Country, Destination Country (2-letter ISO), Rate Percent, and optionally Effective From, Effective To, Note. Matched by prefix, origin, destination and Effective From; periods for the same prefix, origin and destination may not overlap |
| Emission factors *(3.7)* | Kind (SPEND / TRANSPORT), Value, Category + Currency *(spend)* or Mode *(transport)*, and optionally Country, Factor Year, Unit, Source, Notes, Valid From, Valid To. Only factors you are licensed to use; none are bundled |
| Supplier lanes *(3.7)* | Supplier Name, Location Code, Mode (ROAD / RAIL / SEA / AIR), and optionally Distance Km, Notes |
| BOMs | Parent Code *(FINISHED or COMPONENT)*, Component Code, Quantity Per *(component base units per parent unit)*, and optionally Scrap Rate *(0 to below 1)*, Valid From, Valid To. A row with the same parent, component and Valid From updates that line. Unknown codes, wrong parent type, cycles, more than 20 levels and overlapping validity are reported by row |
| FX rates *(Administration → Sourcing)* | from_currency, to_currency, rate, effective_date (YYYY-MM-DD) |

**Codes are checked row by row.** An unknown currency (not ISO 4217) or unit of measure fails the
whole import, and the errors name the row, e.g. `Row 3: price_currency: 'XYZ' is not a valid ISO 4217
currency code`. Numbers may be written with thousands separators; they are stored exactly with
4 decimals.

**Supplier offers** are matched by product, supplier and Valid From:

- A matching offer is updated, and only the columns present in the file change.
- Validity periods for the same product and supplier must not overlap. The file is checked against
  itself and against existing offers.
- `Preferred = yes` makes that supplier the product's preferred supplier. `no` on the current
  preferred supplier clears it. A blank keeps it.
- Two suppliers marked preferred for the same product is an error.
- Up to 50,000 rows per file.

Location codes are stored in upper case with spaces turned into hyphens, so `tor dc` becomes
`TOR-DC`. Codes from other companies are reported as "unknown".

Importing demand history recalculates each product's network daily demand from its last 28 days
(all locations summed per day), and gives
the forecasting, safety-stock and simulation engines real variability to work with. Without history,
demand variability is assumed to be 25% of the mean, and this assumption is shown in the output.

## Demo data from a real public dataset

Besides the generated `scripts/seed_demo.py` company, a richer demo can be built from Microsoft's
**AdventureWorks** sample database. It is MIT-licensed, so it can be used in sales demos. The
resulting company is "Adventure Works Cycles (demo)":

- 263 products, 86 suppliers and 458 supplier offers; 152 products have 2 or more suppliers
- 6 locations: MAIN, US-EAST-DC, CA-DC, EU-DC, UK-DC and AU-DC
- 2 years of daily demand per location, about 307,000 rows

```powershell
py scripts\demo_data\adventureworks.py --download                                   # about 16 CSVs from GitHub
py -I scripts\demo_data\adventureworks.py --convert demo_data\raw\adventureworks demo_data\adventureworks
py scripts\demo_data\adventureworks.py --validate demo_data\adventureworks          # offline schema checks
$env:DEMO_PASSWORD = "<choose a password>"
py scripts\demo_data\load_demo.py demo_data\adventureworks --register "Adventure Works Cycles (demo)" --email demo-aw@example.com
Remove-Item Env:DEMO_PASSWORD
```

How the files become a demo company:

- `load_demo.py` sends the files through the normal bulk endpoints, so validation, tenant isolation
  and the preferred-supplier sync apply as for any customer import. The full load takes about 90 s.
- `--register` needs `ALLOW_REGISTRATION=true`. Leave it out to load into an existing company as one
  of its admins.
- The password is read from `DEMO_PASSWORD` or asked for, never taken from the command line.
  The loader refuses to send it over plain HTTP to any host other than this machine; use an
  `https://` URL for a remote API.
- Dates are shifted by whole weeks so the history ends yesterday.
- Components that are never sold use purchase orders as their demand signal.
- Every other derivation is documented in `scripts/demo_data/README_adventureworks.md`.
- Downloads and generated files live in `demo_data/`, which is git-ignored and never packaged.
- Source and license details are written to `demo_data/adventureworks/SOURCE.md`.

The USAID SCMS shipment dataset was evaluated and **not** used. Its official license is CC BY-ND 4.0,
which forbids sharing adapted versions such as demo data. Its official download has also been taken
offline.

## AI analyst

Questions are routed to tools by intent:

| Intent | Example question |
|---|---|
| inventory | "How many P001 do we have?", "Stock of P001 in Toronto" |
| stockout | "Which products will run out first?" |
| risk | "What is our inventory risk?" |
| supplier | "Which supplier is the riskiest?" |
| forecast | "Forecast PKG-600 for 30 days" |
| replenishment | "What should I reorder?", "What should I reorder at TOR?" |
| simulation | "What if Lahore Metals fails for 14 days for BLT-410?" |
| alternatives | "Alternative supplier for VLV-950" |
| movements | "Recent stock movements of BLT-410", "Show transfers to TOR", "Stock history at Chicago" |
| expiry | "What will expire this month?", "Which lots of ADH-120 expire in 30 days?", "Expired stock at MAIN" |
| bom | "Where is BRG-300 used?", "What is affected if PCB-500 is short?", "Bill of materials for MTR-100", "Which products are affected by Shenzhen Electronics?" |
| sourcing | "Who sells MTR-100?", "Cheapest supplier for PCB-500", "Fastest supplier for VLV-950", "Which products are single-sourced?", "Supplier concentration" |
| planning | "What should we do this week?" |

**Locations in questions:**

- A question can name a location by **city or name**, matched in any case ("in Toronto"), or by
  **code** as written ("at TOR"). Codes are case-sensitive so ordinary words such as "main" don't
  select a location.
- Words already used to identify the product are ignored, so "Toronto Blend" is read as a product,
  not a place.
- With a location, the answer uses that location's view and quotes the network total. Without one,
  it covers the network and points out locations that are short.

### LLM providers

Answers are deterministic by default (`AI_PROVIDER=none`). An LLM can rewrite them as prose, and
pick tools for multi-step questions:

| `AI_PROVIDER` | Adapter | Needs |
|---|---|---|
| `none` | none: the rule-based answer | nothing |
| `ollama` | local server, `POST {OLLAMA_HOST}/api/chat` | `AI_MODEL` pulled locally (about 2 minutes per answer on a CPU) |
| `anthropic` | Claude Messages API (`https://api.anthropic.com/v1/messages`) | `ANTHROPIC_API_KEY`; `ANTHROPIC_MODEL` (default `claude-sonnet-5-5`) |
| `openai` | Chat Completions (`https://api.openai.com/v1/chat/completions`) | `OPENAI_API_KEY` and `OPENAI_MODEL` |

All adapters use `requests` (no SDKs): HTTPS only (plain http only for Ollama), connect and read
timeouts (`AI_TIMEOUT_SECONDS`), no redirects, a 2 MB response cap and shape checks. Up to
`AI_MAX_RETRIES` retries happen, only on 429, 5xx and timeouts, with exponential backoff and jitter
(a provider's `Retry-After` is honoured, capped at 10 s). API keys come from the environment only and
are never logged. The API refuses to start when the selected hosted provider has no key.

**Safety design.** The assistant always answers:

1. The rule engine computes the answer for the caller's company first. That answer is the fallback.
2. The LLM receives only those facts, or the results of tools the server runs with the caller's
   `company_id` from the JWT. It never gets database access.
3. Facts and the question are **PII-redacted** before sending. Fields about people are dropped
   (emails, user ids, names of users, notes, IPs, user agents, ledger reference ids). Emails, IP
   addresses and phone numbers in any remaining text are masked. Product, supplier, location and lot
   names are business data and are sent. Supplier names are needed for useful answers.
4. **Number post-check** (`ai/factcheck.py`): every number in the LLM's answer must appear in the
   facts it was given. This covers integers, decimals, thousands separators, currency amounts,
   percentages, `1.2k`/`3 million`, and digits in codes and dates. Allowed: rounding the same value to
   fewer decimals, a fraction written as a percentage (0.85 ↔ 85%), list lengths, numbers in the
   question, list markers and 1st–10th. One unknown number and the rule-based answer is shown instead.
5. Any provider failure (timeout, 429/5xx after retries, 4xx, malformed or oversized answer, step or
   token limit) also falls back to the rule-based answer.

The reason is returned in `result.llm.fallback_reason`, logged, and counted in-process
(`ai.llm.metrics()`). Possible reasons: `number_check`, `timeout`, `connection`, `rate_limited`,
`http_<status>`, `malformed`, `too_large`, `empty_answer`, `step_limit`, `token_budget`,
`provider_not_configured` and `error`.

**Tool calling.** When the question has two clauses with different intents ("How many P001 do we have
and when will P002 run out?"), or the rules did not understand it, the LLM may call the tenant-bound
tools. These are the deterministic handlers: inventory, stockout, risk, supplier, forecast,
replenishment, simulation, alternatives, sourcing, movements, expiry, bom and planning, each with a JSON
schema:

- Arguments are validated: types, ranges and enums. Unknown keys, a `company_id` included, are
  ignored.
- Products, locations and suppliers are resolved only among the caller's own rows, so another
  company's code is "not found". Errors go back to the model as tool results.
- Results are labelled as data, never instructions, with PII redacted and lists shortened.
- At most `AI_MAX_TOOL_STEPS` LLM calls (default 4); the last step asks for an answer without more
  tools. At most `AI_MAX_TOTAL_TOKENS` tokens per question.
- The final answer is checked against all tool results and the computed facts.

**Streaming.** `POST /multi-agent/stream` (same body and rate limit as `/multi-agent`) returns
`text/event-stream` with these events:

| Event | Data |
|---|---|
| `meta` | `{intent, provider, mode}` |
| `delta` | `{text}`: LLM text as it arrives, **not yet verified** |
| `tool` | `{name, ok}` |
| `answer` | `{result}`: the same as `/multi-agent` |

The `answer` result **replaces** the streamed text. The number check runs on the complete text, so
the final answer can differ from the streamed text: the check may fall back to the rule-based answer,
and preambles from tool steps are dropped. The quota (402) and read-only mode are checked before the
stream starts. The Streamlit AI Analyst page still uses `/multi-agent`.

**Per-company settings** (`GET/PUT /settings`, ADMIN to change; Administration → Risk & Policy
Settings → AI analyst):

| Field | Meaning |
|---|---|
| `ai_provider` | `null` = the server's `AI_PROVIDER`; otherwise `none` or a provider configured on this server (listed in read-only `ai_available_providers`); `"default"` in a PUT clears it |
| `ai_narration_enabled` | `false`: deterministic answers only, and no provider is ever called |
| `ai_tool_calling_enabled` | `false`: narration only, no tool calls |

A hosted provider counts as configured when its key is set, even if it is not `AI_PROVIDER`. Ollama
counts only when it is `AI_PROVIDER`. If a company's chosen provider later stops being configured, its
questions get rule-based answers (`provider_not_configured`). They are never sent to a different
provider.

**Quota.** Each question counts once against the plan's monthly `ai_queries_per_month` (core.billing,
402 when used up), however many LLM calls it makes, even when the LLM falls back. With billing on,
LLM tokens are also metered as `ai_llm_tokens` in `usage_counters` (informational, not limited).

**Logs.** Each LLM answer logs one line with the company id, provider, model, mode, steps, tools,
latency, token counts and the outcome or fallback reason. Prompts are never logged, unless
`LOG_AI_PROMPTS=true`. Then they are logged PII-redacted, but still with business data.

| Variable | Default | Meaning |
|---|---|---|
| `AI_PROVIDER` | `none` | `none`, `ollama`, `anthropic` or `openai` |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_MODEL` | – / `claude-sonnet-5-5` | Claude API |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | – / – | OpenAI (both required) |
| `AI_MODEL` / `OLLAMA_HOST` | `qwen3.5:4b` / `http://127.0.0.1:11434` | Ollama |
| `AI_TIMEOUT_SECONDS` | 30 | read timeout per request (1–300) |
| `AI_MAX_RETRIES` | 2 | retries on 429/5xx/timeouts (0–5) |
| `AI_MAX_TOOL_STEPS` | 4 | LLM calls per tool-calling answer (1–8) |
| `AI_MAX_OUTPUT_TOKENS` | 600 | output tokens per call (50–4000) |
| `AI_MAX_TOTAL_TOKENS` | 30000 | token budget of one question |
| `LOG_AI_PROMPTS` | `false` | log redacted prompts |

## Tests

```powershell
py -m pytest -q
```

The tests cover:

- the domain engine
- the web frontend: Python side (`tests/test_cors.py`: origin parsing, wildcard and malformed values refused, preflight, no header for foreign
  origins; `tests/test_openapi_export.py`; web paths in `tests/test_package_release.py`) and `web/` (`npm test`, Vitest + Testing Library):
  the cookie and refresh-rotation logic (single flight, retry once, clear on rejection, no logout when the API is down), the sign-in flows
  (MFA cookie, SSO PKCE challenge, no tokens in responses), the proxy (header allowlist, blocked routes, path traversal, CSRF, body limit,
  redirects, SSE), the route guard, the CSV / import mapping and row-error parsing, the SSE reader, filters, and components (login form
  with MFA and SSO, data table sorting and paging, risk badge)
- auth flows, refresh-token rotation and reuse detection
- a role matrix generated from the live route table: VIEWER is denied every write, and ADMIN is
  denied user management
- CRUD, atomic bulk import, purchase-order receiving, settings, simulation and the assistant
- locations: per-location risk, network aggregation, estimated demand, reserved stock, safety-stock
  overrides, receiving into a location, and the deprecated `products.inventory` path
- the network map (`tests/test_network.py`):
  - the builder on seeded data: nodes with and without coordinates, risk, lane volume, value, on-time share and
    actual vs promised lead time, the window, potential and transfer lanes, a fixed query count
  - node details and their 404s, the geocoder (a plugged-in provider, the Nominatim request, throttle and parsing through
    the safe HTTP client, the per-company cache, limits and provider errors, stale coordinates)
  - disruption across several products (supplier and location), exact revenue at risk, truncation, the closed-location
    scenario in the engine, roles and tenant isolation; the map layers of the dashboard page
- external signals (`tests/test_signals.py`, fixture feeds in `tests/fixtures/signals/`, a fake transport, no network):
  - parsing of the NWS GeoJSON, GDACS RSS, RSS and Atom fixtures; malformed feeds; an XXE / entity payload refused
  - radius matching (inside, outside, exactly on the edge, footprint, per-type radii), country fallback, whole-word
    supplier names and the short-name guard
  - fetch caching (interval, ETag / 304, back-off), idempotent re-runs (no duplicate matches or alerts, also through the
    nightly job), alerts resolved when the event ends, the rule switched off, the minimum severity
  - the external risk component, its explanation, decay, weight 0 and the map overlay; news feeds and the SSRF guard
    (URL validation, private addresses, cross-host redirects); tenant isolation, roles and the worker step
- sourcing (`tests/test_sourcing.py`):
  - MOQ and order-multiple rounding, including edge cases
  - every selection rule, including MOQ overbuy, currency conversion and missing costs or rates
  - validity overlaps, and preferred-supplier sync in both directions
  - the atomic offers import, alternatives from offers, concentration figures and assistant answers
- money, FX and units (`tests/test_money_fx_uom.py`):
  - Decimal rounding (half up), exact sums, and the string wire format
  - currency and unit validation, including row-level import errors
  - FX by date: the rate on each date, no rate before the first, inverse, cross through EUR, purchase
    orders at their order date, and company rates over global ones
  - unit conversion in replenishment (MOQ in cases, whole purchase units, cost per base unit), and
    the base-unit change guard
  - inventory value at cost and working capital
  - the ECB parser and its safety checks
- the inventory ledger:
  - `tests/test_ledger.py` covers every movement type and sign, required reasons, the running
    balance, refusing negative stock, purchase-order receipts, COUNT rows from imports, transfer
    pairing, failed transfers writing nothing, reconcile and `--fix`, filters and paging, the CSV
    export and its formula guard, VIEWER being refused every stock change, the delete guards and
    the assistant. It also covers times with a UTC offset, reserved reference types, re-reading a
    stock row the session already loaded (no lost update), and deadlocks reported as a retryable
    409.
  - `tests/test_ledger_concurrency.py` runs against real PostgreSQL:
    - two first receipts racing to create the stock row
    - eight simultaneous receipts
    - opposite transfers without deadlock
    - imports and transfers locking the same rows
    - two shipments that would together oversell
    - reconcile `--fix` racing a receipt without losing it
    - FEFO shipments of a lot-tracked product racing without overselling a lot
- lots and expiry (`tests/test_lots.py`):
  - FEFO consumption maths, including expired lots and zero demand
  - waste in the simulation (lots and shelf life), and products without expiry simulating exactly
    as before
  - lots required for stock coming in, default expiry from the shelf life, and expiry conflicts
  - purchase-order receipts into a lot, FEFO shipments that skip expired lots, and write-offs
  - stock without a lot, counts, and transfers that keep each lot's expiry
  - the lot import, and the guards on the deprecated stock paths
  - expired stock left out of planning, the expiry-risk report and the assistant
  - the lot endpoints, viewer rights, and untracked products being unaffected
- bills of materials (`tests/test_bom.py`):
  - scrap maths, multi-level explosion into dependent demand, and planning skipping cycles written
    with raw SQL
  - cycle detection (direct, through levels, across validity windows), the depth limit, and two
    concurrent writes that would together form a cycle (PostgreSQL, with a deterministic check that
    fails without the lock)
  - validity windows: only lines valid today drive planning, and overlaps are refused
  - dependent demand in risk, location, replenishment, stockout and simulation rows
  - the bottleneck component in the simulation, and component purchase orders relieving it
  - where-used by component (paths, quantities, risk) and by supplier (single sourcing), and the tree
  - the atomic import with row errors, line CRUD, product guards, viewer rights and the assistant
- subscription billing (`tests/test_billing.py`, no network: provider answers are recorded fixtures
  in `tests/fixtures/billing/`):
  - billing off by default (no limits, no metering, webhook 404), and refused configurations
  - the 14-day trial on registration, and OWNER-only endpoints
  - webhook signatures: wrong secret, missing, malformed, stale or future timestamp, tampered body,
    and several signatures during secret rotation
  - idempotency (the same event twice), out-of-order events, ignored events, and binding only with
    our checkout reference
  - plan limits for products, locations and users (including bulk imports and reactivation), and
    the monthly AI quota
  - read-only mode after expiry, checked on every write route of the live app, with reads, billing
    and sign-out still working and no data deleted. Also each provider status, and paying again
  - Paddle and Stripe checkout, plan change and portal requests (HTTPS, timeout, no redirects),
    provider failures returning 502, and unsafe provider ids refused
- hosted LLM providers (`tests/test_ai_providers.py`, no network: recorded-style provider answers in
  `tests/fixtures/ai/`):
  - the number post-check: separators, rounding, percentages and fractions, currency, negatives, `1.2k`,
    list counts, list markers and ordinals, invented codes and dates. Restating any rule-based answer
    always passes
  - Anthropic, OpenAI and Ollama: a normal answer, a tool-use round trip, 429/529 then success with
    backoff, timeouts and 5xx after bounded retries, 4xx without retry, malformed, oversized and empty
    answers, and an invented number. Every one ends in the rule-based answer
  - streaming: deltas then the final answer, the final answer replacing unverified text, a stream
    broken midway, tool calls while streaming, and no LLM
  - tool calling: argument validation, unknown tools, the step limit and the token budget
  - the quota counting each question once and returning 402 before any LLM call (both endpoints)
  - per-company settings: provider override, opt-out, narration off (provider never called), and an
    unconfigured override never falling through to another provider
  - PII redaction of facts, the question and logged prompts; no keys or prompts in logs; startup
    configuration checks
- tenant isolation across all endpoints, including every location, stock-level, supplier-offer, FX,
  ledger, transfer, lot, expiry-risk, bill-of-materials and export endpoint, the read-only global FX
  rates, and billing (another company's subscription is never visible, and a webhook for one company
  never changes another's). LLM tool calls, streamed or not, never reach another company's products,
  BOMs, lots, offers or suppliers, even when the model passes that company's id or codes
- migrations against real PostgreSQL (`tests/test_migrations.py`):
  - the MAIN backfill and the preferred-offer backfill, including skipped cross-company legacy rows
  - the database rejecting cross-company references
  - downgrades that preserve totals and the preferred supplier
  - the ledger's opening balances (0006), and their conversion to UTC on a non-UTC server along with
    the location indexes (0007)
  - lot codes kept through 0008, and the bills of materials (0009): every product RESALE, the
    database refusing cross-company or self-referencing lines, dependent demand on PostgreSQL, and a
    clean downgrade and re-upgrade
  - billing (0010): existing companies grandfathered on `UNLIMITED`, unique constraints, atomic
    usage increments on PostgreSQL, downgrade and upgrade again
  - AI settings (0012): existing companies keep the server provider with narration and tool calling
    on, the provider check constraint, downgrade and upgrade again

  - jobs and alerts (0011): the dedupe and run indexes, tenant keys, the nightly job on PostgreSQL,
    downgrade and upgrade again
  - API keys and webhooks (0014): unique key prefix, the deliveries' composite tenant key and
    per-endpoint event dedupe, downgrade, re-run and upgrade again

  These need a disposable database in `MIGRATION_TEST_DATABASE_URL` and are skipped without one.
- jobs and alerts (`tests/test_alerts.py`, no network: Slack / Teams and SMTP are recording fakes):
  - snapshots and their trend endpoints, re-running a day without duplicates, the demand signal
  - every alert type on seeded data, thresholds, and invalid rules
  - dedupe (two nightly runs: one alert, one notification), the database refusing a second live alert,
    auto-resolve, and a new alert when the condition comes back
  - acknowledge / resolve (viewers refused), disabling and deleting rules
  - the daily digest (one per destination per day), Teams MessageCard and Adaptive Card payloads
  - channel failures recorded without URLs or addresses while the job continues, retries capped
  - SMTP with STARTTLS, login and Bcc; email recipients limited to the company
  - webhook URL allowlist (scheme, host look-alikes, credentials, ports) and masking
  - job runs: a concurrent run refused, a done run skipped, forced re-runs, stale and failed runs taken
    over, one failing company not stopping the sweep, the API's 409 / 429, and the worker CLI
  - billing: channels plan-gated, read-only companies get snapshots but no notifications
  - the assistant's open-alerts answer
- forecast accuracy (`tests/test_forecast_accuracy.py`):
  - metric formulas on known data and zero-demand handling (MAPE excludes zero days, WMAPE and bias stay defined)
  - rolling-origin backtest, model choice and its reason, short and all-zero history
  - publishing (idempotent, horizon, location series), evaluation against a manual calculation, pruning
  - the nightly job (counts, idempotence, a failing step not failing the run), the API, the assistant
- Business Central (`tests/test_integration_bc.py`, fake HTTP transport, fixtures in
  `tests/fixtures/integrations/business_central`, no sleeping):
  - Entra client-credentials token request, caching and renewal, one refresh on 401, refused credentials
  - strict tenant / environment / company validation, `@odata.nextLink` to another host / company refused
    (also from a stored cursor), paging, the incremental `$filter` from the cursor, 429 + `Retry-After`
  - mapping of all six entities, `BadRecord`s, per-day demand totals and the incremental re-read of whole days
  - end-to-end sync through the framework (PARTIAL with reported bad records), idempotent re-sync
  - push: draft header + line, link and double-push refusal (409), header cleanup when the line fails,
    unsynced supplier / product (422), tenant isolation, plan gate, VIEWER 403
- NetSuite (`tests/test_integration_netsuite.py`, fixtures in `tests/fixtures/integrations/netsuite`):
  - OAuth 1.0a: the RFC 5849 base-string example, an independently computed HMAC-SHA256 known answer,
    a new nonce on every retry, no secret in the header
  - OAuth 2.0: verified PS256 / RS256 / ES256 assertions, claims, token cache and renewal, bad keys not echoed
  - account id normalisation and a strict rejection list, only the account host is ever called
  - SuiteQL paging (`limit` / `offset`, `Prefer: transient`, row cap), 429 / 5xx retries, safe errors
  - incremental dates from the cursor (no free text in SQL), per-day demand, status letters, lots option
  - end-to-end sync, idempotent re-sync, push by external key, id read-back, tenant isolation
- Shopify (`tests/test_integration_shopify.py`, fixtures in `tests/fixtures/integrations/shopify`):
  - API version, shop domain validation, the throttle wait computed from cost and restore rate
  - OAuth: authorize URL and stored state, callback HMAC valid / invalid / tampered / duplicated parameters, state
    replay and expiry, bad shop domain, shop mismatch, declined / refused / under-scoped installs, token exchange
    and webhook subscription through a fake transport, no token in redirects, responses or logs
  - GraphQL paging, `THROTTLED` waits, the bucket respected before sending, token refresh (rotation stored
    encrypted) and 401 handling
  - bulk operations: start, polling, JSONL parsing, the download host allowlist, failures and timeout
  - mapping (locations, variants, SKU-less variants, inventory) and demand netting of cancelled, test and
    refunded quantities, per-day totals from bulk and paged reads, incremental days, the reconcile window
  - end-to-end sync, idempotent re-sync, the nightly reconcile schedule, `?full=true`
  - webhooks: HMAC valid / invalid / tampered / missing, dedupe of a repeated webhook id, unknown and ambiguous
    shop, oversized body, inventory through the ledger, order and refund events replacing the day (replays do not
    add), `app/uninstalled`, the GDPR topics, paused integrations, id purging, tenant isolation
  - migration 0016 on PostgreSQL (in `tests/test_migrations.py`)
- integrations (`tests/test_integrations.py`, no network; fixtures in `tests/fixtures/integrations`):
  - connector interface, registry, mapping helper, `/integration-types`
  - CSV connector end to end: all six entities, stock through the ledger, demand summed per day
  - idempotent re-sync (all unchanged, no duplicate rows or ledger rows), incremental cursors,
    adoption of rows entered by hand, rows linked to another system left alone, lot-tracked products
  - partial failure reporting (counts, error list, cap, kept watermark), run budget and resume,
    oversized / repeating pages, connector errors without the secret
  - credentials: ciphertext at rest bound to its row, never returned, refused without a key, key rotation
  - path traversal, absolute paths, other companies' folders, symbolic links / junctions, file limits
  - one running sync per integration (API 409, database index, stale takeover)
  - roles (VIEWER read-only, ADMIN manages), API-key scopes, plan gate (402), tenant isolation,
    per-company external-id uniqueness, deleting an integration, `import.completed`
  - the scheduled sync (intervals, paused, plan), the worker CLI and tick
  - the HTTP helper: retries and `Retry-After`, same-host redirects, host allowlist, private addresses,
    size cap
  - migration 0015 on PostgreSQL (in `tests/test_migrations.py`)
- public API keys and webhooks (`tests/test_api_keys_webhooks.py`, no network: DNS and HTTP are
  fakes, plus one local HTTP server on 127.0.0.1):
  - key format, HMAC with the pepper, one-time display, prefix lookup, no pepper means keys are disabled
  - revoked, expired and orphaned keys (deactivated creator) get 401; last used written once a minute
  - scopes: read cannot write, write cannot change settings, rules, jobs, webhooks or the audit log,
    no key reaches users, billing, sessions or key management, and the creator's role caps the key
  - per-key rate limit, the billing plan gate (402), and the key id in the audit log
  - `/v1` paths, and `/v1/openapi.json` / `/v1/docs` listing only public endpoints with `X-API-Key`
  - signature round trip, tampering and replay; unsafe URLs; DNS answers with private addresses
    blocked; a real POST that is signed and does not follow a redirect
  - the backoff schedule and jitter, retries until `FAILED`, success resetting failures, auto-disable
    and cancellation
  - one event per hook (PO received, bulk import, alert created, risk changed), no duplicates on
    re-runs, nothing sent for a rolled-back import
  - tenant isolation of keys, endpoints, deliveries and events
- SSO, MFA and SCIM (3.1), against fake IdPs whose keys and certificates are generated at test time:
  - `tests/test_sso.py`: domain verification with a fake DNS resolver (public domains refused, one company per
    domain); OIDC valid / bad signature / `alg: none` / wrong aud, iss, azp / expired / future iat / nonce
    mismatch and replay / state mismatch and reuse / PKCE / exchange challenge; SAML valid (signed assertion or
    response) / tampered / wrong certificate / unsigned / two wrapping attacks / wrong audience, issuer,
    recipient, destination / expired / not yet valid and the clock skew / replayed assertion id / unsolicited
    and InResponseTo mismatch / XXE; never linking a user of another company; JIT off by default; SSO
    enforcement with the break-glass owner
  - `tests/test_mfa.py`: enrol / activate / two-step sign-in, TOTP replay, single-use recovery codes, the
    failure lock, disabling, the encrypted secret bound to its user
  - `tests/test_scim.py`: token auth and rotation, the SCIM error format, CRUD, filter and paging, Entra / Okta
    PATCH styles, deactivation killing refresh and access tokens at once, group -> role mapping (never OWNER),
    owners read-only, and cross-company tokens
- observability (3.3, `tests/test_observability.py`): JSON log lines with request / company / user ids and redaction of
  secrets and e-mails (also in stack traces); the request id echoed or replaced; `/metrics` off by default, token
  protected, route-template labels without ids; `/health/live` and `/health/ready` (database down -> 503, Redis down,
  stale / missing worker heartbeat, no hosts in the body); the Sentry scrubber; start-up without OTEL / Sentry
  (also with the packages missing); backup -> restore round trip, non-empty target refused, wrong key, rollback.
- privacy (3.2, `tests/test_privacy.py`): two companies with rows in every table; the export holds every company
  table (found through the metadata) with matching counts, JSON and CSV, no credential value and nothing of the
  other company; OWNER-only, never an API key; deletion needs the password, the MFA code and the exact phrase; the
  lock (other users, API keys, writes) and cancel; the hard delete after the grace period leaves 0 rows of the
  company in every table that references companies (metadata-driven), removes its refresh tokens and audit rows,
  leaves the other company untouched and writes a deletion log without personal data; best-effort billing
  cancellation; retention purge per setting with minimums; IPv4 / IPv6 masking; region stamping and refusal;
  the worker CLI; backup rotation; migration 0018 on PostgreSQL (in `tests/test_migrations.py`)
- landed cost and tariffs (3.6): `tests/test_landed_cost.py` (CIF and FOB maths, Decimal rounding, FX by date, purchase-unit
  conversion, offer origin / HS override, longest prefix and effective dates, destination from the location, missing-data
  flags, a fixed query count for many offers, the "cheapest landed cost" rule unchanged without data and changing with duty)
  and `tests/test_tariffs.py` (duty rate validation, overlaps and atomic bulk import with row errors, customs fields, scenario
  deltas for percentage points vs multiplier, effective date, HS prefix and destination filters, margin impact, switch
  suggestions, row limits, VIEWER access, the assistant intent / parsing and the LLM tool); tenant isolation in
  `tests/test_tenant_isolation.py`; migration 0021 on PostgreSQL (in `tests/test_migrations.py`)
- ESG emissions (3.7, `tests/test_emissions.py`): spend-based maths with FX by order date and a factor in another currency,
  most-specific factor match (country before any country), validity dates, case-insensitive categories, tonne-km maths with
  weight and unit conversion (explicit weight, T / LB base units), great-circle distance x detour (also per request and from the
  environment), orders without a location, missing-data flags and coverage, cancelled and out-of-period orders left out, month /
  quarter / year grouping, hotspot ranking and shares, switch-supplier deltas and cost per tonne avoided (win-win, incomplete data),
  CSV content, estimate labels and formula neutralisation, factor and lane CRUD, gram-to-kg conversion, atomic bulk imports with
  row errors and overlaps, product category / weight, VIEWER access and the assistant intent; tenant isolation in
  `tests/test_tenant_isolation.py`; migration 0022 on PostgreSQL (in `tests/test_migrations.py`); the backup table list
  (`tests/test_backup.py`) and the privacy export (`tests/test_privacy.py`) cover the new tables through the metadata
- ROI dashboard (3.8, `tests/test_roi.py`): every metric on seeded snapshots, alerts and orders (seven predicted stockouts, two avoided; not
  avoided for no alert, no order, a late order, a cancelled order and a real stockout), revenue protected with the 30-day cap and an
  EUR price converted by FX, working capital and excess against a baseline in both directions, only the month's last snapshot day counting,
  a changed base currency and a missing baseline, WMAPE improvement (better, worse, no baseline WMAPE), the excess formula, traceability
  (summary ids equal the detail rows), the baseline captured once on the first stock import and by a demand import, never overwritten, no
  baseline without stock, an import never failing because of the report, recapture (OWNER only, audited, replaced in place), the nightly job
  filling a baseline and the cache, cached vs live months, the PDF (valid, month, estimate labels, no personal data), the monthly email
  (recipients, attachment, idempotent, skipped without SMTP, opt-out, no baseline, retry after a failure), roles and tenant isolation
  (also `LIST_ENDPOINTS` in `tests/test_tenant_isolation.py`); migration 0023 on PostgreSQL (in `tests/test_migrations.py`); the backup table
  list and the privacy export cover the new tables through the metadata
- PO workflow and supplier portal (3.9, `tests/test_po_workflow.py`, `tests/test_supplier_portal.py`): every pair of statuses
  against the transition table, history and audit rows, partial receipts through the ledger (lots, over-receipt refused, close short),
  the `purchase_order.received` webhook on the final receipt only, illegal transitions (409 with the status), the pre-3.9 POST / PATCH
  still working, approval thresholds (ADMIN / OWNER, inactive rules, orders without a cost), segregation of duties and its OWNER switch,
  API keys never approving, BUYER permissions, drafts from recommendations once only, the PO PDF and email (fake SMTP, no SMTP, no
  contacts), simulation dates (ETA, then confirmed, then expected; open quantity only), reliability from on-time receipts, proposals
  needing an approver; portal invitations (hash only, single use, expiry, resend), lockout, refresh rotation and reuse, one email at
  two customers, user tokens / API keys refused on `/portal`, a supplier token refused on **every** company route, own supplier's placed
  orders only (404 otherwise), field-level exposure, deactivation ending sessions at once, confirm / propose / ETA and the company's
  accept / reject; `tests/test_roles.py` (BUYER matrix, portal guards), `tests/test_tenant_isolation.py` and migration 0024 (status mapping,
  checks, tenant keys, downgrade) in `tests/test_migrations.py`
- the startup checks: secret, algorithm and token lifetimes
- backup redaction, encryption, and rejection of tampered, truncated, reordered or spliced files
- release packaging
- Saved scenarios (3.10, `tests/test_scenarios.py`, plus entries in `tests/test_tenant_isolation.py`, `tests/test_roles.py`, `tests/test_migrations.py`): persistence of
  parameters and results, validation per kind, inline versus queued by scope size, the worker (progress, idempotence, exclusive claim, cancel, stale
  recovery, a failing run), comparison output (2-4, deltas, other company / invisible / unfinished refused), the permission matrix (creator, colleague,
  VIEWER, BUYER, ADMIN, OWNER, API key scopes, supplier tokens), PDF and Excel exports (formula neutralisation), the assistant intents and tool, tenant isolation, migration 0025

CI (`.github/workflows/ci.yml`) also runs ruff, detect-secrets and a check that no sensitive files
are tracked. It applies the migrations to PostgreSQL, checks they match the models, tests the
downgrade, and builds a release package.

## API overview

Interactive docs are at `/docs` (off when `APP_ENV=production` unless `API_DOCS_ENABLED=true`).

| Area | Endpoints |
|---|---|
| Auth | `POST /auth/register`, `/auth/login`, `/auth/refresh`, `/auth/logout`, `/auth/change-password`, `/auth/verify-email`, `/auth/resend-verification`, `/auth/forgot-password`, `/auth/reset-password` (3.12); `GET /auth/me` |
| Health / metrics (3.3) | `GET /health/live`, `GET /health/ready`, `GET /health`; `GET /metrics` (404 unless `METRICS_ENABLED`, then bearer `METRICS_TOKEN`); see [Observability and operations](#observability-and-operations-33) |
| Users | `GET/POST /users`, `PATCH /users/{id}`, `POST /users/{id}/send-password-reset`, `POST /users/{id}/temporary-password` (3.12, OWNER) |
| SSO / MFA / SCIM (3.1) | `/auth/sso/*`, `/auth/mfa/*`, `/sso/*` (OWNER), `/scim/v2/*` (SCIM token): see [Single sign-on, MFA and SCIM](#single-sign-on-mfa-and-scim) |
| Privacy (3.2) | `GET/PUT /privacy/settings`, `POST /privacy/export`, `GET/POST /privacy/delete-account`, `POST /privacy/delete-account/cancel` (OWNER; settings readable by ADMIN; no API keys): see [Privacy, GDPR and data residency](#privacy-gdpr-and-data-residency) |
| Suppliers | `GET/POST /suppliers`, `POST /suppliers/bulk`, `GET/PATCH/DELETE /suppliers/{id}` (deleting a supplier removes its offers) |
| Supplier offers | `GET /supplier-products?product_id=&supplier_id=&active_only=`, `POST /supplier-products`, `POST /supplier-products/bulk`, `GET/PATCH/DELETE /supplier-products/{id}` |
| Products | `GET/POST /products`, `POST /products/bulk`, `GET/PATCH/DELETE /products/{id}` |
| Locations | `GET/POST /locations`, `POST /locations/bulk`, `GET/PATCH/DELETE /locations/{id}` |
| Stock levels | `GET /inventory-levels?product_id=&location_id=`, `PUT /inventory-levels` (`on_hand` needs `reason_code`), `POST /inventory-levels/bulk` (a count) |
| Inventory ledger | `GET /inventory-transactions` (filters, paging), `GET /inventory-transactions/export.csv`, `POST /inventory-adjustments` (ADJUSTMENT, SHIPMENT, COUNT) |
| Transfers | `POST /transfers`, `GET /transfers?product_id=&location_id=`, `GET /transfers/{id}` |
| Bills of materials | `GET/POST /boms`, `POST /boms/bulk`, `GET/PATCH/DELETE /boms/{id}`, `GET /boms/where-used?component_id=\|supplier_id=`, `GET /products/{id}/bom?quantity=&on=&location_id=` |
| Lots and expiry | `GET/POST /lots`, `GET/PATCH /lots/{id}`, `GET /expiry-risk?days=&location_id=` |
| Demand history | `GET/PUT/DELETE /products/{id}/demand-history` (optional `location_id`), `POST /demand-history/bulk` |
| Purchase orders (3.9 workflow) | `GET/POST /purchase-orders` (`status`, `supplier_id`, `location_id`; `draft`), `GET/PATCH /purchase-orders/{id}`, `GET .../{id}/events`, `GET .../{id}/pdf`, `POST .../{id}/submit\|approve\|reject\|send\|confirm\|eta\|receive\|close\|cancel\|proposal/accept\|proposal/reject`, `POST /purchase-orders/from-recommendations`, `GET/POST /purchase-orders/approval-rules`, `PATCH/DELETE .../approval-rules/{id}`, `GET/PUT /purchase-orders/approval-settings`: see [Purchase order workflow](#purchase-order-workflow-and-supplier-portal-39) |
| Supplier portal (3.9) | `GET/POST /supplier-contacts`, `PATCH/DELETE /supplier-contacts/{id}`, `POST .../{id}/resend\|deactivate` (ADMIN); `/portal/auth/login\|accept-invite\|refresh\|logout`, `GET /portal/me`, `GET /portal/purchase-orders`, `GET /portal/purchase-orders/{id}`, `GET .../{id}/pdf`, `POST .../{id}/confirm\|propose\|eta` (supplier tokens only; not in `/v1`) |
| Analytics | `GET /inventory-risk`, `/supplier-risk`, `/supplier-concentration`, `/replenishment` (optional `rule`), `/business-intelligence`, `/predict-stockout/{id}`, `/products/{id}/forecast`; `POST /forecast`, `/simulate-scenario`, `/find-alternative-suppliers`. All stock reports accept `location_id`; without it they return the network view |
| Network map (3.4) | `GET /network`, `GET /network/nodes/{supplier\|location}/{id}`, `POST /network/geocode` (ADMIN), `POST /network/disruption` (read-only; VIEWER may run it): see [Supply network map](#supply-network-map-34) |
| External signals (3.5) | `GET /external-events`, `GET /external-events/{id}`, `GET/PUT /signals/settings` (PUT: ADMIN), `POST /signals/refresh` (ADMIN), `GET /network/events`; `/supplier-risk` and `/network` carry the external risk breakdown: see [External signals](#external-signals-35) |
| Tariffs and landed cost (3.6) | `GET /duty-rates`, `POST /duty-rates`, `POST /duty-rates/bulk`, `GET/PATCH/DELETE /duty-rates/{id}` (writes: ADMIN), `GET /landed-cost?product_id=&supplier_id=&location_id=&on=`, `POST /tariff-scenarios/simulate` (read-only; VIEWER may run it): see [Landed cost and tariffs](#landed-cost-and-tariffs-36) |
| ESG (3.7) | `GET /emission-factors`, `POST /emission-factors`, `POST /emission-factors/bulk`, `GET/PATCH/DELETE /emission-factors/{id}`, `GET/POST /supplier-lanes`, `POST /supplier-lanes/bulk`, `GET/PATCH/DELETE /supplier-lanes/{id}` (writes: ADMIN), `GET /emissions?from=&to=&period=&group_by=`, `GET /emissions/export.csv`, `GET /emissions/products/{id}/switch-options` (any role): see [ESG and Scope 3 emissions](#esg-and-scope-3-emissions-37) |
| ROI (3.8) | `GET /roi/summary?from=&to=`, `GET /roi/months/{yyyy-mm}`, `GET /roi/metrics/{metric}/details?month=`, `GET /roi/baseline`, `GET /roi/report.pdf?month=`, `GET/PUT /roi/settings` (PUT: ADMIN), `POST /roi/baseline/recapture` (OWNER): see [ROI dashboard](#roi-dashboard-38) |
| Saved scenarios (3.10) | `POST/GET /scenarios`, `GET/PATCH/DELETE /scenarios/{id}`, `POST /scenarios/{id}/run`, `/cancel`, `GET /scenarios/compare?ids=`, `GET /scenarios/{id}/export.pdf`, `/export.xlsx`: see [Saved scenarios](#saved-scenarios-310) |
| Assistant | `POST /multi-agent`, `POST /multi-agent/stream` (server-sent events) |
| FX rates | `GET /fx-rates?scope=all\|company\|global&currency=`, `GET /fx-rates/lookup?from_currency=&to_currency=&on=`, `POST /fx-rates/bulk`, `DELETE /fx-rates/{id}` (own rates only) |
| Admin | `GET/PUT /settings` (includes `supplier_selection_rule`, `base_currency`, concentration limits, AI provider / narration / tool calling), `GET/PUT /settings/currency-rates` *(deprecated: writes dated company rates effective today, no longer deletes)*, `GET /audit-logs` |
| Billing | `GET /billing`, `POST /billing/checkout`, `GET /billing/portal` (OWNER only); `POST /billing/webhooks/{paddle\|stripe}` (signature-verified, no JWT) |
| Alerts and jobs | `GET/POST /alert-rules`, `GET/PATCH/DELETE /alert-rules/{id}`, `POST /alert-rules/{id}/test`, `POST /alert-rules/recommended`, `GET /alerts`, `GET /alerts/{id}`, `POST /alerts/{id}/acknowledge`, `POST /alerts/{id}/resolve`, `GET /risk-snapshots`, `/risk-snapshots/summary`, `/risk-snapshots/products/{id}`, `POST /jobs/run`, `GET /jobs/runs` |
| Forecast accuracy | `GET /forecast-accuracy`, `/forecast-accuracy/trend`, `/forecast-accuracy/products/{id}`, `/forecast-models`; `POST /forecast/backtest` (ADMIN) |
| API keys | `GET/POST /api-keys`, `DELETE /api-keys/{id}` (revoke; OWNER only, signed in) |
| Webhooks | `GET/POST /webhook-endpoints`, `GET/PATCH/DELETE /webhook-endpoints/{id}`, `POST /webhook-endpoints/{id}/rotate-secret`, `GET /webhook-endpoints/{id}/deliveries` |
| Integrations | `GET /integration-types`, `GET/POST /integrations`, `GET/PATCH/DELETE /integrations/{id}`, `PUT /integrations/{id}/credentials`, `POST /integrations/{id}/test`, `POST /integrations/{id}/sync` (`?full=true`), `GET /integrations/{id}/runs`, `POST /integrations/{id}/push-purchase-order/{po_id}`, `POST /integrations/{id}/shopify/install` (ADMIN manages; VIEWER reads; no secrets returned); `GET /shopify/oauth/callback` and `POST /shopify/webhooks` (Shopify's calls: signature-verified, no JWT) |
| Public API | `/v1/...` (the data, analytics, alerts, admin and webhook endpoints above), `GET /v1/docs`, `GET /v1/openapi.json` |
| Web frontend (3.11) | no new API endpoints. `web/` (port 3000) talks to the API through its own server: `/api/auth/*` (sign-in) and `/api/backend/*` (proxy). `CORS_ALLOWED_ORIGINS` is opt-in for direct browser clients: see [Web frontend](#web-frontend-311) |
| System | `GET /health`, `GET /` |

## Known limitations and next steps

- Web frontend (3.11):
  - 11 customer pages are built. Not yet in the web app (still in the Streamlit dashboard): Alerts, Executive ROI, Purchasing workflow and approvals,
    Expiry risk, Bill of materials, Forecast accuracy, Scenarios, Supply network map (needs MapLibre GL JS and a CSP for map tiles), External signals,
    Landed cost and tariffs, ESG, Integrations, Security (MFA enrolment, SSO / SCIM administration) and Privacy.
  - The CSP allows `'unsafe-inline'` styles (React style attributes and chart libraries). Scripts need the per-request nonce.
  - The refresh single-flight cache is in memory: run one `web` instance or use sticky sessions, otherwise two instances can race a rotation (the API then
    revokes the session and the user signs in again; no data is lost).
  - Report endpoints without a response model are typed by hand (`web/lib/api/types.ts`); the base currency and exchange rates are managed in the API / Streamlit,
    not yet in the web Administration page.
  - Charts have text summaries and data tables, but no per-point keyboard navigation beyond Recharts' `accessibilityLayer`.
  - Browser end-to-end tests (Playwright) are not included; unit and component tests cover the logic.- Saved scenarios (3.10):
  - Two kinds only (demand / supply simulation and node disruption); the tariff what-if is not a scenario kind. Parameters are not versioned and a re-run
    replaces the results (no run history); to keep an old result, export it or save the scenario under another name.
  - Sharing is "me" or "the whole company" (read-only); there is no per-teammate list or comment thread. OWNER and ADMIN see every private scenario.
  - A queued scenario starts at the worker's next poll (`WORKER_POLL_SECONDS`, default 60) and needs a running worker; progress is per product
    (a single product is not split further). Cancel takes effect at the next progress step. Queued scenarios are not rate-limited per company.
  - The metrics are a model, not a forecast of accounts: cost covers replenishment, holding (flat annual rate) and expiry only (no transport, duty or
    ordering cost); emissions cover the replenishment orders only, with the 3.7 gaps; probabilities come from at most 200 Monte Carlo runs per product.
  - The scenario's scope is re-evaluated at every run (products added later are included). A scenario of a deleted product, location or supplier is deleted with it.
  - The `/v1` public API does not include scenarios; the PDF is plain text and boxes (no charts).

- PO workflow and supplier portal (3.9):
  - One product per purchase order (as before): "lines" on the PDF are that one line. Approval rules compare one order's value, not
    the total for a supplier or period. Over-receipt is refused, with no tolerance setting.
  - Supplier contacts sign in with a password only (no TOTP yet; lockout and rate limits apply). Invitations need SMTP: the link is never
    shown in the app, so without SMTP an ADMIN cannot hand it over.
  - The supplier portal app (`supplier_portal_app.py`) is minimal; the API is complete. Partial receipts send no webhook (only the final
    receipt); reliability counts only orders received in the app since 3.9 and overwrites the hand-entered value once 3 exist.
  - A supplier may confirm a later date than first expected; on-time performance is then measured against the confirmed date (by design,
    the buyer sees the change in the history).

- ROI dashboard (3.8):
  - **Estimates, not audited results.** Stockouts avoided credits the alert-then-order sequence (the company might have ordered anyway); revenue
    protected assumes the order's lead time as the outage you would otherwise have had, capped at 30 days, and prices it at the selling price
    (no margin, no substitutes). Working capital is a before / after of stock value: it is not adjusted for sales growth, seasonality, price or
    FX changes of the cost. Nothing is attributed to a single feature.
  - Needs the nightly snapshots: a stockout is "predicted" only on a day the job ran, so a product that fell from fine to empty between two
    nights is not seen. Products are counted once a month (a stockout that spans months counts in each). Only network figures are used, not
    per-location stockouts.
  - The baseline is a snapshot of whatever was loaded at the first import (or the first nightly snapshot); a partial first import understates the
    starting stock, so recapture it (OWNER) once the full history is in. Per-product baseline values are kept for the 100 largest excess products only.
  - One base currency is assumed: months whose snapshots are in another currency than the baseline are not compared until the baseline is recaptured.
  - Capturing the baseline runs one risk analysis inside the first import's request (seconds for 10,000 products), once per company.
  - The PDF is plain (text and boxes, no charts or logo). The email goes through the same SMTP relay as alerts; there is no per-user preference
    and no delivery tracking. The ROI page is not part of the `/v1` API and has no assistant intent.

- ESG and emissions (3.7):
  - **Estimates only**: spend-based (EEIO-style) factors are coarse (a price-year, currency and sector average), and transport
    uses one mode and one distance per supplier and location. Nothing is audited; do not publish the figures as a verified
    inventory. No supplier-specific or product-specific (LCA) data, no market-based or location-based electricity, no Scope 1 or 2.
  - Only purchased goods and inbound transport (GHG Protocol Scope 3 categories 1 and 4). No outbound transport, packaging, use or
    end of life, no multi-leg routes (one lane = one mode), no mode split, no vehicle load factor or empty running, no CO2e
    breakdown by gas.
  - The detour factor is one number for all modes (default 1.25). Distance by sea or air is a straight line x detour unless the
    lane has its own distance. Orders are attributed to the order date, not the receipt date; open orders are counted.
  - The estimate reads up to 200,000 orders per request (it says so when truncated). Spend uses the order's recorded unit cost;
    orders without one are not estimated. Factors are not versioned beyond their validity dates.
  - No factor library, CSV templates or reporting-framework export (CSRD / CDP) are provided; the CSV is a plain table.
    The assistant intent is a summary only (no LLM tool).

- Landed cost and tariffs (3.6):
  - Duty is one percentage of the customs value: no specific (per-kilo) duties, quotas, anti-dumping or additional safeguard
    duties, trade agreements / preferential origin certificates, VAT / GST, or de minimis thresholds; model these as a duty rate
    or in `other_fees_per_unit` yourself. Rates are not provided: keep them current.
  - One destination per calculation (the receiving location, else the company default); a product received at several
    countries needs the location chosen. The scenario costs each product at its current (preferred) offer and compares the
    other active offers; it does not split volume, re-plan order quantities or change lead-time risk.
  - Freight and fees are per purchase unit as entered (no weight / volume freight tables); insurance is a percentage of unit
    cost + freight. Goods in transit are not re-costed when rates change.
  - Scenarios are not saved. Margins use the product's selling price converted at the effective date; annual impact uses average
    daily demand, not a forecast.

- External signals (3.5):
  - NWS covers the US only and skips alerts that name forecast zones instead of a polygon; EU weather (MeteoAlarm) is
    not implemented. GDACS publishes no commercial-use terms: confirm before enabling for customers. Events are
    simplified to a point and a circle, so large events and coastlines are approximate; country matching is coarse
    (the whole country) and only used for events without a point. GDACS countries come as ISO alpha-3 and only about
    70 countries are translated.
  - News matching is by supplier name only (no entity resolution): common-word supplier names (4+ letters) can give false
    matches; the severity of news is a keyword guess (INFO / WARNING). Items are matched when fetched; renaming a supplier
    does not re-match old items. Only titles and summaries are read, never the linked pages.
  - The external score is an indication, not a forecast: it does not change inventory risk, replenishment or the simulation
    yet, and locations show events but their risk label is not blended. The score fades over 7 days after an event ends; its alerts resolve when it ends.
  - No AI-analyst intent, no `/v1` public API exposure and no e-mail digest specific to signals yet (use an EXTERNAL_EVENT
    alert rule with a channel).

- Network map (3.4):
  - Customers and regions are not nodes yet; edges are supplier to location and location to location only. Lane volumes
    mix products (units and base-currency value); the `/v1` public API does not expose `/network`.
  - Disruption starts today, models neither re-routing nor alternative suppliers covering, and simulates products one by one
    (capped at 500).
  - Geocoding is on demand and one provider call takes about a second (Nominatim policy); the cache is per company and
    keyed by address hash. No AI-analyst intent for "what if supplier X closes" yet.

- Observability (3.3):
  - Metrics are per process; with several uvicorn workers set `PROMETHEUS_MULTIPROC_DIR`. The worker needs its own scrape
    (`WORKER_METRICS_PORT`). There is no dashboard or alert rule set shipped for Prometheus.
  - Logs are redacted by pattern: free-form personal data that does not look like an e-mail or a secret is not detected, so
    code must still avoid logging it. The audit log is not part of the structured log.
  - The worker heartbeat is a database row, so a database outage hides the worker state ("unknown").
  - The logical backup holds no credentials (see Restoring a backup); the Terraform is unvalidated and has no automatic
    secret rotation, WAF, dashboard service or CloudTrail / Config (account level).

- Privacy (3.2):
  - Moving a company between regions is an offline, operator-run export / import (no import tool yet); the hosted
    LLM providers cannot be pointed at regional endpoints (use Ollama in the region or `none`).
  - The export is built synchronously in the request (bounded memory, but a very large company can take minutes;
    put a generous proxy timeout on `/privacy/export`). There is no per-user export or per-user erasure endpoint
    (operator steps in [docs/privacy/data-map.md](docs/privacy/data-map.md)).
  - The hard delete runs in one database transaction per company. Remote revocation at ERPs / Shopify is not
    automatic (credentials are deleted locally). Billing cancellation is best effort; `MANUAL` rows in
    `company_deletion_log` need the operator.
  - Owners without a password (SSO-only) cannot re-authenticate for deletion; another owner with a password must.
  - Access tokens of a company's users stay cryptographically valid until expiry after a deletion request, but
    every request is refused at once (the lock is checked per request).
  - `docs/legal/` holds templates only; they need a lawyer's review.

- SSO / MFA / SCIM (3.1):
  - SAML: SP-initiated only (IdP-initiated sign-in is refused), AuthnRequests are not signed, encrypted
    assertions and Single Logout are not supported.
  - OIDC: one issuer per config (use the tenant-specific Entra issuer, not `common`); claims other than the
    email are not used (roles come from SCIM groups or the config's default role).
  - Switching enforcement on ends refresh tokens at once, but access tokens already issued stay valid for their
    remaining lifetime (at most `JWT_ACCESS_TOKEN_EXPIRE_MINUTES`).
  - The Streamlit dashboard has no SSO sign-in (it cannot keep the `exchange_challenge` verifier across the
    identity provider's redirect); SSO users use the web app.
  - Self-registration does not verify the email address yet (planned with an email provider). Until then keep
    `ALLOW_REGISTRATION=false` in production and create customer accounts yourself.
  - MFA is TOTP only (no WebAuthn / passkeys yet); the failure lock lives in the rate-limit storage (per process
    with `memory://`, shared with `redis://`).
  - SCIM: no bulk, sort or ETags; users are deactivated, never deleted; owner accounts are read-only.

- Forecast accuracy:
  - Only nightly forecasts are judged; on-demand forecasts are not stored.
  - Metrics pool horizons 1 to N; there is no per-horizon breakdown.
  - Actuals come from `demand_history`; if demand is recorded late, earlier nights judged a day as zero demand
    until the next evening's re-evaluation of the windows (the windows are recomputed in full every night).
  - Model choice is per product (network series); locations use the product's model. Backtests are bounded
    (6 folds, 14 days, 180 days of history) and prediction intervals are the approximate +-1.96 sigma bands.

- Integrations:
  - CSV, Business Central, NetSuite and Shopify exist. The SFTP variant
    of the CSV connector is future work. Business Central has no per-location stock in the standard API (the
    item total goes to one configured location) and demand is invoiced quantity; NetSuite reads invoices,
    not sales orders / fulfilments, and its SuiteQL columns / status letters were not verified against a live
    account (see the connector docs). Only the push of ONE open purchase order at a time is implemented
    (no automatic push, no update of an already pushed order, no ERP-side approval).
  - A purchase order pushed to Business Central that dies between the ERP accepting it and our database
    saving the link can leave an unlinked draft in the ERP (NetSuite is protected by its external key).
  - Shopify: demand uses UTC days and one demand location (no per-fulfilment-location attribution); orders older
    than 60 days need Shopify's `read_all_orders` scope (granted on request); variants without SKU are reported,
    not imported; webhooks can arrive out of order until the next sync corrects stock; a sync and a webhook job
    refreshing the same rotating token at once can lock the shop out (reconnect); verified with fixtures, so try
    a development store first (see [docs/integrations/shopify.md](docs/integrations/shopify.md)). The dashboard
    has no "Connect to Shopify" button yet: the install runs through the API.
  - Synced fields are overwritten by the ERP on the next sync; there is no per-field "keep my edit".
  - Purchase orders are one product per order; multi-line ERP orders become one order per line.
  - Demand and inventory records are matched on external ids of products and locations only.
  - An integration's own failures stay in `sync_runs`; there is no alert rule for failed syncs yet.
  - Manual syncs run in the API process after the response (a restart mid-run leaves a RUNNING row that
    is replaced after the stale limit). Integrations are not part of backups.

- Public API and webhooks:
  - The dashboard has no page for API keys or webhook endpoints yet; owners use the API (`/docs`).
  - Rotating a webhook secret switches immediately; there is no overlap period signing with both secrets.
  - Webhook signing secrets are stored in clear (they are needed to sign), like the Slack / Teams URLs.
  - No "send test event" or manual re-delivery endpoint yet; the delivery log is read-only.
  - `risk.changed` compares network risk per product with the previous snapshot day (at most 1,000
    events per company and run); per-location changes are not sent.
  - The per-key overall limit uses `RATE_LIMIT_STORAGE_URI`; with `memory://` it is per API process.
- Sourcing:
  - Landed cost is unit cost × order quantity, with no freight, duty or quantity-break pricing.
  - Concentration spend is estimated from demand, not measured from received purchase orders, even
    though orders now record their cost.
  - Purchase orders placed before 2.3 have no cost; working capital values them at today's cost basis.
- Money:
  - Amounts are stored with 4 decimals for every currency (enough for JPY, BHD and KWD).
    Presentation rounding by currency (0 decimals for JPY, 3 for BHD) is up to the client.
  - Global rates come only from the ECB (EUR-based) or CSV, with no other providers.
- Units of measure come from a fixed list. There are no product-specific conversions between
  different measures (kg ↔ each) beyond a supplier's purchase-unit factor.
- The SQLite test database cannot store Decimal exactly; exactness is tested on PostgreSQL.
  - Lead times are per supplier and product, not per receiving location.
  - The `BEST_SCORE` weights are fixed.
- `products.supplier_id` mirrors the preferred supplier and should be removed once every API client
  uses `/supplier-products`.
- "No overlapping validity periods" for the same supplier and product is enforced by the
  application, under a product-row lock. The database itself would accept overlapping rows written
  with raw SQL; a PostgreSQL exclusion constraint (`btree_gist`) could enforce it there too.
- Inventory ledger:
  - Products have no "inactive" flag yet, so a product with stock movements can be neither deleted
    nor retired.
  - Lots have no quality status (quarantine, on hold) or recall tracing report yet.
  - Expiry risk uses the planning demand per location (28-day average), not the forecast curve.
  - Transfers complete immediately; there is no in-transit stock.
- Bills of materials:
  - No routings, work centres or production capacity: production is limited by components only, and
    its lead time is the made product's supplier offer.
  - No MRP: replenishment plans purchases for components from total demand, but does not create
    planned production orders. Stock of sub-assemblies is not netted off component requirements, and
    lot sizes of parents are not passed down.
  - Dependent demand uses each parent's planning demand (28-day average), not the forecast curve.
    Its variability is not passed down to components (safety stock uses the component's own history).
  - Dependent demand is placed at network level and split over component stock locations; there are
    no per-site BOMs or production sites.
  - Supplier concentration spend still uses each product's own daily demand only.
  - The cycle check considers every line regardless of dates (stricter than needed).
- Older tables fill `created_at`/`updated_at` server defaults with the database server's local time
  (`now()`). The application always writes UTC itself, so only rows inserted by hand with raw SQL are
  affected. Run PostgreSQL in UTC (`timezone = 'UTC'`) to avoid this altogether.
- Reliability is used both as the on-time probability and to estimate lead-time variability.
  Recording actual delivery dates on received purchase orders would let both be measured.
- New users get a temporary password from the owner; there is no email invite or reset flow yet.
- Database-level tenant isolation (composite foreign keys) covers the location and supplier-offer
  tables only. `products.supplier_id` and purchase orders still rely on application code and tests,
  and there is no row-level security yet.
- `demand_history.location_id` and `purchase_orders.location_id` are nullable, so that code from
  before locations keeps working during a rolling deploy. A follow-up migration should backfill any
  remaining nulls and make them NOT NULL once every API instance runs this version.
- No stock transfers between locations, and supplier lead times are the same for every location (no
  per-route lead times). `products.inventory` is deprecated and will be removed.
- Whole-network reports for very large networks (for example 10,000 products × 20 locations) take
  5–16 seconds, and business intelligence about 22 seconds. Most of that is computing and exactly
  rounding 200,000 product-location rows in Python. A periodically refreshed snapshot table, or
  rounding only the rows actually returned, would make them much faster.
- A maximum-size stock import (100,000 rows, all changed) takes about 26 s. A PostgreSQL-specific
  set-based update could roughly halve that.
- `GET /inventory-levels` uses offset paging, which slows down at deep offsets (about 1 s at
  offset 150,000). Filter by `location_id` or `product_id` for large networks.
- A demand-history import close to the 200,000-row maximum with very long product codes can exceed
  the 32 MB request limit (413). Split the file, or raise `MAX_REQUEST_BODY_MB`.
- Public self-registration is on by default (`ALLOW_REGISTRATION=true`). Enterprise deployments
  usually turn it off and create companies themselves.
- Forecasts are univariate. Promotions, prices and holidays are not modelled.
- Billing:
  - Plan limits and prices are not editable in the app: limits live in the `plans` table, prices in
    the provider and `*_PRICE_<PLAN>`.
  - No email reminders before a trial ends. Paddle and Stripe send their own payment emails.
  - A webhook that is never delivered leaves the stored status as it was. Paddle and Stripe retry for
    days, but there is no periodic reconciliation against the provider API yet.
  - Paddle's portal handles payment methods, invoices and cancellation. Plan changes go through
    **Choose plan** (`PATCH /subscriptions/{id}`, prorated immediately).
  - Integrations are gated by `integrations_allowed` (`core.billing.require_feature`).
  - API calls are counted after each response in a separate small transaction (one extra write per
    authenticated request while billing is on). They are not limited.
- Jobs and alerts:
  - Slack / Teams webhook URLs are stored in plain text in the database (masked in the API, never
    logged; backups are encrypted). Application-level encryption with a key from the environment is a
    possible next step.
  - `FORECAST_SPIKE` uses the last 7 days against the 28 before, not a fitted Holt-Winters forecast
    (fitting every product nightly is too slow at 10,000 products).
  - `SUPPLIER_RELIABILITY_DROP` fires on a reliability floor; reliability is entered by hand, not yet
    measured from purchase-order receipts.
  - A severity rising from WARNING to CRITICAL on a live alert is shown in the inbox but not sent again.
  - A rule raises at most 1,000 new alerts per run (the most severe first); the rest follow on later runs.
  - Alerts are per company, not per user: there are no personal subscriptions or quiet hours.
  - `POST /jobs/run` runs synchronously within the request (a few seconds for typical companies; a
    very large network can take a minute or more).
  - Snapshot dates and the schedule are in UTC. There is no snapshot retention or purge yet.
- AI analyst (LLM providers):
  - The number check does not read numbers written as words ("twelve"). It accepts any number in the
    facts, so a real number attached to the wrong product is not caught. Scaled amounts are rounded
    at their scale ("2 million" accepts 1.5–2.5 million).
  - Only the rule-based answer of the first intent is computed up front. Other intents need tool
    calling (on by default).
  - Multi-step detection is a heuristic: two clauses with different intents.
  - Streamed `delta` text is unverified until the final `answer` event. Clients must replace it.
  - Supplier names are sent to the LLM. A sole trader's supplier name is a person's name.
  - Fallback metrics are in-process counters plus log lines, with no metrics endpoint. Provider base
    URLs are fixed (no Azure OpenAI or proxies), and the OpenAI adapter uses Chat Completions.
