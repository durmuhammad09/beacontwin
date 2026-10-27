# Microsoft Dynamics 365 Business Central connector (`business_central`)

Reads locations, vendors, items, stock, posted sales invoices and purchase orders from **Business Central
online** and can create **draft purchase orders**. Code: `integrations/business_central.py`.

**API versions used (checked against Microsoft Learn on 2026-10-18)**

| What | Version / endpoint |
|---|---|
| Business Central API | standard **API v2.0**: `https://api.businesscentral.dynamics.com/v2.0/{environment}/api/v2.0/companies({companyId})/...` (resource pages dated 2026-08) |
| Authentication | **OAuth 2.0 client credentials** (service-to-service) from Microsoft Entra ID: `POST https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token`, scope `https://api.businesscentral.dynamics.com/.default` |
| Paging | OData v4 server-driven paging: `Prefer: odata.maxpagesize=N`, `@odata.nextLink` |
| Limits (online) | 429 when rate or connection limits are hit (per user / application: 6,000 requests per 5 minutes, 5 concurrent requests, 100 simultaneous connections, 20,000 entities per page, 8 minute request timeout); honour `Retry-After` |

On-premises installations and API v1.0 / beta are not supported.

## Set up in Microsoft (one time, by a Business Central / Entra administrator)

1. **Entra ID**: register an application (single tenant is enough). Copy the **Application (client) ID**
   and the **Directory (tenant) ID**. Under *Certificates & secrets* create a **client secret** and copy its
   value (shown once). Under *API permissions* add *Dynamics 365 Business Central* **Application
   permissions** `API.ReadWrite.All` and grant admin consent. (`API.ReadWrite.All` is the only application
   permission Microsoft offers for the APIs; the real restriction is the permission set in step 2.)
2. **Business Central**: open *Microsoft Entra Applications*, create a new card with the client ID, set the
   state to **Enabled** and assign permission sets. For read-only sync give read access to Locations, Vendors,
   Items, Item Ledger Entries, Sales Invoices and Purchase Orders; for the optional push also insert/modify on
   Purchase Header and Purchase Line. Applications cannot get `SUPER`; use least privilege.
3. Note the **environment name** (Admin center, e.g. `production`) and the **company id**: call
   `GET .../api/v2.0/companies` with the same token (or use the *Companies* page) and copy the `id` (GUID).
4. In the app (Integrations page or `POST /integrations`): type `business_central`, options `tenant_id`,
   `environment`, `company_id` (and `inventory_location`, see below), credentials `client_id`,
   `client_secret`. Use **Test connection**.

Options are validated strictly (tenant: GUID or domain name; environment: letters, digits, `_`, `-`; company:
GUID) because they become URL path segments. The client may only talk to `api.businesscentral.dynamics.com`
and `login.microsoftonline.com`; an `@odata.nextLink` pointing anywhere else (or into another company or
environment) is refused, also when it comes back from a stored cursor.

## Mapping

Source field names are the JSON property names of API v2.0. Every "our field" can be re-pointed with the
integration's `mappings` (`{entity: {our field: source property}}`).

| Our entity | BC resource | Filter | Fields (ours <- BC) |
|---|---|---|---|
| locations | `locations` | `lastModifiedDateTime ge <watermark>` | external_id <- `id`; code <- `code`; name <- `displayName` (else code); country <- `country` (only if a 2-letter code); city <- `city` |
| suppliers | `vendors` | same | external_id <- `id`; name <- `displayName`; location <- `city`. BC has no lead time or reliability: new suppliers get the framework defaults (7 days, 0.90) |
| products | `items` | `type eq 'Inventory'` and the watermark | external_id <- `id`; product_code <- `number`; name <- `displayName`; price <- `unitPrice`; unit_cost <- `unitCost` (0 is read as unknown). `base_uom` is not imported unless mapped (e.g. `baseUnitOfMeasureCode`) because BC unit codes are free text. The standard item has no vendor, so supplier_external_id is empty |
| inventory | `items` (`inventory`) | `type eq 'Inventory'`, always a full read | product <- `id`; on_hand <- `inventory`; location = the `inventory_location` option (see limitations) |
| demand | `salesInvoices` with `$expand=salesInvoiceLines` | `postingDate` window, status `Open` or `Paid` | per line (lineType `Item`): product <- `itemId`; location <- `locationId`; date <- invoice `postingDate`; quantity <- `quantity`; **added up per item, location and day** |
| purchase_orders | `purchaseOrders` with `$expand=purchaseOrderLines` | watermark | one order per Item line: external_id <- line `id`; product <- `itemId`; supplier <- `vendorId`; location <- `locationId`; quantity; unit_cost <- `directUnitCost`; currency <- `currencyCode` (empty = local currency); order_date <- `orderDate`; expected_date <- line `expectedReceiptDate`, else header `requestedReceiptDate`, else order date; status: `RECEIVED` when the order is `fullyReceived` or the line's `receivedQuantity` covers the quantity, else `OPEN` |

