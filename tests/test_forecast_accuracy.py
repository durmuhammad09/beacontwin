"""
Forecast accuracy (2.8): metric formulas on known data, zero-demand handling,
rolling-origin backtest and model choice, publishing (idempotent), evaluation,
the nightly job, the API, roles and the assistant.

Dates are computed when a test runs, never at import.
"""

from datetime import timedelta

import pytest

from core import forecast_accuracy as fa
from core import jobs, services, stock
from database.models import (
    DemandHistory,
    ForecastAccuracy,
    ForecastAccuracySummary,
    ProductForecastModel,
    PublishedForecast,
)
from database.session import SessionLocal, utcnow
from tests.conftest import seed_company


def today():
    return utcnow().date()


def weekly(day) -> float:
    return 10.0 + 3 * day.weekday()


def company_id(client, headers) -> int:
    return client.get("/auth/me", headers=headers).json()["company_id"]


def seed_demand(cid, product_id, days=60, quantity=weekly, location_id=None, end_offset=1):
    """Daily demand for `days` days ending `end_offset` days before today."""

    with SessionLocal() as db:
        location_id = location_id or stock.default_location_id(db, cid)
        end = today() - timedelta(days=end_offset)

        for i in range(days):
            day = end - timedelta(days=i)
            db.add(DemandHistory(company_id=cid, product_id=product_id, location_id=location_id, date=day,
                                 quantity=quantity(day)))

        db.commit()


@pytest.fixture
def alpha(client, company_a):
    data = seed_company(client, company_a, "ALPHA")
    data["headers"] = company_a
    data["cid"] = company_id(client, company_a)
    return data


# ------------------------------------------------------------
# Metric formulas
# ------------------------------------------------------------

def test_metric_formulas_on_known_data():
    actual = [100, 200, 300]
    point = [110, 180, 330]
    m = fa.accuracy_metrics(actual, point, [90, 150, 280], [120, 190, 320])

    # |e| = 10, 20, 30; MAPE = mean(10%, 10%, 10%); WMAPE = 60 / 600; bias = (10 - 20 + 30) / 600.
    assert m["mape"] == pytest.approx(0.10)
    assert m["wmape"] == pytest.approx(0.10)
    assert m["bias"] == pytest.approx(20 / 600)
    assert m["mae"] == pytest.approx(20)
    # 100 in [90, 120]; 200 not in [150, 190]; 300 in [280, 320].
    assert m["coverage"] == pytest.approx(2 / 3)
    assert m["n_points"] == 3


def test_mape_excludes_zero_demand_days_and_wmape_counts_them():
    m = fa.accuracy_metrics([0, 100, 0, 200], [5, 90, 0, 220])

    # MAPE over the two days with demand only: mean(10%, 10%).
    assert m["mape"] == pytest.approx(0.10)
    # WMAPE keeps the zero day's error: (5 + 10 + 0 + 20) / 300.
    assert m["wmape"] == pytest.approx(35 / 300)
    assert m["bias"] == pytest.approx(15 / 300)
    assert m["coverage"] is None  # no intervals given


def test_all_zero_demand_gives_undefined_ratios_not_errors():
    m = fa.accuracy_metrics([0, 0, 0], [1, 0, 2], [0, 0, 0], [2, 0, 3])
    assert m["mape"] is None and m["wmape"] is None and m["bias"] is None
    assert m["coverage"] == pytest.approx(1.0)
    assert fa.metrics_from_sums(0, 0, 0.0, 0.0, 0.0, 0.0, 0)["coverage"] is None

    with pytest.raises(ValueError):
        fa.accuracy_metrics([1, 2], [1])


# ------------------------------------------------------------
# Backtest
# ------------------------------------------------------------

def test_backtest_picks_a_model_and_records_why():
    values = [weekly(today() - timedelta(days=60 - i)) for i in range(60)]
    result = fa.backtest(values, horizon=7, folds=3)

    assert result["folds_used"] == 3 and result["test_points"] == 21
    assert {m["model"] for m in result["models"]} == set(fa.MODELS)
    best = result["models"][0]
    assert best["model"] == result["best_model"] and best["wmape"] == min(m["wmape"] for m in result["models"])
    # A perfectly weekly series is best forecast with a seasonal model, almost without error.
    assert result["best_model"] in ("seasonal_naive", "holt_winters") and best["wmape"] < 0.05
    assert "lowest WMAPE" in result["reason"] and "rolling-origin" in result["reason"]


