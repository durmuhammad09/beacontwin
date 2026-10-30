"""
ESG (3.7): an ESTIMATE of Scope 3 emissions from purchased goods and inbound transport, per supplier, product
and period, and the cost-versus-emissions comparison of alternative suppliers.

THESE ARE ESTIMATES, not audited figures. Every result says so (`estimate: true`) and names its method.

Method (from purchase orders, cancelled ones excluded, attributed to the order date):

  Purchased goods, spend-based (EEIO-style)
      kgCO2e = spend x FX(order currency -> factor currency, order date) x spend factor
      The spend factor is the company's own factor for the product's category, for the supplier's country if
      there is one, else for any country, valid on the order date (core/emission_factors.py). Spend is
      quantity x unit cost of the order (per base unit, as recorded on the order).

  Inbound transport, distance-based
      kgCO2e = tonnes x km x transport factor of the lane's mode
      tonnes = quantity (base units) x weight per base unit (kg) / 1000. The weight is the product's weight_kg,
      else derived from a mass base unit (MG, G, KG, T, OZ, LB), else unknown (flag).
      km = the lane's distance_km if set, else the great-circle (haversine) distance between the supplier and
      the receiving location x a detour factor (default 1.25, environment EMISSIONS_DETOUR_FACTOR, or per
      request). A lane is supplier -> receiving location; orders without a location go to the default location.

Nothing is guessed: a missing category, factor, cost, FX rate, weight, lane, coordinates or mode leaves that part
out of the figure and is reported in `flags`. Coverage is the share of spend (in the base currency) for which
each part could be computed; the total understates the real footprint by the uncovered share.

Units: kgCO2e internally (rounded to milligram-level, 6 decimals, per order group), tCO2e in reports (kg / 1000,
6 decimals, commercial rounding). Money is converted with core.fx by date.

Efficiency: one query for the window's orders (columns only, capped), one each for products, suppliers,
locations, lanes and factors, FX rates once per currency pair: no query per order or product.
"""

import os
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Context, Decimal
from typing import Dict, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from core import fx, services, sourcing, stock
from core.emission_factors import FactorTable, norm_category
from core.landed_cost import LandedCostEngine
from core.money import ZERO, dec, q4
from database.models import PO_PLACED_STATUSES, Location, Product, PurchaseOrder, Supplier, SupplierLane
from database.session import utcnow
from signals.geo import haversine_km


MAX_PO_ROWS = 200_000
MAX_SPAN_DAYS = 3660
DEFAULT_DETOUR = Decimal("1.25")
MIN_DETOUR, MAX_DETOUR = Decimal("1"), Decimal("3")

PERIODS = ("month", "quarter", "year")
GROUPS = ("supplier", "product", "month")

# Flags (missing data), also shown by the dashboard.
FLAG_CATEGORY = "category_missing"
FLAG_COST = "cost_missing"
FLAG_FX = "fx_rate_missing"
FLAG_SPEND_FACTOR = "spend_factor_missing"
FLAG_SUPPLIER = "supplier_missing"
FLAG_WEIGHT = "weight_missing"
FLAG_LANE = "lane_missing"
FLAG_DISTANCE = "distance_missing"
FLAG_TRANSPORT_FACTOR = "transport_factor_missing"

FLAG_TEXT = {
    FLAG_CATEGORY: "Product has no category, so no spend-based factor applies.",
    FLAG_COST: "Order has no unit cost, so its spend is unknown.",
    FLAG_FX: "No exchange rate for the order date.",
    FLAG_SPEND_FACTOR: "No spend emission factor for the product's category (and supplier country) on the order date.",
    FLAG_SUPPLIER: "Order has no supplier, so no transport lane applies.",
    FLAG_WEIGHT: "Product has no weight and its base unit is not a mass unit.",
    FLAG_LANE: "No supplier lane (transport mode) from the supplier to the receiving location.",
    FLAG_DISTANCE: "No distance: the lane has none and the supplier or location has no coordinates.",
    FLAG_TRANSPORT_FACTOR: "No transport emission factor for the lane's mode (and supplier country) on the order date.",
}

