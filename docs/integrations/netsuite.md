# Oracle NetSuite connector (`netsuite`)

Reads locations, vendors, items, inventory balances, invoiced sales and purchase orders from **NetSuite** with
SuiteQL over REST and can create **purchase orders** through the REST record service. Code:
`integrations/netsuite.py`.

**API versions used (checked 2026-10-18)**

| What | Endpoint |
|---|---|
| SuiteTalk **REST Web Services**, SuiteQL | `POST https://<account>.suitetalk.api.netsuite.com/services/rest/query/v1/suiteql?limit=N&offset=M`, header `Prefer: transient`, body `{"q": "<SuiteQL>"}`; response `items`, `hasMore`, `offset`, `count`, `totalResults` (max page 1000, max 100,000 rows per query) |
| REST record service | `PUT .../services/rest/record/v1/purchaseOrder/eid:<external key>` |
| Token-based authentication | **OAuth 1.0a**, `oauth_signature_method=HMAC-SHA256`, signature base string per RFC 5849, `realm` = account id |
| OAuth 2.0 | **client credentials (M2M)**: `POST .../services/rest/auth/oauth2/v1/token`, `client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer`, JWT signed PS256 (default), RS256 or ES256, header `kid` = certificate id |

NetSuite's REST service has no API minor versions (`v1` paths); the behaviour follows the account's NetSuite
release. Oracle's help centre was only partly reachable when this was written (the SuiteQL and web-services
overview pages were read; the OAuth 2.0 M2M and status-code pages were not), so the JWT claims, the
purchase-order status letters and the SuiteQL column names below follow Oracle's documented examples and
widely used integrations. **Run Test connection and one sync against a sandbox account before production**;
a wrong column shows up as a clear per-entity error (`NetSuite answered HTTP 400 (INVALID_PARAMETER)`).

## Set up in NetSuite (one time, by an administrator)

1. Enable *Setup > Company > Enable Features > SuiteCloud*: **REST Web Services**, and for token-based
   authentication **Token-Based Authentication** (for OAuth 2.0: **OAuth 2.0**).
2. Create a **role** for the integration (least privilege) with permissions: *Log in using Access Tokens* (TBA)
   or *Log in using OAuth 2.0 Access Tokens*, **REST Web Services**, *SuiteAnalytics Workbook* and the
   *Lists / Transactions* it reads (Locations, Vendors, Items, Inventory balance / Item Detail, Invoice,
   Purchase Order view; for the push: Purchase Order create/edit).
3. Create an **integration record** (*Setup > Integration > Manage Integrations*). TBA: tick *Token-Based
   Authentication*, save and copy the **consumer key / secret**. OAuth 2.0: tick *Client Credentials (Machine to
   Machine) Grant*, copy the **client id**.
4. TBA: *Setup > Users/Roles > Access Tokens > New* for the integration, a user with the role: copy the **token
   id / token secret**. OAuth 2.0: generate a key pair
   (`openssl req -x509 -newkey rsa:3072 -nodes -keyout key.pem -out cert.pem -days 365 -sigopt rsa_padding_mode:pss -sha256`),
   upload `cert.pem` under *Setup > Integration > OAuth 2.0 Client Credentials (M2M) Setup*, copy the
   **certificate id**; the private key (`key.pem`) goes into the app, nowhere else.
5. In the app: type `netsuite`, options `account_id` (e.g. `1234567` or `1234567_SB1` for a sandbox) and
   `auth_method` (`tba` or `oauth2`), credentials for the chosen method (fields are labelled). Use **Test
   connection**.

