"""
Create a self-contained demo company with realistic data:
four locations (MAIN + Toronto, Chicago, Frankfurt DCs), suppliers,
products with stock per location, supplier offers (costs, MOQs, a second
source for some products, EUR/CAD prices with exchange rates), a bill of
materials (the MTR-100 motor and its components), 180 days
of demand history per location (trend + weekly seasonality + noise) and
open purchase orders.

It never touches other companies. Safe to re-run: if the demo
company exists, nothing is changed.

Run:
    py scripts/seed_demo.py
    py scripts/seed_demo.py --password "MyDemoPassw0rd"
    py scripts/seed_demo.py --company "Fresh Demo Co" --email "fresh@example.com"   # another, separate demo company
"""

import argparse
import secrets
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import alerts, ledger  # noqa: E402
from core.services import refresh_daily_demand  # noqa: E402
from core.stock import ensure_default_location, sync_product_totals  # noqa: E402
from database.models import (  # noqa: E402
    Company,
    CompanySettings,
    DemandHistory,
    FxRate,
    InventoryLevel,
    Location,
    BomLine,
    Product,
    PurchaseOrder,
    Supplier,
    SupplierProduct,
    User,
)
from database.session import SessionLocal  # noqa: E402
from security.password import hash_password, password_problems  # noqa: E402


COMPANY = "Demo Twin Manufacturing"
EMAIL = "demo@example.com"

SUPPLIERS = [
    ("Karachi Components", "Karachi", 4, 0.97),
    ("Lahore Metals", "Lahore", 9, 0.86),
    ("Shenzhen Electronics", "Shenzhen", 21, 0.91),
    ("Dubai Packaging", "Dubai", 6, 0.93),
    ("Faisalabad Textiles", "Faisalabad", 5, 0.95),
]

# code, name, supplier index, base demand, weekend factor, trend/day, price, stock days
PRODUCTS = [
    ("MTR-100", "Electric Motor 1kW", 2, 18, 0.6, 0.03, 4200, 9),
    ("SNS-210", "Temperature Sensor", 2, 55, 0.7, 0.10, 650, 30),
    ("BRG-300", "Steel Ball Bearing", 1, 140, 0.5, 0.00, 85, 6),
    ("BLT-410", "Hex Bolt M8 (box)", 1, 220, 0.4, 0.15, 40, 3),
    ("PCB-500", "Controller PCB", 2, 32, 0.8, 0.05, 2100, 25),
    ("PKG-600", "Shipping Carton L", 3, 400, 0.6, 0.40, 12, 10),
    ("PKG-610", "Bubble Wrap Roll", 3, 90, 0.6, 0.00, 140, 18),
    ("CBL-700", "Copper Cable 10m", 0, 75, 0.7, -0.05, 380, 14),
    ("FLT-800", "Air Filter Cartridge", 0, 60, 0.9, 0.08, 520, 4),
    ("UNF-900", "Work Uniform Set", 4, 25, 0.3, 0.02, 1500, 40),
    ("GLV-910", "Safety Gloves (pair)", 4, 150, 0.5, 0.20, 95, 8),
    ("VLV-950", "Pneumatic Valve", 1, 12, 0.7, 0.00, 3300, 2),
]


# A bill of materials: the motor is assembled from other demo products, which
# also sell as spare parts. (parent, component, quantity per motor, scrap rate)
PRODUCT_TYPES = {"MTR-100": "FINISHED", "PCB-500": "COMPONENT", "BRG-300": "COMPONENT", "CBL-700": "RAW",
                 "BLT-410": "RAW"}
BOM = [
    ("MTR-100", "PCB-500", 1, 0),
    ("MTR-100", "BRG-300", 2, 0.01),
    ("MTR-100", "CBL-700", 0.5, 0.02),
    ("MTR-100", "BLT-410", 0.05, 0),  # boxes of bolts
]

# A lot-tracked product: code, name, supplier index, daily demand, price, shelf life (days).
PERISHABLE = ("ADH-120", "Industrial Adhesive 1L", 3, 8, 240, 120)