def test_backtest_short_history_and_zero_demand():
    with pytest.raises(ValueError, match="Not enough history"):
        fa.backtest([1.0] * 10, horizon=7, folds=3)

    # History for one fold only: folds are reduced, not an error.
    assert fa.backtest([5.0] * 25, horizon=7, folds=6)["folds_used"] == 1

    zero = fa.backtest([0.0] * 40, horizon=7, folds=3)
    assert zero["best_model"] == "mean" and "No demand" in zero["reason"]


# ------------------------------------------------------------
# Publish and evaluate
# ------------------------------------------------------------

def test_publish_is_idempotent_and_evaluation_matches_a_manual_calculation(client, alpha):
    cid, pid = alpha["cid"], alpha["safe"]["id"]
    seed_demand(cid, pid, days=60)
    published_on = today() - timedelta(days=7)

    with SessionLocal() as db:
        first = fa.publish(db, cid, published_on)
        db.commit()
        assert first["products"] == 1 and first["rows"] == fa.publish_days()
        again = fa.publish(db, cid, published_on)
        db.commit()
        assert again == first
        rows = db.query(PublishedForecast).filter(PublishedForecast.company_id == cid).order_by(
            PublishedForecast.horizon).all()
        assert len(rows) == fa.publish_days()
        assert rows[0].target_date == published_on and rows[0].location_id is None and rows[0].model == "holt_winters"
        assert all(r.lower <= r.point <= r.upper and r.generated_on == published_on for r in rows)

        counts = fa.evaluate(db, cid, today())
        db.commit()
        assert counts["accuracy_rows"] == 3  # one network row per window

        expected = fa.accuracy_metrics(
            [weekly(r.target_date) for r in rows], [float(r.point) for r in rows],
            [float(r.lower) for r in rows], [float(r.upper) for r in rows],
        )
        stored = {a.window_days: a for a in db.query(ForecastAccuracy).filter(ForecastAccuracy.company_id == cid)}
        # All 7 forecast days fall inside the 7-day window (targets today-7 .. today-1).
        for window in (7, 30, 90):
            assert stored[window].n_points == fa.publish_days()
            assert stored[window].wmape == pytest.approx(expected["wmape"])
            assert stored[window].mape == pytest.approx(expected["mape"])
            assert stored[window].bias == pytest.approx(expected["bias"])
            assert stored[window].coverage == pytest.approx(expected["coverage"])

        # Re-evaluating the day replaces its rows.
        fa.evaluate(db, cid, today())
        db.commit()
        assert db.query(ForecastAccuracy).filter(ForecastAccuracy.company_id == cid).count() == 3
        assert db.query(ForecastAccuracySummary).filter(ForecastAccuracySummary.company_id == cid).count() == 3


def test_forecasts_whose_days_are_not_known_yet_are_not_judged(client, alpha):
    cid, pid = alpha["cid"], alpha["safe"]["id"]
    seed_demand(cid, pid, days=40)

    with SessionLocal() as db:
        fa.publish(db, cid, today())  # targets today .. today+6: all in the future
        db.commit()
        assert fa.evaluate(db, cid, today())["accuracy_rows"] == 0
        assert db.query(ForecastAccuracySummary).count() == 0


def test_short_history_is_not_published(client, alpha):
    seed_demand(alpha["cid"], alpha["safe"]["id"], days=fa.MIN_PUBLISH_POINTS - 1)

    with SessionLocal() as db:
        assert fa.publish(db, alpha["cid"], today())["rows"] == 0


def test_location_forecasts_for_products_sold_at_several_locations(client, alpha):
    cid, pid = alpha["cid"], alpha["safe"]["id"]
    site = client.post("/locations", headers=alpha["headers"], json={"code": "A2", "name": "Second", "type": "DC"}).json()
    seed_demand(cid, pid, days=40)
    seed_demand(cid, pid, days=40, location_id=site["id"], quantity=lambda d: 4.0)

    with SessionLocal() as db:
        out = fa.publish(db, cid, today() - timedelta(days=7))
        db.commit()
        assert out["location_series"] == 2 and out["rows"] == 3 * fa.publish_days()
        fa.evaluate(db, cid, today())
        db.commit()

    report = client.get("/forecast-accuracy", headers=alpha["headers"], params={"location_id": site["id"]}).json()
    assert report["summary"]["products"] == 1
    # The second location is flat 4/day: the mean-like forecast is close, so WMAPE is small.
    assert report["summary"]["wmape"] < 0.1