The `account_id` is validated strictly (letters and digits, at most one `-` or `_` part) and lower-cased with
`_` replaced by `-` to build the host `<account>.suitetalk.api.netsuite.com`; the HTTP client is allowed to
talk to that host only, so a tenant cannot aim the server at another address. TBA is signed per request with a
fresh nonce (also on retries); the private key, consumer / token secrets and the access token are never
logged, stored outside the encrypted credentials, or placed in error messages (only the HTTP status and
NetSuite's error code are).

## Mapping

SuiteQL rows are flat objects (all values are strings); source names are the column aliases in the queries
below. `mappings` re-points any of our fields at another alias.

| Our entity | SuiteQL | Fields (ours <- source) |
|---|---|---|
| locations | `SELECT id, name, isinactive, lastmodifieddate FROM location` | external_id <- `id`; **code <- `id`** (NetSuite names are long and not unique; map `code` to `name` if yours are short); name <- `name`; is_active <- not `isinactive` |
| suppliers | `FROM vendor` (`entityid`, `companyname`) | external_id <- `id`; name <- `companyname`, else `entityid` |
| products | `FROM item WHERE itemtype IN ('InvtPart', 'Assembly')` | external_id <- `id`; product_code <- `itemid`; name <- `displayname`, else `itemid`; unit_cost <- `cost` (0 is unknown); product_type `FINISHED` for assemblies. Prices, unit of measure and preferred vendor are not read (map extra columns only if you extend the query) |
| inventory | `FROM inventorybalance b GROUP BY b.item, b.location` (`SUM(quantityonhand)`) | product <- `item`; location <- `location`; on_hand <- `onhand`. Option `inventory_lots=yes` also joins `inventorynumber` and reads the lot number as lot_code |
| demand | `FROM transaction t JOIN transactionline tl ... WHERE t.type = 'CustInvc' AND t.voided = 'F' AND tl.mainline = 'F' AND tl.taxline = 'F'` stock items, `SUM(ABS(tl.quantity)) ... GROUP BY t.trandate, tl.item, tl.location` | date <- `trandate`; product <- `item`; location <- `location`; quantity <- the sum. NetSuite adds the day up, so a day is always complete |
| purchase_orders | `t.type = 'PurchOrd'` joined to its item lines | one order per stock-item line: external_id = `<transaction id>:<line id>`; product <- `item`; supplier <- `vendor` (`t.entity`); location <- line `location`; quantity <- `ABS(quantity)`; unit_cost <- `rate`; currency <- `currency.symbol`; order_date <- `trandate`; expected_date <- line `expectedreceiptdate`, else `duedate`; status from `t.status` |

Purchase order status letters (`PO_STATUS` in the connector): `A`, `B` (pending approval / receipt), `D`, `E`
(partially received) -> OPEN; `F`, `G` (pending bill, fully billed = fully received) -> RECEIVED; `C`
(rejected), `H` (closed) -> CANCELLED. An unknown letter is a bad record, not a guess.

Why invoices for demand: `CustInvc` is what was actually sold and billed, available in every account; sales
orders (not yet fulfilled) and item fulfilments would each need their own feature flags and double count when
combined. Demand therefore lags shipping, credit memos are not netted off and quantities are not converted to
the base unit.

## Incremental sync, paging, limits

* **Watermark**: a date. Each page returns *yesterday (UTC)*; the next sync reads `lastmodifieddate >=
  TO_DATE('<watermark>', 'YYYY-MM-DD')`, a day of overlap that covers time zones and in-flight changes (re-reads
  are idempotent). Stored only after a read with no failed records. Inventory has no watermark: balances are
  a full snapshot every time.
* **Demand** first asks for the earliest invoice date among invoices modified since the watermark, then
  re-adds every day from there to today (the page token carries that first day, so a resumed run continues
  the same query). First sync and purchase orders: `demand_history_days` back (default 365, at most 1095).
* **Paging**: `limit` (at most 1000) and `offset`, with a stable `ORDER BY`; the page token is the offset.
  SuiteQL returns at most 100,000 rows per query: beyond that the connector stops with a message (narrow
  `demand_history_days`).
* **Rate limits**: NetSuite answers 429 when the account's REST concurrency limit is reached. 429 / 5xx and
  connection errors are retried up to 3 times (`Retry-After` honoured up to 60 s, else exponential backoff with
  jitter); every attempt is signed again. SuiteQL text is built from fixed strings and validated dates only.

## Push: purchase orders (optional)

`POST /integrations/{id}/push-purchase-order/{purchase_order_id}` (ADMIN, plan feature, 20/minute), same rules
as Business Central: open order, supplier and product from this integration, not yet linked, never automatic,
second push 409.

* `PUT /record/v1/purchaseOrder/eid:SCDT-<company id>-<order id>` with `entity` (vendor), `tranDate`,
  `location`, `subsidiary` (option `subsidiary_id`, required for OneWorld accounts) and one `item` line
  (`item`, `quantity`, `rate`, `expectedReceiptDate`). The **external key makes it idempotent**: repeating the
  call updates the same record, never a second one.
* NetSuite sets the status by its approval routing preference: with approval routing on, the order is created
  *Pending Approval* (the draft); without it, *Pending Receipt*. The app cannot force a draft status.
* The returned id is stored as `<transaction id>:1`, matching what the next purchase order sync produces for
  the line, so the sync updates the row.

## Limitations

* Custom segments, multiple subsidiaries (one integration per subsidiary is the way; the subsidiary option is
  only used for the push), landed cost, bin / lot detail beyond the optional lot number, and assembly BOMs
  are not read.
* Quantities are in the item's stock unit as stored on the line; units of measure are not converted.
* `inventorybalance` needs the Inventory / Locations features; accounts without them return an error for that
  entity (the others still sync).
* SuiteQL limits apply (100,000 rows per query; the account's concurrency governance).
