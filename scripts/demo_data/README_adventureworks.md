# AdventureWorks demo dataset: "Adventure Works Cycles (demo)"

`adventureworks.py` turns Microsoft's AdventureWorks OLTP sample data into import-ready CSVs and
bulk-API JSON payloads for one demo company.

## Source and license

- Data: https://github.com/microsoft/sql-server-samples/tree/master/samples/databases/adventure-works/oltp-install-script
  (raw files from `raw.githubusercontent.com`; the table layouts come from `instawdb.sql`).
- License: MIT, Copyright (c) Microsoft Corporation (`license.txt` at the repository root). MIT allows
  commercial use, including demos. Keep the notice: the converter copies it to
  `demo_data/adventureworks/LICENSE_AdventureWorks.txt`.
- AdventureWorks is a fictional company. The output has no people in it, only vendor companies, products,
  regions, quantities, dates and prices.

## Regenerate

From the repo root:

```powershell
py scripts\demo_data\adventureworks.py --download                      # -> demo_data\raw\adventureworks\
py -I scripts\demo_data\adventureworks.py --convert demo_data\raw\adventureworks demo_data\adventureworks
py scripts\demo_data\adventureworks.py --validate demo_data\adventureworks
```

- `--convert` reads only the downloaded data. Run it with `py -I` because the downloads are untrusted.
  `--as-of YYYY-MM-DD` treats that date as "today", so the history ends the day before. By default the
  history ends yesterday.
- `--validate` imports only `api/schemas.py`. It does not touch the database or start the API. It checks
  every payload with the app's pydantic models and also checks:
  - each JSON file is under 30 MB;
  - product codes, supplier names and location codes are unique;
  - every reference between files points to something that exists;
  - each product has exactly one preferred offer, from the product's own supplier;
  - there are no duplicate or negative values;
  - every date is ISO formatted.

The `demo_data/` folder is gitignored. Both the downloads and the outputs are rebuilt by the commands above.

## Raw file format

The files are UTF-8, with no header row. Most of them are tab-separated with one row per line.
`BusinessEntityAddress.csv` uses `+|` between fields and `&|` at the end of each row. The reader handles
all of these:

- it detects the encoding (UTF-16 with or without a BOM, UTF-8, falling back to cp1252);
- it detects the delimiter;
- it takes the column order from the `CREATE TABLE` statements in `instawdb.sql`.

The data files include computed columns such as `LineTotal`, `TotalDue` and `SalesOrderNumber`, so those
columns are kept when reading.

## Outputs (`demo_data/adventureworks/`)

