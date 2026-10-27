"""
Digital-twin simulation engine.

Projects one product's inventory day by day:

    start of day   receive shipments due today
    during day     serve demand (unmet demand = lost sales)
    end of day     if inventory position ≤ reorder point, place an
                   order up to the order-up-to level

Scenarios (the "disruption window" is the first `disruption_days`
days, or the whole horizon when disruption_days is 0):

    baseline          no disruption
    supplier_delay    orders placed in the window take lead time + disruption_days
    transport_delay   every shipment due in the window arrives disruption_days late
    supplier_failure  no orders can be placed and open orders due in the
                      window are lost
    demand_spike      demand × demand_multiplier during the window
    location_closed   (3.4, network map) the site is shut: nothing is served (all demand
                      is lost), no orders are placed, and shipments due in the window
                      wait at the gate and arrive the day it reopens

Perishable stock (lots with expiry dates, or a shelf life for receipts)
is served earliest-expiring first; what is left after its last usable
day is removed that night and counted as waste.

Manufactured products (a bill of materials) are replenished by production:
an order can only be as large as the components on hand that day allow
(component stock / gross quantity per unit, the smallest wins: the
bottleneck); components are used up by it and topped up by their receipts.

A deterministic run gives the expected path. Monte Carlo runs add
random demand noise and late deliveries (probability 1 − reliability)
to estimate the stockout probability and an inventory range.
"""

from dataclasses import dataclass, field
from math import ceil
from typing import List, Optional, Sequence, Tuple

import numpy as np

from core.risk import RISK_SCORES


SCENARIOS = (
    "baseline",
    "supplier_delay",
    "transport_delay",
    "supplier_failure",
    "demand_spike",
    "location_closed",
)


@dataclass
class SimulationInput:
    inventory: float
    daily_demand: Sequence[float]
    lead_time: Optional[float]
    reliability: float = 1.0
    inbound: List[Tuple[int, float]] = field(default_factory=list)
    reorder_point: Optional[float] = None
    order_up_to: Optional[float] = None
    horizon_days: int = 30
    scenario: str = "baseline"
    disruption_days: int = 0
    demand_multiplier: float = 1.0
    demand_std: float = 0.0
    # Lots in the starting stock: (last usable day, quantity), day 1 = today.
    # The rest of `inventory` does not expire. Receipts expire
    # shelf_life_days after arrival when set. Expired stock leaves as waste.
    lots: List[Tuple[int, float]] = field(default_factory=list)
    shelf_life_days: Optional[int] = None
    # Manufactured products: replenishment orders are production orders,
    # capped by the components available on the day they are placed.
    components: List["ComponentSupply"] = field(default_factory=list)


@dataclass
class ComponentSupply:
    """
    A component of the simulated product: gross quantity per unit produced,
    the stock this product may use (day 1) and receipts as (day, quantity).
    """

    code: str
    per_unit: float
    stock: float
    inbound: List[Tuple[int, float]] = field(default_factory=list)


def _demand_for_day(inp: SimulationInput, day: int) -> float:
    series = list(inp.daily_demand) or [0.0]
    index = min(day - 1, len(series) - 1)
    return max(float(series[index]), 0.0)


def _in_window(inp: SimulationInput, day: int) -> bool:
    if inp.scenario == "baseline":
        return False

    window = inp.disruption_days if inp.disruption_days > 0 else inp.horizon_days
    return day <= window


def _arrival_day(inp: SimulationInput, due_day: int) -> Optional[int]:
    """
    Apply scenario effects to a shipment due on `due_day`.
    Returns None when the shipment is lost.
    """

    if inp.scenario == "supplier_failure" and _in_window(inp, due_day):
        return None

    if inp.scenario == "transport_delay" and _in_window(inp, due_day):
        return due_day + inp.disruption_days

    if inp.scenario == "location_closed" and _in_window(inp, due_day):
        return due_day if inp.disruption_days <= 0 else inp.disruption_days + 1

    return due_day


