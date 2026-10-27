"""
ROI dashboard (3.8): what the product is worth to the customer, per calendar month, in the company's base
currency, from data the nightly job already keeps (risk_snapshots, alerts, purchase orders, forecast accuracy).
Every figure is traceable (the products, alerts, purchase orders and snapshot days behind it) and labelled:
"measured" (read straight from stored figures) or "estimate" (needs an assumption, stated in `method`).

Definitions (METHOD_VERSION 1)

  Stockout predicted     A product whose NETWORK risk snapshot shows demand, a coverage of at most
                         ROI_HORIZON_DAYS (30) and a stockout risk of HIGH or MEDIUM (coverage below the
                         supplier lead time + buffer, i.e. it runs out unless replenished in time). Counted once per
                         product and month, at its first such snapshot in the month (D0). The predicted stockout date S
                         is D0 + coverage_days. measured.
  Stockout avoided       A predicted stockout where (1) an inventory alert (STOCKOUT_WITHIN_DAYS or
                         BELOW_REORDER_POINT) for the product was raised between D0 - 7 days and S (exclusive),
                         (2) a purchase order for it (not cancelled) was placed (order_date) on or after that alert's date
                         and before S, and (3) no network snapshot shows on_hand <= 0 from D0 until that order was
                         received (or its expected date while open). Snapshots are the ledger's nightly on-hand.
                         Events whose check window has not yet been covered by snapshots are counted but flagged
                         `provisional`. estimate: the company may have ordered anyway; we credit the alert-and-order
                         sequence, not causality.
  Revenue protected      avoided stockout days x daily demand x price, per avoided event, summed. Avoided days = the
                         lead time of the placed order (expected_date - order_date): the time you would have been out
                         had you reacted only when stock ran out, capped at ROI_STOCKOUT_DAYS_CAP (30). Daily demand
                         is the snapshot's; price is the product's selling price converted at S's FX rate. Events whose
                         price cannot be converted are left out. estimate (an upper bound on lost sales: customers may
                         wait, or buy a substitute).
  Working capital freed  baseline inventory value (at cost, onboarding) - inventory value on the last snapshot day of
                         the month. Negative when stock grew; shown as is, not hidden. Not adjusted for growth or
                         seasonality. estimate.
  Excess reduced         baseline excess value - excess value on that snapshot day. Excess = for each product with known
                         demand, the cost of on-hand units above (reorder point + N days of demand), N =
                         ROI_EXCESS_COVER_DAYS (30; the baseline keeps its own N, used for both sides). Products without
                         demand or cost are not counted on either side. estimate.
  Forecast accuracy      baseline WMAPE - the month's last 30-day network WMAPE, in percentage points (positive = better).
                         If the baseline has no WMAPE yet, the first one measured afterwards is the reference. measured.

A baseline is captured once after the first stock import (or the first import of anything once stock exists), or from
the first risk snapshot by the nightly job for companies that never imported in bulk. Only an OWNER recaptures it.
"""

import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Tuple

from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from core import fx, snapshots
from core.errors import NotFoundError
from core.money import ZERO, dec, q4
from database.models import (
    PO_PLACED_STATUSES,
    Alert,
    CompanySettings,
    ForecastAccuracy,
    ForecastAccuracySummary,
    Product,
    PurchaseOrder,
    RiskSnapshot,
    RiskSnapshotSummary,
    RoiBaseline,
    RoiMonthly,
)
from database.session import utcnow


logger = logging.getLogger("supply_chain_digital_twin.roi")

METHOD_VERSION = "1"

ALERT_TYPES = ("STOCKOUT_WITHIN_DAYS", "BELOW_REORDER_POINT")
ALERT_LOOKBACK_DAYS = 7
RISKS_PREDICTING_STOCKOUT = ("HIGH", "MEDIUM")
MAX_PRODUCTS = 10000  # the supported size of a company's catalogue
MAX_MONTHS = 24
IDS_LIMIT = 500  # ids listed per metric in summaries (details pages the full list)
DETAIL_LIMIT_MAX = 1000
BASELINE_DETAIL_PRODUCTS = 100
WMAPE_WINDOW = 30
CHUNK = 5000

METRICS = (
    "stockouts_predicted", "stockouts_avoided", "revenue_protected",
    "working_capital_freed", "excess_reduced", "forecast_accuracy_improvement",
)

TITLES = {
    "stockouts_predicted": "Stockouts predicted",
    "stockouts_avoided": "Stockouts avoided",
    "revenue_protected": "Revenue protected",
    "working_capital_freed": "Working capital freed",
    "excess_reduced": "Excess inventory reduced",
    "forecast_accuracy_improvement": "Forecast accuracy improvement",
}


def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        raise RuntimeError(f"{name} must be a whole number.") from None

    if not low <= value <= high:
        raise RuntimeError(f"{name} must be between {low} and {high}.")

    return value