def test_select_models_stores_the_choice_and_forecasts_use_it(client, alpha):
    cid, pid = alpha["cid"], alpha["safe"]["id"]
    seed_demand(cid, pid, days=60)

    with SessionLocal() as db:
        assert fa.select_models(db, cid, today()) == 1
        db.commit()
        row = db.query(ProductForecastModel).one()
        assert row.product_id == pid and row.model in fa.MODELS and row.reason
        assert set(row.metrics["models"]) == set(fa.MODELS)
        # Chosen recently: not chosen again until FORECAST_RESELECT_DAYS have passed.
        assert fa.select_models(db, cid, today()) == 0

    forecast = client.get(f"/products/{pid}/forecast", headers=alpha["headers"], params={"days": 5}).json()
    assert forecast["method"] == row.model and forecast["selected_model"]["model"] == row.model


def test_nightly_job_publishes_evaluates_and_stays_idempotent(client, alpha):
    cid, pid = alpha["cid"], alpha["safe"]["id"]
    seed_demand(cid, pid, days=60)

    with SessionLocal() as db:
        first = jobs.run_company(db, cid, today=today(), trigger="cli", force=True)
        assert first.status == "SUCCEEDED", first.error
        assert first.counts["forecast_products"] == 1 and first.counts["models_selected"] == 1
        assert "forecast_error" not in first.counts
        rows = db.query(PublishedForecast).filter(PublishedForecast.company_id == cid).count()
        assert rows == fa.publish_days()

        jobs.run_company(db, cid, today=today(), trigger="cli", force=True)
        assert db.query(PublishedForecast).filter(PublishedForecast.company_id == cid).count() == rows


