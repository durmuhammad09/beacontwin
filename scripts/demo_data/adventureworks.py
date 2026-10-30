"""
AdventureWorks (OLTP) -> Supply Chain Digital Twin demo dataset.

    py scripts\\demo_data\\adventureworks.py --download [raw_dir]
    py -I scripts\\demo_data\\adventureworks.py --convert <raw_dir> <out_dir> [--as-of YYYY-MM-DD]
    py scripts\\demo_data\\adventureworks.py --validate <out_dir>      (run from the repo root)

See scripts/demo_data/README_adventureworks.md for every derivation.
"""

import argparse
import re
import sys
from datetime import date
from pathlib import Path

BASE_URL = "https://raw.githubusercontent.com/microsoft/sql-server-samples/master/samples/databases/adventure-works/oltp-install-script/"
LICENSE_URL = "https://raw.githubusercontent.com/microsoft/sql-server-samples/master/license.txt"
FILES = [
    "Vendor.csv", "ProductVendor.csv", "Product.csv", "ProductSubcategory.csv", "ProductCategory.csv",
    "PurchaseOrderHeader.csv", "PurchaseOrderDetail.csv", "SalesOrderHeader.csv", "SalesOrderDetail.csv",
    "SalesTerritory.csv", "ProductInventory.csv", "Location.csv",
    "BusinessEntityAddress.csv", "Address.csv", "StateProvince.csv", "AddressType.csv",
    "instawdb.sql",
]


# ------------------------------------------------------------------ download

def download(raw_dir: Path) -> None:
    import requests

    raw_dir.mkdir(parents=True, exist_ok=True)
    for name, url in [("license.txt", LICENSE_URL)] + [(f, BASE_URL + f) for f in FILES]:
        resp = requests.get(url, timeout=120)
        resp.raise_for_status()
        (raw_dir / name).write_bytes(resp.content)
        print(f"{name:32s} {len(resp.content):>10,d} bytes")
    (raw_dir / "DOWNLOADED_ON.txt").write_text(date.today().isoformat() + "\n", encoding="ascii")


# ------------------------------------------------------------------ raw parsing

def _decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    if data[:3] == b"\xef\xbb\xbf":
        return data[3:].decode("utf-8")
    # BOM-less UTF-16LE: every second byte of ASCII text is NUL.
    if len(data) > 8 and data[1:8:2] == b"\x00\x00\x00\x00":
        return data.decode("utf-16-le")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252")


def table_columns(sql_path: Path) -> dict:
    """{table: [column names in order]} from the CREATE TABLE statements in instawdb.sql."""

    text = _decode(sql_path.read_bytes())
    tables = {}
    for m in re.finditer(r"CREATE TABLE \[\w+\]\.\[(\w+)\]\s*\((.*?)\n\)\s*ON", text, re.S | re.I):
        cols = []
        for line in m.group(2).splitlines():
            cm = re.match(r"\s*\[([^\]]+)\]\s+(.*)", line)
            if not cm:
                continue
            # Computed columns (`[LineTotal] AS ...`) ARE present in these data files, so keep them.
            cols.append(cm.group(1))
        tables[m.group(1)] = cols
    return tables