def horizon_days() -> int:
    return _int_env("ROI_HORIZON_DAYS", 30, 1, 180)


def excess_cover_days() -> int:
    return _int_env("ROI_EXCESS_COVER_DAYS", 30, 1, 365)


def stockout_days_cap() -> int:
    return _int_env("ROI_STOCKOUT_DAYS_CAP", 30, 1, 180)


def validate_env() -> None:
    horizon_days(), excess_cover_days(), stockout_days_cap()


# ============================================================
# MONTHS
# ============================================================

def parse_month(text) -> date:
    """'2026-09' (or any 'YYYY-MM-DD') -> date(2026, 9, 1). ValueError otherwise."""

    if isinstance(text, date):
        return text.replace(day=1)

    try:
        parts = str(text).strip().split("-")
        year, month = int(parts[0]), int(parts[1])

        if len(parts) not in (2, 3) or len(parts[0]) != 4 or not 2000 <= year <= 2100:
            raise ValueError

        return date(year, month, 1)
    except (ValueError, IndexError):
        raise ValueError("The month must look like 2026-09.") from None


def month_key(month: date) -> str:
    return f"{month.year:04d}-{month.month:02d}"


def next_month(month: date) -> date:
    return date(month.year + month.month // 12, month.month % 12 + 1, 1)


def previous_month(month: date) -> date:
    return date(month.year - (month.month == 1), (month.month - 2) % 12 + 1, 1)


def month_range(first: date, last: date) -> List[date]:
    months, current = [], first

    while current <= last:
        months.append(current)
        current = next_month(current)

    return months


def _end(month: date) -> date:
    return next_month(month) - timedelta(days=1)


def _chunks(items: List, size: int = CHUNK) -> Iterable[List]:
    for start in range(0, len(items), size):
        yield items[start:start + size]


# ============================================================
# EXCESS AND THE BASELINE
# ============================================================

def excess_value(on_hand, reorder_point, daily_demand, inventory_value, cover_days: int) -> Decimal:
    """
    Cost of the units on hand above reorder point + cover_days of demand. Zero without demand, cost or stock
    (unknown, not excess).
    """

    on_hand, demand, value = dec(on_hand) or ZERO, dec(daily_demand) or ZERO, dec(inventory_value)

    if value is None or on_hand <= 0 or demand <= 0:
        return ZERO

    keep = (dec(reorder_point) or ZERO) + demand * cover_days
    surplus = on_hand - keep
    return q4(value * surplus / on_hand) if surplus > 0 else ZERO


def _figures(rows: List[dict], cover_days: int) -> dict:
    """Inventory and excess value of network snapshot rows (dicts with the RiskSnapshot fields)."""

    total, excess, valued, with_demand = ZERO, ZERO, 0, 0
    top = []

    for r in rows:
        value = dec(r["inventory_value"])

        if value is not None:
            total += value
            valued += 1

        if (dec(r["daily_demand"]) or ZERO) > 0:
            with_demand += 1

        part = excess_value(r["on_hand"], r.get("reorder_point"), r["daily_demand"], r["inventory_value"], cover_days)
        excess += part

        if part > 0:
            top.append((part, r))

    top.sort(key=lambda t: (-t[0], t[1]["product_id"]))
    detail = [
        {
            "product_id": r["product_id"], "on_hand": str(q4(r["on_hand"])), "daily_demand": str(q4(r["daily_demand"])),
            "reorder_point": str(q4(r.get("reorder_point"))) if r.get("reorder_point") is not None else None,
            "inventory_value": str(q4(r["inventory_value"])), "excess_value": str(part),
        }
        for part, r in top[:BASELINE_DETAIL_PRODUCTS]
    ]
    return {
        "inventory_value": q4(total), "excess_value": q4(excess), "products": len(rows), "products_valued": valued,
        "products_with_demand": with_demand, "detail": detail,
    }


def get_baseline(db: Session, company_id: int) -> Optional[RoiBaseline]:
    return db.query(RoiBaseline).filter(RoiBaseline.company_id == company_id).first()


def _wmape_on_or_before(db: Session, company_id: int, day: date) -> Tuple[Optional[float], Optional[date]]:
    s = ForecastAccuracySummary
    row = (
        db.query(s.wmape, s.as_of)
        .filter(s.company_id == company_id, s.window_days == WMAPE_WINDOW, s.as_of <= day, s.wmape.isnot(None))
        .order_by(s.as_of.desc())
        .first()
    )
    return (row[0], row[1]) if row else (None, None)


def _insert_ignore(db: Session, values: dict) -> bool:
    """INSERT ... ON CONFLICT DO NOTHING (a race with another first import never errors or rolls back the import)."""

    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert

    statement = insert(RoiBaseline.__table__).values(**values).on_conflict_do_nothing(index_elements=["company_id"])
    return db.execute(statement).rowcount == 1


def _store_baseline(
    db: Session, company_id: int, source: str, as_of: date, figures: dict, base_currency: str, cover_days: int,
    user_id: Optional[int], replace: bool,
) -> Optional[RoiBaseline]:
    wmape, wmape_day = _wmape_on_or_before(db, company_id, as_of)
    values = {
        "company_id": company_id, "captured_at": utcnow(), "as_of": as_of, "source": source,
        "method_version": METHOD_VERSION, "base_currency": base_currency,
        "inventory_value": figures["inventory_value"], "excess_value": figures["excess_value"],
        "excess_cover_days": cover_days, "products": figures["products"],
        "products_valued": figures["products_valued"], "products_with_demand": figures["products_with_demand"],
        "forecast_wmape": wmape, "forecast_wmape_as_of": wmape_day, "detail": figures["detail"],
        "captured_by": user_id,
    }
    existing = get_baseline(db, company_id)

    if existing is not None:
        if not replace:
            return None

        for name, value in values.items():
            setattr(existing, name, value)

        db.flush()
        return existing

    if not _insert_ignore(db, values):
        return None

    return get_baseline(db, company_id)


def capture_baseline(
    db: Session, company_id: int, source: str = "IMPORT", user_id: Optional[int] = None, replace: bool = False,
    today: Optional[date] = None,
) -> Optional[RoiBaseline]:
    """
    Capture the baseline from the company's CURRENT stock (a live risk analysis). None when one exists already (and
    replace is False), or - for source IMPORT - when there is no stock on hand yet. Does not commit.
    """

    today = today or utcnow().date()

    if replace is False and get_baseline(db, company_id) is not None:
        return None

    analysis = snapshots.analyse(db, company_id, today)
    rows = [r for r in snapshots.snapshot_rows(analysis) if r["location_id"] is None]

    if source == "IMPORT" and not any((dec(r["on_hand"]) or ZERO) > 0 for r in rows):
        return None

    cover = excess_cover_days()
    return _store_baseline(
        db, company_id, source, today, _figures(rows, cover), analysis.ctx.currencies.base, cover, user_id, replace
    )


def on_import(db: Session, company_id: int) -> None:
    """
    Called by the bulk stock / demand imports and the ERP sync before they commit: the first one that finds stock
    captures the baseline, inside the import's transaction. Never raises and never rolls back.
    """

    try:
        if get_baseline(db, company_id) is None:
            capture_baseline(db, company_id, "IMPORT")
    except Exception as exc:  # the import must not fail because of a report
        logger.error("ROI baseline capture failed for company %s: %s", company_id, type(exc).__name__)


def ensure_baseline_from_history(db: Session, company_id: int) -> Optional[RoiBaseline]:
    """
    Nightly job: a company without a baseline (it never used the bulk imports, or it predates 3.8) gets one from its
    FIRST risk snapshot, so its improvement is measured from the day nightly snapshots began. Does not commit.
    """

    if get_baseline(db, company_id) is not None:
        return None

    first = (
        db.query(RiskSnapshotSummary)
        .filter(RiskSnapshotSummary.company_id == company_id)
        .order_by(RiskSnapshotSummary.snapshot_date)
        .first()
    )

    if first is None:
        return None

    rows = _network_rows(db, company_id, first.snapshot_date)
    cover = excess_cover_days()
    return _store_baseline(
        db, company_id, "FIRST_SNAPSHOT", first.snapshot_date, _figures(rows, cover),
        first.base_currency or fx.base_currency(db, company_id), cover, None, False,
    )


def baseline_out(b: Optional[RoiBaseline]) -> Optional[dict]:
    if b is None:
        return None

    return {
        "id": b.id, "captured_at": b.captured_at, "as_of": b.as_of, "source": b.source,
        "method_version": b.method_version, "currency": b.base_currency, "inventory_value": q4(b.inventory_value),
        "excess_value": q4(b.excess_value), "excess_cover_days": b.excess_cover_days, "products": b.products,
        "products_valued": b.products_valued, "products_with_demand": b.products_with_demand,
        "forecast_wmape": b.forecast_wmape, "forecast_wmape_as_of": b.forecast_wmape_as_of,
        "captured_by": b.captured_by, "detail": b.detail or [],
    }


# ============================================================
# SNAPSHOT READS
# ============================================================

_NETWORK = RiskSnapshot.location_id.is_(None)


def _network_rows(db: Session, company_id: int, day: date) -> List[dict]:
    rows = (
        db.query(
            RiskSnapshot.product_id, RiskSnapshot.on_hand, RiskSnapshot.daily_demand, RiskSnapshot.reorder_point,
            RiskSnapshot.inventory_value,
        )
        .filter(RiskSnapshot.company_id == company_id, RiskSnapshot.snapshot_date == day, _NETWORK)
        .order_by(RiskSnapshot.product_id)
        .limit(MAX_PRODUCTS)
        .all()
    )
    return [
        {"product_id": p, "on_hand": o, "daily_demand": d, "reorder_point": r, "inventory_value": v}
        for p, o, d, r, v in rows
    ]


def _names(db: Session, company_id: int, ids: List[int]) -> Dict[int, Tuple[str, str]]:
    names = {}

    for part in _chunks(sorted(set(ids))):
        for pid, code, name in db.query(Product.id, Product.product_code, Product.name).filter(
            Product.company_id == company_id, Product.id.in_(part)
        ):
            names[pid] = (code, name)

    return names


# ============================================================
# STOCKOUT EVENTS
# ============================================================

def _predicted(db: Session, company_id: int, start: date, end: date) -> List[RiskSnapshot]:
    """Each product's first snapshot of the month that predicts a stockout."""

    condition = and_(
        RiskSnapshot.company_id == company_id, _NETWORK,
        RiskSnapshot.snapshot_date >= start, RiskSnapshot.snapshot_date <= end,
        RiskSnapshot.stockout_risk.in_(RISKS_PREDICTING_STOCKOUT), RiskSnapshot.daily_demand > 0,
        RiskSnapshot.coverage_days.isnot(None), RiskSnapshot.coverage_days <= horizon_days(),
    )
    first = (
        db.query(RiskSnapshot.product_id.label("pid"), func.min(RiskSnapshot.snapshot_date).label("d"))
        .filter(condition).group_by(RiskSnapshot.product_id).subquery()
    )
    return (
        db.query(RiskSnapshot)
        .join(first, and_(RiskSnapshot.product_id == first.c.pid, RiskSnapshot.snapshot_date == first.c.d))
        .filter(RiskSnapshot.company_id == company_id, _NETWORK)
        .order_by(RiskSnapshot.product_id)
        .limit(MAX_PRODUCTS)
        .all()
    )


def _day(value) -> Optional[date]:
    return value.date() if isinstance(value, datetime) else value


def _events(db: Session, company_id: int, month: date, converter: fx.Converter, latest: Optional[date]) -> List[dict]:
    start, end = month, _end(month)
    snaps = _predicted(db, company_id, start, end)

    if not snaps:
        return []

    ids = [s.product_id for s in snaps]
    first_day = min(s.snapshot_date for s in snaps)
    cap = stockout_days_cap()

    alerts: Dict[int, List[Alert]] = {}
    orders: Dict[int, List[PurchaseOrder]] = {}
    zero_days: Dict[int, List[date]] = {}
    products: Dict[int, Product] = {}

    for part in _chunks(ids):
        for a in db.query(Alert).filter(
            Alert.company_id == company_id, Alert.product_id.in_(part), Alert.type.in_(ALERT_TYPES),
            Alert.created_at >= datetime.combine(first_day - timedelta(days=ALERT_LOOKBACK_DAYS), datetime.min.time()),
        ).order_by(Alert.created_at, Alert.id):
            alerts.setdefault(a.product_id, []).append(a)

        for po in db.query(PurchaseOrder).filter(
            PurchaseOrder.company_id == company_id, PurchaseOrder.product_id.in_(part),
            # 3.9: placed orders only (DRAFT / PENDING_APPROVAL / CANCELLED were never sent to a supplier).
            PurchaseOrder.status.in_(PO_PLACED_STATUSES),
            PurchaseOrder.order_date >= first_day - timedelta(days=ALERT_LOOKBACK_DAYS),
        ).order_by(PurchaseOrder.order_date, PurchaseOrder.id):
            orders.setdefault(po.product_id, []).append(po)

        for pid, day in db.query(RiskSnapshot.product_id, RiskSnapshot.snapshot_date).filter(
            RiskSnapshot.company_id == company_id, _NETWORK, RiskSnapshot.product_id.in_(part),
            RiskSnapshot.snapshot_date >= first_day, RiskSnapshot.on_hand <= 0,
        ):
            zero_days.setdefault(pid, []).append(day)

        for p in db.query(Product).filter(Product.company_id == company_id, Product.id.in_(part)):
            products[p.id] = p

    events = []

    for s in snaps:
        d0 = s.snapshot_date
        stockout_day = d0 + timedelta(days=int(s.coverage_days))
        alert = next(
            (a for a in alerts.get(s.product_id, [])
             if d0 - timedelta(days=ALERT_LOOKBACK_DAYS) <= _day(a.created_at) < stockout_day),
            None,
        )
        order = None

        if alert is not None:
            alert_day = _day(alert.created_at)
            order = next(
                (po for po in orders.get(s.product_id, []) if alert_day <= po.order_date < stockout_day), None
            )

        event = {
            "product_id": s.product_id, "first_predicted": d0, "coverage_days": s.coverage_days,
            "predicted_stockout_date": stockout_day, "daily_demand": q4(s.daily_demand),
            "alert_id": alert.id if alert else None, "alert_date": _day(alert.created_at) if alert else None,
            "po_id": order.id if order else None, "po_order_date": order.order_date if order else None,
            "po_expected_date": order.expected_date if order else None,
            "po_received_date": _day(order.received_at) if order and order.received_at else None,
            "status": "NOT_AVOIDED", "reason": None, "provisional": False, "avoided_days": 0,
            "price": None, "revenue_protected": None,
        }

        if alert is None:
            event["reason"] = "NO_ALERT"
        elif order is None:
            event["reason"] = "NO_PO_BEFORE_STOCKOUT"
        else:
            window_end = max(event["po_received_date"] or order.expected_date, d0)
            hit = next((z for z in sorted(zero_days.get(s.product_id, [])) if d0 <= z <= window_end), None)

            if hit is not None:
                event["reason"] = "STOCKOUT_OCCURRED"
                event["stockout_date"] = hit
            else:
                event["status"] = "AVOIDED"
                event["provisional"] = latest is None or window_end > latest
                days = min(cap, max((order.expected_date - order.order_date).days, 0))
                product = products.get(s.product_id)
                price = converter.to_base(product.price, product.price_currency, stockout_day) if product else None
                event["avoided_days"] = days

                if price is not None:
                    event["price"] = q4(price)
                    event["revenue_protected"] = q4(days * dec(s.daily_demand) * price)

        events.append(event)

    return events


# ============================================================
# THE MONTH
# ============================================================

@dataclass
class Computation:
    month: date
    currency: str
    metrics: Dict[str, dict]
    items: Dict[str, List[dict]] = field(default_factory=dict)
    snapshot_days: int = 0
    stock_date: Optional[date] = None


def _metric(name: str, value, unit: str, label: str, method: str, items: List[dict], ids: Optional[dict] = None,
            currency: Optional[str] = None, available: bool = True, note: Optional[str] = None, extra: Optional[dict] = None) -> dict:
    ids = ids if ids is not None else _ids_of(items)
    truncated = any(len(v) > IDS_LIMIT for v in ids.values())
    return {
        "metric": name, "title": TITLES[name], "value": value, "unit": unit, "currency": currency, "label": label,
        "method": method, "available": available, "note": note, "item_count": len(items),
        "ids": {k: v[:IDS_LIMIT] for k, v in ids.items()}, "ids_truncated": truncated, **(extra or {}),
    }


def _ids_of(items: List[dict]) -> dict:
    def collect(key):
        seen, out = set(), []

        for item in items:
            value = item.get(key)

            if value is not None and value not in seen:
                seen.add(value)
                out.append(value)

        return out

    return {
        "products": collect("product_id"), "alerts": collect("alert_id"), "purchase_orders": collect("po_id"),
        "snapshot_dates": [d.isoformat() for d in collect("snapshot_date")] if any("snapshot_date" in i for i in items) else [],
    }


METHODS = {
    "stockouts_predicted": (
        "Products whose nightly network snapshot showed demand, at most {horizon} days of cover and a HIGH or MEDIUM "
        "stockout risk (cover below supplier lead time plus buffer). Counted once per product and month."
    ),
    "stockouts_avoided": (
        "Predicted stockouts where an inventory alert was raised (up to {lookback} days before the first prediction) "
        "and a purchase order was placed on or after the alert and before the predicted stockout date, and no snapshot "
        "shows zero stock until that order was received. Credits the alert-then-order sequence; the order might have "
        "been placed anyway."
    ),
    "revenue_protected": (
        "For each avoided stockout: the placed order's lead time in days (capped at {cap}) x daily demand x selling "
        "price (base currency, at the predicted stockout date's FX rate). An upper-bound estimate of the sales you "
        "would have lost had you only reacted when stock ran out."
    ),
    "working_capital_freed": (
        "Inventory value at cost on the last snapshot day of the month, against the baseline captured at onboarding. "
        "Positive: less cash tied up in stock. Not adjusted for sales growth or seasonality."
    ),
    "excess_reduced": (
        "Cost of units above reorder point + {cover} days of demand, against the baseline's excess. Products without "
        "demand or cost are not counted on either side."
    ),
    "forecast_accuracy_improvement": (
        "Baseline WMAPE minus the month's last 30-day network WMAPE, in percentage points (positive: forecasts got "
        "more accurate). Measured from the nightly forecast-accuracy figures."
    ),
}


def _method(name: str, cover: Optional[int] = None) -> str:
    return METHODS[name].format(
        horizon=horizon_days(), lookback=ALERT_LOOKBACK_DAYS, cap=stockout_days_cap(), cover=cover or excess_cover_days()
    )


def _stock_items(db: Session, company_id: int, day: date, cover: int) -> List[dict]:
    rows = _network_rows(db, company_id, day)
    names = _names(db, company_id, [r["product_id"] for r in rows])
    items = []

    for r in rows:
        value = dec(r["inventory_value"])
        code, name = names.get(r["product_id"], (None, None))
        items.append({
            "product_id": r["product_id"], "product_code": code, "product_name": name, "snapshot_date": day,
            "on_hand": q4(r["on_hand"]), "daily_demand": q4(r["daily_demand"]),
            "reorder_point": q4(r["reorder_point"]) if r["reorder_point"] is not None else None,
            "inventory_value": q4(value) if value is not None else None,
            "excess_value": excess_value(r["on_hand"], r["reorder_point"], r["daily_demand"], r["inventory_value"], cover),
        })

    return items


def _accuracy_items(db: Session, company_id: int, as_of: date) -> List[dict]:
    fa = ForecastAccuracy
    sum_abs, sum_actual = func.sum(fa.sum_abs_error), func.sum(fa.sum_actual)
    rows = (
        db.query(fa.product_id, sum_abs, sum_actual)
        .filter(fa.company_id == company_id, fa.as_of == as_of, fa.window_days == WMAPE_WINDOW, fa.location_id.is_(None))
        .group_by(fa.product_id)
        .having(sum_actual > 0)
        .order_by(sum_abs.desc(), fa.product_id)
        .limit(DETAIL_LIMIT_MAX)
        .all()
    )
    names = _names(db, company_id, [r[0] for r in rows])
    return [
        {
            "product_id": pid, "product_code": names.get(pid, (None,))[0], "product_name": names.get(pid, (None, None))[1],
            "as_of": as_of, "abs_error": q4(error), "demand": q4(actual), "wmape": float(error) / float(actual),
        }
        for pid, error, actual in rows
    ]


def compute_month(db: Session, company_id: int, month: date, today: Optional[date] = None) -> Computation:
    """All six metrics of one month, with the items behind them. Read-only; bounded by the supported sizes."""

    month = month.replace(day=1)
    start, end = month, _end(month)
    converter = fx.Converter(db, company_id)
    currency = converter.base
    baseline = get_baseline(db, company_id)

    days = [
        d for (d,) in db.query(RiskSnapshotSummary.snapshot_date).filter(
            RiskSnapshotSummary.company_id == company_id, RiskSnapshotSummary.snapshot_date >= start,
            RiskSnapshotSummary.snapshot_date <= end,
        ).order_by(RiskSnapshotSummary.snapshot_date)
    ]
    latest = db.query(func.max(RiskSnapshotSummary.snapshot_date)).filter(RiskSnapshotSummary.company_id == company_id).scalar()
    result = Computation(month=month, currency=currency, metrics={}, snapshot_days=len(days))
    no_data = "No nightly snapshots exist for this month."

    # --- stockouts ---
    events = _events(db, company_id, month, converter, latest) if days else []
    names = _names(db, company_id, [e["product_id"] for e in events])

    for e in events:
        e["product_code"], e["product_name"] = names.get(e["product_id"], (None, None))

    avoided = [e for e in events if e["status"] == "AVOIDED"]
    revenue = [e for e in avoided if e["revenue_protected"] is not None]
    provisional = sum(1 for e in avoided if e["provisional"])
    result.items["stockouts_predicted"] = sorted(events, key=lambda e: (e["predicted_stockout_date"], e["product_id"]))
    result.items["stockouts_avoided"] = avoided
    result.items["revenue_protected"] = revenue

    result.metrics["stockouts_predicted"] = _metric(
        "stockouts_predicted", len(events) if days else None, "count", "measured", _method("stockouts_predicted"),
        result.items["stockouts_predicted"], available=bool(days), note=None if days else no_data,
    )
    result.metrics["stockouts_avoided"] = _metric(
        "stockouts_avoided", len(avoided) if days else None, "count", "estimate", _method("stockouts_avoided"), avoided,
        available=bool(days), note=no_data if not days else (f"{provisional} still provisional (check window not yet complete)." if provisional else None),
        extra={"provisional": provisional},
    )
    skipped = len(avoided) - len(revenue)
    result.metrics["revenue_protected"] = _metric(
        "revenue_protected", q4(sum((e["revenue_protected"] for e in revenue), ZERO)) if days else None, "money",
        "estimate", _method("revenue_protected"), revenue, currency=currency, available=bool(days),
        note=no_data if not days else (f"{skipped} avoided stockout(s) left out: no FX rate for the price." if skipped else None),
        extra={"days_cap": stockout_days_cap()},
    )

    # --- stock value against the baseline ---
    stock_day = days[-1] if days else None
    result.stock_date = stock_day
    cover = baseline.excess_cover_days if baseline else excess_cover_days()
    stock = _stock_items(db, company_id, stock_day, cover) if stock_day else []
    summary_currency = None

    if stock_day:
        summary_currency = db.query(RiskSnapshotSummary.base_currency).filter(
            RiskSnapshotSummary.company_id == company_id, RiskSnapshotSummary.snapshot_date == stock_day
        ).scalar()

    inventory = q4(sum((i["inventory_value"] for i in stock if i["inventory_value"] is not None), ZERO))
    excess = q4(sum((i["excess_value"] for i in stock), ZERO))
    valued = sorted((i for i in stock if i["inventory_value"]), key=lambda i: (-i["inventory_value"], i["product_id"]))
    excessive = sorted((i for i in stock if i["excess_value"] > 0), key=lambda i: (-i["excess_value"], i["product_id"]))
    result.items["working_capital_freed"] = valued
    result.items["excess_reduced"] = excessive

    if not days:
        problem = no_data
    elif baseline is None:
        problem = "No baseline has been captured yet."
    elif summary_currency and summary_currency != baseline.base_currency:
        problem = "The base currency changed since the baseline was captured; recapture the baseline."
    else:
        problem = None

    base_info = baseline_out(baseline)
    wc_extra = {
        "baseline_value": base_info["inventory_value"] if base_info else None,
        "month_end_value": inventory if stock_day else None, "stock_date": stock_day,
    }
    ex_extra = {
        "baseline_value": base_info["excess_value"] if base_info else None,
        "month_end_value": excess if stock_day else None, "stock_date": stock_day, "cover_days": cover,
    }
    result.metrics["working_capital_freed"] = _metric(
        "working_capital_freed", None if problem else q4(baseline.inventory_value - inventory), "money", "estimate",
        _method("working_capital_freed"), valued, currency=currency, available=problem is None, note=problem, extra=wc_extra,
    )
    result.metrics["excess_reduced"] = _metric(
        "excess_reduced", None if problem else q4(baseline.excess_value - excess), "money", "estimate",
        _method("excess_reduced", cover), excessive, currency=currency, available=problem is None, note=problem, extra=ex_extra,
    )

    # --- forecast accuracy ---
    s = ForecastAccuracySummary
    latest_fa = (
        db.query(s.wmape, s.as_of).filter(
            s.company_id == company_id, s.window_days == WMAPE_WINDOW, s.as_of >= start, s.as_of <= end, s.wmape.isnot(None)
        ).order_by(s.as_of.desc()).first()
    )
    reference, reference_day, note = None, None, None

    if baseline is not None:
        reference, reference_day = baseline.forecast_wmape, baseline.forecast_wmape_as_of

        if reference is None:
            first = (
                db.query(s.wmape, s.as_of).filter(
                    s.company_id == company_id, s.window_days == WMAPE_WINDOW, s.as_of >= baseline.as_of, s.wmape.isnot(None)
                ).order_by(s.as_of).first()
            )

            if first:
                reference, reference_day = first
                note = f"No accuracy figure existed at onboarding; compared with the first one measured ({reference_day})."

    if baseline is None:
        fa_problem = "No baseline has been captured yet."
    elif latest_fa is None:
        fa_problem = "No forecast-accuracy figure exists for this month."
    elif reference is None:
        fa_problem = "No baseline accuracy figure is available yet."
    else:
        fa_problem = None

    items = _accuracy_items(db, company_id, latest_fa[1]) if latest_fa else []
    result.items["forecast_accuracy_improvement"] = items
    improvement = None if fa_problem else round((reference - latest_fa[0]) * 100, 2)
    result.metrics["forecast_accuracy_improvement"] = _metric(
        "forecast_accuracy_improvement", improvement, "percentage_points", "measured",
        _method("forecast_accuracy_improvement"), items, available=fa_problem is None, note=fa_problem or note,
        extra={
            "baseline_wmape": reference, "baseline_wmape_as_of": reference_day,
            "month_wmape": latest_fa[0] if latest_fa else None, "month_wmape_as_of": latest_fa[1] if latest_fa else None,
        },
    )

    return result


def month_out(c: Computation) -> dict:
    """The month as the API and the cache hold it (no items)."""

    return {
        "month": month_key(c.month), "currency": c.currency, "snapshot_days": c.snapshot_days,
        "stock_date": c.stock_date, "metrics": c.metrics,
    }


def _jsonable(value):
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}

    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]

    if isinstance(value, (Decimal, date, datetime)):
        return value.isoformat() if isinstance(value, (date, datetime)) else str(value)

    return value


