"""
Data management: products, suppliers, supplier offers, locations, stock,
purchase orders and file import.
"""

import io
import re
from datetime import date, timedelta

import pandas as pd
import streamlit as st

from core.units import UNITS
from dashboard import api
from dashboard.components import load, load_all, location_params, product_options, require_admin_notice


UNIT_CODES = sorted(UNITS)

REASONS = ["DAMAGE", "LOSS", "THEFT", "FOUND", "CORRECTION", "RETURN", "SAMPLE", "EXPIRY", "OPENING", "OTHER"]
MOVEMENT_TYPES = ["RECEIPT", "SHIPMENT", "ADJUSTMENT", "TRANSFER_OUT", "TRANSFER_IN", "COUNT"]


# ============================================================
# COLUMN DETECTION FOR IMPORTS
# ============================================================

FIELD_ALIASES = {
    "Suppliers": {
        "name": {"name", "supplier name", "supplier", "vendor", "vendor name"},
        "location": {"location", "city", "address", "supplier location", "country"},
        "lead_time": {"lead time", "lead time days", "delivery time", "delivery days", "leadtime"},
        "reliability": {"reliability", "reliability score", "on time rate", "otif", "supplier reliability"},
    },
    "Products": {
        "product_code": {"product code", "sku", "code", "item code", "item number", "item no", "part number"},
        "name": {"product name", "product", "name", "item", "item name", "description"},
        "inventory": {"inventory", "stock", "on hand", "quantity", "stock level", "qty on hand"},
        "daily_demand": {"daily demand", "demand", "avg daily demand", "average daily demand", "daily usage"},
        "base_uom": {"base uom", "uom", "unit", "unit of measure", "base unit"},
        "price": {"price", "unit price", "selling price", "sales price", "list price"},
        "price_currency": {"price currency", "currency", "sales currency"},
        "unit_cost": {"unit cost", "cost", "standard cost", "cost price"},
        "cost_currency": {"cost currency", "purchase currency"},
        "supplier_name": {"supplier name", "supplier", "vendor", "vendor name"},
        "supplier_id": {"supplier id", "vendor id"},
        "track_lots": {"track lots", "lot tracked", "lot tracking", "batch tracked", "track batches"},
        "shelf_life_days": {"shelf life", "shelf life days", "shelf life (days)"},
        "product_type": {"product type", "type", "item type", "make or buy"},
        "country_of_origin": {"country of origin", "origin country", "origin", "coo", "made in"},
        "hs_code": {"hs code", "hs", "hts", "hts code", "tariff code", "commodity code"},
        "category": {"category", "product category", "spend category", "commodity group", "material group"},
        "weight_kg": {"weight kg", "weight", "unit weight", "weight per unit", "weight (kg)", "net weight"},
    },
    "Demand history": {
        "product_code": {"product code", "sku", "code", "item code", "item number"},
        "location_code": {"location code", "location", "site", "site code", "warehouse", "store"},
        "date": {"date", "day", "order date", "sales date"},
        "quantity": {"quantity", "qty", "demand", "units", "units sold", "sales"},
    },
    "Locations": {
        "code": {"code", "location code", "site code", "warehouse code", "store code"},
        "name": {"name", "location name", "site name", "warehouse", "store", "location"},
        "type": {"type", "location type", "site type"},
        "country": {"country", "country code"},
        "city": {"city", "town"},
        "latitude": {"latitude", "lat"},
        "longitude": {"longitude", "lon", "lng", "long"},
        "timezone": {"timezone", "time zone", "tz"},
    },
    "Stock levels": {
        "product_code": {"product code", "sku", "code", "item code", "item number"},
        "location_code": {"location code", "location", "site", "site code", "warehouse", "store"},
        "on_hand": {"on hand", "stock", "inventory", "quantity", "qty on hand", "qty"},
        "reserved": {"reserved", "allocated", "committed"},
        "safety_stock_override": {"safety stock", "safety stock override", "min stock", "minimum stock"},
        "lot_code": {"lot", "lot code", "lot number", "batch", "batch code", "batch number"},
        "expiry_date": {"expiry", "expiry date", "expires", "expiration date", "best before", "use by"},
    },
    "Supplier offers": {
        "product_code": {"product code", "sku", "code", "item code", "item number", "our sku"},
        "supplier_name": {"supplier name", "supplier", "vendor", "vendor name"},
        "supplier_sku": {"supplier sku", "vendor sku", "supplier part number", "vendor part number", "mpn"},
        "purchase_uom": {"purchase uom", "purchase unit", "order unit", "uom", "unit"},
        "uom_factor": {"uom factor", "conversion factor", "conversion", "units per pack", "pack size",
                       "case size", "case pack", "each per case"},
        "unit_cost": {"unit cost", "cost", "purchase price", "buy price", "unit price", "price"},
        "currency": {"currency", "ccy", "currency code"},
        "lead_time_days": {"lead time", "lead time days", "delivery days", "leadtime"},
        "moq": {"moq", "minimum order", "minimum order quantity", "min order qty", "min qty"},
        "order_multiple": {"order multiple", "multiple", "lot size"},
        "is_preferred": {"preferred", "is preferred", "preferred supplier", "primary"},
        "valid_from": {"valid from", "start date", "from", "effective from"},
        "valid_to": {"valid to", "end date", "to", "valid until", "expires"},
        "country_of_origin": {"country of origin", "origin country", "origin", "coo", "made in"},
        "hs_code": {"hs code", "hs", "hts", "hts code", "tariff code", "commodity code"},
        "freight_per_unit": {"freight", "freight per unit", "freight cost", "shipping", "shipping cost"},
        "insurance_percent": {"insurance", "insurance %", "insurance percent", "insurance rate"},
        "other_fees_per_unit": {"other fees", "other fees per unit", "fees", "handling", "handling fees", "other costs"},
    },
    "BOMs": {
        "parent_code": {"parent code", "parent", "parent sku", "finished good", "assembly", "product code", "product"},
        "component_code": {"component code", "component", "component sku", "part", "part number", "material"},
        "quantity_per": {"quantity per", "qty per", "quantity", "qty", "usage", "quantity per unit"},
        "scrap_rate": {"scrap rate", "scrap", "scrap %", "waste", "yield loss"},
        "valid_from": {"valid from", "start date", "from", "effective from"},
        "valid_to": {"valid to", "end date", "to", "valid until"},
    },
    "Duty rates": {
        "hs_code_prefix": {"hs code prefix", "hs prefix", "hs code", "hs", "tariff code", "commodity code"},
        "origin_country": {"origin country", "origin", "country of origin", "from"},
        "destination_country": {"destination country", "destination", "import country", "to"},
        "rate_percent": {"rate percent", "rate", "duty rate", "duty", "rate %", "duty %"},
        "effective_from": {"effective from", "valid from", "start date"},
        "effective_to": {"effective to", "valid to", "end date"},
        "note": {"note", "notes", "comment", "description"},
    },
    "Emission factors": {
        "kind": {"kind", "type", "factor type", "factor kind"},
        "category": {"category", "spend category", "product category", "commodity", "sector"},
        "mode": {"mode", "transport mode"},
        "country": {"country", "supplier country"},
        "currency": {"currency", "ccy", "currency code"},
        "factor_year": {"factor year", "year", "price year"},
        "value": {"value", "factor", "emission factor", "kgco2e"},
        "unit": {"unit", "factor unit"},
        "source": {"source", "license", "licence", "provider"},
        "notes": {"notes", "note", "comment"},
        "valid_from": {"valid from", "start date", "from", "effective from"},
        "valid_to": {"valid to", "end date", "to", "valid until"},
    },
    "Supplier lanes": {
        "supplier_name": {"supplier name", "supplier", "vendor", "vendor name"},
        "location_code": {"location code", "location", "site", "warehouse", "destination", "receiving location"},
        "mode": {"mode", "transport mode"},
        "distance_km": {"distance km", "distance", "km", "distance (km)"},
        "notes": {"notes", "note", "comment"},
    },
}

