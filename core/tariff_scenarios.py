"""
Tariff what-if analysis (3.6): "what if duty on goods from country Y rises by
X from date Z?". Read-only: nothing is stored.

For every product bought from country Y (the offer the company buys from
today: the preferred active offer, else the fastest) the scenario recomputes
the landed cost (core.landed_cost) with the changed duty rate, and reports

  - landed cost per base unit before and after, and the change,
  - the selling-price margin before and after (price - landed cost),
  - the annual cost impact (change x average daily demand x 365),
  - the alternative offers that are cheaper than the current one after the
    change, and which of them only became cheaper because of it.

The change is stated one of two ways, never mixed:
  - increase_percent_points: "+25" adds 25 percentage points to the duty rate
    (10% becomes 35%; goods with no rule go from 0% to 25%)
  - rate_multiplier: "x1.25" multiplies the rate (10% becomes 12.5%; a 0%
    rate stays 0%)
A rate never goes below 0.

Both costs are computed on the effective date Z (rates in force and FX rate of
that day, offers valid that day). hs_code_prefix limits the change to goods
whose HS code starts with it; destination_country (default: the receiving
location's country, else the company default) is where the goods are received.
"""

from datetime import date
from decimal import Decimal
from typing import List, Optional

from sqlalchemy.orm import Session

from core import countries, fx, services, sourcing
from core.errors import NotFoundError
from core.landed_cost import LandedCostEngine
from core.money import ZERO, dec, q4
from database.models import Location, Product


MAX_RATE = Decimal(1000)
DAYS_PER_YEAR = Decimal(365)
MAX_ALTERNATIVES = 5


def _annual(per_unit: Optional[Decimal], annual_demand: Decimal) -> Optional[Decimal]:
    return q4(per_unit * annual_demand) if per_unit is not None else None


def make_adjust(origin: str, hs_prefix: Optional[str], points: Optional[Decimal], multiplier: Optional[Decimal]):
    """The duty-rate change as a function the landed cost engine applies to matching goods."""

    def adjust(goods_origin: str, destination: str, hs_code: Optional[str], rate: Decimal) -> Decimal:
        if goods_origin != origin:
            return rate

        if hs_prefix and not (hs_code and hs_code.startswith(hs_prefix)):
            return rate

        changed = rate + points if points is not None else rate * multiplier
        return q4(max(ZERO, min(changed, MAX_RATE)))

    return adjust