# ============================================================
# CACHE AND READS
# ============================================================

def _cached(db: Session, company_id: int, months: List[date]) -> Dict[date, dict]:
    if not months:
        return {}

    rows = db.query(RoiMonthly).filter(RoiMonthly.company_id == company_id, RoiMonthly.month.in_(months)).all()
    return {r.month: r.metrics for r in rows}


def refresh_cache(db: Session, company_id: int, today: Optional[date] = None) -> int:
    """
    Nightly: recompute the current and previous month, and compute any earlier month since the baseline that has no
    cached figures yet (closed months are written once). Commits. Returns the number of months written.
    """

    today = today or utcnow().date()
    current = today.replace(day=1)
    baseline = get_baseline(db, company_id)
    first = baseline.as_of.replace(day=1) if baseline else previous_month(current)
    months = month_range(max(first, date(current.year - 2, current.month, 1)), current)
    have = _cached(db, company_id, months)
    written = 0

    for month in months:
        if month in have and month < previous_month(current):
            continue

        data = _jsonable(month_out(compute_month(db, company_id, month, today)))
        row = db.query(RoiMonthly).filter(RoiMonthly.company_id == company_id, RoiMonthly.month == month).first()

        if row is None:
            db.add(RoiMonthly(company_id=company_id, month=month, metrics=data, computed_at=utcnow()))
        else:
            row.metrics, row.computed_at = data, utcnow()

        written += 1

    db.commit()
    return written


