"""
Nightly risk snapshots: what the risk, replenishment and demand picture of
a company looked like on each day, so trends can be shown.

analyse() computes everything the nightly job needs once, from one report
context (the same numbers as GET /inventory-risk and /replenishment with
breakdown=all). write() stores it:

    risk_snapshots           one NETWORK row per product (location_id NULL)
                             plus one row per location that is not LOW risk
                             or must reorder now. All-location rows for
                             10,000 products x 20 locations would be 200k
                             rows a night; at-risk rows only keep it to the
                             exceptions, which is what trends are read for.
    risk_snapshot_summaries  one row per company and day (the trend chart)

Rows are bulk-inserted in chunks (no ORM objects). Re-running a day
replaces that day's rows.

The "forecast" figure stored is a short-term demand signal, not a fitted
Holt-Winters curve: the average daily demand of the last 7 complete days
and its ratio to the 28 days before (demand_trend). Fitting a model per
product every night would take minutes for 10,000 products; the signal
is one grouped query and is what the FORECAST_SPIKE alert uses.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

from sqlalchemy import case, func, insert
from sqlalchemy.orm import Session

from core import services
from core.money import q4
from core.money import total as exact_sum
from database.models import DemandHistory, RiskSnapshot, RiskSnapshotSummary


RECENT_DAYS = 7
BASELINE_DAYS = 28
MIN_RECENT_POINTS = 3
MIN_BASELINE_POINTS = 7
INSERT_CHUNK = 5000


@dataclass
class Analysis:
    company_id: int
    today: date
    ctx: "services._Context"
    risk_rows: List[dict]  # network rows, every location in "locations"
    plans: Dict[int, dict]  # product_id -> network replenishment row
    site_plans: Dict[Tuple[int, int], dict]  # (product_id, location_id) -> location plan
    signal: Dict[int, Tuple[float, float, float]]  # product_id -> (recent, baseline, trend)
    _expiry: Dict[int, dict] = field(default_factory=dict)

    def expiry(self, db: Session, days: int) -> dict:
        """The expiry-risk report for `days` ahead (cached per horizon)."""

        if days not in self._expiry:
            from core import expiry

            self._expiry[days] = expiry.expiry_risk_report(db, self.company_id, None, days, self.today)

        return self._expiry[days]


def demand_signal(db: Session, company_id: int, today: date) -> Dict[int, Tuple[float, float, float]]:
    """
    product_id -> (recent mean, baseline mean, recent / baseline) of NETWORK
    daily demand: the last 7 complete days against the 28 days before them.
    Means are over days with recorded demand. Products with too little
    history in either window are left out.
    """

    recent_from = today - timedelta(days=RECENT_DAYS)
    baseline_from = recent_from - timedelta(days=BASELINE_DAYS)

    daily = (
        db.query(
            DemandHistory.product_id.label("product_id"),
            DemandHistory.date.label("day"),
            func.sum(DemandHistory.quantity).label("q"),
        )
        .filter(
            DemandHistory.company_id == company_id,
            DemandHistory.date >= baseline_from,
            DemandHistory.date < today,
        )
        .group_by(DemandHistory.product_id, DemandHistory.date)
        .subquery()
    )

    is_recent = daily.c.day >= recent_from
    rows = (
        db.query(
            daily.c.product_id,
            func.sum(case((is_recent, daily.c.q), else_=0)),
            func.sum(case((is_recent, 1), else_=0)),
            func.sum(case((is_recent, 0), else_=daily.c.q)),
            func.sum(case((is_recent, 0), else_=1)),
        )
        .group_by(daily.c.product_id)
        .all()
    )

    result = {}

    for product_id, recent_sum, recent_n, base_sum, base_n in rows:
        recent_n, base_n = int(recent_n or 0), int(base_n or 0)

        if recent_n < MIN_RECENT_POINTS or base_n < MIN_BASELINE_POINTS:
            continue

        recent, baseline = float(recent_sum or 0) / recent_n, float(base_sum or 0) / base_n

        if baseline > 0:
            result[product_id] = (recent, baseline, recent / baseline)

    return result


def analyse(db: Session, company_id: int, today: Optional[date] = None) -> Analysis:
    """Risk, replenishment and the demand signal for every product and location (one report context)."""

    today = today or date.today()
    ctx = services._Context(db, company_id)
    risk_rows = services.inventory_risk_report(db, company_id, breakdown="all", ctx=ctx)
    plan_rows = services.replenishment_report(db, company_id, ctx=ctx, breakdown="all")

    plans, site_plans = {}, {}

    for row in plan_rows:
        plans[row["product_id"]] = row

        for site in row.get("locations", []):
            site_plans[(row["product_id"], site["location_id"])] = site

    return Analysis(
        company_id=company_id,
        today=today,
        ctx=ctx,
        risk_rows=risk_rows,
        plans=plans,
        site_plans=site_plans,
        signal=demand_signal(db, company_id, today),
    )


def _plan_fields(plan: Optional[dict]) -> dict:
    plan = plan or {}

    return {
        "safety_stock": q4(plan.get("safety_stock")),
        "reorder_point": q4(plan.get("reorder_point")),
        "recommended_qty": q4(plan.get("recommended_order_qty")),
        "action": plan.get("action"),
    }


def snapshot_rows(analysis: Analysis) -> List[dict]:
    rows = []
    base = {"company_id": analysis.company_id, "snapshot_date": analysis.today}

    for r in analysis.risk_rows:
        pid = r["product_id"]
        recent, _, trend = analysis.signal.get(pid, (None, None, None))
        rows.append({
            **base,
            "product_id": pid,
            "location_id": None,
            "on_hand": r["on_hand"],
            "available": r["available"],
            "daily_demand": r["daily_demand"],
            "recent_demand": q4(recent),
            "demand_trend": round(trend, 4) if trend is not None else None,
            "coverage_days": r["coverage_days"],
            "risk": r["risk"],
            "stockout_risk": r["stockout_risk"],
            "overall_risk": r["overall_risk"],
            "inventory_value": r["inventory_value"],
            **_plan_fields(analysis.plans.get(pid)),
        })

        for loc in r.get("locations", []):
            site = analysis.site_plans.get((pid, loc["location_id"]))

            if loc["overall_risk"] == "LOW" and (site or {}).get("action") != "REORDER_NOW":
                continue

            rows.append({
                **base,
                "product_id": pid,
                "location_id": loc["location_id"],
                "on_hand": loc["on_hand"],
                "available": loc["available"],
                "daily_demand": loc["daily_demand"],
                "recent_demand": None,
                "demand_trend": None,
                "coverage_days": loc["coverage_days"],
                "risk": loc["risk"],
                "stockout_risk": loc["stockout_risk"],
                "overall_risk": loc["overall_risk"],
                "inventory_value": loc["inventory_value"],
                **_plan_fields(site),
            })

    return rows


def summary_values(analysis: Analysis) -> dict:
    network = analysis.risk_rows
    values = [r["inventory_value"] for r in network if r["inventory_value"] is not None]

    return {
        "products": len(network),
        "high_risk": sum(1 for r in network if r["overall_risk"] == "HIGH"),
        "medium_risk": sum(1 for r in network if r["overall_risk"] == "MEDIUM"),
        "stockout_high": sum(1 for r in network if r["stockout_risk"] == "HIGH"),
        "reorder_now": sum(1 for p in analysis.plans.values() if p.get("action") == "REORDER_NOW"),
        "locations_at_risk": sum(
            1 for r in network for loc in r.get("locations", []) if loc["overall_risk"] == "HIGH"
        ),
        "inventory_value": q4(exact_sum(values)) if values else None,
        "base_currency": analysis.ctx.currencies.base,
        "supplier_reliability": {str(s.id): float(s.reliability) for s in analysis.ctx.suppliers.values()},
    }


def write(db: Session, analysis: Analysis) -> dict:
    """Replace the company's snapshot for the day. Does not commit."""

    company_id, day = analysis.company_id, analysis.today

    db.query(RiskSnapshot).filter(
        RiskSnapshot.company_id == company_id, RiskSnapshot.snapshot_date == day
    ).delete(synchronize_session=False)
    db.query(RiskSnapshotSummary).filter(
        RiskSnapshotSummary.company_id == company_id, RiskSnapshotSummary.snapshot_date == day
    ).delete(synchronize_session=False)

    rows = snapshot_rows(analysis)

    for start in range(0, len(rows), INSERT_CHUNK):
        db.execute(insert(RiskSnapshot.__table__), rows[start:start + INSERT_CHUNK])

    summary = RiskSnapshotSummary(company_id=company_id, snapshot_date=day, open_alerts=0, **summary_values(analysis))
    db.add(summary)
    db.flush()

    return {"snapshot_rows": len(rows), "products": summary.products}