# Its lots at MAIN: lot code, quantity, expires in N days (negative: already expired).
PERISHABLE_LOTS = [
    ("ADH-2406", 25, -4),   # expired: to be written off
    ("ADH-2409", 160, 12),  # about 104 of it will be used in time
    ("ADH-2412", 300, 95),
]

# Purchase cost of the preferred supplier as a share of price, and its terms.
# code -> (cost share, moq, order multiple)
PREFERRED_TERMS = {
    "BLT-410": (0.50, 200, 50),
    "PKG-600": (0.45, 500, 100),
    "BRG-300": (0.55, None, 25),
}
DEFAULT_COST_SHARE = 0.55

# Second sources, so supplier selection and alternatives have real choices.
# code -> (supplier index, cost share, currency, moq, order multiple, lead time override)
SECOND_SOURCES = {
    "MTR-100": (0, 0.58, "EUR", 20, None, 10),
    "PCB-500": (0, 0.50, "EUR", 50, 25, None),
    "BRG-300": (0, 0.52, "USD", 500, 100, None),
    "PKG-600": (4, 0.60, "CAD", 1000, 250, None),
    "VLV-950": (0, 0.62, "USD", 10, None, 6),
}

# 1 unit of currency = rate x USD (the demo company's base currency), around
# which a monthly history is generated.
CURRENCY_RATES = {"EUR": 1.08, "CAD": 0.73}

# Base unit of measure when it is not EA (each).
BASE_UNITS = {"GLV-910": "PR", "BLT-410": "BX"}

# Bought in packs from the preferred supplier: code -> (purchase unit, base units per pack).
PACKS = {"PKG-600": ("PK", 50), "GLV-910": ("CS", 12)}


# code, name, city, country, timezone, latitude, longitude (MAIN is created separately)
LOCATIONS = [
    ("TOR", "Toronto DC", "Toronto", "CA", "America/Toronto", 43.6532, -79.3832),
    ("CHI", "Chicago DC", "Chicago", "US", "America/Chicago", 41.8781, -87.6298),
    ("FRA", "Frankfurt DC", "Frankfurt", "DE", "Europe/Berlin", 50.1109, 8.6821),
]

