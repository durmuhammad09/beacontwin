"""
Saved scenarios (3.10): planners save a what-if, run it, compare up to four side by side, share it and export it.

Kinds (the engine)
    SIMULATION   core.services.simulate_product for every product in the scope (one product, a location, a
                 supplier's products or the whole network) with a demand / supply what-if (core.simulation.SCENARIOS).
    DISRUPTION   a supplier or location closed for N days (core.network): the products it affects are simulated
                 with supplier_failure / location_closed, most exposed first.
    (The tariff what-if of 3.6 is a different shape - landed cost per SKU, no inventory path - and stays on its own
    endpoint; it is not a scenario kind.)

Running
    A scope of up to SCENARIO_INLINE_MAX_PRODUCTS products runs inside the request. A larger one is QUEUED; the worker
    (worker.py, job "scenarios") claims it with FOR UPDATE SKIP LOCKED, runs it and reports progress (processed / total,
    committed every SCENARIO_PROGRESS_EVERY products). A RUNNING scenario whose heartbeat (updated_at) is older than
    SCENARIO_STALE_MINUTES is requeued (at most SCENARIO_MAX_ATTEMPTS tries), then FAILED. The final write is a
    compare-and-swap on (status RUNNING, attempt), so a run that was taken over can never overwrite the newer one.

Metrics (the same for every scenario, so they compare; base currency; all over the scenario's horizon)
    stockout probability   average and maximum over the products (Monte Carlo share of runs with a stockout)
    lost sales             expected units, and their value at selling price
    inventory value        average and end-of-horizon stock at unit cost
    cost                   purchasing (replenishment orders placed) + holding (annual rate x average value) + waste
    emissions              tCO2e of those replenishment orders (core/emissions.py method); null with a flag when the
                           company's factors, weights or lanes do not cover them
A figure that cannot be computed (no cost, no price) is null and named in `notes`, never guessed.

Visibility
    PRIVATE: the creator and the company's OWNER / ADMIN. COMPANY: every user of the company (read-only).
    Anything else is 404, the same as a scenario that does not exist. Creating, running, cancelling, editing and
    deleting need OWNER, ADMIN or BUYER, and only the creator or an OWNER / ADMIN may change a scenario.
"""

import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import null, or_, update
from sqlalchemy.orm import Session

from core import emissions, network, services
from core.errors import ConflictError, NotFoundError
from core.money import ZERO, dec, q4
from database.models import (
    SCENARIO_KINDS,
    SCENARIO_SCOPES,
    SCENARIO_VISIBILITIES,
    Company,
    Location,
    Scenario,
)
from database.region import deployment_region
from database.session import utcnow


MANAGER_ROLES = ("OWNER", "ADMIN")
PLANNER_ROLES = ("OWNER", "ADMIN", "BUYER")

MAX_SCENARIOS_PER_COMPANY = 500
MAX_PRODUCTS = 2000  # products simulated by one scenario (the rest of a larger scope is reported as truncated)
MAX_RESULT_ROWS = 200  # product rows stored in results (totals always cover every simulated product)
MAX_COMPARE = 4
ACTIVE = ("QUEUED", "RUNNING")

COMPARE_METRICS = (
    # key, label, unit, lower_is_better
    ("stockout_probability_avg", "Stockout probability (average)", "ratio", True),
    ("stockout_probability_max", "Stockout probability (worst product)", "ratio", True),
    ("lost_units", "Lost sales (units)", "units", True),
    ("lost_value", "Lost sales (value)", "money", True),
    ("inventory_value_avg", "Inventory value (average)", "money", None),
    ("inventory_value_end", "Inventory value (end of horizon)", "money", None),
    ("cost_total", "Cost (purchasing + holding + waste)", "money", True),
    ("emissions_tco2e", "Emissions (tCO2e, estimate)", "tco2e", True),
)


def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        raise RuntimeError(f"{name} must be a whole number.") from None

    if not low <= value <= high:
        raise RuntimeError(f"{name} must be between {low} and {high}.")

    return value


def inline_max_products() -> int:
    return _int_env("SCENARIO_INLINE_MAX_PRODUCTS", 10, 0, 200)


def progress_every() -> int:
    return _int_env("SCENARIO_PROGRESS_EVERY", 5, 1, 100)


def stale_minutes() -> int:
    return _int_env("SCENARIO_STALE_MINUTES", 30, 5, 24 * 60)


def max_attempts() -> int:
    return _int_env("SCENARIO_MAX_ATTEMPTS", 3, 1, 10)


def validate_env() -> None:
    inline_max_products(), progress_every(), stale_minutes(), max_attempts()