REQUIRED = {
    "Suppliers": ["name", "lead_time", "reliability"],
    "Products": ["product_code", "name", "inventory", "daily_demand", "price"],
    "Demand history": ["product_code", "date", "quantity"],
    "Locations": ["code", "name"],
    "Stock levels": ["product_code", "location_code", "on_hand"],
    "Supplier offers": ["product_code", "supplier_name"],
    "BOMs": ["parent_code", "component_code", "quantity_per"],
    "Duty rates": ["hs_code_prefix", "origin_country", "destination_country", "rate_percent"],
    "Emission factors": ["kind", "value"],
    "Supplier lanes": ["supplier_name", "location_code", "mode"],
}

NUMERIC = {
    "Suppliers": ["lead_time", "reliability"],
    "Products": ["inventory", "daily_demand", "price", "unit_cost", "supplier_id", "shelf_life_days", "weight_kg"],
    "Demand history": ["quantity"],
    "Locations": ["latitude", "longitude"],
    "Stock levels": ["on_hand", "reserved", "safety_stock_override"],
    "Supplier offers": [
        "unit_cost", "lead_time_days", "moq", "order_multiple", "uom_factor", "freight_per_unit", "insurance_percent",
        "other_fees_per_unit",
    ],
    "BOMs": ["quantity_per", "scrap_rate"],
    "Duty rates": ["rate_percent"],
    "Emission factors": ["value", "factor_year"],
    "Supplier lanes": ["distance_km"],
}

# Codes sent upper-case (currencies, units, location types).
UPPER_FIELDS = {
    "type", "currency", "price_currency", "cost_currency", "base_uom", "purchase_uom", "product_type",
    "country_of_origin", "origin_country", "destination_country", "kind", "mode",
}

DATE_FIELDS = {"date", "valid_from", "valid_to", "expiry_date", "effective_from", "effective_to"}

# HS codes are read as text so "8501.10" keeps its trailing zero.
TEXT_COLUMNS = {"hs code", "hs", "hts", "hts code", "hs code prefix", "hs prefix", "tariff code", "commodity code"}

TEXT_FIELDS = {
    "product_code", "name", "location", "supplier_name", "location_code",
    "code", "type", "country", "city", "timezone", "supplier_sku", "currency",
    "price_currency", "cost_currency", "base_uom", "purchase_uom", "lot_code",
    "product_type", "parent_code", "component_code", "country_of_origin", "hs_code", "hs_code_prefix",
    "origin_country", "destination_country", "note", "category", "kind", "mode", "unit", "source", "notes",
}

# yes/no columns: blank keeps the current value.
BOOL_FIELDS = ("is_preferred", "track_lots")

TRUE_WORDS = {"true", "yes", "y", "1", "x", "preferred", "primary"}

LOT_HELP = (
    "For perishables (food, pharma): stock is held in lots with expiry dates. Stock coming in names its lot, "
    "shipments take the earliest-expiring lot first, and expired lots are left out of planning."
)
FALSE_WORDS = {"false", "no", "n", "0", ""}

PRODUCT_TYPES = ["RAW", "COMPONENT", "FINISHED", "RESALE"]
PRODUCT_TYPE_HELP = (
    "RAW material, COMPONENT (part or sub-assembly), FINISHED good or RESALE (bought and sold as is). "
    "FINISHED and COMPONENT products can have a bill of materials (page Bill of Materials)."
)

ENDPOINTS = {
    "Suppliers": "/suppliers/bulk",
    "Products": "/products/bulk",
    "Demand history": "/demand-history/bulk",
    "Locations": "/locations/bulk",
    "Stock levels": "/inventory-levels/bulk",
    "Supplier offers": "/supplier-products/bulk",
    "BOMs": "/boms/bulk",
    "Duty rates": "/duty-rates/bulk",
    "Emission factors": "/emission-factors/bulk",
    "Supplier lanes": "/supplier-lanes/bulk",
}

IMPORT_HELP = {
    "Suppliers": "`Supplier Name`, `Location`, `Lead Time` (days), `Reliability` (0–1 or %). "
    "Existing suppliers with the same name are updated.",
    "Products": "`Product Code`, `Product Name`, `Inventory`, `Daily Demand`, `Price`, "
    "`Supplier Name` (or `Supplier ID`), and optionally `Unit` (base unit of measure, e.g. EA, KG, CS; "
    "default EA), `Currency` (of the price), `Unit Cost` and `Cost Currency` (3-letter ISO codes, default "
    "the base currency). Unknown currency or unit codes are reported by row and nothing is imported. "
    "Existing products with the same code are updated; optional columns not in the file keep their values. "
    "`Inventory` is deprecated: it goes to the default location and is refused for products "
    "stocked at several locations — use a Stock levels import for those. "
    "Duty: `Country of Origin` (2-letter ISO) and `HS Code` (4 to 10 digits; keep the column as text so 8501.10 "
    "stays 8501.10). "
    "Perishables: `Track Lots` (yes/no) and `Shelf Life` (days); lot-tracked products get their stock "
    "per lot, so leave their `Inventory` empty or 0 and import stock levels with a lot code. "
    "Manufacturers: `Product Type` (RAW, COMPONENT, FINISHED or RESALE; empty keeps the current type, "
    "new products default to RESALE). Only FINISHED and COMPONENT products can have a bill of materials. "
    "ESG: `Category` (selects the spend-based emission factor) and `Weight` (kg per base unit; leave empty for "
    "products counted in a mass unit such as KG or T).",
    "Demand history": "One row per product per location per day: `Product Code`, `Location Code` "
    "(optional — default location), `Date`, `Quantity`. Existing values for the same day and location "
    "are replaced, and each product's network daily demand is recalculated from its last 28 days.",
    "Locations": "`Code`, `Name`, `Type` (WAREHOUSE / DC / STORE / FACTORY), `Country` (2-letter ISO), "
    "`City`, `Latitude`, `Longitude`, `Timezone` (e.g. America/Toronto). Existing codes are updated.",
    "Stock levels": "A stock count: `Product Code`, `Location Code`, `On Hand`, `Reserved` (optional), "
    "`Safety Stock` (optional override). One row per product per location; existing rows are updated. "
    "Every on-hand change is recorded in the inventory ledger as a COUNT with reason CORRECTION. "
    "Lot-tracked products: one row per lot with `Lot` (lot code) and optionally `Expiry` (for a new lot; "
    "default from the shelf life); `On Hand` is then that lot's quantity at the location.",
    "Supplier offers": "Who sells what: `Product Code`, `Supplier Name`, and optionally `Supplier SKU`, "
    "`Purchase Unit` (e.g. CS) with `Pack Size` (base units per purchase unit, e.g. 12), "
    "`Unit Cost` (per purchase unit), `Currency` (3-letter ISO, default = base currency), `Lead Time` "
    "(days, overrides the supplier's default for this product), `MOQ` and `Order Multiple` (in purchase "
    "units), `Preferred` (yes/no), `Valid From`, "
    "`Valid To`. An offer is matched by product, supplier and `Valid From`; matching offers are updated "
    "and only the columns in the file change. Validity periods for the same product and supplier must "
    "not overlap. `Preferred = yes` makes that supplier the product's preferred supplier. Landed cost: "
    "`Freight` and `Other Fees` (per purchase unit, in the offer currency), `Insurance` (% of unit cost + freight), "
    "`Country of Origin` and `HS Code` (override the product's).",
    "BOMs": "Bills of materials, one row per component: `Parent Code` (a FINISHED or COMPONENT product), "
    "`Component Code`, `Quantity Per` (component base units per ONE parent unit), and optionally `Scrap Rate` "
    "(0 to below 1, e.g. 0.02; gross = quantity / (1 - scrap)), `Valid From`, `Valid To`. A row with the same "
    "parent, component and `Valid From` as an existing line updates it. Cycles (a product needing itself through "
    "any level), more than 20 levels and overlapping validity periods for the same parent and component are "
    "refused by row, and nothing is imported.",
    "Duty rates": "Import duty, in percent of the customs value: `HS Code Prefix` (2 to 10 digits; the longest "
    "matching prefix wins), `Origin Country` and `Destination Country` (2-letter ISO), `Rate Percent`, and optionally "
    "`Effective From`, `Effective To` and `Note`. A row with the same prefix, origin, destination and start date updates "
    "the rate. Periods for the same prefix, origin and destination must not overlap. No rates are built in. "
    "See also the page Landed Cost & Tariffs.",
    "Emission factors": "Import only factors you are licensed to use; none are built in. `Kind` (SPEND or TRANSPORT), `Value` "
    "(kgCO2e per currency unit, or per tonne-km), and for SPEND `Category` (the product category it applies to) and "
    "`Currency` (of the factor), for TRANSPORT `Mode` (ROAD, RAIL, SEA, AIR). Optionally `Country` (supplier country; "
    "empty = any), `Factor Year`, `Unit` (kgCO2e or gCO2e per currency unit / tkm; grams are converted), `Source` "
    "(e.g. Customer licensed: name), `Notes`, `Valid From`, `Valid To`. A row with the same kind, category or mode, "
    "country and start date updates the factor. Periods for the same category or mode and country must not overlap. "
    "See also the page ESG & Emissions.",
    "Supplier lanes": "How goods travel from a supplier to a receiving location: `Supplier Name`, `Location Code`, `Mode` "
    "(ROAD, RAIL, SEA, AIR) and optionally `Distance Km` (empty = great-circle distance between the coordinates x the "
    "detour factor) and `Notes`. An existing supplier and location pair is updated. Set product `Category` and `Weight` "
    "(kg per base unit) in the Products import. See also the page ESG & Emissions.",
}