METHOD = {
    "estimate": True,
    "label": "Estimate - not an audited figure",
    "spend": "Spend-based (EEIO-style): purchase value x emission factor for the product category, using the "
             "customer-provided factors.",
    "transport": "Transport, distance-based: tonnes x km x emission factor of the lane's mode; distance = lane "
                 "override, else great-circle distance x detour factor.",
    "attribution": "Non-cancelled purchase orders by order date; spend at the order's unit cost, FX of the order date.",
    "units": "Calculated in kgCO2e, reported in tCO2e.",
}

_ROUNDING = Context(prec=60, rounding=ROUND_HALF_UP)
KG6 = Decimal("0.000001")
KM2 = Decimal("0.01")

# Kilograms in one unit of a mass unit of measure (core/units.py).
MASS_KG = {
    "MG": Decimal("0.000001"), "G": Decimal("0.001"), "KG": Decimal(1), "T": Decimal(1000),
    "OZ": Decimal("0.028349523125"), "LB": Decimal("0.45359237"),
}


def q6(value) -> Optional[Decimal]:
    value = dec(value)
    return None if value is None else value.quantize(KG6, context=_ROUNDING)


def tonnes(kg) -> Optional[Decimal]:
    """kgCO2e -> tCO2e for reports."""

    return q6(dec(kg) / Decimal(1000)) if kg is not None else None


# ============================================================
# INPUTS: WEIGHT, DISTANCE, DETOUR
# ============================================================

def unit_weight_kg(base_uom: Optional[str], weight_kg) -> Optional[Decimal]:
    """Weight of ONE base unit in kg: the product's own weight, else the mass unit itself, else None."""

    if weight_kg is not None:
        return dec(weight_kg)

    return MASS_KG.get((base_uom or "").upper())


def great_circle_km(lat1, lon1, lat2, lon2) -> Decimal:
    return Decimal(repr(haversine_km(float(lat1), float(lon1), float(lat2), float(lon2)))).quantize(KM2, context=_ROUNDING)


def default_detour() -> Decimal:
    """The company-wide detour factor (environment EMISSIONS_DETOUR_FACTOR); an invalid value falls back to 1.25."""

    try:
        value = Decimal(os.getenv("EMISSIONS_DETOUR_FACTOR", "").strip())
    except Exception:
        return DEFAULT_DETOUR

    return value if value.is_finite() and MIN_DETOUR <= value <= MAX_DETOUR else DEFAULT_DETOUR


def check_detour(value) -> Decimal:
    detour = dec(value) if value is not None else default_detour()

    if not (MIN_DETOUR <= detour <= MAX_DETOUR):
        raise ValueError(f"detour_factor must be between {MIN_DETOUR} and {MAX_DETOUR}.")

    return detour


def lane_distance_km(lane_distance, supplier, location, detour: Decimal) -> Optional[Decimal]:
    """The lane's own distance, else great-circle x detour between the supplier and the location, else None."""

    if lane_distance is not None:
        return dec(lane_distance).quantize(KM2, context=_ROUNDING)

    if supplier is None or location is None:
        return None

    if None in (supplier.latitude, supplier.longitude, location.latitude, location.longitude):
        return None

    return (great_circle_km(supplier.latitude, supplier.longitude, location.latitude, location.longitude) * detour).quantize(
        KM2, context=_ROUNDING
    )


# ============================================================
# CONTEXT
# ============================================================