| File | Rows come from |
|---|---|
| suppliers.csv | Vendors that offer at least one selected product |
| products.csv | Purchased products (they have ProductVendor rows) with demand in the 730-day window |
| locations.csv | 6 sites built from SalesTerritory |
| supplier_offers.csv | ProductVendor rows for the selected products |
| stock_levels.csv | ProductInventory, split across locations |
| demand_history.csv | Daily demand per product and location |
| purchase_orders.csv | Reference only (there is no bulk endpoint for it): the last 90 days of POs |
| payloads/*.json | `{"items": [...]}` bodies for the `/…/bulk` endpoints. Demand is split into files of 200,000 items or fewer |
| SOURCE.md, stats.json | Where the data came from, row counts, the date shift and any data-quality notes |

Import order: locations, then suppliers, products, supplier offers, stock levels, and finally demand history.

## Derivations

### Date shift

- **Where the history ends.** AdventureWorks reseller orders (`OnlineOrderFlag = 0`) come in one batch at
  the end of each month. After the last batch (2025-04-30) only web orders exist, so demand would look like
  it collapsed. The history therefore ends on the first source day on or after that date that falls on the
  same weekday as yesterday (2025-05-01 for a 2026-10-16 run).
- **How dates move.** Every date is shifted by the same whole number of weeks, so weekdays stay the same and
  the last day becomes yesterday. A 2026-10-16 run shifts by 532 days.
- **How much is kept.** Only the last 730 days are kept.
- **Purchase orders.** Reference POs use the same shift. Order dates are never later than yesterday.
  Expected dates can be in the future, which gives open POs.

### Locations

Codes, cities and timezones (each site uses a real city's coordinates):

| Code | Type | City | Timezone | SalesTerritory regions served |
|---|---|---|---|---|
| MAIN | WAREHOUSE | Bothell, WA, US (Adventure Works HQ) | America/Los_Angeles | Northwest, Southwest; also all component consumption |
| US-EAST-DC | DC | Memphis, US | America/Chicago | Northeast, Central, Southeast |
| CA-DC | DC | Toronto | America/Toronto | Canada |
| EU-DC | DC | Frankfurt am Main, DE | Europe/Berlin | France, Germany |
| UK-DC | DC | Birmingham, GB | Europe/London | United Kingdom |
| AU-DC | DC | Sydney | Australia/Sydney | Australia |

Orders without a territory go to MAIN.

### Suppliers (Vendor)

- **Name.** The vendor name. Duplicate names would get the account number appended; there are none.
- **Location.** "City, State, Country" from the vendor's address (`BusinessEntityAddress` → `Address` →
  `StateProvince`). Street lines are not used.
- **Lead time.** The median `AverageLeadTime`, in days, across all of the vendor's ProductVendor rows.
- **Reliability.**
  - Formula: `0.7 × quality + 0.3 × credit`, clipped to [0.6, 0.995] and rounded to 3 decimals.
  - Quality: `quality = 1 − ΣRejectedQty / ΣReceivedQty` over all of the vendor's PO lines.
  - Credit: `credit = 1 − 0.1 × (CreditRating − 1)`, so rating 1 (best) gives 1.0 and rating 5 (worst)
    gives 0.6.
  - Vendors with no receipts get the median quality instead.
  - The upper clip stops perfect vendors from showing 100%. The lower clip keeps the demo plausible.

### Supplier offers (ProductVendor)

| Column | Value |
|---|---|
| Unit Cost | `StandardPrice` (USD, 2 decimals) |
| Lead Time | `AverageLeadTime` |
| MOQ | `MinOrderQty` |
| Order Multiple | Blank. The data does not define a pack size; `MaxOrderQty` has no matching field |
| Supplier SKU | `<Vendor AccountNumber>-<ProductNumber>` |
| Valid From / Valid To | Blank |
| Preferred | The vendor with the largest total PO `OrderQty` for that product, counting only vendors listed in ProductVendor and leaving out rejected POs (Status 3). Ties go to the lower `StandardPrice`, then the lower vendor id. There is exactly one preferred offer per product |

### Products

- **Which products.** Products that have ProductVendor rows (all of them are purchased, `MakeFlag = 0`) and
  at least one unit of demand in the 730-day window.
- **Product Code.** `ProductNumber`.
- **Supplier Name.** The preferred vendor.
- **Price.**
  - `ListPrice`.
  - If that is 0, `StandardCost × 1.4`.
  - If that is also 0, the preferred vendor's `StandardPrice × 1.4`. This applies to all 182 purchased
    components (nuts, washers, tubes, metal stock), which have neither a list price nor a standard cost
    in AdventureWorks.
- **Daily Demand.** The total network demand over the last 28 days divided by the number of days that have
  data (28, or fewer for very new products). This is the same rule the app uses when it recalculates daily
  demand.

### Demand history

There are two signals:

1. **Sales (true demand).** About 74 products: accessories, helmets, tyres, bottles, clothing.
   - Built from `SalesOrderDetail.OrderQty`, joined to `SalesOrderHeader`. The header's `OrderDate` is the
     date and its `TerritoryID` gives the location.
   - Quantities are summed per day.
   - Reseller orders arrive in end-of-month batches, so these series have monthly B2B spikes on top of
     daily web orders.
2. **Consumption proxy.** About 189 purchased components that are never sold directly.
   - Built from `PurchaseOrderDetail.OrderQty`, leaving out rejected POs.
   - Each PO's quantity is spread evenly, in whole units, from its order date to the product's next PO
     date. The spread is capped at 90 days. The last PO uses the product's median gap between POs.
   - All of this demand is booked at MAIN, where the bikes are assembled.
   - This is a proxy for factory consumption, not customer demand.

Each (product, location) series is **dense**: it has a row for every day from the product's first demand
day to yesterday, with zeros filled in. The app averages over the days that have rows, so gaps would
inflate daily demand and its standard deviation.

### Stock levels

- **On Hand.** For each product, `ProductInventory.Quantity` is summed over all AdventureWorks bins. The
  total is split across the locations where the product has demand, in proportion to each location's demand
  in the last 90 days. If there was no demand in the last 90 days, the whole history is used instead.
  Integer units are kept by giving leftover units to the largest remainders.
- **Reserved.** 0.

### Purchase orders (reference)

- **Which lines.** Non-rejected PO lines ordered in the last 90 source days, for selected products.
- **Location Code.** Always MAIN.
- **Quantity.** `OrderQty`.
- **Expected Date.** `DueDate`. When `DueDate` is before the order date or more than 90 days after it
  (2 lines), it is replaced with order date + `AverageLeadTime`.

## Known data-quality notes

- AdventureWorks PO volume jumps about 10× from August 2024 in the source (October 2025 after the shift).
  Component demand therefore steps up during the window, and about 64 components only start then.
- Sales of purchased products also grow over the source years. That trend is real in the data.
- A few vendor addresses have unusual city/state pairs, for example "West Covina, ID". They are kept as they
  are because this is fictional data.
- Some products have zero demand in the last 28 days, so their daily demand is 0. A few products have no
  ProductInventory rows, so their stock is 0.
- Component prices are derived from vendor cost and are not real list prices.