# ============================================================
# READS (trends)
# ============================================================

SUMMARY_FIELDS = (
    "snapshot_date", "products", "high_risk", "medium_risk", "stockout_high", "reorder_now",
    "locations_at_risk", "inventory_value", "open_alerts", "base_currency",
)


def summary_history(db: Session, company_id: int, days: int = 90, today: Optional[date] = None) -> List[dict]:
    since = (today or date.today()) - timedelta(days=days)
    rows = (
        db.query(RiskSnapshotSummary)
        .filter(RiskSnapshotSummary.company_id == company_id, RiskSnapshotSummary.snapshot_date >= since)
        .order_by(RiskSnapshotSummary.snapshot_date)
        .all()
    )
    return [{name: getattr(row, name) for name in SUMMARY_FIELDS} for row in rows]


def previous_summary(db: Session, company_id: int, before: date) -> Optional[RiskSnapshotSummary]:
    return (
        db.query(RiskSnapshotSummary)
        .filter(RiskSnapshotSummary.company_id == company_id, RiskSnapshotSummary.snapshot_date < before)
        .order_by(RiskSnapshotSummary.snapshot_date.desc())
        .first()
    )


ROW_FIELDS = (
    "snapshot_date", "product_id", "location_id", "on_hand", "available", "daily_demand", "recent_demand",
    "demand_trend", "coverage_days", "risk", "stockout_risk", "overall_risk", "safety_stock", "reorder_point",
    "recommended_qty", "action", "inventory_value",
)


def product_history(
    db: Session, company_id: int, product_id: int, days: int = 90, location_id: Optional[int] = None,
    today: Optional[date] = None,
) -> List[dict]:
    """
    One product over time: network rows, or one location's rows (a location
    only has a row on days it was at risk).
    """

    services.get_product(db, company_id, product_id)
    since = (today or date.today()) - timedelta(days=days)
    query = db.query(RiskSnapshot).filter(
        RiskSnapshot.company_id == company_id,
        RiskSnapshot.product_id == product_id,
        RiskSnapshot.snapshot_date >= since,
    )
    query = query.filter(
        RiskSnapshot.location_id.is_(None) if location_id is None else RiskSnapshot.location_id == location_id
    )
    return [{name: getattr(r, name) for name in ROW_FIELDS} for r in query.order_by(RiskSnapshot.snapshot_date)]


def latest_date(db: Session, company_id: int) -> Optional[date]:
    return (
        db.query(func.max(RiskSnapshotSummary.snapshot_date))
        .filter(RiskSnapshotSummary.company_id == company_id)
        .scalar()
    )