# ============================================================
# PARAMETERS (validated per kind)
# ============================================================

class SimulationParams(BaseModel):
    """SIMULATION: what changes, for how long, and how the products are simulated."""

    model_config = ConfigDict(extra="forbid")

    scenario: Literal["baseline", "supplier_delay", "transport_delay", "supplier_failure", "demand_spike", "location_closed"] = "supplier_delay"
    disruption_days: int = Field(default=7, ge=0, le=365, description="Length of the disruption window; 0 = the whole horizon.")
    demand_multiplier: float = Field(default=1.0, ge=0.1, le=10)
    horizon_days: int = Field(default=30, ge=7, le=365)
    monte_carlo_runs: int = Field(default=50, ge=0, le=200)
    replenish: bool = True
    use_forecast: bool = True
    holding_rate_percent: float = Field(default=20, ge=0, le=100, description="Annual holding cost as a share of inventory value.")


class DisruptionParams(BaseModel):
    """DISRUPTION: the supplier / location of the scope is closed for `days`."""

    model_config = ConfigDict(extra="forbid")

    days: int = Field(default=14, ge=1, le=365)
    max_products: int = Field(default=200, ge=1, le=network.DISRUPTION_MAX_PRODUCTS)
    monte_carlo_runs: int = Field(default=50, ge=0, le=200)
    holding_rate_percent: float = Field(default=20, ge=0, le=100)


PARAMS = {"SIMULATION": SimulationParams, "DISRUPTION": DisruptionParams}


def validate_parameters(kind: str, parameters) -> dict:
    """The parameters with defaults filled in; ValueError (never echoing the input) when invalid."""

    if kind not in PARAMS:
        raise ValueError(f"kind must be one of: {', '.join(SCENARIO_KINDS)}.")

    try:
        return PARAMS[kind].model_validate(parameters or {}).model_dump()
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'parameters'}: {e['msg']}" for e in exc.errors()[:5])
        raise ValueError(f"Invalid parameters: {problems}") from None


# ============================================================
# WHO MAY DO WHAT
# ============================================================

@dataclass(frozen=True)
class Viewer:
    """The signed-in user (or API key principal) a scenario operation acts for."""

    user_id: int
    role: str

    @property
    def is_manager(self) -> bool:
        return self.role in MANAGER_ROLES

    @property
    def can_plan(self) -> bool:
        return self.role in PLANNER_ROLES


def viewer_of(user) -> Viewer:
    return Viewer(user_id=user.id, role=user.role)


def _visible(db: Session, company_id: int, viewer: Viewer):
    query = db.query(Scenario).filter(Scenario.company_id == company_id)

    if not viewer.is_manager:
        query = query.filter(or_(Scenario.created_by == viewer.user_id, Scenario.visibility == "COMPANY"))

    return query


def get_visible(db: Session, company_id: int, viewer: Viewer, scenario_id: int) -> Scenario:
    scenario = _visible(db, company_id, viewer).filter(Scenario.id == scenario_id).first()

    if scenario is None:
        raise NotFoundError("Scenario not found.")

    return scenario


def can_modify(scenario: Scenario, viewer: Viewer) -> bool:
    return viewer.can_plan and (viewer.is_manager or scenario.created_by == viewer.user_id)


def get_editable(db: Session, company_id: int, viewer: Viewer, scenario_id: int) -> Scenario:
    """A visible scenario the viewer may change: 404 when not visible, 403-style refusal (ConflictError-free) otherwise."""

    scenario = get_visible(db, company_id, viewer, scenario_id)

    if not can_modify(scenario, viewer):
        raise PermissionError("Only the scenario's creator or an administrator can change it.")

    return scenario


def list_visible(db: Session, company_id: int, viewer: Viewer, status: Optional[str] = None, limit: int = 200) -> List[Scenario]:
    query = _visible(db, company_id, viewer)

    if status:
        query = query.filter(Scenario.status == status)

    return query.order_by(Scenario.created_at.desc(), Scenario.id.desc()).limit(max(1, min(limit, 500))).all()


# ============================================================
# SCOPE -> PRODUCTS
# ============================================================