def _late_days(inp: SimulationInput, rng) -> int:
    if rng is None or inp.lead_time is None:
        return 0

    if rng.random() < inp.reliability:
        return 0

    worst = max(1, ceil((inp.lead_time or 1) * 0.5))
    return int(rng.integers(1, worst + 1))


def _run_once(inp: SimulationInput, rng=None) -> dict:
    pipeline = {}

    def schedule(due_day: int, qty: float):
        arrival = _arrival_day(inp, due_day)

        if arrival is not None:
            pipeline[arrival] = pipeline.get(arrival, 0.0) + qty

    for due_day, qty in inp.inbound:
        schedule(max(int(due_day), 1) + _late_days(inp, rng), float(qty))

    inventory = max(float(inp.inventory), 0.0)

    # Stock in buckets [last usable day or None, quantity], served
    # earliest-expiring first (FEFO). Without lots or shelf life this is
    # one bucket that never expires: the plain model.
    in_lots = [[int(day), float(qty)] for day, qty in inp.lots if qty > 0]
    buckets = in_lots + [[None, max(inventory - sum(q for _, q in in_lots), 0.0)]]
    rows = []
    total_demand = 0.0
    total_lost = 0.0
    total_waste = 0.0

    # Components (manufactured products only): stock left for production.
    parts = {c.code: max(float(c.stock), 0.0) for c in inp.components}
    part_receipts = {}

    for c in inp.components:
        for due_day, qty in c.inbound:
            part_receipts.setdefault(max(int(due_day), 1), []).append((c.code, float(qty)))

    produced = 0.0
    first_capped_day = None
    binding = None

    for day in range(1, inp.horizon_days + 1):
        for code, qty in part_receipts.get(day, ()):
            parts[code] += qty

        expired = sum(q for last, q in buckets if last is not None and last < day)
        buckets = [b for b in buckets if b[0] is None or b[0] >= day]
        inventory -= expired
        total_waste += expired

        received = pipeline.pop(day, 0.0)
        inventory += received

        if received > 0:
            buckets.append([day + inp.shelf_life_days - 1 if inp.shelf_life_days else None, received])

        demand = _demand_for_day(inp, day)

        if inp.scenario == "demand_spike" and _in_window(inp, day):
            demand *= inp.demand_multiplier

        if rng is not None and inp.demand_std > 0:
            demand = max(0.0, demand + rng.normal(0, inp.demand_std))

        closed = inp.scenario == "location_closed" and _in_window(inp, day)
        served = 0.0 if closed else min(inventory, demand)
        lost = demand - served
        inventory -= served
        left = served

        for bucket in sorted(buckets, key=lambda b: (b[0] is None, b[0] or 0)):
            take = min(bucket[1], left)
            bucket[1] -= take
            left -= take

            if left <= 0:
                break

        total_demand += demand
        total_lost += lost

        ordered = 0.0
        can_order = (
            inp.reorder_point is not None
            and inp.order_up_to is not None
            and inp.lead_time is not None
            and not (inp.scenario in ("supplier_failure", "location_closed") and _in_window(inp, day))
        )

        if can_order:
            position = inventory + sum(pipeline.values())

            if position <= inp.reorder_point:
                ordered = max(inp.order_up_to - position, 0.0)

                if ordered > 0 and inp.components:
                    # Production can only use the components on hand today.
                    limits = {c.code: parts[c.code] / c.per_unit for c in inp.components if c.per_unit > 0}
                    short = min(limits, key=lambda code: (limits[code], code)) if limits else None

                    if short is not None and limits[short] < ordered - 1e-9:
                        ordered = limits[short] if limits[short] > 1e-9 else 0.0
                        first_capped_day = first_capped_day or day
                        binding = binding or short

                    for c in inp.components:
                        parts[c.code] = max(parts[c.code] - ordered * c.per_unit, 0.0)

                    produced += ordered

                if ordered > 0:
                    lead = inp.lead_time

                    if inp.scenario == "supplier_delay" and _in_window(inp, day):
                        lead += inp.disruption_days

                    due = day + max(1, ceil(lead)) + _late_days(inp, rng)
                    schedule(due, ordered)

        rows.append(
            {
                "day": day,
                "demand": round(demand, 2),
                "received": round(received, 2),
                "ordered": round(ordered, 2),
                "inventory": round(inventory, 2),
                "lost_sales": round(lost, 2),
                "expired": round(expired, 2),
            }
        )

    # Stockout day = first day a customer's demand could not be met.
    stockout_day = next((r["day"] for r in rows if r["lost_sales"] > 0), None)

    fill_rate = 1.0 if total_demand <= 0 else (total_demand - total_lost) / total_demand

    return {
        "daily": rows,
        "stockout_day": stockout_day,
        "lost_sales": round(total_lost, 2),
        "fill_rate": round(fill_rate, 4),
        "waste": round(total_waste, 2),
        "production": (
            {
                "produced": round(produced, 2),
                "first_capped_day": first_capped_day,
                "binding_component": binding,
                "components_left": {code: round(qty, 2) for code, qty in parts.items()},
            }
            if inp.components else None
        ),
    }


