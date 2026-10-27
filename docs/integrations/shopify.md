# Shopify connector (`shopify`)

Reads **locations**, **products** (one product per variant, SKU = product code), **inventory levels per location** and
**daily demand from orders** from a Shopify store through the **GraphQL Admin API**, installs through Shopify
**OAuth**, is kept current by **webhooks** (inventory and order updates) and runs a **nightly full reconcile**.
Code: `integrations/shopify.py` (connector), `core/shopify.py` (install flow, webhooks), `api/routers/shopify.py`.

**Shopify API version used: `2026-10`** (checked on shopify.dev, 2026-10-18: the latest stable version, released
2026-10-01, accessible until 2027-10-16; 2026-01, 2026-04 and 2026-07 are still supported, 2027-01 is a release
candidate). Quarterly versions are supported for 12 months, so review the version about twice a year. Change it
with `SHOPIFY_API_VERSION` (format `YYYY-MM` with month 01, 04, 07 or 10).

Facts from the Shopify documentation that the design follows (checked the same day):

- Authorization code grant: `https://{shop}/admin/oauth/authorize?client_id&scope&redirect_uri&state`; the callback
  carries `code, hmac, shop, state, timestamp`; the `hmac` is the hex HMAC-SHA256 (client secret) of the other
  parameters, sorted, as `key=value` joined by `&`; the shop must match `*.myshopify.com` (anchored); the code is
  exchanged at `POST https://{shop}/admin/oauth/access_token`.
- **New public apps must use expiring offline access tokens** (`expiring=1`): the access token lasts 1 hour, comes
  with a refresh token (90 days) that **rotates** on every refresh. The connector refreshes before expiry and stores
  both new values (encrypted) immediately.
- GraphQL cost: single query at most 1000 points; bucket and restore rate per plan (Standard 100/s, Advanced 200/s,
  Plus 1000/s); every answer carries `extensions.cost.throttleStatus {maximumAvailable, currentlyAvailable,
  restoreRate}`.
- Bulk operations (`bulkOperationRunQuery`) for large reads: JSONL result, children after their parent with
  `__parentId`, signed download URL (valid one week), at most 5 connections / 2 levels of nesting.
- Webhooks: HTTPS delivery, `X-Shopify-Hmac-Sha256` = base64 HMAC-SHA256 of the **raw body** with the client secret;
  answer `200` within 5 seconds; retried 8 times over 4 hours (then the subscription is deleted); duplicates are
  possible and are recognised by `X-Shopify-Webhook-Id`.
- Orders older than **60 days** need the `read_all_orders` scope, which Shopify grants on request only.

## Set up (one time)

1. **Create the app** in the Shopify Partner Dashboard (or Dev Dashboard): *Apps > Create app* (a public / custom
   distribution app). Copy the **Client ID** and **Client secret** into `.env` (`SHOPIFY_CLIENT_ID`,
   `SHOPIFY_CLIENT_SECRET`). Set `SHOPIFY_APP_URL` to the public https URL of this API.
2. **Access scopes**: `read_products, read_inventory, read_orders, read_locations` (exactly these are requested at
   install; `SHOPIFY_SCOPES` changes the list). Optional: apply for `read_all_orders` to read order history beyond
   60 days, then add it to `SHOPIFY_SCOPES`.
3. **Redirect URL** (*App setup > URLs > Allowed redirection URL(s)*): `<SHOPIFY_APP_URL>/shopify/oauth/callback`.
   It must match exactly (`http://localhost` is accepted by Shopify for development).
4. **Compliance (GDPR) webhooks** (mandatory for public apps; *Configuration > Compliance webhooks*, or
   `[webhooks] compliance_topics` in `shopify.app.toml`): point `customers/data_request`, `customers/redact` and
   `shop/redact` to `<SHOPIFY_APP_URL>/shopify/webhooks`. They are verified and acknowledged. The connector stores
   **no customer personal data** (orders are reduced to quantities per day and SKU; names, emails and addresses are
   never requested), so there is nothing to export or erase; `shop/redact` additionally makes sure the access token
   is gone.