class _Context:
    """Everything the calculation looks up, loaded once per request."""

    def __init__(self, db: Session, company_id: int, detour: Decimal, converter: Optional[fx.Converter] = None):
        self.db = db
        self.company_id = company_id
        self.detour = detour
        self.converter = converter or fx.Converter(db, company_id)
        self.table = FactorTable.load(db, company_id)
        self.default_location_id = stock.default_location_id(db, company_id)
        self.suppliers = {
            s.id: s for s in db.query(
                Supplier.id, Supplier.name, Supplier.country, Supplier.latitude, Supplier.longitude
            ).filter(Supplier.company_id == company_id)
        }
        self.locations = {
            loc.id: loc for loc in db.query(
                Location.id, Location.code, Location.name, Location.latitude, Location.longitude
            ).filter(Location.company_id == company_id)
        }
        self.lanes = {
            (r.supplier_id, r.location_id): r for r in db.query(
                SupplierLane.supplier_id, SupplierLane.location_id, SupplierLane.mode, SupplierLane.distance_km
            ).filter(SupplierLane.company_id == company_id)
        }

    @property
    def base(self) -> str:
        return self.converter.base

    def load_products(self) -> None:
        self.products = {
            p.id: p for p in self.db.query(
                Product.id, Product.product_code, Product.name, Product.category, Product.weight_kg, Product.base_uom
            ).filter(Product.company_id == self.company_id)
        }

    def transport(self, product, supplier_id: Optional[int], location_id: Optional[int], on: date):
        """
        (km, factor, mode, flags) for moving `product` from the supplier to the location on `on`.
        km / factor are None where missing; the flags say why.
        """

        flags: List[str] = []
        supplier = self.suppliers.get(supplier_id) if supplier_id else None

        if unit_weight_kg(product.base_uom, product.weight_kg) is None:
            flags.append(FLAG_WEIGHT)

        if supplier is None:
            flags.append(FLAG_SUPPLIER)
            return None, None, None, flags

        lane = self.lanes.get((supplier.id, location_id or self.default_location_id))

        if lane is None:
            flags.append(FLAG_LANE)
            return None, None, None, flags

        km = lane_distance_km(lane.distance_km, supplier, self.locations.get(location_id or self.default_location_id), self.detour)
        factor = self.table.match("TRANSPORT", lane.mode, supplier.country, on)

        if km is None:
            flags.append(FLAG_DISTANCE)

        if factor is None:
            flags.append(FLAG_TRANSPORT_FACTOR)

        return km, factor, lane.mode, flags


# ============================================================
# ONE GROUP OF ORDERS (same supplier, product, location, currency, day)
# ============================================================

@dataclass
class _Result:
    spend_kg: Optional[Decimal] = None
    transport_kg: Optional[Decimal] = None
    spend_base: Optional[Decimal] = None
    tonne_km: Optional[Decimal] = None
    flags: List[str] = field(default_factory=list)


def _group_emissions(ctx: _Context, product, supplier_id, location_id, currency, day: date, quantity: Decimal, spend: Optional[Decimal]) -> _Result:
    result = _Result()
    flags = result.flags
    supplier = ctx.suppliers.get(supplier_id) if supplier_id else None

    if spend is None:
        flags.append(FLAG_COST)
    else:
        result.spend_base = ctx.converter.to_base(spend, currency, day)

        if result.spend_base is None:
            flags.append(FLAG_FX)

    # Purchased goods.
    if not norm_category(product.category):
        flags.append(FLAG_CATEGORY)
    elif spend is not None:
        factor = ctx.table.match("SPEND", product.category, supplier.country if supplier else None, day)

        if factor is None:
            flags.append(FLAG_SPEND_FACTOR)
        else:
            rate = ctx.converter.rate(currency, factor.currency, day)

            if rate is None:
                if FLAG_FX not in flags:
                    flags.append(FLAG_FX)
            else:
                result.spend_kg = q6(spend * rate.value * factor.value)

    # Inbound transport.
    km, factor, _mode, transport_flags = ctx.transport(product, supplier_id, location_id, day)
    flags.extend(transport_flags)

    if km is not None and factor is not None and FLAG_WEIGHT not in transport_flags:
        weight = unit_weight_kg(product.base_uom, product.weight_kg)
        result.tonne_km = quantity * weight / Decimal(1000) * km
        result.transport_kg = q6(result.tonne_km * factor.value)

    return result


