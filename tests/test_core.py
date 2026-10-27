"""
Unit tests for the pure domain engine (no database).
"""

import math

import pytest

from core.forecasting import forecast_demand, forecast_series
from core.inventory_policy import replenishment_plan
from core.risk import inventory_risk, stockout_risk, supplier_risk, worst_risk
from core.simulation import SimulationInput, simulate
from core.thresholds import Thresholds


# ------------------------------------------------------------
# Risk
# ------------------------------------------------------------

@pytest.mark.parametrize(
    "reliability, lead_time, expected",
    [
        (0.97, 3, "LOW"),
        (0.92, 3, "MEDIUM"),
        (0.97, 6, "MEDIUM"),
        (0.85, 3, "HIGH"),
        (0.97, 8, "HIGH"),
    ],
)
def test_supplier_risk(reliability, lead_time, expected):
    assert supplier_risk(reliability, lead_time)["risk"] == expected


def test_inventory_risk_levels():
    assert inventory_risk(40, 10)["risk"] == "HIGH"       # 4 days
    assert inventory_risk(70, 10)["risk"] == "MEDIUM"     # 7 days
    assert inventory_risk(200, 10)["risk"] == "LOW"       # 20 days
    assert inventory_risk(0, 10)["risk"] == "HIGH"
    assert inventory_risk(100, 0)["coverage_days"] is None


def test_stockout_risk():
    assert stockout_risk(30, 10, 5)["risk"] == "HIGH"     # 3 < 5
    assert stockout_risk(60, 10, 5)["risk"] == "MEDIUM"   # 6 < 5 + 2
    assert stockout_risk(100, 10, 5)["risk"] == "LOW"
    assert stockout_risk(100, 10, None)["risk"] == "UNKNOWN"


def test_thresholds_are_configurable():
    strict = Thresholds(coverage_high_days=30, coverage_medium_days=60)
    assert inventory_risk(200, 10, strict)["risk"] == "HIGH"


def test_worst_risk():
    assert worst_risk("LOW", "HIGH", "MEDIUM") == "HIGH"
    assert worst_risk() == "UNKNOWN"


# ------------------------------------------------------------
# Forecasting
# ------------------------------------------------------------

def test_forecast_short_history_uses_mean():
    result = forecast_series([10, 20], 3)
    assert result["method"] == "mean"
    assert [r["predicted_demand"] for r in result["forecast"]] == [15, 15, 15]


def test_forecast_trend_is_damped_and_positive():
    result = forecast_series([80, 90, 100, 110, 120, 130, 140], 30)

    assert result["method"] == "holt"
    values = [r["predicted_demand"] for r in result["forecast"]]
    assert values[0] > 140
    # Damping means growth slows rather than continuing at +10/day.
    assert values[-1] < 140 + 10 * 30


def test_forecast_captures_weekly_season():
    week = [100, 100, 100, 100, 100, 200, 200]
    result = forecast_series(week * 6, 7)

    assert result["method"] == "holt_winters"
    values = [r["predicted_demand"] for r in result["forecast"]]
    assert values[5] > values[0] * 1.5


def test_forecast_intervals_and_validation():
    rows = forecast_series([10, 12, 9, 11, 13, 10, 12, 11], 5)["forecast"]

    for row in rows:
        assert row["lower"] <= row["predicted_demand"] <= row["upper"]
        assert row["lower"] >= 0

    with pytest.raises(ValueError):
        forecast_series([1, -2, 3], 3)

    with pytest.raises(ValueError):
        forecast_series([], 3)

    assert len(forecast_demand([5, 6, 7, 8], 4)) == 4


# ------------------------------------------------------------
# Inventory policy
# ------------------------------------------------------------

def test_reorder_point_math():
    plan = replenishment_plan(
        inventory=100,
        daily_demand=20,
        lead_time=5,
        reliability=1.0,
        demand_std=4,
        t=Thresholds(service_level=0.95, review_period_days=7),
    )

    z = 1.6449
    expected_ss = z * math.sqrt(5 * 16)
    assert plan["safety_stock"] == pytest.approx(expected_ss, rel=1e-3)
    assert plan["reorder_point"] == pytest.approx(100 + expected_ss, rel=1e-3)
    assert plan["action"] == "REORDER_NOW"
    assert plan["recommended_order_qty"] == round(20 * 12 + expected_ss - 100)


def test_open_orders_count_towards_position():
    plan = replenishment_plan(inventory=100, daily_demand=20, lead_time=5, reliability=1.0, on_order=500, demand_std=4)
    assert plan["action"] == "OK"


def test_no_supplier_and_no_demand():
    assert replenishment_plan(100, 10, None, None)["action"] == "ASSIGN_SUPPLIER"
    assert replenishment_plan(100, 0, 5, 0.9)["action"] == "NO_DEMAND"


# ------------------------------------------------------------
# Simulation
# ------------------------------------------------------------

def _base(**overrides):
    values = dict(
        inventory=200,
        daily_demand=[20],
        lead_time=5,
        reliability=1.0,
        reorder_point=120,
        order_up_to=260,
        horizon_days=30,
    )
    values.update(overrides)
    return SimulationInput(**values)


def test_baseline_with_policy_avoids_stockout():
    result = simulate(_base(), runs=0)
    assert result["stockout_expected"] is False
    assert result["fill_rate"] == 1.0


def test_without_replenishment_stock_runs_out_on_expected_day():
    result = simulate(_base(reorder_point=None, order_up_to=None), runs=0)
    assert result["stockout_day"] == 11  # 200 units / 20 per day
    assert result["risk"] in ("HIGH", "CRITICAL")


def test_supplier_failure_is_worse_than_baseline():
    baseline = simulate(_base(), runs=0)
    failure = simulate(_base(scenario="supplier_failure", disruption_days=20), runs=0)

    assert failure["lost_sales"] > baseline["lost_sales"]
    assert failure["stockout_expected"]


def test_demand_spike_increases_demand_only_in_window():
    result = simulate(_base(scenario="demand_spike", disruption_days=3, demand_multiplier=2), runs=0)
    demands = [row["demand"] for row in result["daily"]]
    assert demands[:3] == [40, 40, 40]
    assert demands[3] == 20


def test_inbound_orders_arrive():
    result = simulate(
        _base(reorder_point=None, order_up_to=None, inbound=[(5, 300)]),
        runs=0,
    )
    assert result["daily"][4]["received"] == 300
    assert result["stockout_day"] == 26


def test_monte_carlo_outputs():
    result = simulate(_base(reliability=0.6, demand_std=5), runs=100)

    assert 0 <= result["stockout_probability"] <= 1
    assert len(result["bands"]) == 30
    band = result["bands"][10]
    assert band["p10"] <= band["p50"] <= band["p90"]


def test_unknown_scenario_rejected():
    with pytest.raises(ValueError):
        simulate(_base(scenario="meteor"), runs=0)