5. **Other webhook subscriptions** are created automatically after a successful install
   (`webhookSubscriptionCreate`, best effort): `inventory_levels/update`, `orders/create`, `orders/updated`,
   `orders/cancelled`, `refunds/create`, `app/uninstalled`, all to `<SHOPIFY_APP_URL>/shopify/webhooks`. If the
   install redirect says `webhooks=partial`, declare them in the app configuration instead (`[[webhooks.subscriptions]]`
   with `uri = "<SHOPIFY_APP_URL>/shopify/webhooks"`).
6. Make sure `INTEGRATIONS_ENCRYPTION_KEY` is set (the token is stored in the encrypted credentials) and run the
   worker (`worker.py`) for the scheduled syncs and the nightly reconcile.

## Connect a shop (per company, by an ADMIN)

1. Create the integration: `POST /integrations` with `{"type": "shopify", "name": "My shop", "settings":
   {"options": {"shop": "my-store.myshopify.com"}}}` (no credentials: they come from the install).
2. `POST /integrations/{id}/shopify/install` returns `{"authorize_url", "expires_in": 600}`. Open the URL in the
   browser of the shop owner (logged in to Shopify); after approval Shopify calls
   `GET /shopify/oauth/callback`, which verifies everything, stores the token and redirects the browser to
   `SHOPIFY_RETURN_URL?shopify=connected&integration_id=..` (errors: `shopify=invalid_request|expired|denied|failed|scopes|not_configured`).
   The token never appears in a URL, a response or a log.
3. `POST /integrations/{id}/test` checks the connection and that all required scopes were granted; then
   `POST /integrations/{id}/sync`.

Rules enforced: the state is random, stored hashed server side with company, integration, user and shop, valid
**10 minutes** and **single use**; the callback shop must equal the integration's shop; one shop belongs to one
integration across all companies (a second install of the same shop is refused with 409); installing again
replaces the tokens and reactivates a paused integration. The `code` and `state` appear in the web server's access
log of the callback request (both are single-use); do not log query strings at that path if you can avoid it.

## Options

| Option | Meaning |
|---|---|
| `shop` (required) | The `*.myshopify.com` domain in lower case. Validated with `^[a-z0-9][a-z0-9-]*\.myshopify\.com$`; it is the only host the API client may call. |
| `demand_location` | Shopify location (number or `gid://shopify/Location/123`) that demand is booked to; default: the company's default location. |
| `demand_history_days` | First-sync lookback of orders (default 365, max 1095; beyond 60 days needs `read_all_orders`). |
| `reconcile_demand_days` | Days of orders the nightly reconcile re-reads (default 30). |

## Mapping

| Our entity | Shopify | Fields |
|---|---|---|
| locations | `locations(includeInactive: true)` | external_id = location gid; **code = `SHOPIFY-<location number>`** (names are not unique; map `code` to `name` if yours are); name; country (`address.countryCode`); city; is_active |
| products | `productVariants` (bulk operation on the first / a full read, paged `updated_at` filter afterwards) | **external_id = the variant's inventory item gid** (it is what inventory webhooks carry); **product_code = variant SKU** (a variant without SKU is a `BadRecord`: reported, the rest continues); name = product title (+ `" - "` variant title unless `Default Title`); price (shop currency); unit_cost (inventory item cost, 0 = unknown) |
| inventory | `inventoryItems > inventoryLevels`, quantity name `available` (bulk operation, always complete) | one figure per item and location, posted through the inventory ledger as an `ADJUSTMENT` (only when it differs); negative (oversold) = 0; untracked items and items without SKU are skipped |
| demand | `orders`, bulk operation for history, paged queries for the days of changed orders | see below |

`mappings` can re-point our fields at other source names (the keys used above, e.g. `sku`, `name`, `isActive`).

### Demand: netting, day, location

Demand is **the total quantity of one SKU on one day**; the sync engine REPLACES the stored quantity of that day,
so repeated syncs and replayed webhooks can never double count.

- **Day**: the order's `processedAt` (else `createdAt`) in **UTC**. The shop's time zone is not applied (the whole
  system stores UTC); orders placed late in the evening of a shop in the Americas count for the next UTC day.
- **Location**: all demand is booked to **one** location: option `demand_location`, else the company's default
  location. Per-fulfilment-location demand is not attributed (an unfulfilled order has no location yet).