# ============================================================
# AGGREGATION
# ============================================================

@dataclass
class _Acc:
    key: object
    name: str = ""
    code: Optional[str] = None
    quantity: Decimal = ZERO
    spend_base: Decimal = ZERO
    spend_kg: Decimal = ZERO
    transport_kg: Decimal = ZERO
    covered_spend_base: Decimal = ZERO  # spend whose spend-based part was computed
    covered_transport_base: Decimal = ZERO
    lines: int = 0
    flags: Set[str] = field(default_factory=set)

    def add(self, quantity: Decimal, result: _Result) -> None:
        self.lines += 1
        self.quantity += quantity
        self.spend_kg += result.spend_kg or ZERO
        self.transport_kg += result.transport_kg or ZERO
        self.flags.update(result.flags)

        if result.spend_base is not None:
            self.spend_base += result.spend_base
            self.covered_spend_base += result.spend_base if result.spend_kg is not None else ZERO
            self.covered_transport_base += result.spend_base if result.transport_kg is not None else ZERO


def _pct(part: Decimal, whole: Decimal) -> Optional[Decimal]:
    return q4(part * 100 / whole) if whole > 0 else None


def _bucket(day: date, period: str) -> str:
    if period == "year":
        return f"{day.year}"

    if period == "quarter":
        return f"{day.year}-Q{(day.month - 1) // 3 + 1}"

    return f"{day.year}-{day.month:02d}"


def _row(acc: _Acc, total_kg: Decimal, extra: dict) -> dict:
    total = acc.spend_kg + acc.transport_kg

    return {
        **extra,
        "quantity": acc.quantity,
        "order_lines": acc.lines,
        "spend": q4(acc.spend_base),
        "spend_based_tco2e": tonnes(acc.spend_kg),
        "transport_tco2e": tonnes(acc.transport_kg),
        "total_tco2e": tonnes(total),
        "share_percent": _pct(total, total_kg),
        "coverage_spend_percent": _pct(acc.covered_spend_base, acc.spend_base),
        "coverage_transport_percent": _pct(acc.covered_transport_base, acc.spend_base),
        "flags": sorted(acc.flags),
        "estimate": True,
    }


def _check_window(date_from: Optional[date], date_to: Optional[date]) -> Tuple[date, date]:
    end = date_to or utcnow().date()  # purchase orders are dated in UTC (po_workflow._today)
    start = date_from or end - timedelta(days=364)

    if start > end:
        raise ValueError("from cannot be after to.")

    if (end - start).days > MAX_SPAN_DAYS:
        raise ValueError(f"The period can span at most {MAX_SPAN_DAYS} days.")

    return start, end