def get_month(db: Session, company_id: int, month: date, today: Optional[date] = None, use_cache: bool = True) -> dict:
    today = today or utcnow().date()
    month = month.replace(day=1)

    if use_cache and month < previous_month(today.replace(day=1)):
        cached = _cached(db, company_id, [month]).get(month)

        if cached is not None:
            return cached

    return month_out(compute_month(db, company_id, month, today))


def _sum_metric(months: List[dict], name: str) -> Optional[Decimal]:
    values = [dec(m["metrics"][name]["value"]) for m in months if m["metrics"][name]["value"] is not None]
    return q4(sum(values, ZERO)) if values else None


def summary(db: Session, company_id: int, first: Optional[date] = None, last: Optional[date] = None, today: Optional[date] = None) -> dict:
    """The months from `first` to `last` (default: the last 12 up to the current one), their totals and the baseline."""

    today = today or utcnow().date()
    last = (last or today).replace(day=1)
    first = (first or date(last.year - (last.month < 12), (last.month % 12) + 1, 1)).replace(day=1)

    if first > last:
        raise ValueError("'from' must not be after 'to'.")

    months = month_range(first, last)

    if len(months) > MAX_MONTHS:
        raise ValueError(f"At most {MAX_MONTHS} months can be requested at once.")

    cached = _cached(db, company_id, [m for m in months if m < previous_month(today.replace(day=1))])
    rows = [cached[m] if m in cached else get_month(db, company_id, m, today, use_cache=False) for m in months]
    baseline = get_baseline(db, company_id)
    newest = rows[-1]

    return {
        "from": month_key(first), "to": month_key(last), "currency": fx.base_currency(db, company_id),
        "baseline": {k: v for k, v in (baseline_out(baseline) or {}).items() if k != "detail"} or None,
        "months": rows,
        "totals": {
            "stockouts_predicted": sum(m["metrics"]["stockouts_predicted"]["value"] or 0 for m in rows),
            "stockouts_avoided": sum(m["metrics"]["stockouts_avoided"]["value"] or 0 for m in rows),
            "revenue_protected": _sum_metric(rows, "revenue_protected"),
            "working_capital_freed": newest["metrics"]["working_capital_freed"]["value"],
            "excess_reduced": newest["metrics"]["excess_reduced"]["value"],
            "forecast_accuracy_improvement": newest["metrics"]["forecast_accuracy_improvement"]["value"],
        },
        "labels": {name: newest["metrics"][name]["label"] for name in METRICS},
        "note": (
            "Totals add the monthly counts and revenue; working capital, excess and accuracy are positions, so the "
            "latest month in the range is shown."
        ),
    }