def _classify(deterministic: dict, stockout_probability: Optional[float]) -> str:
    if deterministic["fill_rate"] < 0.8:
        return "CRITICAL"

    if deterministic["stockout_day"] is not None:
        return "HIGH"

    if stockout_probability is not None and stockout_probability >= 0.2:
        return "MEDIUM"

    return "LOW"


def simulate(inp: SimulationInput, runs: int = 200, seed: Optional[int] = 42) -> dict:
    if inp.scenario not in SCENARIOS:
        raise ValueError(
            f"Unsupported scenario '{inp.scenario}'. "
            f"Choose one of: {', '.join(SCENARIOS)}"
        )

    if inp.horizon_days < 1:
        raise ValueError("horizon_days must be at least 1.")

    deterministic = _run_once(inp)

    stockout_probability = None
    bands = None
    expected_lost_sales = None
    expected_waste = None

    if runs and runs > 0:
        rng = np.random.default_rng(seed)
        paths = []
        stockouts = 0
        lost = []
        waste = []

        for _ in range(runs):
            result = _run_once(inp, rng)
            paths.append([r["inventory"] for r in result["daily"]])
            lost.append(result["lost_sales"])
            waste.append(result["waste"])

            if result["stockout_day"] is not None:
                stockouts += 1

        matrix = np.array(paths)
        p10, p50, p90 = np.percentile(matrix, [10, 50, 90], axis=0)

        stockout_probability = round(stockouts / runs, 4)
        expected_lost_sales = round(float(np.mean(lost)), 2)
        expected_waste = round(float(np.mean(waste)), 2)
        bands = [
            {
                "day": day,
                "p10": round(float(p10[i]), 2),
                "p50": round(float(p50[i]), 2),
                "p90": round(float(p90[i]), 2),
            }
            for i, day in enumerate(range(1, inp.horizon_days + 1))
        ]

    risk = _classify(deterministic, stockout_probability)

    return {
        "scenario": inp.scenario,
        "horizon_days": inp.horizon_days,
        "disruption_days": inp.disruption_days,
        "demand_multiplier": inp.demand_multiplier,
        "risk": risk,
        "risk_score": RISK_SCORES[risk],
        "stockout_expected": deterministic["stockout_day"] is not None,
        "stockout_day": deterministic["stockout_day"],
        "lost_sales": deterministic["lost_sales"],
        "fill_rate": deterministic["fill_rate"],
        "stockout_probability": stockout_probability,
        "expected_lost_sales": expected_lost_sales,
        # Stock that expires unsold (lots / shelf life); 0 for products without expiry.
        "waste": deterministic["waste"],
        "expected_waste": expected_waste,
        # Manufactured products: production capped by components (None otherwise).
        "production": deterministic["production"],
        "monte_carlo_runs": runs or 0,
        "daily": deterministic["daily"],
        "bands": bands,
    }