def read_table(raw_dir: Path, table: str, columns: dict):
    import pandas as pd

    cols = columns[table]
    text = _decode((raw_dir / f"{table}.csv").read_bytes())
    if "+|" in text[:20000]:
        rows = [r.strip("\r\n") for r in text.split("&|")]
        records = [r.split("+|") for r in rows if r]
    else:
        records = [r.rstrip("\r").split("\t") for r in text.split("\n") if r.strip("\r")]
    bad = [r for r in records if len(r) != len(cols)]
    if len(bad) > max(0, len(records) // 1000):
        raise ValueError(f"{table}: {len(bad)} of {len(records)} rows do not have {len(cols)} fields "
                         f"(first bad row has {len(bad[0])})")
    if bad:
        print(f"  warning: {table}: skipped {len(bad)} malformed rows")
    records = [r for r in records if len(r) == len(cols)]
    df = pd.DataFrame(records, columns=cols)
    return df.replace({"": None, "NULL": None})


# ------------------------------------------------------------------ demo network

COMPANY = "Adventure Works Cycles (demo)"

# code, name, type, country, city, lat, lon, timezone
LOCATIONS = [
    ("MAIN", "Adventure Works HQ & Central Warehouse", "WAREHOUSE", "US", "Bothell", 47.7601, -122.2054, "America/Los_Angeles"),
    ("US-EAST-DC", "US East Distribution Center", "DC", "US", "Memphis", 35.1495, -90.0490, "America/Chicago"),
    ("CA-DC", "Canada Distribution Center", "DC", "CA", "Toronto", 43.6532, -79.3832, "America/Toronto"),
    ("EU-DC", "Continental Europe Distribution Center", "DC", "DE", "Frankfurt am Main", 50.1109, 8.6821, "Europe/Berlin"),
    ("UK-DC", "UK Distribution Center", "DC", "GB", "Birmingham", 52.4862, -1.8904, "Europe/London"),
    ("AU-DC", "Australia Distribution Center", "DC", "AU", "Sydney", -33.8688, 151.2093, "Australia/Sydney"),
]

# SalesTerritory.Name -> location code. Orders without a territory go to MAIN.
TERRITORY_TO_LOCATION = {
    "Northwest": "MAIN", "Southwest": "MAIN",
    "Northeast": "US-EAST-DC", "Central": "US-EAST-DC", "Southeast": "US-EAST-DC",
    "Canada": "CA-DC",
    "France": "EU-DC", "Germany": "EU-DC",
    "United Kingdom": "UK-DC",
    "Australia": "AU-DC",
}

HISTORY_DAYS = 730
DAILY_DEMAND_WINDOW = 28       # same window the app uses (core/services.refresh_daily_demand)
STOCK_SHARE_WINDOW = 90        # days of demand used to split on-hand stock across locations
PO_REFERENCE_DAYS = 90         # purchase_orders.csv covers the last N days of PO history
PO_SPREAD_CAP_DAYS = 90        # consumption proxy: one PO is spread over at most N days
PRICE_MARKUP = 1.4
RELIABILITY_CLIP = (0.6, 0.995)
DEMAND_FILE_MAX_ITEMS = 200_000


def _num(s):
    import pandas as pd
    return pd.to_numeric(s, errors="coerce")


def _day(s):
    import pandas as pd
    return pd.to_datetime(s, errors="coerce").dt.normalize()


def _spread(total: int, days: int):
    """Split an integer quantity over `days` days, keeping the total (cumulative rounding)."""
    return [round(total * (i + 1) / days) - round(total * i / days) for i in range(days)]


def convert(raw_dir: Path, out_dir: Path, as_of: date) -> dict:
    import json
    from datetime import timedelta

    import numpy as np
    import pandas as pd

    columns = table_columns(raw_dir / "instawdb.sql")
    load = lambda t: read_table(raw_dir, t, columns)  # noqa: E731

    vendor = load("Vendor")
    pv = load("ProductVendor")
    product = load("Product")
    poh = load("PurchaseOrderHeader")
    pod = load("PurchaseOrderDetail")
    soh = load("SalesOrderHeader")
    sod = load("SalesOrderDetail")
    territory = load("SalesTerritory")
    inventory = load("ProductInventory")
    bea = load("BusinessEntityAddress")
    address = load("Address")
    state = load("StateProvince")
    issues = []

    # ---- typed frames
    for c in ["ProductID", "BusinessEntityID", "AverageLeadTime", "MinOrderQty", "MaxOrderQty"]:
        pv[c] = _num(pv[c]).astype("Int64")
    pv["StandardPrice"] = _num(pv["StandardPrice"])
    vendor["BusinessEntityID"] = _num(vendor["BusinessEntityID"]).astype("Int64")
    vendor["CreditRating"] = _num(vendor["CreditRating"])
    product["ProductID"] = _num(product["ProductID"]).astype("Int64")
    product["ListPrice"] = _num(product["ListPrice"])
    product["StandardCost"] = _num(product["StandardCost"])
    poh["PurchaseOrderID"] = _num(poh["PurchaseOrderID"]).astype("Int64")
    poh["VendorID"] = _num(poh["VendorID"]).astype("Int64")
    poh["Status"] = _num(poh["Status"])
    poh["OrderDate"] = _day(poh["OrderDate"])
    pod["PurchaseOrderID"] = _num(pod["PurchaseOrderID"]).astype("Int64")
    pod["ProductID"] = _num(pod["ProductID"]).astype("Int64")
    pod["OrderQty"] = _num(pod["OrderQty"])
    pod["ReceivedQty"] = _num(pod["ReceivedQty"])
    pod["RejectedQty"] = _num(pod["RejectedQty"])
    pod["DueDate"] = _day(pod["DueDate"])
    soh["SalesOrderID"] = _num(soh["SalesOrderID"]).astype("Int64")
    soh["OrderDate"] = _day(soh["OrderDate"])
    soh["TerritoryID"] = _num(soh["TerritoryID"]).astype("Int64")
    sod["SalesOrderID"] = _num(sod["SalesOrderID"]).astype("Int64")
    sod["ProductID"] = _num(sod["ProductID"]).astype("Int64")
    sod["OrderQty"] = _num(sod["OrderQty"])
    territory["TerritoryID"] = _num(territory["TerritoryID"]).astype("Int64")
    inventory["ProductID"] = _num(inventory["ProductID"]).astype("Int64")
    inventory["Quantity"] = _num(inventory["Quantity"])

    pv = pv.dropna(subset=["ProductID", "BusinessEntityID"])
    pv_products = set(pv["ProductID"].astype(int))

    # ---- date shift. The last COMPLETE month of AdventureWorks sales ends with the last reseller
    # (OnlineOrderFlag = 0) order batch; after it only web orders exist, so demand would look like it
    # collapsed. History ends on the first source day >= that date with the same weekday as
    # yesterday, so a whole-week shift lands it exactly on yesterday.
    yesterday = as_of - timedelta(days=1)
    reseller = soh[soh["OnlineOrderFlag"].astype(str).str.strip() == "0"]
    complete_end = reseller["OrderDate"].max().date()
    source_end = complete_end + timedelta(days=(yesterday.weekday() - complete_end.weekday()) % 7)
    shift_days = (yesterday - source_end).days
    if shift_days % 7:
        raise ValueError(f"date shift {shift_days} is not a whole number of weeks")
    shift = pd.Timedelta(days=shift_days)
    src_end = pd.Timestamp(source_end)
    src_start = src_end - pd.Timedelta(days=HISTORY_DAYS - 1)

    # ---- sales demand (true customer demand), by territory -> location
    terr = territory.assign(code=territory["Name"].map(TERRITORY_TO_LOCATION))
    if terr["code"].isna().any():
        issues.append(f"unmapped territories sent to MAIN: {sorted(terr[terr['code'].isna()]['Name'])}")
    terr["code"] = terr["code"].fillna("MAIN")
    sales = sod.merge(soh[["SalesOrderID", "OrderDate", "TerritoryID"]], on="SalesOrderID", how="inner")
    sales = sales.merge(terr[["TerritoryID", "code"]], on="TerritoryID", how="left")
    sales["code"] = sales["code"].fillna("MAIN")
    sales = sales[sales["ProductID"].isin(pv_products) & sales["OrderDate"].between(src_start, src_end)]
    sales = (sales.groupby(["ProductID", "code", "OrderDate"])["OrderQty"].sum().reset_index()
             .rename(columns={"code": "location", "OrderDate": "date", "OrderQty": "qty"}))
    sold_products = set(sales.loc[sales["qty"] > 0, "ProductID"].astype(int))

    # ---- purchase history (rejected POs, Status 3, excluded)
    po = pod.merge(poh[["PurchaseOrderID", "VendorID", "Status", "OrderDate"]], on="PurchaseOrderID", how="inner")
    po_ok = po[(po["Status"] != 3) & (po["OrderDate"] <= src_end)]

    # ---- consumption proxy for purchased components that are never sold: every PO's quantity is
    # consumed evenly from its order date until the product's next PO (capped), at MAIN.
    proxy_rows = []
    for pid, grp in po_ok[po_ok["ProductID"].isin(pv_products - sold_products)].groupby("ProductID"):
        per_day = grp.groupby("OrderDate")["OrderQty"].sum().sort_index()
        dates = list(per_day.index)
        gaps = [(b - a).days for a, b in zip(dates, dates[1:], strict=False)]
        typical = int(np.median(gaps)) if gaps else 14
        for i, (d, q) in enumerate(per_day.items()):
            n = gaps[i] if i < len(gaps) else typical
            n = max(1, min(n, PO_SPREAD_CAP_DAYS))
            for k, part in enumerate(_spread(int(q), n)):
                day = d + pd.Timedelta(days=k)
                if src_start <= day <= src_end and part:
                    proxy_rows.append((int(pid), "MAIN", day, part))
    proxy = pd.DataFrame(proxy_rows, columns=["ProductID", "location", "date", "qty"])
    proxy = proxy.groupby(["ProductID", "location", "date"])["qty"].sum().reset_index()
    proxy_products = set(proxy.loc[proxy["qty"] > 0, "ProductID"].astype(int))

    demand = pd.concat([sales, proxy], ignore_index=True)
    demand["ProductID"] = demand["ProductID"].astype(int)
    demand = demand[demand["qty"] > 0]
    selected = sorted(set(demand["ProductID"]))

    # dense daily series (zeros included): the app averages over days that HAVE rows, so gaps would
    # inflate daily demand. Each (product, location) runs from the product's first demand day.
    first_day = demand.groupby("ProductID")["date"].min()
    pairs = demand[["ProductID", "location"]].drop_duplicates()
    dense = []
    for pid, loc in pairs.itertuples(index=False):
        idx = pd.date_range(first_day[pid], src_end, freq="D")
        dense.append(pd.DataFrame({"ProductID": pid, "location": loc, "date": idx}))
    dense = pd.concat(dense, ignore_index=True)
    demand = dense.merge(demand, on=["ProductID", "location", "date"], how="left")
    demand["qty"] = demand["qty"].fillna(0).astype(int)
    demand["date"] = demand["date"] + shift

    # ---- products
    prod = product[product["ProductID"].isin(selected)].copy()
    prod["ProductID"] = prod["ProductID"].astype(int)

    # preferred vendor = most PO volume for the product among its ProductVendor vendors;
    # ties -> lower StandardPrice -> lower vendor id.
    volume = po_ok.groupby(["ProductID", "VendorID"])["OrderQty"].sum().rename("po_qty").reset_index()
    offers = pv[pv["ProductID"].isin(selected)].copy()
    offers["ProductID"] = offers["ProductID"].astype(int)
    offers = offers.merge(volume, left_on=["ProductID", "BusinessEntityID"], right_on=["ProductID", "VendorID"],
                          how="left")
    offers["po_qty"] = offers["po_qty"].fillna(0)
    offers = offers.sort_values(["ProductID", "po_qty", "StandardPrice", "BusinessEntityID"],
                                ascending=[True, False, True, True])
    offers["preferred"] = ~offers.duplicated("ProductID")

    # ---- suppliers (only vendors that offer a selected product)
    vend = vendor[vendor["BusinessEntityID"].isin(set(offers["BusinessEntityID"]))].copy()
    vend["Name"] = vend["Name"].str.strip()
    dup = vend["Name"].duplicated(keep=False)
    if dup.any():
        issues.append(f"{int(dup.sum())} vendors share a name; account number appended")
        vend.loc[dup, "Name"] = vend.loc[dup, "Name"] + " (" + vend.loc[dup, "AccountNumber"] + ")"

    # location "City, ST, CC" from the vendor's address
    bea["BusinessEntityID"] = _num(bea["BusinessEntityID"]).astype("Int64")
    bea["AddressID"] = _num(bea["AddressID"]).astype("Int64")
    bea["AddressTypeID"] = _num(bea["AddressTypeID"])
    address["AddressID"] = _num(address["AddressID"]).astype("Int64")
    address["StateProvinceID"] = _num(address["StateProvinceID"]).astype("Int64")
    state["StateProvinceID"] = _num(state["StateProvinceID"]).astype("Int64")
    addr = (bea.sort_values("AddressTypeID").drop_duplicates("BusinessEntityID")
            .merge(address[["AddressID", "City", "StateProvinceID"]], on="AddressID")
            .merge(state[["StateProvinceID", "StateProvinceCode", "CountryRegionCode"]], on="StateProvinceID"))
    addr["loc"] = (addr["City"].str.strip() + ", " + addr["StateProvinceCode"].str.strip() + ", "
                   + addr["CountryRegionCode"].str.strip())
    vend = vend.merge(addr[["BusinessEntityID", "loc"]], on="BusinessEntityID", how="left")

    lead = pv.groupby("BusinessEntityID")["AverageLeadTime"].median().rename("lead")
    q = po.groupby("VendorID")[["ReceivedQty", "RejectedQty"]].sum()
    q = (1 - q["RejectedQty"] / q["ReceivedQty"].where(q["ReceivedQty"] > 0)).rename("quality")
    vend = vend.merge(lead, left_on="BusinessEntityID", right_index=True, how="left")
    vend = vend.merge(q, left_on="BusinessEntityID", right_index=True, how="left")
    median_q = float(q.median())
    no_hist = int(vend["quality"].isna().sum())
    if no_hist:
        issues.append(f"{no_hist} suppliers have no receipts; their quality uses the median ({median_q:.3f})")
    vend["quality"] = vend["quality"].fillna(median_q)
    credit = 1 - 0.1 * (vend["CreditRating"].clip(1, 5) - 1)          # 1 -> 1.0 ... 5 -> 0.6
    vend["reliability"] = (0.7 * vend["quality"] + 0.3 * credit).clip(*RELIABILITY_CLIP).round(3)
    vend_name = dict(zip(vend["BusinessEntityID"].astype(int), vend["Name"], strict=True))
    vend_acct = dict(zip(vend["BusinessEntityID"].astype(int), vend["AccountNumber"], strict=True))

    offers["supplier"] = offers["BusinessEntityID"].astype(int).map(vend_name)
    pref = offers[offers["preferred"]].set_index("ProductID")

    # price: ListPrice; 0 -> StandardCost x 1.4; still 0 -> preferred vendor StandardPrice x 1.4
    prod["price"] = prod["ListPrice"]
    prod.loc[prod["price"] <= 0, "price"] = prod["StandardCost"] * PRICE_MARKUP
    fallback = prod["ProductID"].map(pref["StandardPrice"]) * PRICE_MARKUP
    n_fallback = int((prod["price"] <= 0).sum())
    prod.loc[prod["price"] <= 0, "price"] = fallback
    prod["price"] = prod["price"].round(2)

    end = pd.Timestamp(yesterday)
    recent = demand[demand["date"] > end - pd.Timedelta(days=DAILY_DEMAND_WINDOW)]
    net = recent.groupby(["ProductID", "date"])["qty"].sum().reset_index()
    dd = net.groupby("ProductID")["qty"].agg(["sum", "count"])
    prod["daily_demand"] = prod["ProductID"].map((dd["sum"] / dd["count"]).round(3)).fillna(0.0)
    prod["supplier"] = prod["ProductID"].map(pref["supplier"])
    prod["code"] = prod["ProductNumber"].str.strip()
    prod["Name"] = prod["Name"].str.strip()
    code_of = dict(zip(prod["ProductID"], prod["code"], strict=True))
    if not prod["code"].is_unique:
        raise ValueError("ProductNumber values are not unique among the selected products")

    # ---- stock: ProductInventory total split by each location's demand share
    onhand = inventory.groupby("ProductID")["Quantity"].sum()
    share_recent = demand[demand["date"] > end - pd.Timedelta(days=STOCK_SHARE_WINDOW)]
    share_recent = share_recent.groupby(["ProductID", "location"])["qty"].sum()
    share_all = demand.groupby(["ProductID", "location"])["qty"].sum()
    stock_rows = []
    for pid in prod["ProductID"]:
        locs = share_all.loc[pid]
        weights = share_recent.loc[pid] if pid in share_recent.index.get_level_values(0) else locs
        weights = weights.reindex(locs.index).fillna(0)
        if weights.sum() <= 0:
            weights = locs
        total = int(onhand.get(pid, 0) or 0)
        raw_split = weights / weights.sum() * total
        alloc = np.floor(raw_split).astype(int)
        for loc in (raw_split - alloc).sort_values(ascending=False).index[: total - int(alloc.sum())]:
            alloc[loc] += 1
        for loc, qty in alloc.items():
            stock_rows.append((code_of[pid], loc, int(qty), 0))

    # ---- reference POs: last N days of non-rejected PO lines, delivered to MAIN
    ref = po_ok[(po_ok["OrderDate"] > src_end - pd.Timedelta(days=PO_REFERENCE_DAYS))
                & po_ok["ProductID"].isin(selected) & po_ok["VendorID"].isin(set(vend_name))].copy()
    lt = pv.set_index(["ProductID", "BusinessEntityID"])["AverageLeadTime"]
    lag = (ref["DueDate"] - ref["OrderDate"]).dt.days
    bad_due = ref["DueDate"].isna() | (lag < 0) | (lag > 90)
    if bad_due.any():
        issues.append(f"{int(bad_due.sum())} reference PO lines had a due date before the order date or "
                      ">90 days after it; expected date = order date + AverageLeadTime")
        fix = [ref.at[i, "OrderDate"] + pd.Timedelta(days=int(lt.get((ref.at[i, "ProductID"], ref.at[i, "VendorID"]), 14)))
               for i in ref.index[bad_due]]
        ref.loc[bad_due, "DueDate"] = fix
    ref = ref.sort_values(["OrderDate", "PurchaseOrderID"])

    # ---- write CSVs
    out_dir.mkdir(parents=True, exist_ok=True)
    pay_dir = out_dir / "payloads"
    pay_dir.mkdir(exist_ok=True)
    iso = lambda s: s.dt.strftime("%Y-%m-%d")  # noqa: E731

    suppliers_df = pd.DataFrame({
        "Supplier Name": vend["Name"], "Location": vend["loc"], "Lead Time": vend["lead"].astype(float),
        "Reliability": vend["reliability"],
    }).sort_values("Supplier Name")
    products_df = pd.DataFrame({
        "Product Code": prod["code"], "Product Name": prod["Name"], "Daily Demand": prod["daily_demand"],
        "Price": prod["price"], "Supplier Name": prod["supplier"],
    }).sort_values("Product Code")
    locations_df = pd.DataFrame(LOCATIONS, columns=["Code", "Name", "Type", "Country", "City", "Latitude",
                                                     "Longitude", "Timezone"])
    offers_df = pd.DataFrame({
        "Product Code": offers["ProductID"].map(code_of),
        "Supplier Name": offers["supplier"],
        "Supplier SKU": [f"{vend_acct[int(v)]}-{code_of[p]}" for p, v in zip(offers["ProductID"], offers["BusinessEntityID"], strict=True)],
        "Unit Cost": offers["StandardPrice"].round(2),
        "Currency": "USD",
        "Lead Time": offers["AverageLeadTime"].astype(float),
        "MOQ": offers["MinOrderQty"].astype(float),
        "Order Multiple": None,
        "Preferred": np.where(offers["preferred"], "Yes", "No"),
        "Valid From": None, "Valid To": None,
    }).sort_values(["Product Code", "Supplier Name"])
    stock_df = pd.DataFrame(stock_rows, columns=["Product Code", "Location Code", "On Hand", "Reserved"])
    demand = demand.sort_values(["ProductID", "location", "date"])
    demand_df = pd.DataFrame({
        "Product Code": demand["ProductID"].map(code_of), "Location Code": demand["location"],
        "Date": iso(demand["date"]), "Quantity": demand["qty"],
    })
    po_df = pd.DataFrame({
        "Product Code": ref["ProductID"].astype(int).map(code_of),
        "Supplier Name": ref["VendorID"].astype(int).map(vend_name),
        "Location Code": "MAIN",
        "Quantity": ref["OrderQty"].astype(int),
        "Order Date": iso(ref["OrderDate"] + shift),
        "Expected Date": iso(ref["DueDate"] + shift),
    })

    files = {
        "suppliers.csv": suppliers_df, "products.csv": products_df, "locations.csv": locations_df,
        "supplier_offers.csv": offers_df, "stock_levels.csv": stock_df, "demand_history.csv": demand_df,
        "purchase_orders.csv": po_df,
    }
    for name, df in files.items():
        df.to_csv(out_dir / name, index=False, encoding="utf-8", lineterminator="\n")

    # ---- JSON payloads for the bulk endpoints
    def none(v):
        return None if v is None or (isinstance(v, float) and np.isnan(v)) else v

    def dump(name, payload):
        (pay_dir / name).write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                                    encoding="utf-8")

    for old in pay_dir.glob("*.json"):
        old.unlink()
    dump("suppliers.json", {"items": [
        {"name": r["Supplier Name"], "location": none(r["Location"]), "lead_time": float(r["Lead Time"]),
         "reliability": float(r["Reliability"])} for _, r in suppliers_df.iterrows()]})
    dump("products.json", {"items": [
        {"product_code": r["Product Code"], "name": r["Product Name"], "daily_demand": float(r["Daily Demand"]),
         "price": float(r["Price"]), "supplier_name": r["Supplier Name"]} for _, r in products_df.iterrows()]})
    dump("locations.json", {"items": [
        {"code": r.Code, "name": r.Name, "type": r.Type, "country": r.Country, "city": r.City,
         "latitude": float(r.Latitude), "longitude": float(r.Longitude), "timezone": r.Timezone}
        for r in locations_df.itertuples(index=False)]})
    dump("stock_levels.json", {"items": [
        {"product_code": p, "location_code": loc, "on_hand": float(oh), "reserved": float(rs)}
        for p, loc, oh, rs in stock_df.itertuples(index=False)]})
    dump("supplier_offers.json", {"items": [
        {"product_code": r["Product Code"], "supplier_name": r["Supplier Name"], "supplier_sku": r["Supplier SKU"],
         "unit_cost": float(r["Unit Cost"]), "currency": "USD", "lead_time_days": float(r["Lead Time"]),
         "moq": float(r["MOQ"]), "order_multiple": None, "is_preferred": r["Preferred"] == "Yes"}
        for _, r in offers_df.iterrows()]})
    items = [{"product_code": p, "location_code": loc, "date": d, "quantity": float(q)}
             for p, loc, d, q in demand_df.itertuples(index=False)]
    parts = [items[i:i + DEMAND_FILE_MAX_ITEMS] for i in range(0, len(items), DEMAND_FILE_MAX_ITEMS)]
    for i, part in enumerate(parts, 1):
        name = "demand_history.json" if len(parts) == 1 else f"demand_history_part{i}.json"
        dump(name, {"items": part, "update_daily_demand": True})

    stats = {
        "as_of": as_of.isoformat(),
        "source_complete_end": complete_end.isoformat(),
        "source_end": source_end.isoformat(),
        "shift_days": shift_days,
        "history_start": demand_df["Date"].min(), "history_end": demand_df["Date"].max(),
        "rows": {k: len(v) for k, v in files.items()},
        "products": len(products_df), "suppliers": len(suppliers_df), "locations": len(locations_df),
        "products_sales_based": len(set(selected) & sold_products),
        "products_po_proxy": len(set(selected) & proxy_products - sold_products),
        "products_with_2plus_suppliers": int((offers.groupby("ProductID").size() >= 2).sum()),
        "price_from_vendor_cost": n_fallback,
        "demand_payload_files": len(parts),
        "issues": issues,
    }
    (out_dir / "stats.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    write_source_md(raw_dir, out_dir, stats)
    return stats


def write_source_md(raw_dir: Path, out_dir: Path, stats: dict) -> None:
    downloaded = (raw_dir / "DOWNLOADED_ON.txt").read_text(encoding="ascii").strip() \
        if (raw_dir / "DOWNLOADED_ON.txt").exists() else "unknown"
    lines = [
        f"# Source: {COMPANY}", "",
        "Derived from Microsoft's AdventureWorks OLTP sample database (fictional company data).", "",
        "- Source folder: https://github.com/microsoft/sql-server-samples/tree/master/samples/databases/adventure-works/oltp-install-script",
        f"- Raw files (raw.githubusercontent.com): {BASE_URL}<Table>.csv and instawdb.sql",
        "- Files used: " + ", ".join(FILES),
        f"- License: MIT (Copyright (c) Microsoft Corporation), per the repository root {LICENSE_URL}",
        "  - MIT permits use, copy, modification, distribution, sublicensing and sale, including commercial demos,",
        "    provided the copyright and permission notice are included (copied to LICENSE_AdventureWorks.txt here).",
        f"- Downloaded: {downloaded}",
        f"- Converted: {stats['as_of']} by scripts/demo_data/adventureworks.py",
        f"- Dates shifted by +{stats['shift_days']} days (a whole number of weeks): source "
        f"{stats['source_end']} -> {stats['history_end']}.",
        "- No people are included: only vendor companies, products, territories, quantities, dates and prices.",
        "", "Derivations: see scripts/demo_data/README_adventureworks.md.", "",
    ]
    (out_dir / "SOURCE.md").write_text("\n".join(lines), encoding="utf-8")
    if (raw_dir / "license.txt").exists():
        text = _decode((raw_dir / "license.txt").read_bytes())
        (out_dir / "LICENSE_AdventureWorks.txt").write_text(text, encoding="utf-8")


# ------------------------------------------------------------------ validation (offline)

def validate(out_dir: Path) -> None:
    """Validate payloads with the app's pydantic models (api/schemas.py only) plus cross-file checks."""
    import json

    repo = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(repo))
    from api.schemas import (DemandBulk, InventoryBulk, LocationBulk, ProductBulk, SupplierBulk,
                             SupplierProductBulk)

    pay = out_dir / "payloads"
    models = {"suppliers.json": SupplierBulk, "products.json": ProductBulk, "locations.json": LocationBulk,
              "stock_levels.json": InventoryBulk, "supplier_offers.json": SupplierProductBulk}
    for p in sorted(pay.glob("demand_history*.json")):
        models[p.name] = DemandBulk
    data, problems = {}, []
    for name, model in models.items():
        path = pay / name
        size = path.stat().st_size
        if size >= 30 * 1024 * 1024:
            problems.append(f"{name} is {size / 1e6:.1f} MB (>= 30 MB)")
        payload = json.loads(path.read_text(encoding="utf-8"))
        m = model.model_validate(payload)
        data[name] = m.items
        print(f"OK {name:32s} {len(m.items):>7,d} items  {size / 1e6:6.2f} MB")

    suppliers = [s.name for s in data["suppliers.json"]]
    products = [p.product_code for p in data["products.json"]]
    locations = [loc.code for loc in data["locations.json"]]
    sup_l = {s.lower() for s in suppliers}
    if len(sup_l) != len(suppliers):
        problems.append("supplier names not unique (case-insensitive)")
    if len(set(products)) != len(products):
        problems.append("product codes not unique")
    if len(set(locations)) != len(locations) or "MAIN" not in locations:
        problems.append("location codes not unique or MAIN missing")
    for p in data["products.json"]:
        if p.supplier_name is None or p.supplier_name.lower() not in sup_l:
            problems.append(f"product {p.product_code}: unknown supplier {p.supplier_name}")
    pset, lset = set(products), set(locations)
    preferred = {}
    for o in data["supplier_offers.json"]:
        if o.product_code not in pset or o.supplier_name.lower() not in sup_l:
            problems.append(f"offer {o.product_code}/{o.supplier_name} references unknown product/supplier")
        if o.is_preferred:
            preferred[o.product_code] = preferred.get(o.product_code, 0) + 1
    if any(n != 1 for n in preferred.values()) or set(preferred) != pset:
        problems.append("not exactly one preferred offer per product")
    pref_sup = {o.product_code: o.supplier_name for o in data["supplier_offers.json"] if o.is_preferred}
    for p in data["products.json"]:
        if pref_sup.get(p.product_code) != p.supplier_name:
            problems.append(f"product {p.product_code}: supplier differs from preferred offer")
    for s in data["stock_levels.json"]:
        if s.product_code not in pset or s.location_code not in lset:
            problems.append(f"stock {s.product_code}@{s.location_code} references unknown product/location")
    seen = set()
    n_demand = 0
    for name in models:
        if not name.startswith("demand_history"):
            continue
        for d in data[name]:
            n_demand += 1
            if d.product_code not in pset or d.location_code not in lset:
                problems.append(f"demand {d.product_code}@{d.location_code} references unknown product/location")
                break
            key = (d.product_code, d.location_code, d.date)
            if key in seen:
                problems.append(f"duplicate demand row {key}")
                break
            seen.add(key)
    # negatives are rejected by the models (ge=0 / gt=0); dates are parsed as ISO dates by the models.
    import csv
    for f in ["suppliers.csv", "products.csv", "locations.csv", "supplier_offers.csv", "stock_levels.csv",
              "demand_history.csv", "purchase_orders.csv"]:
        with open(out_dir / f, encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        for r in rows:
            for k, v in r.items():
                if v and k not in ("Latitude", "Longitude") and v.startswith("-") and v[1:2].isdigit():
                    problems.append(f"{f}: negative value in {k}")
                    break
        if f == "purchase_orders.csv":
            for r in rows:
                if r["Product Code"] not in pset or r["Supplier Name"].lower() not in sup_l \
                        or r["Location Code"] not in lset:
                    problems.append("purchase_orders.csv references unknown product/supplier/location")
                    break
                date.fromisoformat(r["Order Date"])
                date.fromisoformat(r["Expected Date"])
    print(f"demand rows checked: {n_demand:,d}")
    if problems:
        print("PROBLEMS:")
        for p in problems[:50]:
            print(" -", p)
        sys.exit(1)
    print("All checks passed.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--download", nargs="?", const="demo_data/raw/adventureworks", metavar="RAW_DIR")
    ap.add_argument("--convert", nargs=2, metavar=("RAW_DIR", "OUT_DIR"))
    ap.add_argument("--as-of", default=None, help="Pretend today is this date (history ends the day before).")
    ap.add_argument("--validate", metavar="OUT_DIR")
    a = ap.parse_args()
    if not (a.download or a.convert or a.validate):
        ap.error("choose --download, --convert or --validate")
    if a.download:
        download(Path(a.download))
    if a.convert:
        as_of = date.fromisoformat(a.as_of) if a.as_of else date.today()
        stats = convert(Path(a.convert[0]), Path(a.convert[1]), as_of)
        import json
        print(json.dumps(stats, indent=2))
    if a.validate:
        validate(Path(a.validate))