def simulate(
    db: Session,
    company_id: int,
    origin_country: str,
    increase_percent_points: Optional[Decimal] = None,
    rate_multiplier: Optional[Decimal] = None,
    effective_from: Optional[date] = None,
    destination_country: Optional[str] = None,
    hs_code_prefix: Optional[str] = None,
    location_id: Optional[int] = None,
    limit: int = 200,
) -> dict:
    origin = countries.normalise(origin_country, "origin_country")
    destination = countries.normalise(destination_country, "destination_country")
    prefix = countries.normalise_hs_prefix(hs_code_prefix)
    points, multiplier = dec(increase_percent_points), dec(rate_multiplier)

    if not origin:
        raise ValueError("origin_country is required.")

    if (points is None) == (multiplier is None):
        raise ValueError("Give exactly one of increase_percent_points and rate_multiplier.")

    if multiplier is not None and multiplier < 0:
        raise ValueError("rate_multiplier cannot be negative.")

    if location_id is not None and db.query(Location.id).filter(
        Location.id == location_id, Location.company_id == company_id
    ).first() is None:
        raise NotFoundError("Location not found.")

    on = effective_from or date.today()
    converter = fx.Converter(db, company_id)
    engine = LandedCostEngine(db, company_id, converter, on)
    destination = destination or engine.destination(location_id)
    suppliers = services.supplier_map(db, company_id)
    products = db.query(Product).filter(Product.company_id == company_id).order_by(Product.id).all()
    offers = sourcing.active_offers(db, company_id, suppliers, converter, today=on)
    adjust = make_adjust(origin, prefix, points, multiplier)

    rows: List[dict] = []
    considered = without_supplier = incomplete = 0
    warnings: List[str] = []

    if destination is None:
        warnings.append(
            "No destination country: set a country on the receiving location or default_destination_country in "
            "the settings. Without it no duty is charged."
        )

    if not engine.table.count and points is not None and points != 0:
        warnings.append(
            "No duty rates are recorded, so the change adds a new duty of that many percentage points to goods "
            "from this country. A multiplier would change nothing."
        )

    for product in products:
        product_offers = offers.get(product.id, [])
        candidates = sourcing.candidates_for(product, product_offers, suppliers, converter)

        if not candidates:
            without_supplier += 1
            continue

        considered += 1
        current = sourcing.current_offer(product, product_offers, suppliers, converter)

        # Only goods the company buys from the country are affected.
        if (current.country_of_origin or product.country_of_origin) != origin:
            continue

        before = engine.compute(product, current, destination=destination, location_id=location_id)
        after = engine.compute(product, current, destination=destination, location_id=location_id, adjust=adjust)

        if before.total is None or after.total is None:
            incomplete += 1
            continue

        if before.total == after.total:
            continue

        annual_demand = (dec(product.daily_demand) or ZERO) * DAYS_PER_YEAR
        delta = after.total - before.total
        price = converter.to_base(product.price, product.price_currency, on)
        price = q4(price) if price is not None else None

        # Other offers for the same product, before and after.
        alternatives = []

        for candidate in candidates:
            if candidate.id == current.id and candidate.supplier_id == current.supplier_id:
                continue

            alt_before = engine.compute(
                product, candidate, destination=destination, location_id=location_id, standard_cost_fallback=False
            )
            alt_after = engine.compute(
                product, candidate, destination=destination, location_id=location_id, adjust=adjust,
                standard_cost_fallback=False,
            )

            if alt_before.total is None or alt_after.total is None:
                continue

            cheaper_after = alt_after.total < after.total
            cheaper_before = alt_before.total < before.total
            alternatives.append({
                "offer_id": candidate.id,
                "supplier_id": candidate.supplier_id,
                "supplier_name": candidate.supplier_name,
                "lead_time": candidate.lead_time,
                "reliability": candidate.reliability,
                "origin_country": alt_after.origin_country,
                "landed_before": alt_before.total,
                "landed_after": alt_after.total,
                "cheaper_after": cheaper_after,
                "newly_cheaper": cheaper_after and not cheaper_before,
                "saving_per_unit": q4(after.total - alt_after.total) if cheaper_after else None,
                "annual_saving": _annual(after.total - alt_after.total, annual_demand) if cheaper_after else None,
            })

        alternatives.sort(key=lambda a: (a["landed_after"], a["lead_time"], a["supplier_name"]))
        cheaper = [a for a in alternatives if a["cheaper_after"]]
        switch = cheaper[0] if cheaper else None

        rows.append({
            "product_id": product.id,
            "product_code": product.product_code,
            "product_name": product.name,
            "supplier_id": current.supplier_id,
            "supplier_name": current.supplier_name,
            "offer_id": current.id,
            "origin_country": before.origin_country,
            "destination_country": before.destination_country,
            "hs_code": before.hs_code,
            "cost_basis": before.cost_basis,
            "daily_demand": dec(product.daily_demand),
            "annual_demand": q4(annual_demand),
            "price": price,
            "landed_before": before.total,
            "landed_after": after.total,
            "delta_per_unit": q4(delta),
            "delta_percent": float(round(delta / before.total * 100, 4)) if before.total else None,
            "duty_rate_before": before.duty_rate_percent,
            "duty_rate_after": after.duty_rate_percent,
            "margin_before": q4(price - before.total) if price is not None else None,
            "margin_after": q4(price - after.total) if price is not None else None,
            "margin_percent_before": float(round((price - before.total) / price * 100, 2)) if price else None,
            "margin_percent_after": float(round((price - after.total) / price * 100, 2)) if price else None,
            "annual_cost_before": _annual(before.total, annual_demand),
            "annual_cost_after": _annual(after.total, annual_demand),
            "annual_cost_delta": _annual(delta, annual_demand),
            "annual_margin_delta": _annual(-delta, annual_demand),
            "flags": list(after.flags),
            "switch": switch,
            "alternatives": alternatives[:MAX_ALTERNATIVES],
        })

    rows.sort(key=lambda r: (-abs(r["annual_cost_delta"]), r["product_code"]))

    def total(key: str, only: Optional[List[dict]] = None) -> Decimal:
        return q4(sum((r[key] for r in (only if only is not None else rows) if r[key] is not None), ZERO))

    priced = [r for r in rows if r["margin_before"] is not None]
    switches = [r for r in rows if r["switch"]]
    shown = rows[:limit]

    return {
        "origin_country": origin,
        "origin_country_name": countries.name_of(origin),
        "destination_country": destination,
        "effective_from": on,
        "mode": "percentage_points" if points is not None else "multiplier",
        "increase_percent_points": points,
        "rate_multiplier": multiplier,
        "hs_code_prefix": prefix,
        "base_currency": converter.base,
        "duty_basis": engine.basis,
        "summary": {
            "skus_considered": considered,
            "skus_without_supplier": without_supplier,
            "skus_affected": len(rows),
            "skus_incomplete": incomplete,
            "skus_with_cheaper_alternative": len(switches),
            "annual_cost_before": total("annual_cost_before"),
            "annual_cost_after": total("annual_cost_after"),
            "annual_cost_delta": total("annual_cost_delta"),
            "annual_margin_delta": total("annual_margin_delta"),
            # Margin totals cover the affected SKUs that have a selling price (price - landed cost, per year).
            "annual_margin_before": q4(sum(((r["price"] - r["landed_before"]) * r["annual_demand"] for r in priced), ZERO)),
            "annual_margin_after": q4(sum(((r["price"] - r["landed_after"]) * r["annual_demand"] for r in priced), ZERO)),
            "skus_without_price": len(rows) - len(priced),
            "annual_saving_if_switched": q4(sum((r["switch"]["annual_saving"] or ZERO for r in switches), ZERO)),
        },
        "rows": shown,
        "truncated": len(rows) > len(shown),
        "warnings": warnings,
    }