def _normalize(value) -> str:
    value = re.sub(r"[_\-/]+", " ", str(value).strip().lower())
    return re.sub(r"\s+", " ", value)


def detect_mapping(columns, aliases) -> dict:
    mapping, used = {}, set()

    for field, names in aliases.items():
        match = next(
            (c for c in columns if c not in used and _normalize(c) in names),
            None,
        )
        mapping[field] = match

        if match:
            used.add(match)

    return mapping


def read_file(uploaded) -> pd.DataFrame:
    data = uploaded.getvalue()
    name = uploaded.name.lower()

    if name.endswith(".csv"):
        header = pd.read_csv(io.BytesIO(data), nrows=0).columns
        df = pd.read_csv(io.BytesIO(data), dtype={c: str for c in header if _normalize(c) in TEXT_COLUMNS})
    elif name.endswith((".xlsx", ".xls")):
        header = pd.read_excel(io.BytesIO(data), nrows=0).columns
        df = pd.read_excel(io.BytesIO(data), dtype={c: str for c in header if _normalize(c) in TEXT_COLUMNS})
    else:
        raise ValueError("Upload a CSV or Excel file.")

    df = df.dropna(how="all")
    df.columns = [re.sub(r"\s+", " ", str(c)).strip() for c in df.columns]
    return df


def _number(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series.astype(str).str.replace(",", "").str.replace("%", "").str.strip(), errors="coerce")


# ============================================================
# PRODUCTS TAB
# ============================================================