def estimate(
    db: Session,
    company_id: int,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    period: str = "month",
    group_by: str = "supplier",
    detour_factor=None,
    limit: int = 100,
    offset: int = 0,
) -> dict:
    """
    Emissions of the purchase orders dated in [date_from, date_to] (default: the last 12 months), grouped by
    supplier, product or period bucket. Also returns the trend by period bucket, the totals, coverage and the
    list of data gaps. ValueError (422) for an invalid period, group or detour factor.
    """

    if period not in PERIODS:
        raise ValueError(f"period must be one of {', '.join(PERIODS)}.")

    if group_by not in GROUPS:
        raise ValueError(f"group_by must be one of {', '.join(GROUPS)}.")

    start, end = _check_window(date_from, date_to)
    detour = check_detour(detour_factor)
    ctx = _Context(db, company_id, detour)
    ctx.load_products()

    rows = (
        db.query(
            PurchaseOrder.supplier_id, PurchaseOrder.product_id, PurchaseOrder.location_id, PurchaseOrder.currency,
            PurchaseOrder.order_date, PurchaseOrder.quantity, PurchaseOrder.unit_cost,
        )
        .filter(
            PurchaseOrder.company_id == company_id, PurchaseOrder.status.in_(PO_PLACED_STATUSES),  # 3.9: not drafts
            PurchaseOrder.order_date >= start, PurchaseOrder.order_date <= end,
        )
        .order_by(PurchaseOrder.order_date, PurchaseOrder.id)
        .limit(MAX_PO_ROWS + 1)
        .all()
    )
    truncated = len(rows) > MAX_PO_ROWS

    # Orders with the same supplier, product, location, currency and day share one calculation.
    groups: Dict[tuple, list] = {}

    for supplier_id, product_id, location_id, currency, day, quantity, unit_cost in rows[:MAX_PO_ROWS]:
        key = (supplier_id, product_id, location_id or ctx.default_location_id, currency, day)
        entry = groups.setdefault(key, [ZERO, None])
        entry[0] += dec(quantity) or ZERO

        if unit_cost is not None:
            entry[1] = (entry[1] or ZERO) + (dec(quantity) or ZERO) * dec(unit_cost)

    by_supplier: Dict[object, _Acc] = {}
    by_product: Dict[object, _Acc] = {}
    by_bucket: Dict[object, _Acc] = {}
    total = _Acc(key=None)
    gap_lines: Dict[str, int] = defaultdict(int)
    gap_spend: Dict[str, Decimal] = defaultdict(lambda: ZERO)

    for (supplier_id, product_id, location_id, currency, day), (quantity, spend) in groups.items():
        product = ctx.products.get(product_id)

        if product is None:
            continue

        result = _group_emissions(ctx, product, supplier_id, location_id, currency, day, quantity, spend)
        supplier = ctx.suppliers.get(supplier_id) if supplier_id else None

        accs = (
            by_supplier.setdefault(supplier_id, _Acc(supplier_id, supplier.name if supplier else "(no supplier)")),
            by_product.setdefault(product_id, _Acc(product_id, product.name, product.product_code)),
            by_bucket.setdefault(_bucket(day, period), _Acc(_bucket(day, period), _bucket(day, period))),
            total,
        )

        for acc in accs:
            acc.add(quantity, result)

        for flag in set(result.flags):
            gap_lines[flag] += 1
            gap_spend[flag] += result.spend_base or ZERO

    total_kg = total.spend_kg + total.transport_kg

    def supplier_rows():
        return [_row(a, total_kg, {"key": str(a.key) if a.key is not None else "none", "id": a.key, "code": None, "name": a.name}) for a in by_supplier.values()]

    def product_rows():
        return [_row(a, total_kg, {"key": str(a.key), "id": a.key, "code": a.code, "name": a.name}) for a in by_product.values()]

    def bucket_rows():
        return [_row(a, total_kg, {"key": a.key, "id": None, "code": None, "name": a.name}) for a in by_bucket.values()]

    def ordered(table):
        return sorted(table, key=lambda r: (-(r["total_tco2e"] or ZERO), r["name"]))

    trend = sorted(bucket_rows(), key=lambda r: r["key"])
    chosen = {"supplier": supplier_rows, "product": product_rows, "month": bucket_rows}[group_by]()
    chosen = trend if group_by == "month" else ordered(chosen)

    return {
        "estimate": True,
        "method": METHOD,
        "from_date": start,
        "to_date": end,
        "period": period,
        "group_by": group_by,
        "base_currency": ctx.base,
        "detour_factor": q4(detour),
        "factors_defined": ctx.table.count,
        "orders_considered": min(len(rows), MAX_PO_ROWS),
        "truncated": truncated,
        "totals": {
            "spend": q4(total.spend_base),
            "spend_based_tco2e": tonnes(total.spend_kg),
            "transport_tco2e": tonnes(total.transport_kg),
            "total_tco2e": tonnes(total_kg),
            "coverage_spend_percent": _pct(total.covered_spend_base, total.spend_base),
            "coverage_transport_percent": _pct(total.covered_transport_base, total.spend_base),
            "estimate": True,
        },
        "data_gaps": [
            {"flag": flag, "description": FLAG_TEXT[flag], "order_groups": gap_lines[flag], "spend": q4(gap_spend[flag])}
            for flag in sorted(gap_lines, key=lambda f: (-gap_spend[f], f))
        ],
        "rows_total": len(chosen),
        "rows": chosen[offset:offset + limit],
        "trend": trend,
    }