def _check_scope(scope: str, kind: str, product_id, location_id, supplier_id) -> None:
    if scope not in SCENARIO_SCOPES:
        raise ValueError(f"scope must be one of: {', '.join(SCENARIO_SCOPES)}.")

    if kind == "DISRUPTION" and scope not in ("SUPPLIER", "LOCATION"):
        raise ValueError("A disruption scenario needs the supplier or location that is closed (scope SUPPLIER or LOCATION).")

    wanted = {
        "PRODUCT": (product_id is not None and supplier_id is None, "A product scenario needs product_id (location_id optional)."),
        "LOCATION": (location_id is not None and product_id is None and supplier_id is None, "A location scenario needs location_id only."),
        "SUPPLIER": (supplier_id is not None and product_id is None and location_id is None, "A supplier scenario needs supplier_id only."),
        "NETWORK": (product_id is None and location_id is None and supplier_id is None, "A network scenario takes no product, location or supplier."),
    }[scope]

    if not wanted[0]:
        raise ValueError(wanted[1])


def _check_references(db: Session, company_id: int, product_id, location_id, supplier_id) -> None:
    if product_id is not None:
        services.get_product(db, company_id, product_id)

    if supplier_id is not None:
        services.get_supplier(db, company_id, supplier_id)

    if location_id is not None and db.query(Location.id).filter(Location.company_id == company_id, Location.id == location_id).first() is None:
        raise NotFoundError("Location not found.")


def _plan(scenario: Scenario) -> dict:
    """How each product of the scenario is simulated (from its kind and parameters)."""

    p = scenario.parameters or {}

    if scenario.kind == "DISRUPTION":
        node_location = scenario.scope == "LOCATION"
        days = int(p.get("days", 14))
        return {
            "scenario": "location_closed" if node_location else "supplier_failure",
            "disruption_days": days, "demand_multiplier": 1.0, "horizon_days": min(max(30, days + 14), 365),
            "runs": int(p.get("monte_carlo_runs", 50)), "replenish": True, "use_forecast": True,
            "holding_rate": float(p.get("holding_rate_percent", 20)), "max_products": int(p.get("max_products", 200)),
        }

    return {
        "scenario": p.get("scenario", "supplier_delay"), "disruption_days": int(p.get("disruption_days", 7)),
        "demand_multiplier": float(p.get("demand_multiplier", 1.0)), "horizon_days": int(p.get("horizon_days", 30)),
        "runs": int(p.get("monte_carlo_runs", 50)), "replenish": bool(p.get("replenish", True)),
        "use_forecast": bool(p.get("use_forecast", True)), "holding_rate": float(p.get("holding_rate_percent", 20)),
        "max_products": MAX_PRODUCTS,
    }


def select_items(db: Session, scenario: Scenario):
    """
    (ctx, items, in_scope): the (product, location_id) pairs to simulate, most exposed first for a disruption, else
    by product code; at most MAX_PRODUCTS; in_scope counts the products before that cap.
    """

    company_id = scenario.company_id
    ctx = services._Context(db, company_id)
    plan = _plan(scenario)

    if scenario.kind == "DISRUPTION":
        node_type = "location" if scenario.scope == "LOCATION" else "supplier"
        node = network.get_node(db, company_id, node_type, scenario.location_id or scenario.supplier_id)
        affected = network._affected(ctx, node_type, node)
        location_id = node.id if node_type == "location" else None
        items = [(h["product"], location_id) for h in affected[: plan["max_products"]]]
        return ctx, items, len(affected)

    products = sorted(ctx.products, key=lambda p: p.product_code)

    if scenario.scope == "PRODUCT":
        found = ctx.product_by_id.get(scenario.product_id)
        pairs = [(found, scenario.location_id)] if found is not None else []
    elif scenario.scope == "LOCATION":
        pairs = [(p, scenario.location_id) for p in products if scenario.location_id in ctx.product_locations(p.id)]
    elif scenario.scope == "SUPPLIER":
        pairs = []

        for p in products:
            offer = ctx.current_offer(p)

            if (offer is not None and offer.supplier_id == scenario.supplier_id) or (offer is None and p.supplier_id == scenario.supplier_id):
                pairs.append((p, None))
    else:
        pairs = [(p, None) for p in products]

    return ctx, pairs[:MAX_PRODUCTS], len(pairs)


# ============================================================
# CREATE / START / CANCEL
# ============================================================