def test_forecast_step_failure_does_not_fail_the_run(client, alpha, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(fa, "publish", boom)

    with SessionLocal() as db:
        run = jobs.run_company(db, alpha["cid"], today=today(), trigger="cli", force=True)
        assert run.status == "SUCCEEDED" and run.counts["forecast_error"] == "RuntimeError"
        assert "secret" not in str(run.counts)


# ------------------------------------------------------------
# API
# ------------------------------------------------------------

def test_accuracy_endpoints_empty_then_filled(client, alpha):
    h, cid, pid = alpha["headers"], alpha["cid"], alpha["safe"]["id"]
    empty = client.get("/forecast-accuracy", headers=h).json()
    assert empty["summary"] is None and empty["worst_products"] == []
    assert client.get("/forecast-accuracy/trend", headers=h).json() == []
    assert client.get("/forecast-models", headers=h).json() == []

    seed_demand(cid, pid, days=60)
    seed_demand(cid, alpha["risky"]["id"], days=60, quantity=lambda d: 2.0 if d.weekday() < 6 else 40.0)

    with SessionLocal() as db:
        fa.publish(db, cid, today() - timedelta(days=7))
        fa.evaluate(db, cid, today())
        db.commit()

    report = client.get("/forecast-accuracy", headers=h, params={"limit": 5}).json()
    assert report["as_of"] == today().isoformat()
    assert [w["window_days"] for w in report["windows"]] == [7, 30, 90]
    assert report["summary"]["products"] == 2 and report["summary"]["n_points"] == 2 * fa.publish_days()
    assert [m["model"] for m in report["by_model"]] == ["holt_winters"]
    worst = report["worst_products"]
    assert [w["product_code"] for w in worst][0] == "ALPHA-002" or worst[0]["wmape"] >= worst[-1]["wmape"]
    assert worst[0]["wmape"] >= worst[-1]["wmape"]

    trend = client.get("/forecast-accuracy/trend", headers=h, params={"window_days": 7}).json()
    assert len(trend) == 1 and trend[0]["as_of"] == today().isoformat() and trend[0]["wmape"] is not None

    one = client.get(f"/forecast-accuracy/products/{pid}", headers=h).json()
    assert {r["window_days"] for r in one["accuracy"]} == {7, 30, 90} and one["selected_model"] is None

    assert client.get("/forecast-accuracy", headers=h, params={"window_days": 14}).status_code == 422
    assert client.get("/forecast-accuracy", headers=h, params={"limit": 0}).status_code == 422


def test_backtest_endpoint_and_apply(client, alpha):
    h, cid, pid = alpha["headers"], alpha["cid"], alpha["safe"]["id"]
    assert client.post("/forecast/backtest", headers=h, json={"product_id": pid}).status_code == 422  # no history

    seed_demand(cid, pid, days=60)
    result = client.post("/forecast/backtest", headers=h, json={"product_id": pid, "horizon": 7, "folds": 3})
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["applied"] is False and len(body["models"]) == 4 and body["reason"] and body["folds_used"] == 3
    assert client.get("/forecast-models", headers=h).json() == []

    applied = client.post("/forecast/backtest", headers=h, json={"product_id": pid, "apply": True}).json()
    assert applied["applied"] is True
    chosen = client.get("/forecast-models", headers=h).json()
    assert [(c["product_id"], c["model"]) for c in chosen] == [(pid, applied["best_model"])]
    assert chosen[0]["reason"] == applied["reason"]

    # Bounds and location rules.
    for bad in ({"folds": 7}, {"horizon": 15}, {"horizon": 0}, {"product_id": 0}):
        assert client.post("/forecast/backtest", headers=h, json={"product_id": pid, **bad}).status_code == 422
    main = next(loc for loc in client.get("/locations", headers=h).json() if loc["code"] == "MAIN")
    assert client.post("/forecast/backtest", headers=h,
                       json={"product_id": pid, "location_id": main["id"], "apply": True}).status_code == 422
    assert client.post("/forecast/backtest", headers=h,
                       json={"product_id": pid, "location_id": main["id"]}).status_code == 200


def test_assistant_answers_how_accurate_our_forecasts_are(client, alpha):
    h, cid, pid = alpha["headers"], alpha["cid"], alpha["safe"]["id"]

    def ask(query):
        return client.post("/multi-agent", headers=h, json={"query": query}).json()["result"]

    empty = ask("How accurate are our forecasts?")
    assert empty["intent"] == "forecast_accuracy" and "No forecast accuracy yet" in empty["response"]

    seed_demand(cid, pid, days=60)

    with SessionLocal() as db:
        fa.publish(db, cid, today() - timedelta(days=7))
        fa.evaluate(db, cid, today())
        db.commit()

    answer = ask("how accurate are our forecasts?")
    assert answer["intent"] == "forecast_accuracy" and "WMAPE" in answer["response"]
    assert answer["results"]["forecast_accuracy"]["windows"]
    one = ask("forecast accuracy for ALPHA-001")
    assert one["intent"] == "forecast_accuracy" and "ALPHA Widget" in one["response"]
    # Plain forecasts are still forecasts.
    assert ask("forecast for ALPHA-001")["intent"] == "forecast"


def test_prune_removes_old_rows_only(client, alpha, monkeypatch):
    cid, pid = alpha["cid"], alpha["safe"]["id"]
    seed_demand(cid, pid, days=60)
    monkeypatch.setenv("FORECAST_RETENTION_DAYS", "30")

    with SessionLocal() as db:
        fa.publish(db, cid, today() - timedelta(days=40))
        fa.publish(db, cid, today() - timedelta(days=5))
        fa.prune(db, cid, today())
        db.commit()
        assert {r.generated_on for r in db.query(PublishedForecast)} == {today() - timedelta(days=5)}


def test_settings_are_validated(monkeypatch):
    monkeypatch.setenv("FORECAST_PUBLISH_DAYS", "15")

    with pytest.raises(RuntimeError, match="FORECAST_PUBLISH_DAYS"):
        fa.publish_days()


def test_product_forecast_without_a_choice_is_unchanged(client, alpha):
    pid = alpha["safe"]["id"]
    seed_demand(alpha["cid"], pid, days=30)

    with SessionLocal() as db:
        result = services.product_forecast(db, alpha["cid"], pid, 3)
        assert result["method"] == "holt_winters" and result["selected_model"] is None


