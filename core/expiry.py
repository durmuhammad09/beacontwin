"""
Expiry risk: stock of lot-tracked products that will expire before it is used.

For each product and location, its unexpired lots are consumed earliest
expiry first (FEFO) at the planning demand of that location (the same daily
demand the risk reports use). Whatever a lot still holds on its expiry date
is at risk. Lots already expired are listed too, entirely at risk, until
they are written off.
"""

from datetime import date, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from core import lots, services
from core.money import ZERO, dec, q4
from core.money import total as exact_sum


def expiry_risk_report(
    db: Session, company_id: int, location_id: Optional[int] = None, days: int = 30, today: Optional[date] = None,
) -> dict:
    """
    Lots expiring within `days` (or already expired) with stock that will not
    be used in time, for one location or every location. Values at unit
    cost in the base currency.
    """

    today = today or date.today()
    horizon = today + timedelta(days=days)
    rows_by_level = {}

    for product_id, loc_id, lot_id, lot_code, expiry, on_hand in lots.lot_levels_for(db, company_id, None, location_id):
        rows_by_level.setdefault((product_id, loc_id), []).append((lot_id, lot_code, expiry, on_hand))

    if not rows_by_level:
        return _report(today, days, location_id, [], None)

    ctx = services._Context(db, company_id)
    rows = []

    for (product_id, loc_id), level_lots in rows_by_level.items():
        product = ctx.product_by_id[product_id]
        demand, estimated = ctx.location_demand(product_id, loc_id)
        unit_cost = ctx.valuation(product)["unit_cost_base"]
        projection = lots.fefo_projection(
            [((lot_id, code), expiry, float(qty)) for lot_id, code, expiry, qty in level_lots], demand, today,
        )
        balances = {lot_id: q4(qty) for lot_id, _, _, qty in level_lots}

        for p in projection:
            (lot_id, code), expiry = p["key"], next(e for i, _, e, _ in level_lots if i == p["key"][0])

            if expiry is None or expiry > horizon or p["at_risk"] <= 0:
                continue

            at_risk = min(q4(dec(p["at_risk"])), balances[lot_id])
            rows.append({
                "product_id": product_id,
                "product_code": product.product_code,
                "product_name": product.name,
                "location_id": loc_id,
                "location_code": ctx.location(loc_id).code,
                "lot_id": lot_id,
                "lot_code": code,
                "expiry_date": expiry,
                "days_to_expiry": p["days_to_expiry"],
                "status": "EXPIRED" if expiry < today else "AT_RISK",
                "on_hand": balances[lot_id],
                "expected_use": q4(balances[lot_id] - at_risk),
                "at_risk_quantity": at_risk,
                "at_risk_value": q4(at_risk * unit_cost) if unit_cost is not None else None,
                "daily_demand": round(demand, 4),
                "demand_estimated": estimated,
            })

    rows.sort(key=lambda r: (r["expiry_date"], r["product_code"], r["location_code"], r["lot_code"]))
    return _report(today, days, location_id, rows, ctx.currencies.base)


def _report(today, days, location_id, rows, currency) -> dict:
    expired = [r for r in rows if r["status"] == "EXPIRED"]
    values = [r["at_risk_value"] for r in rows if r["at_risk_value"] is not None]

    return {
        "as_of": today,
        "days": days,
        "location_id": location_id,
        "base_currency": currency,
        "summary": {
            "lots_at_risk": len(rows),
            "quantity_at_risk": exact_sum(r["at_risk_quantity"] for r in rows) if rows else ZERO,
            "value_at_risk": exact_sum(values) if values else ZERO,
            "value_complete": len(values) == len(rows),
            "expired_lots": len(expired),
            "expired_quantity": exact_sum(r["at_risk_quantity"] for r in expired) if expired else ZERO,
        },
        "lots": rows,
    }