def _products_tab(can_edit: bool):
    products = load_all("/products")
    suppliers = load_all("/suppliers") or []

    if products is None:
        return

    supplier_names = {s["id"]: s["name"] for s in suppliers}
    search = st.text_input("Search products", key="dm_product_search")

    df = pd.DataFrame(products)

    if df.empty:
        st.info("No products yet.")
    else:
        df["supplier"] = df["supplier_id"].map(supplier_names)
        df["type"] = df["product_type"] if "product_type" in df else "RESALE"
        df["lots"] = [
            ("✅" + (f" {int(days)} d" if pd.notna(days) else "")) if tracked else ""
            for tracked, days in zip(df["track_lots"], df["shelf_life_days"], strict=True)
        ]

        if search:
            needle = search.lower()
            df = df[
                df["name"].str.lower().str.contains(needle, regex=False)
                | df["product_code"].str.lower().str.contains(needle, regex=False)
            ]

        st.caption(f"{len(df):,} of {len(products):,} products · quantities in each product's base unit")
        st.dataframe(
            df[[
                "id", "product_code", "name", "base_uom", "inventory", "daily_demand",
                "price", "price_currency", "unit_cost", "cost_currency", "supplier", "lots", "type",
            ]].rename(columns={
                "product_code": "Code", "name": "Product", "base_uom": "Unit", "inventory": "Stock",
                "daily_demand": "Daily Demand", "price": "Price", "price_currency": "Price Ccy",
                "unit_cost": "Unit Cost", "cost_currency": "Cost Ccy", "supplier": "Preferred Supplier",
                "lots": "Lots / Shelf Life", "type": "Type",
            }),
            width="stretch",
            hide_index=True,
            height=380,
        )

    if not can_edit:
        return

    supplier_choices = {"— none —": None, **{f"{s['name']} (#{s['id']})": s["id"] for s in suppliers}}

    with st.expander("➕ Add product"):
        with st.form("add_product", clear_on_submit=True):
            c1, c2 = st.columns(2)
            code = c1.text_input("Product code *")
            name = c2.text_input("Product name *")
            c3, c4, c5 = st.columns(3)
            inventory = c3.number_input(
                "Opening stock (default location)", min_value=0.0, step=1.0,
                help="Stock at other locations is set in Stock Levels.",
            )
            demand = c4.number_input("Daily demand", min_value=0.0, step=1.0)
            price = c5.text_input("Selling price per unit", value="0")
            c6, c7, c8, c9 = st.columns(4)
            base_uom = c6.selectbox("Base unit", UNIT_CODES, index=UNIT_CODES.index("EA"),
                                    help="Stock, demand and orders are counted in this unit. It cannot change later.")
            unit_cost = c7.text_input("Unit cost (blank = from supplier)", value="")
            price_ccy = c8.text_input("Price currency", value="", max_chars=3, help="Blank = base currency.")
            cost_ccy = c9.text_input("Cost currency", value="", max_chars=3, help="Blank = base currency.")
            supplier = st.selectbox("Supplier", list(supplier_choices.keys()))
            c10, c11 = st.columns(2)
            track = c10.checkbox("Track lots and expiry dates", help=LOT_HELP)
            shelf = c11.number_input("Shelf life (days, 0 = none)", min_value=0, max_value=36500, step=1)
            product_type = st.selectbox("Product type", PRODUCT_TYPES, index=PRODUCT_TYPES.index("RESALE"),
                                        help=PRODUCT_TYPE_HELP)

            if st.form_submit_button("Add product", type="primary"):
                try:
                    api.post(
                        "/products",
                        {
                            "product_code": code,
                            "name": name,
                            "base_uom": base_uom,
                            "inventory": inventory,
                            "daily_demand": demand,
                            "price": price.strip() or "0",
                            "price_currency": price_ccy.strip().upper() or None,
                            "unit_cost": unit_cost.strip() or None,
                            "cost_currency": cost_ccy.strip().upper() or None,
                            "supplier_id": supplier_choices[supplier],
                            "track_lots": track,
                            "shelf_life_days": int(shelf) or None,
                            "product_type": product_type,
                        },
                    )
                    st.success(f"Added {name}.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)

    if not products:
        return

    with st.expander("✏️ Edit or delete a product"):
        options = product_options()
        label = st.selectbox("Product", list(options.keys()), key="dm_edit_product")
        product = next(p for p in products if p["id"] == options[label])

        with st.form("edit_product"):
            c1, c2 = st.columns(2)
            code = c1.text_input("Product code", value=product["product_code"])
            name = c2.text_input("Product name", value=product["name"])
            c3, c4, c5 = st.columns(3)
            c3.number_input(
                "Total stock (all locations)", value=float(product["inventory"]), disabled=True,
                help="Read-only network total. Change stock per location in the Stock Levels tab.",
            )
            demand = c4.number_input("Daily demand", min_value=0.0, value=float(product["daily_demand"]))
            price = c5.text_input(f"Selling price ({product['price_currency']})", value=f"{product['price']:g}")
            c6, c7, c8, c9 = st.columns(4)
            base_uom = c6.selectbox(
                "Base unit", UNIT_CODES, index=UNIT_CODES.index(product["base_uom"]) if product["base_uom"] in UNIT_CODES else 0,
                help="Can only change while the product has no stock, demand or orders.",
            )
            unit_cost = c7.text_input(
                "Unit cost (blank = from supplier)",
                value="" if product.get("unit_cost") is None else f"{product['unit_cost']:g}",
            )
            price_ccy = c8.text_input("Price currency", value=product["price_currency"], max_chars=3)
            cost_ccy = c9.text_input("Cost currency", value=product["cost_currency"], max_chars=3)

            labels = list(supplier_choices.keys())
            current = next((k for k, v in supplier_choices.items() if v == product["supplier_id"]), labels[0])
            supplier = st.selectbox("Supplier", labels, index=labels.index(current))
            c10, c11 = st.columns(2)
            track = c10.checkbox("Track lots and expiry dates", value=bool(product.get("track_lots")), help=LOT_HELP)
            shelf = c11.number_input(
                "Shelf life (days, 0 = none)", min_value=0, max_value=36500, step=1,
                value=int(product.get("shelf_life_days") or 0),
            )
            current_type = product.get("product_type") or "RESALE"
            product_type = st.selectbox("Product type", PRODUCT_TYPES, index=PRODUCT_TYPES.index(current_type),
                                        help=PRODUCT_TYPE_HELP)

            if st.form_submit_button("Save changes", type="primary"):
                try:
                    # Stock is not sent: it is managed per location.
                    api.patch(
                        f"/products/{product['id']}",
                        {
                            "product_code": code,
                            "name": name,
                            "base_uom": base_uom,
                            "daily_demand": demand,
                            "price": price.strip() or "0",
                            "price_currency": price_ccy.strip().upper(),
                            "unit_cost": unit_cost.strip() or None,
                            "cost_currency": cost_ccy.strip().upper(),
                            "supplier_id": supplier_choices[supplier],
                            "track_lots": track,
                            "shelf_life_days": int(shelf) or None,
                            "product_type": product_type,
                        },
                    )
                    st.success("Saved.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)

        confirm = st.checkbox(
            f"I understand deleting {product['product_code']} also deletes its demand history and purchase orders."
        )

        if st.button("Delete product", disabled=not confirm):
            try:
                api.delete(f"/products/{product['id']}")
                st.success("Deleted.")
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)


# ============================================================
# SUPPLIERS TAB
# ============================================================

def _suppliers_tab(can_edit: bool):
    suppliers = load_all("/suppliers")

    if suppliers is None:
        return

    if suppliers:
        st.dataframe(
            pd.DataFrame(suppliers),
            width="stretch",
            hide_index=True,
            column_config={"reliability": st.column_config.ProgressColumn(min_value=0, max_value=1, format="percent")},
        )
    else:
        st.info("No suppliers yet.")

    if not can_edit:
        return

    with st.expander("➕ Add supplier"):
        with st.form("add_supplier", clear_on_submit=True):
            c1, c2 = st.columns(2)
            name = c1.text_input("Supplier name *")
            location = c2.text_input("Location")
            c3, c4 = st.columns(2)
            lead_time = c3.number_input("Lead time (days)", min_value=0.0, max_value=365.0, value=5.0)
            reliability = c4.slider("Reliability (on-time rate)", 0.0, 1.0, 0.95, 0.01)

            if st.form_submit_button("Add supplier", type="primary"):
                try:
                    api.post(
                        "/suppliers",
                        {"name": name, "location": location or None, "lead_time": lead_time, "reliability": reliability},
                    )
                    st.success(f"Added {name}.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)

    if not suppliers:
        return

    with st.expander("✏️ Edit or delete a supplier"):
        choices = {f"{s['name']} (#{s['id']})": s for s in suppliers}
        supplier = choices[st.selectbox("Supplier", list(choices.keys()), key="dm_edit_supplier")]

        with st.form("edit_supplier"):
            c1, c2 = st.columns(2)
            name = c1.text_input("Supplier name", value=supplier["name"])
            location = c2.text_input("Location", value=supplier["location"] or "")
            c3, c4 = st.columns(2)
            lead_time = c3.number_input("Lead time (days)", min_value=0.0, max_value=365.0, value=float(supplier["lead_time"]))
            reliability = c4.slider("Reliability", 0.0, 1.0, float(supplier["reliability"]), 0.01)

            if st.form_submit_button("Save changes", type="primary"):
                try:
                    api.patch(
                        f"/suppliers/{supplier['id']}",
                        {"name": name, "location": location or None, "lead_time": lead_time, "reliability": reliability},
                    )
                    st.success("Saved.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)

        if st.button("Delete supplier"):
            try:
                api.delete(f"/suppliers/{supplier['id']}")
                st.success("Deleted.")
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)


# ============================================================
# PURCHASE ORDERS TAB
# ============================================================

def _location_options(active_only: bool = True) -> dict:
    """{"CODE — Name": id}, default location first."""

    locations = load("/locations") or []
    locations = sorted(locations, key=lambda loc: (not loc["is_default"], loc["code"]))

    return {
        f"{loc['code']} — {loc['name']}" + (" (default)" if loc["is_default"] else ""): loc["id"]
        for loc in locations
        if loc["is_active"] or not active_only
    }


def _orders_tab(can_edit: bool):
    status = st.radio("Status", ["OPEN", "RECEIVED", "CANCELLED"], horizontal=True)
    orders = load("/purchase-orders", {"status": status, **location_params()})

    if orders is None:
        return

    names = {v: k for k, v in product_options().items()}
    location_codes = {loc["id"]: loc["code"] for loc in (load("/locations") or [])}

    if orders:
        df = pd.DataFrame(orders)
        df["product"] = df["product_id"].map(names)
        df["location"] = df["location_id"].map(location_codes)
        st.dataframe(
            df[["id", "product", "location", "quantity", "order_date", "expected_date", "status"]],
            width="stretch",
            hide_index=True,
        )
    else:
        st.info(f"No {status.lower()} purchase orders.")

    if not can_edit:
        return

    if status == "OPEN" and orders:
        st.markdown("#### Update an open order")
        choices = {f"PO #{o['id']} — {names.get(o['product_id'], o['product_id'])} ({o['quantity']:,.0f})": o for o in orders}
        order = choices[st.selectbox("Order", list(choices.keys()))]

        l1, l2 = st.columns(2)
        lot = l1.text_input("Lot received", key="po_lot", help="Required for lot-tracked products.")
        expiry = l2.date_input("Lot expiry (optional)", value=None, key="po_expiry",
                               help="Blank: from the product's shelf life.")
        c1, c2 = st.columns(2)

        if c1.button("Mark received (adds to inventory)", type="primary"):
            body = {"status": "RECEIVED"}

            if lot.strip():
                body["lot_code"] = lot.strip()

            if expiry is not None:
                body["expiry_date"] = expiry.isoformat()

            try:
                api.patch(f"/purchase-orders/{order['id']}", body)
                st.success("Received; inventory updated.")
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)

        if c2.button("Cancel order"):
            try:
                api.patch(f"/purchase-orders/{order['id']}", {"status": "CANCELLED"})
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)

    with st.expander("➕ New purchase order"):
        options = product_options()

        if not options:
            st.info("Add products first.")
            return

        sites = _location_options()

        with st.form("new_po", clear_on_submit=True):
            label = st.selectbox("Product", list(options.keys()))
            site = st.selectbox("Receiving location", list(sites.keys()))
            quantity = st.number_input("Quantity", min_value=1.0, value=100.0)
            set_date = st.checkbox("Set expected delivery date (otherwise today + supplier lead time)")
            expected = st.date_input("Expected date", value=date.today())

            if st.form_submit_button("Create order", type="primary"):
                payload = {"product_id": options[label], "quantity": quantity, "location_id": sites.get(site)}

                if set_date:
                    payload["expected_date"] = expected.isoformat()

                try:
                    api.post("/purchase-orders", payload)
                    st.success("Purchase order created.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)


# ============================================================
# LOCATIONS TAB
# ============================================================

LOCATION_TYPES = ["WAREHOUSE", "DC", "STORE", "FACTORY"]


def _location_form(key: str, current: dict = None) -> dict:
    current = current or {}
    c1, c2, c3 = st.columns(3)
    values = {
        "code": c1.text_input("Code *", value=current.get("code", ""), key=f"{key}_code"),
        "name": c2.text_input("Name *", value=current.get("name", ""), key=f"{key}_name"),
        "type": c3.selectbox(
            "Type", LOCATION_TYPES, index=LOCATION_TYPES.index(current.get("type", "WAREHOUSE")), key=f"{key}_type"
        ),
    }
    c4, c5, c6 = st.columns(3)
    values["city"] = c4.text_input("City", value=current.get("city") or "", key=f"{key}_city") or None
    values["country"] = c5.text_input(
        "Country (2-letter ISO)", value=current.get("country") or "", max_chars=2, key=f"{key}_country"
    ) or None
    values["timezone"] = c6.text_input(
        "Timezone (e.g. America/Toronto)", value=current.get("timezone") or "", key=f"{key}_tz"
    ) or None

    c7, c8 = st.columns(2)
    lat = c7.text_input("Latitude", value="" if current.get("latitude") is None else str(current["latitude"]), key=f"{key}_lat")
    lon = c8.text_input("Longitude", value="" if current.get("longitude") is None else str(current["longitude"]), key=f"{key}_lon")

    try:
        values["latitude"] = float(lat) if lat.strip() else None
        values["longitude"] = float(lon) if lon.strip() else None
    except ValueError:
        values["latitude"] = values["longitude"] = "invalid"

    return values


def _locations_tab(can_edit: bool):
    locations = load("/locations")

    if locations is None:
        return

    df = pd.DataFrame(locations)
    df["default"] = df["is_default"].map({True: "★", False: ""})
    st.dataframe(
        df[["default", "code", "name", "type", "city", "country", "timezone", "latitude", "longitude", "is_active"]],
        width="stretch",
        hide_index=True,
    )
    st.caption("★ default location: stock, orders and demand without a location go here (change it in Administration).")

    if not can_edit:
        return

    with st.expander("➕ Add location"):
        with st.form("add_location", clear_on_submit=True):
            values = _location_form("new")

            if st.form_submit_button("Add location", type="primary"):
                if "invalid" in (values["latitude"], values["longitude"]):
                    st.error("Latitude and longitude must be numbers.")
                else:
                    try:
                        api.post("/locations", values)
                        st.success(f"Added {values['code']}.")
                        st.rerun()
                    except api.ApiError as exc:
                        api.show_error(exc)

    with st.expander("✏️ Edit, deactivate or delete a location"):
        choices = {f"{loc['code']} — {loc['name']}": loc for loc in locations}
        location = choices[st.selectbox("Location", list(choices.keys()), key="dm_edit_location")]

        with st.form("edit_location"):
            values = _location_form(f"edit_{location['id']}", location)
            active = st.checkbox("Active", value=location["is_active"], disabled=location["is_default"])

            if st.form_submit_button("Save changes", type="primary"):
                if "invalid" in (values["latitude"], values["longitude"]):
                    st.error("Latitude and longitude must be numbers.")
                else:
                    try:
                        api.patch(f"/locations/{location['id']}", {**values, "is_active": active})
                        st.success("Saved.")
                        st.rerun()
                    except api.ApiError as exc:
                        api.show_error(exc)

        if st.button("Delete location", disabled=location["is_default"]):
            try:
                api.delete(f"/locations/{location['id']}")
                st.success("Deleted.")
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)

        st.caption("Locations that hold stock, orders or demand history can only be deactivated.")