def create(
    db: Session, company_id: int, viewer: Viewer, *, name: str, scope: str, kind: str, parameters,
    description: Optional[str] = None, product_id: Optional[int] = None, location_id: Optional[int] = None,
    supplier_id: Optional[int] = None, visibility: str = "PRIVATE", run: bool = True,
) -> Scenario:
    name = (name or "").strip()

    if not name or len(name) > 120:
        raise ValueError("Give the scenario a name of 1 to 120 characters.")

    if visibility not in SCENARIO_VISIBILITIES:
        raise ValueError(f"visibility must be one of: {', '.join(SCENARIO_VISIBILITIES)}.")

    _check_scope(scope, kind, product_id, location_id, supplier_id)
    clean = validate_parameters(kind, parameters)
    _check_references(db, company_id, product_id, location_id, supplier_id)

    if db.query(Scenario.id).filter(Scenario.company_id == company_id).count() >= MAX_SCENARIOS_PER_COMPANY:
        raise ConflictError(f"A company can keep {MAX_SCENARIOS_PER_COMPANY} saved scenarios. Delete old ones first.")

    scenario = Scenario(
        company_id=company_id, name=name, description=(description or "").strip()[:2000] or None, created_by=viewer.user_id,
        scope=scope, product_id=product_id, location_id=location_id, supplier_id=supplier_id, kind=kind,
        parameters=clean, status="DRAFT", visibility=visibility,
    )
    db.add(scenario)
    db.commit()

    if run:
        return start(db, scenario)

    return scenario


def start(db: Session, scenario: Scenario) -> Scenario:
    """Run a scenario now (small scope) or queue it for the worker (large scope). Results of an earlier run are cleared."""

    if scenario.status in ACTIVE:
        raise ConflictError("This scenario is already queued or running.")

    scenario_id, company_id = scenario.id, scenario.company_id
    _, items, _ = select_items(db, scenario)
    inline = len(items) <= inline_max_products()
    now = utcnow()
    values = {
        "results": null(), "error": None, "progress": 0, "processed_items": 0, "total_items": len(items),
        "cancel_requested": False, "finished_at": None, "attempts": 1 if inline else 0,
        "status": "RUNNING" if inline else "QUEUED", "queued_at": now, "started_at": now if inline else None,
    }
    taken = db.execute(
        update(Scenario).where(
            Scenario.id == scenario_id, Scenario.company_id == company_id, Scenario.status.notin_(ACTIVE)
        ).values(**values).execution_options(synchronize_session=False)
    ).rowcount
    db.commit()

    if taken != 1:
        raise ConflictError("This scenario is already queued or running.")

    db.expire_all()

    if inline:
        execute(db, scenario_id, company_id)

    return db.get(Scenario, scenario_id)


def cancel(db: Session, scenario: Scenario) -> Scenario:
    scenario_id, company_id = scenario.id, scenario.company_id
    now = utcnow()
    queued = db.execute(
        update(Scenario).where(Scenario.id == scenario_id, Scenario.company_id == company_id, Scenario.status == "QUEUED")
        .values(status="CANCELLED", finished_at=now).execution_options(synchronize_session=False)
    ).rowcount
    running = 0

    if not queued:
        running = db.execute(
            update(Scenario).where(Scenario.id == scenario_id, Scenario.company_id == company_id, Scenario.status == "RUNNING")
            .values(cancel_requested=True).execution_options(synchronize_session=False)
        ).rowcount

    db.commit()

    if not queued and not running:
        raise ConflictError("Only a queued or running scenario can be cancelled.")

    db.expire_all()
    return db.get(Scenario, scenario_id)


def delete(db: Session, scenario: Scenario) -> None:
    if scenario.status == "RUNNING":
        raise ConflictError("Cancel the running scenario first.")

    db.delete(scenario)
    db.commit()


# ============================================================
# RUNNING
# ============================================================