# Share of each product's demand and stock at MAIN, TOR, CHI, FRA.
SITE_SHARES = (0.4, 0.2, 0.25, 0.15)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--password", help="Demo user password (generated if omitted)")
    parser.add_argument("--company", default=COMPANY, help=f"company name (default: {COMPANY})")
    parser.add_argument("--email", default=EMAIL, help=f"owner sign-in email (default: {EMAIL})")
    args = parser.parse_args()
    company_name, email = args.company.strip(), args.email.strip().lower()

    password = args.password or f"Demo-{secrets.token_urlsafe(9)}1"
    problems = password_problems(password)

    if problems:
        print("Password must contain " + ", ".join(problems))
        return 1

    db = SessionLocal()

    try:
        if db.query(Company).filter(Company.name == company_name).first():
            print(f"'{company_name}' already exists; nothing changed. Sign in as {email}.")
            return 0

        if db.query(User).filter(User.email == email).first():
            print(f"{email} already belongs to another company; aborting.")
            return 1

        rng = np.random.default_rng(7)
        today = date.today()

        company = Company(name=company_name, is_active=True)
        db.add(company)
        db.flush()

        db.add(CompanySettings(company_id=company.id))
        db.add(User(company_id=company.id, email=email, password_hash=hash_password(password), role="OWNER"))
        db.flush()

        # Sites: MAIN (default) plus three distribution centres.
        main = ensure_default_location(db, company.id)
        alerts.add_recommended_rules(db, company.id)
        main.name, main.type = "Main warehouse", "WAREHOUSE"
        main.city, main.country, main.timezone = "Hamilton", "CA", "America/Toronto"
        main.latitude, main.longitude = 43.2557, -79.8711

        sites = [main]

        for code, name, city, country, tz, lat, lon in LOCATIONS:
            site = Location(
                company_id=company.id, code=code, name=name, type="DC", city=city, country=country,
                timezone=tz, latitude=lat, longitude=lon, is_active=True,
            )
            db.add(site)
            sites.append(site)

        db.flush()

        suppliers = []

        for name, location, lead_time, reliability in SUPPLIERS:
            supplier = Supplier(
                company_id=company.id,
                name=name,
                location=location,
                lead_time=lead_time,
                reliability=reliability,
            )
            db.add(supplier)
            suppliers.append(supplier)

        db.flush()

        # Monthly FX history (1 X = rate USD), so reports convert by date.
        for currency, rate in CURRENCY_RATES.items():
            for months_back in range(6, -1, -1):
                month_index = today.year * 12 + today.month - 1 - months_back
                effective = date(month_index // 12, month_index % 12 + 1, 1)
                drift = 1 + 0.004 * (3 - months_back)
                db.add(FxRate(
                    company_id=company.id, from_currency=currency, to_currency="USD",
                    rate=round(rate * drift, 6), effective_date=effective,
                ))

        history_rows = 0
        openings = []
        offers = 0

        product_ids = []
        by_code = {}

        for code, name, s_index, base, weekend, trend, price, stock_days in PRODUCTS:
            share, moq, multiple = PREFERRED_TERMS.get(code, (DEFAULT_COST_SHARE, None, None))
            base_uom = BASE_UNITS.get(code, "EA")

            product = Product(
                company_id=company.id,
                product_code=code,
                name=name,
                base_uom=base_uom,
                inventory=0,
                daily_demand=base,
                price=price,
                price_currency="USD",
                # Standard cost (inventory valuation) a little above the purchase price.
                unit_cost=round(price * share * 1.03, 2),
                cost_currency="USD",
                supplier_id=suppliers[s_index].id,
                product_type=PRODUCT_TYPES.get(code, "RESALE"),
            )
            db.add(product)
            db.flush()
            product_ids.append(product.id)
            by_code[code] = product.id

            if code in PACKS:
                # Bought in packs: MOQ, multiple and cost are per pack.
                pack_uom, factor = PACKS[code]
                db.add(
                    SupplierProduct(
                        company_id=company.id, product_id=product.id, supplier_id=suppliers[s_index].id,
                        supplier_sku=f"{suppliers[s_index].name[:3].upper()}-{code}",
                        purchase_uom=pack_uom, uom_factor=factor,
                        unit_cost=round(price * share * factor, 2), currency="USD",
                        moq=(moq / factor) if moq else None, order_multiple=(multiple / factor) if multiple else None,
                        is_preferred=True,
                    )
                )
            else:
                db.add(
                    SupplierProduct(
                        company_id=company.id, product_id=product.id, supplier_id=suppliers[s_index].id,
                        supplier_sku=f"{suppliers[s_index].name[:3].upper()}-{code}", unit_cost=round(price * share, 2),
                        currency="USD", purchase_uom=base_uom, uom_factor=1,
                        moq=moq, order_multiple=multiple, is_preferred=True,
                    )
                )

            offers += 1

            if code in SECOND_SOURCES:
                index, share, currency, moq, multiple, lead = SECOND_SOURCES[code]
                rate = CURRENCY_RATES.get(currency, 1.0)
                db.add(
                    SupplierProduct(
                        company_id=company.id, product_id=product.id, supplier_id=suppliers[index].id,
                        supplier_sku=f"{suppliers[index].name[:3].upper()}-{code}",
                        unit_cost=round(price * share / rate, 2), currency=currency,
                        purchase_uom=base_uom, uom_factor=1,
                        moq=moq, order_multiple=multiple, lead_time_days=lead, is_preferred=False,
                    )
                )
                offers += 1

            for site, share in zip(sites, SITE_SHARES, strict=True):
                site_base = base * share

                # Stock follows demand, except bolts are deliberately short in
                # Toronto so the network vs location difference shows up.
                site_days = 1.5 if (code == "BLT-410" and site.code == "TOR") else stock_days
                # Stock starts at zero; the opening balance is posted to the
                # ledger below, so on_hand always equals the ledger.
                db.add(
                    InventoryLevel(
                        company_id=company.id,
                        product_id=product.id,
                        location_id=site.id,
                        on_hand=0,
                        reserved=round(site_base * 0.5) if site.code == "CHI" else 0,
                    )
                )
                openings.append((product.id, site.id, round(site_base * site_days)))

                for offset in range(180, 0, -1):
                    day = today - timedelta(days=offset)
                    level = site_base + trend * share * (180 - offset)
                    season = weekend if day.weekday() >= 5 else 1.0
                    quantity = max(0.0, rng.normal(level * season, max(level, 0.1) * 0.12))

                    db.add(
                        DemandHistory(
                            company_id=company.id,
                            product_id=product.id,
                            location_id=site.id,
                            date=day,
                            quantity=round(quantity, 1),
                        )
                    )
                    history_rows += 1

            # A few products already have stock on the way to a site.
            if code in ("BLT-410", "MTR-100", "FLT-800"):
                supplier = suppliers[s_index]
                db.add(
                    PurchaseOrder(
                        company_id=company.id,
                        product_id=product.id,
                        supplier_id=supplier.id,
                        location_id=main.id,
                        quantity=round(base * 10),
                        # Agreed cost per base unit, as the API captures it from the offer.
                        unit_cost=round(price * share, 2),
                        currency="USD",
                        order_date=today - timedelta(days=2),
                        expected_date=today + timedelta(days=max(int(supplier.lead_time) - 2, 1)),
                        # Already placed with the supplier (3.9 workflow; "OPEN" before 3.9).
                        status="SENT",
                    )
                )

        for parent, component, quantity, scrap in BOM:
            db.add(BomLine(
                company_id=company.id, parent_product_id=by_code[parent], component_product_id=by_code[component],
                quantity_per=quantity, scrap_rate=scrap,
            ))

        db.flush()
        ledger.set_many(
            db, company.id, openings, type_="ADJUSTMENT", reason_code="OPENING", user_id=None,
            reference_type="IMPORT", note="Demo opening stock",
        )

        # A perishable: adhesive held in lots with expiry dates at MAIN. One lot
        # will not be used up before it expires, one has already expired.
        code, name, s_index, base, price, shelf_life = PERISHABLE
        adhesive = Product(
            company_id=company.id, product_code=code, name=name, base_uom="EA", inventory=0, daily_demand=base,
            price=price, price_currency="USD", unit_cost=round(price * 0.5, 2), cost_currency="USD",
            supplier_id=suppliers[s_index].id, track_lots=True, shelf_life_days=shelf_life,
        )
        db.add(adhesive)
        db.flush()
        product_ids.append(adhesive.id)
        db.add(SupplierProduct(
            company_id=company.id, product_id=adhesive.id, supplier_id=suppliers[s_index].id,
            supplier_sku=f"{suppliers[s_index].name[:3].upper()}-{code}", unit_cost=round(price * 0.48, 2),
            currency="USD", purchase_uom="EA", uom_factor=1, is_preferred=True,
        ))
        offers += 1

        for offset in range(180, 0, -1):
            day = today - timedelta(days=offset)
            db.add(DemandHistory(
                company_id=company.id, product_id=adhesive.id, location_id=main.id, date=day,
                quantity=round(max(0.0, rng.normal(base, base * 0.15)), 1),
            ))
            history_rows += 1

        for lot_code, quantity, expires_in in PERISHABLE_LOTS:
            ledger.post(
                db, company.id, adhesive.id, main.id, "RECEIPT", quantity, user_id=None,
                reference_type="IMPORT", note="Demo lot", lot_code=lot_code,
                expiry_date=today + timedelta(days=expires_in), lot_supplier_id=suppliers[s_index].id,
            )

        sync_product_totals(db, company.id, product_ids)
        refresh_daily_demand(db, company.id, product_ids)
        db.commit()

        print(f"Created '{company_name}': {len(sites)} locations, {len(SUPPLIERS)} suppliers, {len(PRODUCTS) + 1} products, "
              f"{offers} supplier offers, {len(BOM)} bill-of-materials lines, {history_rows} demand-history rows, "
              "3 open purchase orders.")
        print(f"Sign in with:  {email}  /  {password}")
        return 0

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