# ============================================================
# STOCK LEVELS TAB
# ============================================================

def _stock_tab(can_edit: bool):
    levels = load_all("/inventory-levels", location_params())

    if levels is None:
        return

    if levels:
        df = pd.DataFrame(levels)
        search = st.text_input("Search product or location", key="dm_stock_search")

        if search:
            needle = search.lower()
            df = df[
                df["product_code"].str.lower().str.contains(needle, regex=False)
                | df["product_name"].str.lower().str.contains(needle, regex=False)
                | df["location_code"].str.lower().str.contains(needle, regex=False)
            ]

        st.caption(f"{len(df):,} stock level(s)")
        st.dataframe(
            df[["product_code", "product_name", "location_code", "on_hand", "reserved", "available",
                "safety_stock_override", "updated_at"]].rename(
                columns={
                    "product_code": "Code",
                    "product_name": "Product",
                    "location_code": "Location",
                    "on_hand": "On Hand",
                    "reserved": "Reserved",
                    "available": "Available",
                    "safety_stock_override": "Safety Stock (manual)",
                    "updated_at": "Updated",
                }
            ),
            width="stretch",
            hide_index=True,
            height=380,
        )
    else:
        st.info("No stock recorded here yet.")

    if not can_edit:
        return

    with st.expander("✏️ Set stock for a product at a location"):
        products = product_options()
        sites = _location_options()

        if not products or not sites:
            st.info("Add products and locations first.")
            return

        with st.form("set_stock"):
            c1, c2 = st.columns(2)
            product = c1.selectbox("Product", list(products.keys()))
            site = c2.selectbox("Location", list(sites.keys()))
            c3, c4, c5 = st.columns(3)
            on_hand = c3.number_input("On hand", min_value=0.0, value=0.0)
            reserved = c4.number_input("Reserved", min_value=0.0, value=0.0)
            override = c5.text_input("Safety stock override (blank = calculated)")
            c6, c7 = st.columns([1, 2])
            reason = c6.selectbox("Reason for the stock change", REASONS, index=REASONS.index("CORRECTION"),
                                  help="Every stock change is recorded in the inventory ledger with its reason.")
            note = c7.text_input("Note (required for OTHER)")

            if st.form_submit_button("Save stock level", type="primary"):
                payload = {
                    "product_id": products[product],
                    "location_id": sites[site],
                    "on_hand": on_hand,
                    "reason_code": reason,
                    "note": note.strip() or None,
                    "reserved": reserved,
                }

                try:
                    payload["safety_stock_override"] = float(override) if override.strip() else None
                    api.put("/inventory-levels", payload)
                    st.success("Saved.")
                    st.rerun()
                except ValueError:
                    st.error("Safety stock override must be a number.")
                except api.ApiError as exc:
                    api.show_error(exc)