def _row_metrics(ctx, ectx, product, location_id: Optional[int], sim: dict, plan: dict, today: date) -> dict:
    """One product's figures from its simulation (base currency)."""

    valuation = ctx.valuation(product)
    unit_cost, price = valuation["unit_cost_base"], valuation["price_base"]
    daily = sim["daily"]
    horizon = len(daily) or 1
    avg_units = sum(d["inventory"] for d in daily) / horizon
    end_units = daily[-1]["inventory"] if daily else 0.0
    ordered = sum(d["ordered"] for d in daily)
    probability = sim["stockout_probability"]

    if probability is None:  # no Monte Carlo runs: the deterministic path says yes or no
        probability = 1.0 if sim["stockout_expected"] else 0.0

    lost_units = sim["expected_lost_sales"] if sim["expected_lost_sales"] is not None else sim["lost_sales"]
    waste = sim["expected_waste"] if sim["expected_waste"] is not None else sim["waste"]
    lost_value = q4(dec(lost_units) * price) if price is not None else None
    notes = []

    if price is None:
        notes.append("price_missing")

    row = {
        "product_id": product.id, "product_code": product.product_code, "product_name": product.name,
        "location_id": location_id, "risk": sim["risk"], "stockout_probability": round(float(probability), 4),
        "stockout_day": sim["stockout_day"], "fill_rate": sim["fill_rate"], "lost_units": round(float(lost_units), 2),
        "lost_value": lost_value, "inventory_value_avg": None, "inventory_value_end": None, "purchasing": None,
        "holding": None, "waste_cost": None, "cost_total": None, "emissions_tco2e": None, "replenished_units": round(float(ordered), 2),
    }

    if unit_cost is None:
        notes.append("cost_missing")
    else:
        avg_value = dec(avg_units) * unit_cost
        purchasing = dec(ordered) * unit_cost
        holding = avg_value * dec(plan["holding_rate"]) / dec(100) * dec(horizon) / dec(365)
        waste_cost = dec(waste) * unit_cost
        row.update(
            inventory_value_avg=q4(avg_value), inventory_value_end=q4(dec(end_units) * unit_cost), purchasing=q4(purchasing),
            holding=q4(holding), waste_cost=q4(waste_cost), cost_total=q4(purchasing + holding + waste_cost),
        )

    if ordered <= 0:
        row["emissions_tco2e"] = Decimal("0.000000")
    elif ectx is not None and unit_cost is not None:
        offer = ctx.current_offer(product)
        supplier_id = offer.supplier_id if offer is not None else product.supplier_id

        try:
            result = emissions._group_emissions(
                ectx, product, supplier_id, location_id, ctx.currencies.base, today, dec(ordered), dec(ordered) * unit_cost
            )
        except Exception:  # an estimate must never fail a scenario
            result = None

        if result is not None and (result.spend_kg is not None or result.transport_kg is not None):
            row["emissions_tco2e"] = emissions.tonnes((result.spend_kg or ZERO) + (result.transport_kg or ZERO))

    if row["emissions_tco2e"] is None:
        notes.append("emissions_missing")

    row["notes"] = notes
    return row


def _money(value) -> Optional[str]:
    return None if value is None else str(q4(value))


def _summarise(rows: List[dict], failed: int, in_scope: int, simulated_cap: int, base: str, plan: dict) -> dict:
    """Totals over every simulated product (the stored rows are capped, the totals are not)."""

    n = len(rows)
    probs = [r["stockout_probability"] for r in rows]

    def total(key):
        values = [r[key] for r in rows if r[key] is not None]
        return (sum(values, ZERO), len(values))

    lost_value, lost_n = total("lost_value")
    avg_value, avg_n = total("inventory_value_avg")
    end_value, _ = total("inventory_value_end")
    cost, cost_n = total("cost_total")
    parts = {k: total(k)[0] for k in ("purchasing", "holding", "waste_cost")}
    co2, co2_n = total("emissions_tco2e")
    notes = []

    if in_scope > simulated_cap:
        notes.append(f"Only the first {simulated_cap} of {in_scope} products in scope were simulated.")

    if failed:
        notes.append(f"{failed} product(s) could not be simulated and are left out.")

    if n and lost_n < n:
        notes.append(f"{n - lost_n} product(s) have no selling price: their lost sales are not valued.")

    if n and cost_n < n:
        notes.append(f"{n - cost_n} product(s) have no unit cost: their inventory value and cost are left out.")

    if n and co2_n < n:
        notes.append(
            f"Emissions cover {co2_n} of {n} product(s) (missing emission factors, weights or supplier lanes are left out); "
            "the figure understates the footprint."
        )

    metrics = {
        "products_simulated": n, "products_failed": failed, "products_in_scope": in_scope,
        "products_with_stockout": sum(1 for r in rows if r["stockout_day"] is not None),
        "stockout_probability_avg": round(sum(probs) / n, 4) if n else None,
        "stockout_probability_max": max(probs) if probs else None,
        "lost_units": round(sum(r["lost_units"] for r in rows), 2) if n else None,
        "lost_value": _money(lost_value) if lost_n else None,
        "inventory_value_avg": _money(avg_value) if avg_n else None,
        "inventory_value_end": _money(end_value) if avg_n else None,
        "cost_total": _money(cost) if cost_n else None,
        "cost_purchasing": _money(parts["purchasing"]) if cost_n else None,
        "cost_holding": _money(parts["holding"]) if cost_n else None,
        "cost_waste": _money(parts["waste_cost"]) if cost_n else None,
        "emissions_tco2e": str(emissions.q6(co2)) if co2_n else None,
        "emissions_products_covered": co2_n, "emissions_estimate": True,
        "base_currency": base, "horizon_days": plan["horizon_days"],
    }
    ranked = sorted(
        rows, key=lambda r: (-(r["lost_value"] or ZERO), -r["lost_units"], -r["stockout_probability"], r["product_code"])
    )
    out = [{k: (str(v) if isinstance(v, Decimal) else v) for k, v in r.items()} for r in ranked[:MAX_RESULT_ROWS]]

    return {
        "metrics": metrics, "products": out, "products_total": n, "products_truncated": n > MAX_RESULT_ROWS, "notes": notes,
        "engine": {
            "scenario": plan["scenario"], "disruption_days": plan["disruption_days"], "horizon_days": plan["horizon_days"],
            "demand_multiplier": plan["demand_multiplier"], "monte_carlo_runs": plan["runs"],
            "holding_rate_percent": plan["holding_rate"],
        },
    }


