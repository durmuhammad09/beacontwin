"""
Forecast accuracy: prove how good the forecasts are.

    publish()    the nightly job stores the forecasts it makes (published_forecasts):
                 per product for the network, plus per location for the busiest
                 product-location pairs, for the next FORECAST_PUBLISH_DAYS days
                 after the product's last recorded demand day. Bulk-inserted;
                 re-running a day replaces that day's rows.
    evaluate()   compares published forecasts with the demand that really happened
                 and stores MAPE, WMAPE, bias and interval coverage per product,
                 location and model over 7 / 30 / 90 days (forecast_accuracy) plus a
                 company-level row per day (forecast_accuracy_summaries, the trend).
    backtest()   rolling-origin evaluation of the four models on a product's history;
                 select_models() applies it to a bounded batch of products each night.

Metric definitions (a = actual demand, f = forecast, e = f - a)
    MAPE      mean of |e| / a over the days with a > 0. Zero-demand days are EXCLUDED
              (the percentage is undefined); None if every day had zero demand.
    WMAPE     sum |e| / sum a over all days, so zero days count in the errors but
              cannot divide by zero; None if the total demand is zero.
    bias      sum e / sum a; positive = over-forecast; None if the total demand is zero.
    coverage  share of days where lower <= a <= upper (the 95% interval promises ~95%).

What counts as "actual": demand_history summed per day (network: all locations; a
location: that location, rows without a location belong to the default location).
A forecast day is evaluated once it is in the past and on or before the company's
latest recorded demand day; a day inside that range without a row is zero demand.

Cost: fitting Holt-Winters is a grid search, so the nightly job uses the most recent
FORECAST_HISTORY_DAYS days and each product's stored model (see select_models).
Accuracy itself is one grouped query per window (x2: network and locations).
"""

import os
from datetime import date, datetime, timedelta
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import case, func, insert, tuple_
from sqlalchemy.orm import Session

from core import stock
from core.forecasting import MODELS, forecast_series
from database.models import (
    DemandHistory,
    ForecastAccuracy,
    ForecastAccuracySummary,
    Product,
    ProductForecastModel,
    PublishedForecast,
)
from database.session import utcnow


WINDOWS = (7, 30, 90)
MIN_TRAIN = 14  # every model can be fitted from this many points
MIN_PUBLISH_POINTS = 7  # products with less history are not forecast (nor judged)
MIN_SELECT_POINTS = 28
HISTORY_DAYS = 180  # series used by the nightly job and by backtests
INSERT_CHUNK = 5000
PRODUCT_CHUNK = 500
KEEP_ACCURACY_DAYS = 45  # per-product accuracy rows; the company summaries are kept longer
KEEP_SUMMARY_DAYS = 400
WORST_LIMIT_MAX = 100

# On a tie the simpler model wins.
PREFERENCE = ("mean", "seasonal_naive", "holt", "holt_winters")
LABELS = {
    "holt_winters": "Holt-Winters", "holt": "Holt", "mean": "Mean", "seasonal_naive": "Seasonal naive",
}


def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        raise RuntimeError(f"{name} must be a whole number.") from None

    if not low <= value <= high:
        raise RuntimeError(f"{name} must be between {low} and {high}.")

    return value


def publish_days() -> int:
    return _int_env("FORECAST_PUBLISH_DAYS", 7, 1, 14)


def retention_days() -> int:
    return _int_env("FORECAST_RETENTION_DAYS", 100, 30, 400)


def max_location_series() -> int:
    return _int_env("FORECAST_MAX_LOCATION_SERIES", 1000, 0, 100000)


def select_per_night() -> int:
    return _int_env("FORECAST_SELECT_PER_NIGHT", 200, 0, 100000)


def reselect_days() -> int:
    return _int_env("FORECAST_RESELECT_DAYS", 30, 1, 365)


# ============================================================
# METRICS (pure)
# ============================================================

def metrics_from_sums(
    n: int, n_nonzero: int, sum_abs: float, sum_actual: float, sum_error: float, sum_ape: float, covered: int
) -> dict:
    """The four ratios from the additive sums (None where undefined)."""

    has_demand = sum_actual > 0

    return {
        "n_points": int(n),
        "mape": sum_ape / n_nonzero if n_nonzero else None,
        "wmape": sum_abs / sum_actual if has_demand else None,
        "bias": sum_error / sum_actual if has_demand else None,
        "coverage": covered / n if n else None,
    }