def metric_details(
    db: Session, company_id: int, metric: str, month: date, limit: int = 200, offset: int = 0, today: Optional[date] = None,
) -> dict:
    """The items behind one metric of one month: products, alerts, purchase orders, snapshot day."""

    if metric not in METRICS:
        raise NotFoundError("Unknown metric.")

    limit = max(1, min(limit, DETAIL_LIMIT_MAX))
    computation = compute_month(db, company_id, month, today or utcnow().date())
    items = computation.items.get(metric, [])
    info = computation.metrics[metric]
    baseline = baseline_out(get_baseline(db, company_id))

    return {
        "metric": metric, "title": info["title"], "month": month_key(computation.month), "label": info["label"],
        "method": info["method"], "value": info["value"], "unit": info["unit"], "currency": info["currency"],
        "available": info["available"], "note": info["note"], "total": len(items),
        "limit": limit, "offset": offset, "items": items[offset:offset + limit],
        "baseline": baseline if metric in ("working_capital_freed", "excess_reduced", "forecast_accuracy_improvement") else None,
    }


# ============================================================
# SETTINGS
# ============================================================

def email_enabled(db: Session, company_id: int) -> bool:
    settings = db.get(CompanySettings, company_id)
    return True if settings is None else bool(settings.roi_email_enabled)


def set_email_enabled(db: Session, company_id: int, enabled: bool) -> bool:
    settings = db.get(CompanySettings, company_id)

    if settings is None:
        settings = CompanySettings(company_id=company_id)
        db.add(settings)

    settings.roi_email_enabled = enabled
    db.commit()
    return enabled