def _fail(db: Session, scenario_id: int, company_id: int, attempt: int, error: str) -> None:
    db.rollback()
    db.execute(
        update(Scenario).where(
            Scenario.id == scenario_id, Scenario.company_id == company_id, Scenario.status == "RUNNING", Scenario.attempts == attempt
        ).values(status="FAILED", error=error[:300], finished_at=utcnow()).execution_options(synchronize_session=False)
    )
    db.commit()


def execute(db: Session, scenario_id: int, company_id: int) -> Optional[Scenario]:
    """
    Run a RUNNING scenario (claimed by start() or the worker) to the end: progress every few products, results at
    the end. Errors are recorded on the scenario (class name only), never raised. Idempotent: it does nothing unless
    the scenario is RUNNING, and the final write only succeeds for the attempt that claimed it.
    """

    scenario = db.query(Scenario).filter(Scenario.id == scenario_id, Scenario.company_id == company_id).first()

    if scenario is None or scenario.status != "RUNNING":
        return scenario

    attempt = scenario.attempts

    try:
        ctx, items, in_scope = select_items(db, scenario)
        plan = _plan(scenario)
        every = progress_every()
        today = date.today()
        total = len(items)
        db.execute(
            update(Scenario).where(Scenario.id == scenario_id, Scenario.attempts == attempt)
            .values(total_items=total).execution_options(synchronize_session=False)
        )
        db.commit()

        try:
            ectx = emissions._Context(db, company_id, emissions.default_detour())
        except Exception:
            ectx = None

        rows, failed = [], 0

        for index, (product, location_id) in enumerate(items, 1):
            try:
                sim = services.simulate_product(
                    db, company_id, product.id, scenario=plan["scenario"], disruption_days=plan["disruption_days"],
                    demand_multiplier=plan["demand_multiplier"], horizon_days=plan["horizon_days"], runs=plan["runs"],
                    replenish=plan["replenish"], use_forecast=plan["use_forecast"], location_id=location_id,
                )
                rows.append(_row_metrics(ctx, ectx, product, location_id, sim, plan, today))
            except (ValueError, NotFoundError):
                failed += 1

            if index % every == 0 or index == total:
                db.execute(
                    update(Scenario).where(Scenario.id == scenario_id, Scenario.attempts == attempt, Scenario.status == "RUNNING")
                    .values(processed_items=index, progress=int(100 * index / total) if total else 100)
                    .execution_options(synchronize_session=False)
                )
                db.commit()
                db.expire_all()
                current = db.get(Scenario, scenario_id)

                if current is None or current.status != "RUNNING" or current.attempts != attempt:
                    return current  # taken over or deleted

                if current.cancel_requested and index < total:
                    _finish(db, scenario_id, company_id, attempt, "CANCELLED", None, None)
                    return db.get(Scenario, scenario_id)

        results = _summarise(rows, failed, in_scope, MAX_PRODUCTS if scenario.kind == "SIMULATION" else plan["max_products"], ctx.currencies.base, plan)
        _finish(db, scenario_id, company_id, attempt, "SUCCEEDED", results, None)
    except Exception as exc:
        _fail(db, scenario_id, company_id, attempt, type(exc).__name__)

    db.expire_all()
    return db.get(Scenario, scenario_id)


def _finish(db: Session, scenario_id: int, company_id: int, attempt: int, status: str, results, error) -> bool:
    values = {"status": status, "results": null() if results is None else results, "error": error, "finished_at": utcnow(), "cancel_requested": False}

    if status == "SUCCEEDED":
        values.update(progress=100)

    done = db.execute(
        update(Scenario).where(
            Scenario.id == scenario_id, Scenario.company_id == company_id, Scenario.status == "RUNNING", Scenario.attempts == attempt
        ).values(**values).execution_options(synchronize_session=False)
    ).rowcount
    db.commit()
    return done == 1


# ============================================================
# THE WORKER
# ============================================================