def accuracy_metrics(
    actual: Sequence[float], point: Sequence[float],
    lower: Optional[Sequence[float]] = None, upper: Optional[Sequence[float]] = None,
) -> dict:
    """Metrics of paired actuals and forecasts (coverage only when both bounds are given)."""

    if len(actual) != len(point):
        raise ValueError("actual and point must have the same length.")

    sums = [0, 0, 0.0, 0.0, 0.0, 0.0, 0]

    for i, (a, f) in enumerate(zip(actual, point, strict=True)):
        a, f = float(a), float(f)
        sums[0] += 1
        sums[2] += abs(f - a)
        sums[3] += a
        sums[4] += f - a

        if a > 0:
            sums[1] += 1
            sums[5] += abs(f - a) / a

        if lower is not None and upper is not None and float(lower[i]) <= a <= float(upper[i]):
            sums[6] += 1

    result = metrics_from_sums(*sums)

    if lower is None or upper is None:
        result["coverage"] = None

    result["mae"] = sums[2] / sums[0] if sums[0] else None
    return result


# ============================================================
# BACKTEST (rolling origin)
# ============================================================

def backtest(values: Sequence[float], horizon: int = 7, folds: int = 3) -> dict:
    """
    Rolling-origin evaluation: fit each model on the history up to an origin,
    forecast `horizon` days, compare with what followed; the origins step
    back from the end of the series by `horizon` days (non-overlapping test
    periods), at most `folds` of them and as many as the history allows
    (training starts with at least MIN_TRAIN points). The best model has the
    lowest WMAPE over all test days pooled; ties go to the simpler model.
    """

    y = [float(v) for v in values]
    n = len(y)
    possible = (n - MIN_TRAIN) // horizon

    if possible < 1:
        raise ValueError(f"Not enough history to backtest: need at least {MIN_TRAIN + horizon} days, have {n}.")

    used = min(folds, possible)
    origins = [n - horizon * (used - k) for k in range(used)]
    pooled = {m: ([], [], [], []) for m in MODELS}

    for origin in origins:
        train, test = y[:origin], y[origin:origin + horizon]

        for model in MODELS:
            rows = forecast_series(train, horizon, model=model)["forecast"]
            actual, point, lower, upper = pooled[model]
            actual.extend(test)
            point.extend(float(r["predicted_demand"]) for r in rows)
            lower.extend(float(r["lower"]) for r in rows)
            upper.extend(float(r["upper"]) for r in rows)

    models = []

    for model, (actual, point, lower, upper) in pooled.items():
        m = accuracy_metrics(actual, point, lower, upper)
        models.append({"model": model, **{k: m[k] for k in ("wmape", "mape", "bias", "coverage", "mae")}})

    best = _pick(models)
    result = {
        "horizon": horizon,
        "folds_requested": folds,
        "folds_used": used,
        "history_points": n,
        "test_points": used * horizon,
        "models": sorted(models, key=lambda r: (r["wmape"] is None, r["wmape"] or 0.0, PREFERENCE.index(r["model"]))),
        "best_model": best,
    }
    result["reason"] = _reason(result)
    return result


def _pick(models: List[dict]) -> str:
    scored = [m for m in models if m["wmape"] is not None]

    if not scored:
        return "mean"

    return min(scored, key=lambda m: (round(m["wmape"], 9), PREFERENCE.index(m["model"])))["model"]