- **Net quantity of a line**: Shopify's `refundableQuantity` (ordered quantity minus units removed by order edits
  and refunded units); a **cancelled order** and a **test order** count 0; lines without SKU or variant (custom
  items, tips) are ignored. A day where every order was cancelled is written as **0** (replacing an earlier total).
- **Incremental**: only the days of orders changed since the last read (`updated_at`) are added up again, completely.

## Webhooks

`POST /shopify/webhooks` (public, no JWT):

1. body size cap (1 MB) then **HMAC of the raw body** verified in constant time before anything is parsed
   (`401` otherwise); a valid body is parsed afterwards;
2. the shop (`X-Shopify-Shop-Domain`, pattern-checked) is mapped to its one integration; **unknown or ambiguous shop:
   `404`**, nothing processed; the company always comes from that integration, never from the payload;
3. `X-Shopify-Webhook-Id` is stored in `shopify_events` (kept 7 days, purged lazily); a repeat is answered `200`
   `duplicate` and ignored;
4. `inventory_levels/update` posts through the ledger at once (`applied`; `not_synced` when the item or location is
   not in the system yet); `orders/create|updated|cancelled` and `refunds/create` answer `200 queued` and re-add the
   affected UTC day from Shopify in a background task (a refund looks the order's day up first), replacing the day's
   totals; `app/uninstalled` wipes the stored token, sets the integration to `PAUSED` and clears its cursors (the
   synced data stays); the three GDPR topics are acknowledged; other topics are ignored (`200`);
5. a `PAUSED` integration, or a company whose plan no longer includes integrations, acknowledges and ignores events.

Shopify retries anything that is not `200`, so errors inside the background processing are never answered with an
error: they are logged (class name only) and repaired by the nightly reconcile.

## Rate limits and bulk operations

- Every GraphQL answer's `throttleStatus` is tracked. Before a query whose estimated cost exceeds
  `currentlyAvailable` the client waits `(cost - available) / restoreRate` seconds (rounded up to 0.1 s, at most
  60); a `THROTTLED` answer is waited out the same way (using the cost Shopify reports) and retried up to 6 times,
  then the entity fails with a clear message. HTTP 429 and 5xx are retried with `Retry-After` by the shared HTTP
  client. Page sizes keep every query below 1000 points.
- History (first sync, full reconcile, many changed days) and complete reads (products, inventory) use **bulk
  operations**: started with `bulkOperationRunQuery`, polled with growing delays (2 s up to 15 s, at most 30 minutes,
  then cancelled), downloaded as JSONL. The download URL comes from Shopify; it is only fetched from
  `storage.googleapis.com` plus `SHOPIFY_BULK_DOWNLOAD_HOSTS` (operator setting), over https, to a public address,
  with no credentials, at most 64 MB. Another host is an error.

## Nightly full reconcile

The worker runs, once per UTC day from `INTEGRATIONS_RECONCILE_HOUR_UTC` (default 02:00 UTC), one **full reconcile**
per ACTIVE Shopify integration that has completed a sync before: stored cursors are ignored, locations, products
and inventory are read completely and the last `reconcile_demand_days` (30) days of orders are added up again.
It also repairs events a restart lost. `POST /integrations/{id}/sync?full=true` runs the same on demand.

## Limitations

- Offline tokens that Shopify made expiring are refreshed by whoever uses them first; a sync and a webhook job
  refreshing at the very same moment can invalidate each other's refresh token (Shopify retires older ones). If a
  token can no longer be renewed the integration needs **Connect again**.
- Webhooks can arrive out of order; an older `inventory_levels/update` after a newer one is applied until the next
  sync / reconcile corrects it (stock is always complete in every sync).
- Demand uses UTC days and a single location (see above); orders older than 60 days need `read_all_orders`.
- Variants without SKU are not imported; bundles, gift cards and custom line items are not demand. Product price
  is the variant price in the shop currency.
- Purchase orders and suppliers do not exist in Shopify: only locations, products, inventory and demand are read;
  nothing is written to Shopify.
- A day's demand is added up from Shopify at the moment of the event: a very busy day (thousands of orders) takes a
  few seconds of API time per event in the background.
- Verified with recorded fixtures only (`tests/test_integration_shopify.py`); run **Test connection**, one install
  and one sync against a **development store** before connecting a production shop. The refresh-token request and the
  bulk download host follow Shopify's documentation as read on 2026-10-18; confirm them on the development store.