def recover_stale(db: Session, now: Optional[datetime] = None) -> dict:
    """RUNNING scenarios whose worker went away: requeued while attempts remain, else FAILED."""

    now = now or utcnow()
    cutoff = now - timedelta(minutes=stale_minutes())
    stale = db.query(Scenario).filter(Scenario.status == "RUNNING", Scenario.updated_at < cutoff).all()
    counts = {"requeued": 0, "failed": 0}

    for scenario in stale:
        if scenario.attempts < max_attempts():
            values = {"status": "QUEUED", "progress": 0, "processed_items": 0, "queued_at": now}
            key = "requeued"
        else:
            values = {"status": "FAILED", "error": "WorkerStopped", "finished_at": now}
            key = "failed"

        changed = db.execute(
            update(Scenario).where(Scenario.id == scenario.id, Scenario.status == "RUNNING", Scenario.attempts == scenario.attempts)
            .values(**values).execution_options(synchronize_session=False)
        ).rowcount
        counts[key] += changed

    db.commit()
    return counts


def claim_next(db: Session, now: Optional[datetime] = None) -> Optional[Tuple[int, int]]:
    """Claim the oldest QUEUED scenario of a serviceable company (FOR UPDATE SKIP LOCKED): (id, company_id) or None."""

    now = now or utcnow()
    row = (
        db.query(Scenario)
        .join(Company, Company.id == Scenario.company_id)
        .filter(
            Scenario.status == "QUEUED", Company.is_active.is_(True), Company.region == deployment_region(),
            Company.deletion_scheduled_for.is_(None),
        )
        .order_by(Scenario.queued_at, Scenario.id)
        .with_for_update(skip_locked=True, of=Scenario)
        .first()
    )

    if row is None:
        db.rollback()
        return None

    row.status, row.started_at, row.attempts, row.progress, row.processed_items = "RUNNING", now, row.attempts + 1, 0, 0
    claimed = (row.id, row.company_id)
    db.commit()
    return claimed


def run_queued(session_factory, now: Optional[datetime] = None, limit: int = 20) -> dict:
    """The worker's step: recover stale runs, then run up to `limit` queued scenarios (each in its own session)."""

    counts = {"recovered": 0, "ran": 0, "succeeded": 0, "failed": 0}

    with session_factory() as db:
        recovered = recover_stale(db, now)
        counts["recovered"] = recovered["requeued"] + recovered["failed"]

    for _ in range(limit):
        with session_factory() as db:
            claimed = claim_next(db, now)

        if claimed is None:
            break

        with session_factory() as db:
            result = execute(db, claimed[0], claimed[1])

        counts["ran"] += 1
        counts["succeeded" if result is not None and result.status == "SUCCEEDED" else "failed"] += 1

    return counts


# ============================================================
# OUTPUT
# ============================================================

def to_dict(scenario: Scenario, detail: bool = False) -> dict:
    results = scenario.results or None
    out = {
        "id": scenario.id, "name": scenario.name, "description": scenario.description, "created_by": scenario.created_by,
        "scope": scenario.scope, "product_id": scenario.product_id, "location_id": scenario.location_id,
        "supplier_id": scenario.supplier_id, "kind": scenario.kind, "parameters": scenario.parameters,
        "status": scenario.status, "progress": scenario.progress, "processed_items": scenario.processed_items,
        "total_items": scenario.total_items, "attempts": scenario.attempts, "error": scenario.error,
        "visibility": scenario.visibility, "created_at": scenario.created_at, "updated_at": scenario.updated_at,
        "queued_at": scenario.queued_at, "started_at": scenario.started_at, "finished_at": scenario.finished_at,
        "metrics": results["metrics"] if results else None,
    }

    if detail:
        out["results"] = results

    return out


def update_details(scenario: Scenario, name=None, description=None, visibility=None) -> None:
    if name is not None:
        name = name.strip()

        if not name or len(name) > 120:
            raise ValueError("Give the scenario a name of 1 to 120 characters.")

        scenario.name = name

    if description is not None:
        scenario.description = description.strip()[:2000] or None

    if visibility is not None:
        if visibility not in SCENARIO_VISIBILITIES:
            raise ValueError(f"visibility must be one of: {', '.join(SCENARIO_VISIBILITIES)}.")

        scenario.visibility = visibility


# ============================================================
# COMPARISON
# ============================================================

def _number(value) -> Optional[Decimal]:
    return None if value is None else Decimal(str(value))


