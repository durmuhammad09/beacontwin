"""
Inventory policy: safety stock, reorder point and order quantity.

    Safety stock   SS  = z · sqrt(L·σd² + d²·σL²)
    Reorder point  ROP = d·L + SS
    Order-up-to    S   = d·(L + R) + SS
    Order qty      Q   = S − inventory position     (when position ≤ ROP)

d   mean daily demand          σd  std-dev of daily demand
L   supplier lead time (days)  σL  std-dev of lead time
R   review period (days)       z   service-level factor

When there is no demand history, σd is assumed to be 25% of the
mean. Lead-time variability is estimated from supplier reliability:
σL = L · (1 − reliability). Both assumptions are flagged in the output.
"""

from statistics import NormalDist
from typing import Optional

from core.sourcing import round_order_qty
from core.thresholds import DEFAULT_THRESHOLDS, Thresholds


ASSUMED_DEMAND_CV = 0.25


def service_level_z(service_level: float) -> float:
    service_level = min(max(float(service_level), 0.5), 0.9999)
    return NormalDist().inv_cdf(service_level)


def replenishment_plan(
    inventory: float,
    daily_demand: float,
    lead_time: Optional[float],
    reliability: Optional[float],
    on_order: float = 0.0,
    demand_std: Optional[float] = None,
    t: Thresholds = DEFAULT_THRESHOLDS,
    safety_stock_override: Optional[float] = None,
    moq: Optional[float] = None,
    order_multiple: Optional[float] = None,
) -> dict:
    """
    moq / order_multiple: the supplier's ordering terms. The recommended
    quantity is rounded up to satisfy them (see core.sourcing.round_order_qty);
    unrounded_order_qty keeps what was actually needed.
    """
    inventory = max(float(inventory or 0), 0.0)
    demand = max(float(daily_demand or 0), 0.0)
    on_order = max(float(on_order or 0), 0.0)
    position = inventory + on_order

    assumptions = []

    if lead_time is None:
        return {
            "action": "ASSIGN_SUPPLIER",
            "inventory_position": round(position, 2),
            "on_order": round(on_order, 2),
            "safety_stock": None,
            "reorder_point": None,
            "order_up_to": None,
            "recommended_order_qty": 0,
            "unrounded_order_qty": 0.0,
            "rounding_reason": None,
            "assumptions": ["No supplier assigned; cannot compute a reorder point"],
        }

    lead_time = max(float(lead_time), 0.0)
    reliability = min(max(float(reliability if reliability is not None else 1.0), 0.0), 1.0)

    if demand <= 0:
        return {
            "action": "NO_DEMAND",
            "inventory_position": round(position, 2),
            "on_order": round(on_order, 2),
            "safety_stock": 0.0,
            "reorder_point": 0.0,
            "order_up_to": 0.0,
            "recommended_order_qty": 0,
            "unrounded_order_qty": 0.0,
            "rounding_reason": None,
            "assumptions": [],
        }

    if safety_stock_override is not None:
        safety_stock = max(float(safety_stock_override), 0.0)
        assumptions.append("Safety stock set manually for this location")
    else:
        if demand_std is None:
            demand_std = demand * ASSUMED_DEMAND_CV
            assumptions.append(
                f"Demand variability assumed at {ASSUMED_DEMAND_CV:.0%} of mean (no history)"
            )

        lead_time_std = lead_time * (1 - reliability)
        assumptions.append(
            f"Lead-time variability estimated from {reliability:.0%} supplier reliability"
        )

        z = service_level_z(t.service_level)
        safety_stock = z * ((lead_time * demand_std ** 2 + demand ** 2 * lead_time_std ** 2) ** 0.5)

    reorder_point = demand * lead_time + safety_stock
    order_up_to = demand * (lead_time + t.review_period_days) + safety_stock

    if position <= reorder_point:
        action = "REORDER_NOW"
        quantity = max(order_up_to - position, 0.0)
    else:
        action = "OK"
        quantity = 0.0

    rounded, rounding_reason = round_order_qty(quantity, moq, order_multiple)

    return {
        "action": action,
        "inventory_position": round(position, 2),
        "on_order": round(on_order, 2),
        "safety_stock": round(safety_stock, 2),
        "reorder_point": round(reorder_point, 2),
        "order_up_to": round(order_up_to, 2),
        "recommended_order_qty": rounded,
        "unrounded_order_qty": round(quantity, 2),
        "rounding_reason": rounding_reason,
        "days_until_reorder": (
            round((position - reorder_point) / demand, 1)
            if position > reorder_point
            else 0.0
        ),
        "service_level": t.service_level,
        "assumptions": assumptions,
    }