# ============================================================
# CSV EXPORT
# ============================================================

CSV_COLUMNS = [
    "group_by", "key", "code", "name", "from", "to", "base_currency", "spend", "spend_based_tco2e", "transport_tco2e",
    "total_tco2e", "share_percent", "coverage_spend_percent", "coverage_transport_percent", "data_gaps", "estimate",
    "method",
]


def csv_cell(value) -> str:
    """CSV cell; text that a spreadsheet would run as a formula is neutralised."""

    if value is None:
        return ""

    text = str(value)

    if isinstance(value, str) and text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text

    return text


def csv_rows(result: dict):
    """Header, then one line per row of an estimate() result; every line carries the estimate label and method."""

    yield CSV_COLUMNS
    method = f"{METHOD['label']}. {METHOD['spend']} {METHOD['transport']} Detour factor {result['detour_factor']}."

    for row in result["rows"]:
        yield [
            result["group_by"], csv_cell(row["key"]), csv_cell(row["code"]), csv_cell(row["name"]),
            result["from_date"].isoformat(), result["to_date"].isoformat(), result["base_currency"], row["spend"],
            row["spend_based_tco2e"], row["transport_tco2e"], row["total_tco2e"], row["share_percent"],
            row["coverage_spend_percent"], row["coverage_transport_percent"], ";".join(row["flags"]), "true", method,
        ]


# ============================================================
# SWITCH SUPPLIER: COST VERSUS EMISSIONS
# ============================================================

def _verdict(delta_cost: Optional[Decimal], delta_kg: Optional[Decimal]) -> str:
    if delta_cost is None or delta_kg is None:
        return "incomplete"

    if delta_kg < 0:
        return "win_win" if delta_cost <= 0 else "pay_to_reduce"

    if delta_kg > 0:
        return "save_but_emit_more" if delta_cost < 0 else "worse_on_both"

    return "same_emissions"


VERDICT_TEXT = {
    "reference": "The supplier you buy from today.",
    "win_win": "Not more expensive and lower emissions.",
    "pay_to_reduce": "Lower emissions at a higher landed cost.",
    "save_but_emit_more": "Cheaper but higher emissions.",
    "worse_on_both": "Not cheaper and higher emissions.",
    "same_emissions": "Same estimated emissions.",
    "incomplete": "Cost or emissions could not be estimated (see flags).",
}