def _pct(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _reason(result: dict) -> str:
    best = result["best_model"]
    ranked = result["models"]
    span = f"{result['folds_used']} rolling-origin fold(s) of {result['horizon']} day(s)"

    if all(m["wmape"] is None for m in ranked):
        return f"No demand in the {span}; the {LABELS[best]} model is kept as the simplest."

    winner = next(m for m in ranked if m["model"] == best)
    others = ", ".join(f"{LABELS[m['model']]} {_pct(m['wmape'])}" for m in ranked if m["model"] != best)
    text = (
        f"{LABELS[best]} had the lowest WMAPE ({_pct(winner['wmape'])}) over {span} "
        f"({result['test_points']} test days); others: {others}."
    )

    if winner["bias"] is not None and abs(winner["bias"]) >= 0.1:
        text += f" It tends to {'over' if winner['bias'] > 0 else 'under'}-forecast by {_pct(abs(winner['bias']))}."

    return text[:500]


def save_selection(
    db: Session, company_id: int, product_id: int, result: dict, now: Optional[datetime] = None
) -> ProductForecastModel:
    """Store (replace) the product's chosen model with the reason and the compared metrics."""

    row = (
        db.query(ProductForecastModel)
        .filter(ProductForecastModel.company_id == company_id, ProductForecastModel.product_id == product_id)
        .first()
    )

    if row is None:
        row = ProductForecastModel(company_id=company_id, product_id=product_id)
        db.add(row)

    row.model = result["best_model"]
    row.reason = result["reason"]
    row.selected_at = now or utcnow()
    row.metrics = {
        "horizon": result["horizon"], "folds": result["folds_used"], "history_points": result["history_points"],
        "models": {
            m["model"]: {k: (round(m[k], 6) if m[k] is not None else None) for k in ("wmape", "mape", "bias", "coverage")}
            for m in result["models"]
        },
    }
    db.flush()
    return row


def selected_model(db: Session, company_id: int, product_id: int) -> Optional[ProductForecastModel]:
    return (
        db.query(ProductForecastModel)
        .filter(ProductForecastModel.company_id == company_id, ProductForecastModel.product_id == product_id)
        .first()
    )


def selection_out(row: ProductForecastModel) -> dict:
    return {
        "product_id": row.product_id, "model": row.model, "reason": row.reason, "metrics": row.metrics,
        "selected_at": row.selected_at,
    }


# ============================================================
# SERIES (bulk)
# ============================================================

def _chunks(items: Sequence, size: int) -> Iterable[list]:
    for start in range(0, len(items), size):
        yield list(items[start:start + size])


def network_series(
    db: Session, company_id: int, product_ids: Sequence[int], since: date, until: date
) -> Dict[int, List[Tuple[date, float]]]:
    """{product_id: [(day, network demand)]} for since <= day < until, one query for the ids given."""

    result: Dict[int, list] = {}

    for product_id, day, quantity in (
        db.query(DemandHistory.product_id, DemandHistory.date, func.sum(DemandHistory.quantity))
        .filter(
            DemandHistory.company_id == company_id, DemandHistory.product_id.in_(list(product_ids)),
            DemandHistory.date >= since, DemandHistory.date < until,
        )
        .group_by(DemandHistory.product_id, DemandHistory.date)
        .order_by(DemandHistory.product_id, DemandHistory.date)
    ):
        result.setdefault(product_id, []).append((day, float(quantity)))

    return result


def _location_expr(default_id: int):
    return func.coalesce(DemandHistory.location_id, default_id)


def location_series(
    db: Session, company_id: int, default_id: int, pairs: Sequence[Tuple[int, int]], since: date, until: date
) -> Dict[Tuple[int, int], List[Tuple[date, float]]]:
    """{(product_id, location_id): [(day, demand)]} for the pairs given."""

    loc = _location_expr(default_id)
    result: Dict[Tuple[int, int], list] = {}

    for chunk in _chunks(list(pairs), PRODUCT_CHUNK):
        for product_id, location_id, day, quantity in (
            db.query(DemandHistory.product_id, loc, DemandHistory.date, func.sum(DemandHistory.quantity))
            .filter(
                DemandHistory.company_id == company_id,
                tuple_(DemandHistory.product_id, loc).in_(chunk),
                DemandHistory.date >= since, DemandHistory.date < until,
            )
            .group_by(DemandHistory.product_id, loc, DemandHistory.date)
            .order_by(DemandHistory.product_id, loc, DemandHistory.date)
        ):
            result.setdefault((product_id, location_id), []).append((day, float(quantity)))

    return result


def busiest_location_pairs(
    db: Session, company_id: int, default_id: int, today: date, limit: int
) -> List[Tuple[int, int]]:
    """
    (product, location) pairs worth forecasting on their own: products sold at
    two or more locations in the last 90 days, the pairs with most demand
    first, at most `limit` (FORECAST_MAX_LOCATION_SERIES) with enough history.
    """

    if limit <= 0:
        return []

    loc = _location_expr(default_id)
    rows = (
        db.query(DemandHistory.product_id, loc, func.sum(DemandHistory.quantity), func.count(func.distinct(DemandHistory.date)))
        .filter(DemandHistory.company_id == company_id, DemandHistory.date >= today - timedelta(days=90),
                DemandHistory.date < today)
        .group_by(DemandHistory.product_id, loc)
        .all()
    )

    per_product: Dict[int, int] = {}

    for product_id, _, _, _ in rows:
        per_product[product_id] = per_product.get(product_id, 0) + 1

    ranked = sorted(
        (r for r in rows if per_product[r[0]] > 1 and r[3] >= MIN_PUBLISH_POINTS),
        key=lambda r: (-float(r[2]), r[0], r[1]),
    )
    return [(r[0], r[1]) for r in ranked[:limit]]


def known_until(db: Session, company_id: int, today: date) -> Optional[date]:
    """The last day with demand data that is also in the past: actuals are known up to it."""

    latest = (
        db.query(func.max(DemandHistory.date))
        .filter(DemandHistory.company_id == company_id, DemandHistory.date < today)
        .scalar()
    )
    return latest


# ============================================================
# PUBLISH
# ============================================================

def _selected_models(db: Session, company_id: int) -> Dict[int, str]:
    return dict(
        db.query(ProductForecastModel.product_id, ProductForecastModel.model)
        .filter(ProductForecastModel.company_id == company_id)
    )


def _rows_for(series: List[Tuple[date, float]], model: Optional[str], horizon: int, base: dict) -> List[dict]:
    result = forecast_series([q for _, q in series], horizon, model=model)
    last = series[-1][0]

    return [
        {
            **base,
            "target_date": last + timedelta(days=row["day"]), "horizon": row["day"],
            "point": float(row["predicted_demand"]), "lower": float(row["lower"]), "upper": float(row["upper"]),
            "model": result["method"],
        }
        for row in result["forecast"]
    ]


def publish(db: Session, company_id: int, today: date, now: Optional[datetime] = None) -> dict:
    """
    Store today's forecasts (replacing any of today's earlier run). Products
    with fewer than MIN_PUBLISH_POINTS days of history are skipped: their
    forecast is only a baseline, not a model. Returns the counts.
    """

    now = now or utcnow()
    horizon = publish_days()
    since = today - timedelta(days=HISTORY_DAYS)
    default_id = stock.default_location_id(db, company_id)
    models = _selected_models(db, company_id)
    product_ids = [pid for (pid,) in db.query(Product.id).filter(Product.company_id == company_id).order_by(Product.id)]

    db.query(PublishedForecast).filter(
        PublishedForecast.company_id == company_id, PublishedForecast.generated_on == today
    ).delete(synchronize_session=False)

    counts = {"products": 0, "location_series": 0, "rows": 0}
    pending: List[dict] = []

    def flush(force: bool = False) -> None:
        while len(pending) >= INSERT_CHUNK or (force and pending):
            batch = pending[:INSERT_CHUNK]
            del pending[:INSERT_CHUNK]
            db.execute(insert(PublishedForecast), batch)
            counts["rows"] += len(batch)

    for chunk in _chunks(product_ids, PRODUCT_CHUNK):
        for product_id, series in network_series(db, company_id, chunk, since, today).items():
            if len(series) < MIN_PUBLISH_POINTS:
                continue

            base = {"company_id": company_id, "product_id": product_id, "location_id": None,
                    "generated_at": now, "generated_on": today}
            pending.extend(_rows_for(series, models.get(product_id), horizon, base))
            counts["products"] += 1

        flush()

    pairs = busiest_location_pairs(db, company_id, default_id, today, max_location_series())

    for (product_id, location_id), series in location_series(db, company_id, default_id, pairs, since, today).items():
        if len(series) < MIN_PUBLISH_POINTS:
            continue

        base = {"company_id": company_id, "product_id": product_id, "location_id": location_id,
                "generated_at": now, "generated_on": today}
        pending.extend(_rows_for(series, models.get(product_id), horizon, base))
        counts["location_series"] += 1
        flush()

    flush(force=True)
    return counts


# ============================================================
# EVALUATE
# ============================================================

def _aggregates(actual):
    """Column expressions over published forecasts (PublishedForecast) joined with `actual` (q)."""

    pf = PublishedForecast
    a = func.coalesce(actual.c.q, 0)
    error = pf.point - a

    return [
        func.count(pf.id),
        func.sum(case((a > 0, 1), else_=0)),
        func.sum(func.abs(error)),
        func.sum(a),
        func.sum(error),
        func.sum(case((a > 0, func.abs(error) / case((a > 0, a), else_=1)), else_=0)),
        func.sum(case(((a >= pf.lower) & (a <= pf.upper), 1), else_=0)),
    ]


def _window_rows(db: Session, company_id: int, default_id: int, since: date, until: date) -> List[tuple]:
    """(product_id, location_id, model, n, n_nonzero, sum_abs, sum_actual, sum_error, sum_ape, covered) rows."""

    pf = PublishedForecast
    dh = DemandHistory
    window = [dh.company_id == company_id, dh.date >= since, dh.date <= until]
    rows = []

    net = (
        db.query(dh.product_id.label("product_id"), dh.date.label("d"), func.sum(dh.quantity).label("q"))
        .filter(*window).group_by(dh.product_id, dh.date).subquery()
    )
    rows += (
        db.query(pf.product_id, pf.location_id, pf.model, *_aggregates(net))
        .outerjoin(net, (net.c.product_id == pf.product_id) & (net.c.d == pf.target_date))
        .filter(pf.company_id == company_id, pf.location_id.is_(None), pf.target_date >= since, pf.target_date <= until)
        .group_by(pf.product_id, pf.location_id, pf.model)
        .all()
    )

    loc = _location_expr(default_id)
    site = (
        db.query(dh.product_id.label("product_id"), loc.label("location_id"), dh.date.label("d"),
                 func.sum(dh.quantity).label("q"))
        .filter(*window).group_by(dh.product_id, loc, dh.date).subquery()
    )
    rows += (
        db.query(pf.product_id, pf.location_id, pf.model, *_aggregates(site))
        .outerjoin(
            site,
            (site.c.product_id == pf.product_id) & (site.c.location_id == pf.location_id) & (site.c.d == pf.target_date),
        )
        .filter(pf.company_id == company_id, pf.location_id.isnot(None), pf.target_date >= since, pf.target_date <= until)
        .group_by(pf.product_id, pf.location_id, pf.model)
        .all()
    )
    return rows


def evaluate(db: Session, company_id: int, today: date) -> dict:
    """
    Compute and store the accuracy rows and summaries as of `today` (replacing
    today's earlier ones). Nothing is stored when no actuals are known yet.
    """

    until = known_until(db, company_id, today)
    db.query(ForecastAccuracy).filter(ForecastAccuracy.company_id == company_id, ForecastAccuracy.as_of == today).delete(
        synchronize_session=False
    )
    db.query(ForecastAccuracySummary).filter(
        ForecastAccuracySummary.company_id == company_id, ForecastAccuracySummary.as_of == today
    ).delete(synchronize_session=False)

    counts = {"accuracy_rows": 0}

    if until is None:
        return counts

    default_id = stock.default_location_id(db, company_id)

    for window_days in WINDOWS:
        since = today - timedelta(days=window_days)
        rows = _window_rows(db, company_id, default_id, since, min(until, today - timedelta(days=1)))
        records = []
        total = [0, 0, 0.0, 0.0, 0.0, 0.0, 0]
        products = set()

        for product_id, location_id, model, n, n_nonzero, s_abs, s_actual, s_err, s_ape, covered in rows:
            sums = (int(n), int(n_nonzero or 0), float(s_abs or 0), float(s_actual or 0), float(s_err or 0),
                    float(s_ape or 0), int(covered or 0))
            records.append({
                "company_id": company_id, "product_id": product_id, "location_id": location_id, "model": model,
                "window_days": window_days, "as_of": today, "n_points": sums[0], "n_nonzero": sums[1],
                "sum_abs_error": sums[2], "sum_actual": sums[3], "sum_error": sums[4], "sum_ape": sums[5],
                "covered": sums[6], **{k: v for k, v in metrics_from_sums(*sums).items() if k != "n_points"},
            })

            if location_id is None:
                products.add(product_id)

                for i, value in enumerate(sums):
                    total[i] += value

        for chunk in _chunks(records, INSERT_CHUNK):
            db.execute(insert(ForecastAccuracy), chunk)

        counts["accuracy_rows"] += len(records)

        if total[0]:
            db.add(ForecastAccuracySummary(
                company_id=company_id, as_of=today, window_days=window_days, products=len(products),
                **{k: v for k, v in metrics_from_sums(*total).items()},
            ))

    return counts


def select_models(db: Session, company_id: int, today: date, now: Optional[datetime] = None) -> int:
    """
    Backtest a bounded batch of products (FORECAST_SELECT_PER_NIGHT, those
    never chosen first, then the oldest choices past FORECAST_RESELECT_DAYS)
    and store each best model with the reason. Returns how many were chosen.
    """

    limit = select_per_night()

    if limit <= 0:
        return 0

    now = now or utcnow()
    since = today - timedelta(days=HISTORY_DAYS)
    stale = now - timedelta(days=reselect_days())
    chosen = dict(
        db.query(ProductForecastModel.product_id, ProductForecastModel.selected_at)
        .filter(ProductForecastModel.company_id == company_id)
    )
    eligible = [
        pid for (pid, days) in (
            db.query(DemandHistory.product_id, func.count(func.distinct(DemandHistory.date)))
            .filter(DemandHistory.company_id == company_id, DemandHistory.date >= since, DemandHistory.date < today)
            .group_by(DemandHistory.product_id)
        )
        if days >= MIN_SELECT_POINTS and (pid not in chosen or chosen[pid] < stale)
    ]
    eligible.sort(key=lambda pid: (pid in chosen, chosen.get(pid) or now, pid))
    done = 0

    for chunk in _chunks(eligible[:limit], PRODUCT_CHUNK):
        for product_id, series in network_series(db, company_id, chunk, since, today).items():
            try:
                result = backtest([q for _, q in series], horizon=7, folds=3)
            except ValueError:
                continue

            save_selection(db, company_id, product_id, result, now)
            done += 1

    return done


def prune(db: Session, company_id: int, today: date) -> None:
    db.query(PublishedForecast).filter(
        PublishedForecast.company_id == company_id,
        PublishedForecast.generated_on < today - timedelta(days=retention_days()),
    ).delete(synchronize_session=False)
    db.query(ForecastAccuracy).filter(
        ForecastAccuracy.company_id == company_id, ForecastAccuracy.as_of < today - timedelta(days=KEEP_ACCURACY_DAYS)
    ).delete(synchronize_session=False)
    db.query(ForecastAccuracySummary).filter(
        ForecastAccuracySummary.company_id == company_id,
        ForecastAccuracySummary.as_of < today - timedelta(days=KEEP_SUMMARY_DAYS),
    ).delete(synchronize_session=False)


def run_nightly(db: Session, company_id: int, today: date, now: Optional[datetime] = None) -> dict:
    """
    The nightly step, in this order (each committed; all idempotent):
    judge the forecasts made earlier, choose models for a batch of products,
    publish today's forecasts with them, prune old rows.
    """

    now = now or utcnow()
    counts = evaluate(db, company_id, today)
    db.commit()
    counts["models_selected"] = select_models(db, company_id, today, now)
    db.commit()
    published = publish(db, company_id, today, now)
    counts.update({"forecast_products": published["products"], "forecast_location_series": published["location_series"],
                   "forecast_rows": published["rows"]})
    prune(db, company_id, today)
    db.commit()
    return counts


# ============================================================
# REPORTS
# ============================================================

def latest_as_of(db: Session, company_id: int) -> Optional[date]:
    return db.query(func.max(ForecastAccuracy.as_of)).filter(ForecastAccuracy.company_id == company_id).scalar()


def _sum_columns():
    fa = ForecastAccuracy
    return [func.sum(fa.n_points), func.sum(fa.n_nonzero), func.sum(fa.sum_abs_error), func.sum(fa.sum_actual),
            func.sum(fa.sum_error), func.sum(fa.sum_ape), func.sum(fa.covered)]


def _combine(row) -> dict:
    n, n_nonzero, s_abs, s_actual, s_err, s_ape, covered = row
    return metrics_from_sums(int(n or 0), int(n_nonzero or 0), float(s_abs or 0), float(s_actual or 0),
                             float(s_err or 0), float(s_ape or 0), int(covered or 0))


def _scope(query, company_id: int, as_of: date, location_id: Optional[int]):
    fa = ForecastAccuracy
    query = query.filter(fa.company_id == company_id, fa.as_of == as_of)
    return query.filter(fa.location_id.is_(None) if location_id is None else fa.location_id == location_id)


def accuracy_report(
    db: Session, company_id: int, window_days: int = 30, location_id: Optional[int] = None, limit: int = 10,
) -> dict:
    """
    The latest accuracy: the three windows, the chosen window per model, and the
    worst products (highest WMAPE, products with demand only). location_id None
    is the network view. Callers validate location_id belongs to the company.
    """

    if window_days not in WINDOWS:
        raise ValueError(f"window_days must be one of {', '.join(map(str, WINDOWS))}.")

    limit = max(1, min(limit, WORST_LIMIT_MAX))
    as_of = latest_as_of(db, company_id)
    empty = {"as_of": None, "window_days": window_days, "location_id": location_id, "windows": [], "summary": None,
             "by_model": [], "worst_products": []}

    if as_of is None:
        return empty

    fa = ForecastAccuracy
    windows = []

    for w in WINDOWS:
        row = _scope(db.query(*_sum_columns(), func.count(func.distinct(fa.product_id))), company_id, as_of, location_id).filter(
            fa.window_days == w
        ).one()
        windows.append({"window_days": w, "products": int(row[7] or 0), **_combine(row[:7])})

    by_model = [
        {"model": model, **_combine(row)}
        for model, *row in _scope(db.query(fa.model, *_sum_columns()), company_id, as_of, location_id)
        .filter(fa.window_days == window_days).group_by(fa.model).order_by(fa.model)
    ]

    sum_abs, sum_actual = func.sum(fa.sum_abs_error), func.sum(fa.sum_actual)
    worst = (
        _scope(db.query(fa.product_id, *_sum_columns()), company_id, as_of, location_id)
        .filter(fa.window_days == window_days)
        .group_by(fa.product_id)
        .having(sum_actual > 0)
        .order_by((sum_abs / sum_actual).desc(), fa.product_id)
        .limit(limit)
        .all()
    )
    names = {
        p.id: p for p in db.query(Product).filter(Product.company_id == company_id, Product.id.in_([w[0] for w in worst]))
    }

    return {
        **empty,
        "as_of": as_of,
        "windows": windows,
        "summary": next(w for w in windows if w["window_days"] == window_days),
        "by_model": by_model,
        "worst_products": [
            {
                "product_id": pid, "product_code": names[pid].product_code, "product_name": names[pid].name,
                "total_demand": float(row[3] or 0), **_combine(row),
            }
            for pid, *row in worst
        ],
    }


def accuracy_trend(db: Session, company_id: int, window_days: int = 30, days: int = 90, today: Optional[date] = None):
    """Company WMAPE (and the other metrics) per day, oldest first."""

    if window_days not in WINDOWS:
        raise ValueError(f"window_days must be one of {', '.join(map(str, WINDOWS))}.")

    since = (today or utcnow().date()) - timedelta(days=days)
    s = ForecastAccuracySummary
    rows = (
        db.query(s).filter(s.company_id == company_id, s.window_days == window_days, s.as_of >= since)
        .order_by(s.as_of).all()
    )
    return [
        {"as_of": r.as_of, "window_days": r.window_days, "products": r.products, "n_points": r.n_points,
         "wmape": r.wmape, "mape": r.mape, "bias": r.bias, "coverage": r.coverage}
        for r in rows
    ]


def product_accuracy(db: Session, company_id: int, product_id: int, location_id: Optional[int] = None) -> dict:
    """One product: its metrics per window and model (latest day) and its chosen model."""

    as_of = latest_as_of(db, company_id)
    fa = ForecastAccuracy
    rows = []

    if as_of is not None:
        query = db.query(fa).filter(fa.company_id == company_id, fa.product_id == product_id, fa.as_of == as_of)
        query = query.filter(fa.location_id.is_(None) if location_id is None else fa.location_id == location_id)
        rows = [
            {"window_days": r.window_days, "model": r.model, "n_points": r.n_points, "mape": r.mape,
             "wmape": r.wmape, "bias": r.bias, "coverage": r.coverage}
            for r in query.order_by(fa.window_days, fa.model)
        ]

    chosen = selected_model(db, company_id, product_id)
    return {"product_id": product_id, "location_id": location_id, "as_of": as_of, "accuracy": rows,
            "selected_model": selection_out(chosen) if chosen else None}


def list_selections(db: Session, company_id: int, limit: int = 100, offset: int = 0) -> List[dict]:
    rows = (
        db.query(ProductForecastModel).filter(ProductForecastModel.company_id == company_id)
        .order_by(ProductForecastModel.product_id).offset(offset).limit(limit).all()
    )
    return [selection_out(r) for r in rows]