# ============================================================
# STOCK MOVEMENTS TAB (inventory ledger)
# ============================================================

def _movements_tab(can_edit: bool):
    st.caption(
        "Every change to stock on hand, oldest to newest is the ledger; on hand is its running total. "
        "Movements cannot be edited or deleted: correct a mistake with a new adjustment."
    )

    products = product_options()
    sites = _location_options(active_only=False)

    c1, c2, c3, c4 = st.columns(4)
    product = c1.selectbox("Product", ["All"] + list(products), key="mv_product")
    site = c2.selectbox("Location", ["All"] + list(sites), key="mv_site")
    types = c3.multiselect("Type", MOVEMENT_TYPES, key="mv_types")
    period = c4.date_input("Period", value=(date.today() - timedelta(days=30), date.today()), key="mv_period")

    params = {"limit": 1000}

    if product != "All":
        params["product_id"] = products[product]

    if site != "All":
        params["location_id"] = sites[site]

    if types:
        params["type"] = types

    if isinstance(period, (list, tuple)) and len(period) == 2:
        params["date_from"], params["date_to"] = period[0].isoformat(), period[1].isoformat()

    rows = load("/inventory-transactions", params)

    if rows is None:
        return

    if rows:
        df = pd.DataFrame(rows)
        st.caption(f"{len(df):,} movement(s), newest first (up to 1,000 shown; download for all).")
        st.dataframe(
            df[["occurred_at", "type", "product_code", "location_code", "quantity", "balance_after", "reason_code",
                "reference_type", "reference_id", "lot_code", "note", "created_by_email"]].rename(columns={
                "occurred_at": "When", "type": "Type", "product_code": "Product", "location_code": "Location",
                "quantity": "Change", "balance_after": "On Hand After", "reason_code": "Reason",
                "reference_type": "Reference", "reference_id": "Ref #", "lot_code": "Lot", "note": "Note",
                "created_by_email": "By",
            }),
            width="stretch", hide_index=True, height=380,
        )
    else:
        st.info("No movements match these filters.")

    export = {k: v for k, v in params.items() if k != "limit"}

    if st.button("Prepare CSV download"):
        try:
            st.download_button(
                "⬇️ Download CSV", api.get_text("/inventory-transactions/export.csv", export),
                file_name=f"inventory-transactions-{date.today().isoformat()}.csv", mime="text/csv",
            )
        except api.ApiError as exc:
            api.show_error(exc)

    if not can_edit:
        return

    with st.expander("➕ Adjust, ship or count stock"):
        with st.form("adjustment_form", clear_on_submit=True):
            c1, c2, c3 = st.columns(3)
            kind = c1.selectbox("Type", ["ADJUSTMENT", "SHIPMENT", "COUNT"],
                                help="ADJUSTMENT: + or − change. SHIPMENT: goods out. COUNT: the quantity you counted.")
            a_product = c2.selectbox("Product", list(products), key="adj_product")
            a_site = c3.selectbox("Location", list(sites), key="adj_site")
            c4, c5, c6 = st.columns(3)
            quantity = c4.text_input("Quantity (change, shipped, or counted)")
            reason = c5.selectbox("Reason", REASONS, index=REASONS.index("CORRECTION"),
                                  help="Required for ADJUSTMENT and COUNT.")
            lot = c6.text_input(
                "Lot / batch", help="Lot-tracked products: required for stock coming in and for counts; "
                "a shipment without a lot takes the earliest-expiring lots first.",
            )
            c7, c8 = st.columns([2, 1])
            note = c7.text_input("Note (required for OTHER)")
            expiry = c8.date_input("Expiry of a new lot (optional)", value=None)

            if st.form_submit_button("Record movement", type="primary"):
                body = {
                    "product_id": products[a_product], "location_id": sites[a_site], "type": kind,
                    "note": note.strip() or None, "lot_code": lot.strip() or None,
                }

                if expiry is not None and kind != "SHIPMENT":
                    body["expiry_date"] = expiry.isoformat()

                if kind == "COUNT":
                    body["counted_quantity"] = quantity.strip()
                else:
                    body["quantity"] = quantity.strip()

                if kind != "SHIPMENT":
                    body["reason_code"] = reason

                try:
                    row = api.post("/inventory-adjustments", body)
                    st.success(f"Recorded. On hand is now {row['balance_after']:g}.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)

    with st.expander("🔁 Transfer stock between locations"):
        active = _location_options(active_only=True)

        with st.form("transfer_form", clear_on_submit=True):
            c1, c2, c3, c4 = st.columns(4)
            t_product = c1.selectbox("Product", list(products), key="tr_product")
            source = c2.selectbox("From", list(sites), key="tr_from")
            target = c3.selectbox("To", list(active), key="tr_to")
            quantity = c4.text_input("Quantity")
            c5, c6 = st.columns([2, 1])
            note = c5.text_input("Note", key="tr_note")
            t_lot = c6.text_input("Lot (optional)", key="tr_lot",
                                  help="Lot-tracked products: blank moves the earliest-expiring lots first.")

            if st.form_submit_button("Transfer", type="primary"):
                try:
                    api.post("/transfers", {
                        "product_id": products[t_product], "from_location_id": sites[source],
                        "to_location_id": active[target], "quantity": quantity.strip(), "note": note.strip() or None,
                        "lot_code": t_lot.strip() or None,
                    })
                    st.success("Transferred: stock left one location and arrived at the other.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)


# ============================================================
# SUPPLIER OFFERS TAB
# ============================================================

def _optional_number(text: str, label: str):
    """'' -> None, '12.5' -> 12.5; raises ValueError naming the field."""

    text = (text or "").strip().replace(",", "")

    if not text:
        return None

    try:
        return float(text)
    except ValueError:
        raise ValueError(f"{label} must be a number.") from None


def _offer_terms_form(prefix: str, current: dict = None) -> dict:
    current = current or {}

    def text(value):
        return "" if value is None else f"{value:g}"

    c1, c2, c3 = st.columns(3)
    sku = c1.text_input("Supplier SKU", value=current.get("supplier_sku") or "", key=f"{prefix}_sku")
    unit_choices = ["(product's base unit)"] + UNIT_CODES
    current_uom = current.get("purchase_uom")
    purchase_uom = c2.selectbox(
        "Purchase unit", unit_choices,
        index=unit_choices.index(current_uom) if current_uom in unit_choices else 0, key=f"{prefix}_uom",
        help="The unit this supplier sells in. MOQ, multiple and cost below are per purchase unit.",
    )
    factor = c3.text_input(
        "Base units per purchase unit", value=text(current.get("uom_factor")), key=f"{prefix}_factor",
        help="e.g. 12 when 1 case = 12 each. Required when the purchase unit differs from the base unit.",
    )
    c4, c5, c6 = st.columns(3)
    cost = c4.text_input("Unit cost per purchase unit (blank = unknown)", value=text(current.get("unit_cost")),
                         key=f"{prefix}_cost")
    currency = c5.text_input("Currency", value=current.get("currency") or "", max_chars=3, key=f"{prefix}_ccy",
                             help="3-letter ISO code; blank = the base currency.")
    lead = c6.text_input("Lead time days (blank = supplier default)", value=text(current.get("lead_time_days")),
                         key=f"{prefix}_lead")
    c4b, c5b = st.columns(2)
    moq = c4b.text_input("MOQ (purchase units)", value=text(current.get("moq")), key=f"{prefix}_moq")
    multiple = c5b.text_input("Order multiple (purchase units)", value=text(current.get("order_multiple")),
                              key=f"{prefix}_mult")
    c7, c8 = st.columns(2)
    has_from = c7.checkbox("Valid from a date", value=current.get("valid_from") is not None, key=f"{prefix}_hf")
    valid_from = c7.date_input("Valid from", value=pd.to_datetime(current.get("valid_from") or date.today()),
                               disabled=not has_from, key=f"{prefix}_vf")
    has_to = c8.checkbox("Valid until a date", value=current.get("valid_to") is not None, key=f"{prefix}_ht")
    valid_to = c8.date_input("Valid to", value=pd.to_datetime(current.get("valid_to") or date.today()),
                             disabled=not has_to, key=f"{prefix}_vt")

    in_base_unit = purchase_uom == unit_choices[0]

    return {
        "supplier_sku": sku.strip() or None,
        # Base unit: say so explicitly when editing (blank would keep the old unit), factor 1.
        "purchase_uom": current.get("base_uom") if in_base_unit else purchase_uom,
        "uom_factor": None if in_base_unit else _optional_number(factor, "Base units per purchase unit"),
        "unit_cost": _optional_number(cost, "Unit cost"),
        "currency": currency.strip().upper() or None,
        "lead_time_days": _optional_number(lead, "Lead time"),
        "moq": _optional_number(moq, "MOQ"),
        "order_multiple": _optional_number(multiple, "Order multiple"),
        "valid_from": valid_from.isoformat() if has_from else None,
        "valid_to": valid_to.isoformat() if has_to else None,
    }


def _offers_tab(can_edit: bool):
    st.caption(
        "Which suppliers sell each product, at what cost and terms. Replenishment chooses among a "
        "product's active offers using the rule set in Administration → Sourcing."
    )

    offers = load_all("/supplier-products")

    if offers is None:
        return

    if offers:
        df = pd.DataFrame(offers)
        c1, c2 = st.columns([3, 1])
        search = c1.text_input("Search product or supplier", key="dm_offer_search")
        active_only = c2.toggle("Active only", value=False, key="dm_offer_active")

        if search:
            needle = search.lower()
            df = df[
                df["product_code"].str.lower().str.contains(needle, regex=False)
                | df["product_name"].str.lower().str.contains(needle, regex=False)
                | df["supplier_name"].str.lower().str.contains(needle, regex=False)
            ]

        if active_only:
            df = df[df["is_active"]]

        single = df.groupby("product_id")["supplier_id"].nunique()
        st.caption(
            f"{len(df):,} offer(s) · {df['product_id'].nunique():,} product(s) · "
            f"{int((single == 1).sum()):,} single-sourced"
        )
        st.dataframe(
            df.assign(
                is_preferred=df["is_preferred"].map({True: "⭐", False: ""}),
                is_active=df["is_active"].map({True: "✅", False: "⏸️"}),
                pack=[
                    f"1 {p} = {f:g} {b}" if p != b else b
                    for p, f, b in zip(df["purchase_uom"], df["uom_factor"], df["base_uom"], strict=True)
                ],
            )[[
                "product_code", "product_name", "supplier_name", "is_preferred", "supplier_sku", "pack", "unit_cost",
                "currency", "effective_lead_time", "moq", "order_multiple", "valid_from", "valid_to", "is_active",
            ]].rename(columns={
                "product_code": "Code",
                "product_name": "Product",
                "supplier_name": "Supplier",
                "is_preferred": "Preferred",
                "supplier_sku": "Supplier SKU",
                "pack": "Purchase Unit",
                "unit_cost": "Cost / Purchase Unit",
                "currency": "Currency",
                "effective_lead_time": "Lead Time",
                "moq": "MOQ (purchase units)",
                "order_multiple": "Multiple",
                "valid_from": "Valid From",
                "valid_to": "Valid To",
                "is_active": "Active",
            }),
            width="stretch",
            hide_index=True,
            height=380,
        )
    else:
        st.info("No supplier offers yet. Products with a supplier get one automatically.")

    if not can_edit:
        return

    products = product_options()
    suppliers = {s["name"]: s["id"] for s in (load_all("/suppliers") or [])}

    with st.expander("➕ Add an offer"):
        if not products or not suppliers:
            st.info("Add products and suppliers first.")
        else:
            with st.form("add_offer"):
                c1, c2, c3 = st.columns([2, 2, 1])
                product = c1.selectbox("Product", list(products.keys()))
                supplier = c2.selectbox("Supplier", list(suppliers.keys()))
                preferred = c3.checkbox("Preferred", help="Becomes the product's preferred supplier.")

                try:
                    terms = _offer_terms_form("new")
                    error = None
                except ValueError as exc:
                    terms, error = None, str(exc)

                if st.form_submit_button("Add offer", type="primary"):
                    if error:
                        st.error(error)
                    else:
                        try:
                            api.post("/supplier-products", {
                                "product_id": products[product], "supplier_id": suppliers[supplier],
                                "is_preferred": preferred, **terms,
                            })
                            st.success("Offer added.")
                            st.rerun()
                        except api.ApiError as exc:
                            api.show_error(exc)

    if not offers:
        return

    with st.expander("✏️ Edit or remove an offer"):
        labels = {
            f"{o['product_code']} · {o['supplier_name']}"
            + (f" · from {o['valid_from']}" if o["valid_from"] else "")
            + (" ⭐" if o["is_preferred"] else ""): o
            for o in offers
        }
        label = st.selectbox("Offer", list(labels.keys()), key="dm_offer_pick")
        offer = labels[label]

        with st.form(f"edit_offer_{offer['id']}"):
            try:
                terms = _offer_terms_form(f"edit{offer['id']}", offer)
                error = None
            except ValueError as exc:
                terms, error = None, str(exc)

            preferred = st.checkbox("Preferred supplier for this product", value=offer["is_preferred"],
                                    key=f"edit{offer['id']}_pref")

            c1, c2 = st.columns(2)
            save = c1.form_submit_button("Save changes", type="primary")
            remove = c2.form_submit_button("Delete offer")

            if save:
                if error:
                    st.error(error)
                else:
                    try:
                        changes = {**terms}

                        if not changes["currency"]:
                            changes.pop("currency")  # blank keeps the current currency

                        if preferred != offer["is_preferred"]:
                            changes["is_preferred"] = preferred

                        api.patch(f"/supplier-products/{offer['id']}", changes)
                        st.success("Saved.")
                        st.rerun()
                    except api.ApiError as exc:
                        api.show_error(exc)

            if remove:
                try:
                    api.delete(f"/supplier-products/{offer['id']}")
                    st.success("Offer deleted.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)


# ============================================================
# IMPORT TAB
# ============================================================

def _build_items(kind: str, df: pd.DataFrame, mapping: dict):
    """
    Return (items, problems) for the bulk endpoint.
    """

    out = pd.DataFrame(index=df.index)
    problems = []

    for field, column in mapping.items():
        if column is not None:
            out[field] = df[column]

    for field in NUMERIC[kind]:
        if field in out:
            out[field] = _number(out[field])

    if kind == "Suppliers" and "reliability" in out and out["reliability"].max() > 1:
        out["reliability"] = out["reliability"] / 100
        st.info("Reliability looked like a percentage and was divided by 100.")

    if kind == "BOMs" and "scrap_rate" in out and out["scrap_rate"].max() >= 1:
        out["scrap_rate"] = out["scrap_rate"] / 100
        st.info("Scrap rate looked like a percentage and was divided by 100.")

    for field in DATE_FIELDS & set(out.columns):
        given = out[field].notna() & (out[field].astype(str).str.strip() != "")
        parsed = pd.to_datetime(out[field], errors="coerce")

        for index in out.index[given & parsed.isna()][:20]:
            problems.append(f"Row {index + 2}: '{field}' is not a date.")

        out[field] = parsed.dt.date.where(parsed.notna(), None)

    for field in (f for f in BOOL_FIELDS if f in out):
        words = out[field].fillna("").astype(str).str.strip().str.lower()
        unknown = ~words.isin(TRUE_WORDS | FALSE_WORDS)

        for index in out.index[unknown][:20]:
            problems.append(f"Row {index + 2}: '{field}' must be yes or no.")

        # Blank cells keep the current value; only explicit values change it.
        out[field] = [
            True if w in TRUE_WORDS else (False if w in FALSE_WORDS - {""} else None) for w in words
        ]

    for field in REQUIRED[kind]:
        bad = out[field].isna() | (out[field].astype(str).str.strip() == "")

        for index in out.index[bad][:20]:
            problems.append(f"Row {index + 2}: '{field}' is missing or invalid.")

    items = []

    for record in out.to_dict(orient="records"):
        item = {}

        for key, value in record.items():
            if value is None or (isinstance(value, float) and pd.isna(value)):
                continue

            if key in TEXT_FIELDS:
                value = str(value).strip()

                if not value:
                    continue

                # Spreadsheets turn codes like 1001 into 1001.0.
                if key in ("product_code", "code", "location_code", "hs_code", "hs_code_prefix") and value.endswith(".0"):
                    value = value[:-2]

                if key in UPPER_FIELDS:
                    value = value.upper()

            if key in ("supplier_id", "shelf_life_days", "factor_year"):
                value = int(value)

            if key in DATE_FIELDS:
                value = value.isoformat()

            item[key] = value

        items.append(item)

    return items, problems


def _import_tab():
    kind = st.radio("What are you importing?", list(FIELD_ALIASES.keys()), horizontal=True)

    with st.expander("Expected columns"):
        st.markdown(IMPORT_HELP[kind])

    uploaded = st.file_uploader("CSV or Excel file", type=["csv", "xlsx", "xls"], key=f"upload_{kind}")

    if uploaded is None:
        return

    try:
        df = read_file(uploaded)
    except Exception as exc:
        st.error(f"Could not read the file: {exc}")
        return

    if df.empty:
        st.error("The file has no rows.")
        return

    st.caption(f"{len(df):,} rows × {len(df.columns)} columns")
    st.dataframe(df.head(10), width="stretch", hide_index=True)

    st.markdown("#### Column mapping")
    detected = detect_mapping(list(df.columns), FIELD_ALIASES[kind])
    options = ["— not in file —"] + list(df.columns)
    mapping = {}
    cols = st.columns(3)

    for i, field in enumerate(FIELD_ALIASES[kind]):
        default = options.index(detected[field]) if detected[field] else 0
        required = " *" if field in REQUIRED[kind] else ""
        choice = cols[i % 3].selectbox(f"{field}{required}", options, index=default, key=f"map_{kind}_{field}")
        mapping[field] = None if choice == options[0] else choice

    missing = [f for f in REQUIRED[kind] if mapping.get(f) is None]

    if missing:
        st.error("Map the required columns: " + ", ".join(missing))
        return

    items, problems = _build_items(kind, df, mapping)

    if problems:
        st.error(f"{len(problems)} problem(s) found. Fix the file and upload it again.")

        for problem in problems[:20]:
            st.caption(f"• {problem}")

        return

    # Products may reference suppliers that don't exist yet.
    create_missing = None

    if kind == "Products" and mapping.get("supplier_name"):
        existing = {s["name"].lower() for s in (load_all("/suppliers") or [])}
        unknown = sorted({i["supplier_name"] for i in items if i.get("supplier_name") and i["supplier_name"].lower() not in existing})

        if unknown:
            st.warning(f"{len(unknown)} supplier(s) in the file do not exist yet: {', '.join(unknown[:15])}")
            create_missing = st.checkbox("Create them first with these values (edit them later in Suppliers):")
            c1, c2 = st.columns(2)
            default_lead = c1.number_input("Lead time (days)", min_value=0.0, value=7.0, disabled=not create_missing)
            default_rel = c2.slider("Reliability", 0.0, 1.0, 0.9, 0.01, disabled=not create_missing)

    st.success(f"{len(items):,} row(s) ready. Nothing is saved unless every row is valid.")

    if not st.button(f"Import {kind.lower()}", type="primary"):
        return

    endpoint = ENDPOINTS[kind]

    try:
        if create_missing:
            api.post(
                "/suppliers/bulk",
                {
                    "items": [{"name": n, "lead_time": default_lead, "reliability": default_rel} for n in unknown],
                    "update_existing": False,
                },
            )

        with st.spinner("Importing..."):
            result = api.post(endpoint, {"items": items}, timeout=300)

        st.success(f"Imported: {result['created']:,} created, {result['updated']:,} updated.")
    except api.ApiError as exc:
        api.show_error(exc)


# ============================================================
# PAGE
# ============================================================

def render_data_management():
    st.title("📊 Data Management")
    st.caption("Products, suppliers, supplier offers, locations, stock levels, purchase orders and bulk import "
               "(including bills of materials).")

    can_edit = require_admin_notice()

    tabs = st.tabs(
        ["📦 Products", "🏭 Suppliers", "🤝 Supplier Offers", "📍 Locations", "🗄️ Stock Levels",
         "📒 Stock Movements", "🚚 Purchase Orders", "📥 Import"]
    )

    with tabs[0]:
        _products_tab(can_edit)

    with tabs[1]:
        _suppliers_tab(can_edit)

    with tabs[2]:
        _offers_tab(can_edit)

    with tabs[3]:
        _locations_tab(can_edit)

    with tabs[4]:
        _stock_tab(can_edit)

    with tabs[5]:
        _movements_tab(can_edit)

    with tabs[6]:
        _orders_tab(can_edit)

    with tabs[7]:
        if can_edit:
            _import_tab()
        else:
            st.info("Only owners and admins can import data.")