def switch_options(
    db: Session,
    company_id: int,
    product_id: int,
    location_id: Optional[int] = None,
    on: Optional[date] = None,
    detour_factor=None,
) -> dict:
    """
    For one product: each supplier with an offer valid on `on`, with the landed cost (core.landed_cost) and the
    estimated emissions per BASE unit delivered to `location_id` (default: the default location), and the
    difference to the supplier bought from today (the preferred active offer, else the fastest). Spend-based
    emissions use the purchase price (not duty or freight). cost_per_tco2e_avoided = extra landed cost per
    tonne CO2e saved, given only when the option costs more and emits less. NotFoundError (404) for another
    company's product or location.
    """

    on = on or utcnow().date()
    detour = check_detour(detour_factor)
    product = services.get_product(db, company_id, product_id)
    ctx = _Context(db, company_id, detour)
    destination = stock.resolve_location_id(db, company_id, location_id)
    engine = LandedCostEngine(db, company_id, ctx.converter, on)

    suppliers = {s.id: s for s in db.query(Supplier).filter(Supplier.company_id == company_id)}
    offers = sourcing.active_offers(db, company_id, suppliers, ctx.converter, product_id=product.id, today=on)
    candidates = sourcing.candidates_for(product, offers.get(product.id, []), suppliers, ctx.converter)
    current = sourcing.current_offer(product, offers.get(product.id, []), suppliers, ctx.converter)
    weight = unit_weight_kg(product.base_uom, product.weight_kg)

    options = []

    for offer in candidates:
        supplier = ctx.suppliers.get(offer.supplier_id)
        landed = engine.compute(product, offer, location_id=destination, on=on)
        flags = list(landed.flags)
        spend_kg = transport_kg = km = mode = None

        if not norm_category(product.category):
            flags.append(FLAG_CATEGORY)
        elif landed.unit_cost is not None:
            factor = ctx.table.match("SPEND", product.category, supplier.country if supplier else None, on)
            rate = ctx.converter.rate(ctx.base, factor.currency, on) if factor else None

            if factor is None:
                flags.append(FLAG_SPEND_FACTOR)
            elif rate is None:
                flags.append(FLAG_FX)
            else:
                spend_kg = q6(landed.unit_cost * rate.value * factor.value)

        km, transport_factor, mode, transport_flags = ctx.transport(product, offer.supplier_id, destination, on)
        flags.extend(transport_flags)

        if km is not None and transport_factor is not None and weight is not None:
            transport_kg = q6(weight / Decimal(1000) * km * transport_factor.value)

        # A total needs both parts: a half-estimated option would look greener than it is.
        total_kg = spend_kg + transport_kg if spend_kg is not None and transport_kg is not None else None
        options.append({
            "offer": offer, "landed": landed, "supplier": supplier, "spend_kg": spend_kg, "transport_kg": transport_kg,
            "total_kg": total_kg, "km": km, "mode": mode, "flags": sorted(set(flags)),
        })

    ref = next((o for o in options if current is not None and o["offer"].supplier_id == current.supplier_id), None)
    rows = []

    for option in options:
        offer, landed = option["offer"], option["landed"]
        is_ref = option is ref
        delta_cost = delta_kg = avoided = None

        if ref is not None and not is_ref and landed.total is not None and ref["landed"].total is not None:
            delta_cost = landed.total - ref["landed"].total

        if ref is not None and not is_ref and option["total_kg"] is not None and ref["total_kg"] is not None:
            delta_kg = option["total_kg"] - ref["total_kg"]

        if delta_cost is not None and delta_kg is not None and delta_cost > 0 and delta_kg < 0:
            avoided = q4(delta_cost * Decimal(1000) / -delta_kg)

        verdict = "reference" if is_ref else _verdict(delta_cost, delta_kg)
        rows.append({
            "offer_id": offer.id,
            "supplier_id": offer.supplier_id,
            "supplier_name": offer.supplier_name,
            "supplier_country": option["supplier"].country if option["supplier"] else None,
            "is_current": is_ref,
            "lead_time_days": offer.lead_time,
            "landed_cost": landed.total,
            "transport_mode": option["mode"],
            "distance_km": q4(option["km"]),
            "spend_based_kgco2e_per_unit": option["spend_kg"],
            "transport_kgco2e_per_unit": option["transport_kg"],
            "total_kgco2e_per_unit": option["total_kg"],
            "delta_landed_cost": delta_cost,
            "delta_kgco2e_per_unit": delta_kg,
            "cost_per_tco2e_avoided": avoided,
            "verdict": verdict,
            "verdict_text": VERDICT_TEXT[verdict],
            "flags": option["flags"],
            "estimate": True,
        })

    rows.sort(key=lambda r: (not r["is_current"], r["landed_cost"] is None, r["landed_cost"] or ZERO, r["supplier_name"]))

    return {
        "estimate": True,
        "method": METHOD,
        "product_id": product.id,
        "product_code": product.product_code,
        "product_name": product.name,
        "location_id": destination,
        "on": on,
        "base_currency": ctx.base,
        "detour_factor": q4(detour),
        "per": "base unit of the product",
        "unit": "kgCO2e per base unit; cost in the base currency",
        "options": rows,
    }