def compare(db: Session, company_id: int, viewer: Viewer, ids: List[int]) -> dict:
    """
    2 to 4 finished scenarios side by side. The first is the baseline: every other value also carries its change
    against it. Another company's, an invisible or a missing id is 404 (nothing says which); an unfinished one 409.
    """

    ids = list(dict.fromkeys(ids))

    if not 2 <= len(ids) <= MAX_COMPARE:
        raise ValueError(f"Choose between 2 and {MAX_COMPARE} different scenarios to compare.")

    found = {s.id: s for s in _visible(db, company_id, viewer).filter(Scenario.id.in_(ids))}

    if len(found) != len(ids):
        raise NotFoundError("Scenario not found.")

    scenarios = [found[i] for i in ids]
    unfinished = [s.name for s in scenarios if s.status != "SUCCEEDED" or not s.results]

    if unfinished:
        raise ConflictError("Only finished scenarios can be compared. Not finished: " + ", ".join(unfinished[:4]) + ".")

    currencies = {s.results["metrics"]["base_currency"] for s in scenarios}

    if len(currencies) > 1:
        raise ConflictError("These scenarios were calculated in different base currencies and cannot be compared.")

    rows = []

    for key, label, unit, lower_is_better in COMPARE_METRICS:
        values = [s.results["metrics"].get(key) for s in scenarios]
        base = _number(values[0])
        deltas, percents = [None], [None]

        for value in values[1:]:
            now = _number(value)

            if now is None or base is None:
                deltas.append(None)
                percents.append(None)
                continue

            diff = now - base
            deltas.append(str(q4(diff)) if unit == "money" else (str(round(diff, 6)) if unit in ("ratio", "tco2e") else float(round(diff, 2))))
            percents.append(round(float(diff / base * 100), 2) if base != 0 else None)

        rows.append({
            "key": key, "label": label, "unit": unit, "lower_is_better": lower_is_better,
            "values": values, "delta": deltas, "delta_percent": percents,
        })

    return {
        "baseline_id": ids[0], "base_currency": currencies.pop(),
        "scenarios": [
            {
                "id": s.id, "name": s.name, "kind": s.kind, "scope": s.scope, "status": s.status, "finished_at": s.finished_at,
                "products_simulated": s.results["metrics"]["products_simulated"], "engine": s.results.get("engine"),
            }
            for s in scenarios
        ],
        "metrics": rows,
        "notes": ["Emissions are an estimate, not an audited figure."] + [n for s in scenarios for n in s.results.get("notes", [])][:6],
    }


# ============================================================
# TEXT (assistant, exports)
# ============================================================

def _fmt_money(value, currency: str) -> str:
    return "n/a" if value is None else f"{currency} {Decimal(str(value)):,.2f}"


def summary_text(scenario: Scenario) -> str:
    """A deterministic summary of one scenario for the assistant."""

    where = {"PRODUCT": "one product", "LOCATION": "a location", "SUPPLIER": "a supplier's products", "NETWORK": "the whole network"}[scenario.scope]

    if scenario.status in ACTIVE:
        return f"Scenario '{scenario.name}' is {scenario.status.lower()}: {scenario.progress}% ({scenario.processed_items} of {scenario.total_items} products)."

    if scenario.status != "SUCCEEDED" or not scenario.results:
        reason = f" ({scenario.error})" if scenario.error else ""
        return f"Scenario '{scenario.name}' has no results: its status is {scenario.status.lower()}{reason}."

    m, c = scenario.results["metrics"], scenario.results["metrics"]["base_currency"]
    engine = scenario.results["engine"]
    text = (
        f"Scenario '{scenario.name}' ({scenario.kind.lower()}: {engine['scenario'].replace('_', ' ')}"
        + (f" for {engine['disruption_days']} days" if engine["disruption_days"] else "")
        + f", {where}, {m['horizon_days']}-day horizon, {m['products_simulated']} product(s)): "
    )

    if not m["products_simulated"]:
        return text + "no products matched this scope, so there is nothing to simulate."

    text += (
        f"stockout probability {m['stockout_probability_avg'] * 100:.1f}% on average and {m['stockout_probability_max'] * 100:.1f}% "
        f"for the worst product; {m['products_with_stockout']} product(s) run out; lost sales {m['lost_units']:,.0f} units "
        f"({_fmt_money(m['lost_value'], c)}); average inventory value {_fmt_money(m['inventory_value_avg'], c)}; "
        f"cost {_fmt_money(m['cost_total'], c)}"
    )
    text += (
        f"; emissions about {Decimal(m['emissions_tco2e']):,.2f} tCO2e (estimate)."
        if m["emissions_tco2e"] is not None else "; emissions not available."
    )
    top = scenario.results["products"][:3]

    if top:
        text += " Most exposed: " + ", ".join(f"{r['product_name']} ({r['stockout_probability'] * 100:.0f}%)" for r in top) + "."

    for note in scenario.results.get("notes", [])[:2]:
        text += f" Note: {note}"

    return text