Ids are BC GUIDs, so renaming a code or number in BC does not create duplicates.

### Why invoices and not shipments for demand

`salesInvoices` exists in every Business Central setup, carries `postingDate`, `status` and
`lastModifiedDateTime`, and its lines carry `itemId`, `quantity` and `locationId`, so one resource gives
the whole picture (shipments would need a second resource and are empty for businesses that invoice without
shipping). The cost: demand is **invoiced** quantity, which lags shipping. Credit memos are not netted off (a returned
invoice stays in demand), and quantities are in the line's unit of measure, not converted to the base unit.
Unposted (draft / in review) and cancelled invoices are ignored.

## Incremental sync, paging, limits

* **Watermark** = the newest `lastModifiedDateTime` the connector saw; the next read uses
  `lastModifiedDateTime ge <watermark>` (inclusive, so records sharing the watermark are read again, harmlessly).
  Only stored after a read with no failed records. Cursors are cleared when mappings, options or credentials
  change.
* **Demand** is a total per day that *replaces* the stored figure, so the incremental read first asks for the
  earliest posting date among invoices changed since the watermark and then re-reads and re-adds **every
  day from there to today** (a changed line never produces a partial day). The first sync reads
  `demand_history_days` back (default 365, at most 1095).
* **Paging**: `@odata.nextLink`, 500 records per page (25 parents when lines are expanded). A run that hits its
  budget stores the next link and resumes there.
* **Rate limits**: HTTP 429 / 5xx are retried (up to 3 times, `Retry-After` honoured up to 60 s, otherwise
  exponential backoff with jitter). A 429 that outlasts the retries ends that entity with a clear message and
  the next scheduled run continues. A 401 gets one fresh token and one retry.
* **Token**: cached in memory per connector instance until two minutes before it expires; never stored,
  logged or put in an error message. Error messages carry the HTTP status and the OData error code only.

## Push: approved purchase orders as drafts (optional)

`POST /integrations/{id}/push-purchase-order/{purchase_order_id}` (ADMIN, plan feature `integrations_allowed`,
20/minute). There is no separate approval state in the app: an **open** order placed in the app is the
approved one. Never automatic.

* Needs the order's supplier and product to come from this integration (they carry the BC ids), the order to be
  `OPEN` and not yet linked. Otherwise 409 (already pushed / not open) or 422 (supplier or product not from
  this integration, no credentials).
* Creates `purchaseOrders` (`vendorId`, `orderDate`, `requestedReceiptDate`; BC creates it as a **draft**,
  status `Draft`, nothing is posted or released) and one `purchaseOrderLines` row (`lineType` Item, `itemId`,
  `quantity`, `directUnitCost`, `expectedReceiptDate`, `locationId` when the location comes from BC). If the
  line fails, the new empty header is deleted again.
* The line id becomes the order's `external_id` (and `source` the integration), so a **second push is
  refused (409)** and the next purchase order sync updates the same row.
* The currency of the order is not sent; BC uses the vendor's currency (unit cost is sent as is).
* A crash after BC accepted the order and before our database saved the link would leave an unlinked draft in
  BC; BC has no external-key upsert for purchase orders, so check the drafts if a push request died.

## Limitations

* **Stock has no per-location figure in the standard API.** `items.inventory` is the item's total over all
  locations; `itemLedgerEntries` (also read-only) carries no location code either. The total is credited to
  the one location named in the option `inventory_location` (a BC location code); sync inventory only if that
  suits you, or publish a custom API page with per-location balances and point the mappings at it.
* Lot / serial tracking is not read; lot-tracked products fail the inventory row ("needs a lot code").
* Item variants, units of measure other than the base unit, and multi-currency price lists are not handled.
* One company per integration; create several integrations for several companies.
* Vendors are not linked to items (the standard item has no vendor), and no lead times are read.
* Items of type Service / Non-Inventory are not imported.
