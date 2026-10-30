"""
ESG (3.7): the Scope 3 emissions ESTIMATE: spend-based maths (FX by date, factor currency), transport tonne-km
maths (weight and unit conversion, great-circle distance and detour), most-specific factor match and validity,
missing-data flags and coverage, period grouping, switch-supplier trade-off, CSV export, bulk imports and roles.

Every emission factor here is a made-up TEST number, not a real factor.
"""

import csv
import io
import json
from datetime import date
from decimal import Decimal

import pytest

from core import emissions
from core.emission_factors import Factor, FactorTable, resolve_unit
from tests.conftest import PASSWORD, auth_header, register


D = Decimal


# ------------------------------------------------------------
# Helpers: a small importer with two suppliers and one product
# ------------------------------------------------------------

def _post(client, h, path, body, status=(200, 201)):
    response = client.post(path, headers=h, json=body)
    assert response.status_code in status, f"{path}: {response.status_code} {response.text}"
    return response.json()


def _factor(client, h, **body):
    return _post(client, h, "/emission-factors", body)


def _spend(client, h, category="Widgets", value="0.5", currency="USD", **extra):
    return _factor(client, h, kind="SPEND", category=category, value=value, currency=currency, **extra)


def _transport(client, h, mode="ROAD", value="0.1", **extra):
    return _factor(client, h, kind="TRANSPORT", mode=mode, value=value, **extra)


def _lane(client, h, supplier, location, mode="ROAD", distance_km=100):
    return _post(client, h, "/supplier-lanes", {
        "supplier_id": supplier["id"], "location_id": location["id"], "mode": mode, "distance_km": distance_km,
    })


def _order(client, h, product, supplier, location, quantity, cost, day, currency="USD"):
    return _post(client, h, "/purchase-orders", {
        "product_id": product["id"], "supplier_id": supplier["id"], "location_id": location["id"], "quantity": quantity,
        "unit_cost": cost, "currency": currency, "order_date": day,
    })


def _estimate(client, h, **params):
    params = {"from": "2026-01-01", "to": "2026-12-31", **params}
    response = client.get("/emissions", headers=h, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _by_name(result):
    return {row["name"]: row for row in result["rows"]}


@pytest.fixture
def world(client, company_a):
    h = company_a
    dc = _post(client, h, "/locations", {"code": "DC1", "name": "Receiving DC", "type": "DC", "country": "US", "latitude": 0, "longitude": 1})
    cn = _post(client, h, "/suppliers", {"name": "Alpha Metals", "lead_time": 10, "reliability": 0.9, "country": "CN", "latitude": 0, "longitude": 0})
    de = _post(client, h, "/suppliers", {"name": "Beta Works", "lead_time": 6, "reliability": 0.95, "country": "DE"})
    widget = _post(client, h, "/products", {
        "product_code": "W-1", "name": "Widget", "inventory": 0, "daily_demand": 5, "price": 20,
        "category": "  Widgets ", "weight_kg": 2,
    })
    return {"h": h, "dc": dc, "cn": cn, "de": de, "widget": widget}


# ------------------------------------------------------------
# Spend-based maths
# ------------------------------------------------------------

def test_spend_based_uses_the_most_specific_factor_and_labels_the_estimate(client, world):
    h = world["h"]
    _spend(client, h, value="0.5")                    # any country
    _spend(client, h, value="0.8", country="CN")      # suppliers in CN
    _order(client, h, world["widget"], world["cn"], world["dc"], 10, 5, "2026-03-10")   # spend 50 -> CN factor
    _order(client, h, world["widget"], world["de"], world["dc"], 10, 5, "2026-03-11")   # spend 50 -> any-country factor

    result = _estimate(client, h)
    rows = _by_name(result)

    assert rows["Alpha Metals"]["spend_based_tco2e"] == D("0.040000")   # 50 x 0.8 = 40 kg
    assert rows["Beta Works"]["spend_based_tco2e"] == D("0.025000")     # 50 x 0.5 = 25 kg
    assert result["totals"]["spend_based_tco2e"] == D("0.065000")
    assert result["totals"]["spend"] == D("100")
    assert (result["estimate"], result["totals"]["estimate"], rows["Alpha Metals"]["estimate"]) == (True, True, True)
    assert "Estimate" in result["method"]["label"] and "Spend-based" in result["method"]["spend"]
    assert result["base_currency"] == "USD"


def test_spend_converts_with_the_fx_rate_of_the_order_date_into_the_factor_currency(client, world):
    h = world["h"]
    _post(client, h, "/fx-rates/bulk", {"items": [
        {"from_currency": "EUR", "to_currency": "USD", "rate": "1.1", "effective_date": "2026-01-01"},
        {"from_currency": "EUR", "to_currency": "USD", "rate": "1.2", "effective_date": "2026-03-01"},
    ]})
    _spend(client, h, value="0.5", currency="USD", factor_year=2024)
    _order(client, h, world["widget"], world["de"], world["dc"], 10, 10, "2026-02-15", currency="EUR")   # 100 EUR at 1.1
    _order(client, h, world["widget"], world["de"], world["dc"], 10, 10, "2026-03-15", currency="EUR")   # 100 EUR at 1.2

    months = {row["key"]: row for row in _estimate(client, h, group_by="month")["rows"]}

    assert months["2026-02"]["spend_based_tco2e"] == D("0.055000")   # 100 x 1.1 x 0.5
    assert months["2026-03"]["spend_based_tco2e"] == D("0.060000")   # 100 x 1.2 x 0.5
    assert months["2026-03"]["spend"] == D("120")                     # spend in the base currency, same dated rate


def test_a_factor_in_the_order_currency_needs_no_exchange_rate(client, world):
    h = world["h"]
    _spend(client, h, value="2", currency="EUR")
    _order(client, h, world["widget"], world["de"], world["dc"], 4, 10, "2026-03-10", currency="EUR")

    result = _estimate(client, h)

    assert result["totals"]["spend_based_tco2e"] == D("0.080000")    # 40 EUR x 2
    assert "fx_rate_missing" in {g["flag"] for g in result["data_gaps"]}   # only the conversion to the base currency


def test_factor_validity_dates_select_the_factor_by_order_date(client, world):
    h = world["h"]
    _spend(client, h, value="1", valid_to="2026-02-28")
    _spend(client, h, value="3", valid_from="2026-03-01", valid_to="2026-03-31")
    for day in ("2026-02-10", "2026-03-10", "2026-04-10"):
        _order(client, h, world["widget"], world["de"], world["dc"], 1, 10, day)

    result = _estimate(client, h, group_by="month")
    months = {row["key"]: row for row in result["rows"]}

    assert months["2026-02"]["spend_based_tco2e"] == D("0.010000")
    assert months["2026-03"]["spend_based_tco2e"] == D("0.030000")
    assert months["2026-04"]["spend_based_tco2e"] == D("0")           # no factor in force in April
    assert "spend_factor_missing" in months["2026-04"]["flags"]
    assert {g["flag"]: g["order_groups"] for g in result["data_gaps"]}["spend_factor_missing"] == 1


def test_category_matching_ignores_case_and_spaces(client, world):
    h = world["h"]
    _spend(client, h, category="WIDGETS", value="1")
    _order(client, h, world["widget"], world["de"], world["dc"], 1, 10, "2026-03-10")

    assert _estimate(client, h)["totals"]["spend_based_tco2e"] == D("0.010000")


# ------------------------------------------------------------
# Transport maths
# ------------------------------------------------------------

def test_transport_is_tonnes_times_km_times_the_mode_factor(client, world):
    h = world["h"]
    _transport(client, h, "ROAD", "0.1")
    _lane(client, h, world["cn"], world["dc"], "ROAD", 100)
    _order(client, h, world["widget"], world["cn"], world["dc"], 10, 5, "2026-03-10")

    result = _estimate(client, h)

    # 10 units x 2 kg = 0.02 t; x 100 km = 2 tkm; x 0.1 = 0.2 kg
    assert _by_name(result)["Alpha Metals"]["transport_tco2e"] == D("0.000200")
    assert result["totals"]["transport_tco2e"] == D("0.000200")
    assert "Transport" in result["method"]["transport"]


def test_mass_base_units_give_the_weight_and_an_explicit_weight_wins(client, world):
    h = world["h"]
    _transport(client, h, "ROAD", "0.1")
    _spend(client, h, "Bulk", "0.1")
    _lane(client, h, world["cn"], world["dc"], "ROAD", 100)
    tonnes = _post(client, h, "/products", {
        "product_code": "T-1", "name": "Ore", "daily_demand": 1, "price": 1, "base_uom": "T", "category": "Bulk",
    })
    pounds = _post(client, h, "/products", {"product_code": "L-1", "name": "Resin", "daily_demand": 1, "price": 1, "base_uom": "LB"})
    kilos = _post(client, h, "/products", {
        "product_code": "K-1", "name": "Wire", "daily_demand": 1, "price": 1, "base_uom": "KG", "weight_kg": "2.5",
    })
    _order(client, h, tonnes, world["cn"], world["dc"], 3, 100, "2026-03-10")
    _order(client, h, pounds, world["cn"], world["dc"], 1000, 1, "2026-03-10")
    _order(client, h, kilos, world["cn"], world["dc"], 100, 1, "2026-03-10")

    rows = {r["code"]: r for r in _estimate(client, h, group_by="product")["rows"]}

    # 3 T = 3000 kg -> 3 t x 100 km x 0.1 = 30 kg of transport; spend 300 x 0.1 = 30 kg.
    assert (rows["T-1"]["transport_tco2e"], rows["T-1"]["spend_based_tco2e"], rows["T-1"]["total_tco2e"]) == (D("0.030000"), D("0.030000"), D("0.060000"))
    # 1000 LB = 453.59237 kg -> 0.45359237 t x 100 km x 0.1 = 4.5359237 kg
    assert rows["L-1"]["transport_tco2e"] == D("0.004536")
    # An explicit weight (2.5 kg) is used even though the base unit is KG: 100 x 2.5 kg = 0.25 t x 100 x 0.1 = 2.5 kg
    assert rows["K-1"]["transport_tco2e"] == D("0.002500")


def test_unit_weight_and_distance_helpers():
    assert emissions.unit_weight_kg("EA", None) is None
    assert emissions.unit_weight_kg("g", None) == D("0.001")
    assert emissions.unit_weight_kg("KG", D("3")) == D("3")
    assert emissions.unit_weight_kg("OZ", None) == D("0.028349523125")
    # One degree of longitude at the equator, on the 6371.0088 km mean Earth radius.
    assert emissions.great_circle_km(0, 0, 0, 1) == D("111.20")
    assert emissions.great_circle_km(48.8566, 2.3522, 51.5074, -0.1278) == pytest.approx(D("343.5"), abs=D("1.5"))
    assert emissions.great_circle_km(10, 20, 10, 20) == D("0.00")


def test_distance_defaults_to_great_circle_times_the_detour_factor(client, world):
    h = world["h"]
    _transport(client, h, "ROAD", "0.1")
    _post(client, h, "/supplier-lanes", {"supplier_id": world["cn"]["id"], "location_id": world["dc"]["id"], "mode": "road"})
    _order(client, h, world["widget"], world["cn"], world["dc"], 10, 5, "2026-03-10")

    default = _estimate(client, h)

    # 111.20 km x 1.25 = 139.00 km; 0.02 t x 139 km x 0.1 = 0.278 kg
    assert default["detour_factor"] == D("1.25")
    assert default["totals"]["transport_tco2e"] == D("0.000278")

    doubled = _estimate(client, h, detour_factor=2)
    assert doubled["detour_factor"] == D("2")
    assert doubled["totals"]["transport_tco2e"] == D("0.000445")    # 0.02 t x 222.40 km x 0.1 = 0.4448 kg

    assert client.get("/emissions", headers=h, params={"detour_factor": 5}).status_code == 422


def test_detour_factor_comes_from_the_environment(monkeypatch):
    assert emissions.default_detour() == D("1.25")
    monkeypatch.setenv("EMISSIONS_DETOUR_FACTOR", "1.4")
    assert emissions.default_detour() == D("1.4")
    monkeypatch.setenv("EMISSIONS_DETOUR_FACTOR", "nonsense")
    assert emissions.default_detour() == D("1.25")
    monkeypatch.setenv("EMISSIONS_DETOUR_FACTOR", "9")
    assert emissions.default_detour() == D("1.25")


def test_orders_without_a_location_go_to_the_default_location(client, world):
    h = world["h"]
    main = next(loc for loc in client.get("/locations", headers=h).json() if loc["code"] == "MAIN")
    _transport(client, h, "ROAD", "0.1")
    _lane(client, h, world["cn"], main, "ROAD", 50)
    _post(client, h, "/purchase-orders", {
        "product_id": world["widget"]["id"], "supplier_id": world["cn"]["id"], "quantity": 10, "unit_cost": 5,
        "currency": "USD", "order_date": "2026-03-10",
    })

    assert _estimate(client, h)["totals"]["transport_tco2e"] == D("0.000100")   # 0.02 t x 50 km x 0.1


# ------------------------------------------------------------
# Factor lookup and units (no database)
# ------------------------------------------------------------

def _f(i, kind, key, country, value, start=None, end=None, currency="USD"):
    return Factor(i, kind, key, country, currency if kind == "SPEND" else None, D(value), None, None, start, end)


def test_factor_table_prefers_the_country_then_any_country_and_respects_dates():
    table = FactorTable([
        _f(1, "SPEND", "steel", None, "1"),
        _f(2, "SPEND", "steel", "CN", "2", start=date(2026, 1, 1), end=date(2026, 6, 30)),
        _f(3, "TRANSPORT", "SEA", None, "0.01"),
    ])
    day = date(2026, 3, 1)

    assert table.match("SPEND", "Steel", "CN", day).id == 2
    assert table.match("SPEND", " STEEL ", "DE", day).id == 1
    assert table.match("SPEND", "steel", None, day).id == 1
    assert table.match("SPEND", "steel", "CN", date(2026, 7, 1)).id == 1     # the CN factor has ended
    assert table.match("SPEND", "wood", "CN", day) is None
    assert table.match("SPEND", "", "CN", day) is None
    assert table.match("TRANSPORT", "SEA", "CN", day).id == 3
    assert table.match("TRANSPORT", "AIR", "CN", day) is None


def test_unit_resolution_converts_grams_and_refuses_unknown_units():
    assert resolve_unit("TRANSPORT", None, None) == ("kgCO2e/tkm", D(1))
    assert resolve_unit("TRANSPORT", None, "gCO2e/t-km") == ("kgCO2e/tkm", D("0.001"))
    assert resolve_unit("SPEND", "EUR", "gCO2e/EUR") == ("kgCO2e/EUR", D("0.001"))
    assert resolve_unit("SPEND", "EUR", "kgco2e/eur") == ("kgCO2e/EUR", D(1))

    for kind, currency, unit in (("TRANSPORT", None, "kgCO2e/mile"), ("SPEND", "EUR", "kgCO2e/USD"), ("SPEND", "EUR", "tCO2e/EUR")):
        with pytest.raises(ValueError):
            resolve_unit(kind, currency, unit)


def test_grams_are_converted_when_a_factor_is_saved(client, world):
    h = world["h"]
    created = _factor(client, h, kind="TRANSPORT", mode="SEA", value="12", unit="gCO2e/tkm")

    assert (created["value"], created["unit"]) == (D("0.012"), "kgCO2e/tkm")
    assert client.post("/emission-factors", headers=h, json={"kind": "TRANSPORT", "mode": "SEA", "value": 1, "unit": "kgCO2e/mile",
                                                              "valid_from": "2030-01-01"}).status_code == 422


# ------------------------------------------------------------
# Missing data and coverage
# ------------------------------------------------------------

def test_missing_data_is_flagged_and_coverage_is_the_share_of_spend(client, world):
    h = world["h"]
    _spend(client, h, value="0.5")
    _transport(client, h, "ROAD", "0.1")
    _lane(client, h, world["cn"], world["dc"], "ROAD", 100)
    bare = _post(client, h, "/products", {"product_code": "B-1", "name": "Bare", "daily_demand": 1, "price": 1})
    _order(client, h, world["widget"], world["cn"], world["dc"], 10, 5, "2026-03-10")   # complete, spend 50
    _order(client, h, bare, world["cn"], world["dc"], 10, 5, "2026-03-10")              # no category, no weight, spend 50
    _order(client, h, world["widget"], world["de"], world["dc"], 10, 5, "2026-03-10")   # DE: no lane, spend 50

    result = _estimate(client, h)
    rows = _by_name(result)
    gaps = {g["flag"]: g for g in result["data_gaps"]}

    assert result["totals"]["spend"] == D("150")
    assert result["totals"]["coverage_spend_percent"] == D("66.6667")      # 100 of 150 have a spend factor
    assert result["totals"]["coverage_transport_percent"] == D("33.3333")  # only the first order has weight + lane + factor
    assert set(rows["Alpha Metals"]["flags"]) == {"category_missing", "weight_missing"}
    assert rows["Beta Works"]["flags"] == ["lane_missing"]
    assert gaps["category_missing"]["spend"] == D("50") and gaps["category_missing"]["order_groups"] == 1
    assert {"weight_missing", "lane_missing"} <= set(gaps)
    assert rows["Alpha Metals"]["coverage_spend_percent"] == D("50")


def test_distance_transport_factor_cost_and_supplier_gaps_are_named(client, world):
    h = world["h"]
    _spend(client, h, value="0.5")
    # DE has no coordinates and the lane no distance; no transport factor exists; one order has no cost; one no supplier.
    _post(client, h, "/supplier-lanes", {"supplier_id": world["de"]["id"], "location_id": world["dc"]["id"], "mode": "SEA"})
    _order(client, h, world["widget"], world["de"], world["dc"], 10, 5, "2026-03-10")
    _post(client, h, "/purchase-orders", {
        "product_id": world["widget"]["id"], "supplier_id": world["cn"]["id"], "location_id": world["dc"]["id"],
        "quantity": 1, "order_date": "2026-03-10",
    })
    _post(client, h, "/purchase-orders", {
        "product_id": world["widget"]["id"], "location_id": world["dc"]["id"], "quantity": 1, "unit_cost": 5,
        "currency": "USD", "order_date": "2026-03-10", "expected_date": "2026-03-20",
    })

    flags = {g["flag"] for g in _estimate(client, h)["data_gaps"]}

    assert {"distance_missing", "transport_factor_missing", "supplier_missing", "lane_missing"} <= flags
    assert "cost_missing" in flags


def test_no_factors_at_all_gives_zero_with_every_gap_reported(client, world):
    h = world["h"]
    _order(client, h, world["widget"], world["cn"], world["dc"], 10, 5, "2026-03-10")

    result = _estimate(client, h)

    assert result["factors_defined"] == 0
    assert result["totals"]["total_tco2e"] == D("0")
    assert result["totals"]["coverage_spend_percent"] == D("0")
    assert {"spend_factor_missing", "lane_missing"} <= {g["flag"] for g in result["data_gaps"]}


def test_cancelled_orders_and_orders_outside_the_period_are_left_out(client, world):
    h = world["h"]
    _spend(client, h, value="1")
    keep = _order(client, h, world["widget"], world["cn"], world["dc"], 10, 1, "2026-03-10")
    cancelled = _order(client, h, world["widget"], world["cn"], world["dc"], 10, 1, "2026-03-11")
    _order(client, h, world["widget"], world["cn"], world["dc"], 10, 1, "2027-03-11")
    assert client.patch(f"/purchase-orders/{cancelled['id']}", headers=h, json={"status": "CANCELLED"}).status_code == 200

    result = _estimate(client, h)

    assert keep["id"] != cancelled["id"]
    assert result["totals"]["spend_based_tco2e"] == D("0.010000")
    assert result["orders_considered"] == 1


# ------------------------------------------------------------
# Grouping
# ------------------------------------------------------------

def test_period_grouping_by_month_quarter_and_year(client, world):
    h = world["h"]
    _spend(client, h, value="1")

    for day in ("2026-01-15", "2026-02-20", "2026-04-05"):
        _order(client, h, world["widget"], world["cn"], world["dc"], 10, 1, day)    # 10 kg each

    def trend(period):
        return {r["key"]: r["total_tco2e"] for r in _estimate(client, h, period=period, group_by="month")["rows"]}

    assert trend("month") == {"2026-01": D("0.01"), "2026-02": D("0.01"), "2026-04": D("0.01")}
    assert trend("quarter") == {"2026-Q1": D("0.02"), "2026-Q2": D("0.01")}
    assert trend("year") == {"2026": D("0.03")}
    assert [r["key"] for r in _estimate(client, h, period="quarter")["trend"]] == ["2026-Q1", "2026-Q2"]


def test_hotspot_products_are_ranked_and_shares_add_up(client, world):
    h = world["h"]
    _spend(client, h, "Widgets", "1")
    _spend(client, h, "Gears", "1")
    gear = _post(client, h, "/products", {"product_code": "G-1", "name": "Gear", "daily_demand": 1, "price": 1, "category": "Gears"})
    _order(client, h, world["widget"], world["cn"], world["dc"], 10, 1, "2026-03-10")   # 10 kg
    _order(client, h, gear, world["cn"], world["dc"], 30, 1, "2026-03-10")              # 30 kg

    result = _estimate(client, h, group_by="product")

    assert [r["code"] for r in result["rows"]] == ["G-1", "W-1"]
    assert [r["share_percent"] for r in result["rows"]] == [D("75"), D("25")]
    assert _estimate(client, h, group_by="product", limit=1)["rows_total"] == 2
    assert len(_estimate(client, h, group_by="product", limit=1)["rows"]) == 1


def test_invalid_periods_are_refused(client, world):
    h = world["h"]

    for params in ({"from": "2026-05-01", "to": "2026-01-01"}, {"from": "2000-01-01", "to": "2026-01-01"}, {"period": "week"}, {"group_by": "colour"}):
        assert client.get("/emissions", headers=h, params=params).status_code == 422, params


# ------------------------------------------------------------
# Switch supplier
# ------------------------------------------------------------

def _offer(client, h, supplier, product, cost, preferred=False):
    return _post(client, h, "/supplier-products", {
        "supplier_id": supplier["id"], "product_id": product["id"], "unit_cost": cost, "currency": "USD", "is_preferred": preferred,
    })


def test_switch_options_show_cost_versus_emissions_and_the_cost_per_tonne_avoided(client, world):
    h = world["h"]
    _spend(client, h, value="0.5")
    _spend(client, h, value="0.8", country="CN")
    _transport(client, h, "ROAD", "0.1")
    _transport(client, h, "SEA", "0.01")
    _lane(client, h, world["cn"], world["dc"], "ROAD", 100)
    _lane(client, h, world["de"], world["dc"], "SEA", 100)
    _offer(client, h, world["cn"], world["widget"], 5, preferred=True)
    _offer(client, h, world["de"], world["widget"], 6)

    response = client.get(f"/emissions/products/{world['widget']['id']}/switch-options", headers=h, params={"location_id": world["dc"]["id"]})
    assert response.status_code == 200, response.text
    body = response.json()
    options = {o["supplier_name"]: o for o in body["options"]}

    assert body["estimate"] is True and "Estimate" in body["method"]["label"]
    assert [o["supplier_name"] for o in body["options"]][0] == "Alpha Metals"          # the current supplier first
    current, other = options["Alpha Metals"], options["Beta Works"]

    # Alpha: spend 5 x 0.8 = 4.0 kg + transport 0.002 t x 100 km x 0.1 = 0.02 kg. Beta: 6 x 0.5 = 3.0 + 0.002 x 100 x 0.01 = 0.002.
    assert (current["is_current"], current["verdict"], current["landed_cost"]) == (True, "reference", D("5"))
    assert (current["spend_based_kgco2e_per_unit"], current["transport_kgco2e_per_unit"], current["total_kgco2e_per_unit"]) == (D("4"), D("0.02"), D("4.02"))
    assert other["total_kgco2e_per_unit"] == D("3.002")
    assert (other["delta_landed_cost"], other["delta_kgco2e_per_unit"]) == (D("1"), D("-1.018"))
    assert other["verdict"] == "pay_to_reduce"
    assert other["cost_per_tco2e_avoided"] == D("982.3183")          # 1 x 1000 / 1.018
    assert other["transport_mode"] == "SEA" and other["distance_km"] == D("100")


def test_switch_options_verdicts_and_incomplete_data(client, world):
    h = world["h"]
    _spend(client, h, value="1")
    _transport(client, h, "ROAD", "0.1")
    _lane(client, h, world["cn"], world["dc"], "ROAD", 100)
    _lane(client, h, world["de"], world["dc"], "ROAD", 10)
    third = _post(client, h, "/suppliers", {"name": "Gamma Co", "lead_time": 3, "reliability": 0.9})
    _offer(client, h, world["cn"], world["widget"], 10, preferred=True)
    _offer(client, h, world["de"], world["widget"], 8)           # cheaper and (shorter lane) lower emissions
    _offer(client, h, third, world["widget"], 9)                 # no lane

    options = {
        o["supplier_name"]: o
        for o in client.get(f"/emissions/products/{world['widget']['id']}/switch-options", headers=h, params={"location_id": world["dc"]["id"]}).json()["options"]
    }

    assert options["Beta Works"]["verdict"] == "win_win"
    assert options["Beta Works"]["cost_per_tco2e_avoided"] is None       # it saves money, so nothing to pay per tonne
    assert options["Gamma Co"]["verdict"] == "incomplete"
    assert "lane_missing" in options["Gamma Co"]["flags"] and options["Gamma Co"]["delta_kgco2e_per_unit"] is None


def test_switch_options_for_other_companys_product_or_location_is_404(client, world, company_b):
    other = _post(client, company_b, "/products", {"product_code": "B-9", "name": "Theirs", "daily_demand": 1, "price": 1})
    other_dc = _post(client, company_b, "/locations", {"code": "BDC", "name": "Their DC"})

    assert client.get(f"/emissions/products/{other['id']}/switch-options", headers=world["h"]).status_code == 404
    assert client.get(f"/emissions/products/{world['widget']['id']}/switch-options", headers=world["h"], params={"location_id": other_dc["id"]}).status_code == 404
    assert client.get("/emissions/products/999999/switch-options", headers=world["h"]).status_code == 404


# ------------------------------------------------------------
# CSV export
# ------------------------------------------------------------

def test_csv_export_has_the_numbers_the_estimate_label_and_neutralised_formulas(client, world):
    h = world["h"]
    _spend(client, h, value="0.5")
    evil = _post(client, h, "/suppliers", {"name": "=SUM(A1)", "lead_time": 5, "reliability": 0.9})
    _order(client, h, world["widget"], world["cn"], world["dc"], 10, 5, "2026-03-10")
    _order(client, h, world["widget"], evil, world["dc"], 10, 5, "2026-03-10")

    response = client.get("/emissions/export.csv", headers=h, params={"from": "2026-01-01", "to": "2026-12-31", "group_by": "supplier"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    lines = list(csv.reader(io.StringIO(response.text)))
    header = lines[0]
    rows = [dict(zip(header, line, strict=True)) for line in lines[1:]]

    assert header[:4] == ["group_by", "key", "code", "name"] and "total_tco2e" in header and "method" in header
    assert {r["name"] for r in rows} == {"Alpha Metals", "'=SUM(A1)"}
    assert all(r["estimate"] == "true" and "Estimate" in r["method"] and "great-circle" in r["method"] for r in rows)
    assert {r["total_tco2e"] for r in rows} == {"0.025000"}
    assert all(r["from"] == "2026-01-01" and r["to"] == "2026-12-31" and r["base_currency"] == "USD" for r in rows)
    assert "@" not in response.text and "owner" not in response.text.lower()      # no user data


# ------------------------------------------------------------
# Factor and lane management, imports
# ------------------------------------------------------------

def test_factor_crud_validation_and_overlap(client, world):
    h = world["h"]
    first = _spend(client, h, value="1", valid_to="2026-06-30", source="Customer licensed: Test Source")

    assert first["unit"] == "kgCO2e/USD" and first["source"] == "Customer licensed: Test Source"
    assert client.get(f"/emission-factors/{first['id']}", headers=h).json()["value"] == D("1")
    assert client.post("/emission-factors", headers=h, json={
        "kind": "SPEND", "category": "Widgets", "currency": "USD", "value": 2, "valid_from": "2026-06-01"}).status_code == 409
    assert _spend(client, h, value="2", valid_from="2026-07-01")["id"] != first["id"]

    for bad in (
        {"kind": "SPEND", "value": 1, "currency": "USD"},                              # no category
        {"kind": "SPEND", "category": "A", "value": 1},                                # no currency
        {"kind": "SPEND", "category": "A", "currency": "USD", "mode": "ROAD", "value": 1},
        {"kind": "TRANSPORT", "value": 1},                                             # no mode
        {"kind": "TRANSPORT", "mode": "ROAD", "category": "A", "value": 1},
        {"kind": "TRANSPORT", "mode": "ROCKET", "value": 1},
        {"kind": "TRANSPORT", "mode": "ROAD", "value": -1},
        {"kind": "TRANSPORT", "mode": "ROAD", "value": 1, "valid_from": "2026-02-01", "valid_to": "2026-01-01"},
    ):
        assert client.post("/emission-factors", headers=h, json=bad).status_code == 422, bad

    patched = client.patch(f"/emission-factors/{first['id']}", headers=h, json={"value": "1.5", "notes": "checked"})
    assert patched.status_code == 200 and patched.json()["value"] == D("1.5")
    assert client.patch(f"/emission-factors/{first['id']}", headers=h, json={"valid_to": "2026-12-31"}).status_code == 409
    assert len(client.get("/emission-factors", headers=h, params={"kind": "SPEND"}).json()) == 2
    assert client.get("/emission-factors", headers=h, params={"active_on": "2026-08-01"}).headers["x-total-count"] == "1"
    assert client.delete(f"/emission-factors/{first['id']}", headers=h).status_code == 204
    assert client.get(f"/emission-factors/{first['id']}", headers=h).status_code == 404


def test_factor_bulk_import_is_atomic_with_row_errors(client, world):
    h = world["h"]
    good = {"kind": "SPEND", "category": "Steel", "currency": "USD", "value": "0.4"}
    bad_rows = [
        good,
        {"kind": "TRANSPORT", "value": "0.1"},                                   # no mode
        {**good, "value": "0.9"},                                                # duplicate of row 1
        {"kind": "SPEND", "category": "Wood", "currency": "USD", "value": 1, "valid_from": "2026-01-01", "valid_to": "2026-06-30"},
        {"kind": "SPEND", "category": "wood", "currency": "USD", "value": 2, "valid_from": "2026-06-01"},     # overlaps row 4
        {"kind": "TRANSPORT", "mode": "AIR", "value": "5", "unit": "kgCO2e/mile"},
    ]
    response = client.post("/emission-factors/bulk", headers=h, json={"items": bad_rows})

    assert response.status_code == 422
    errors = response.json()["detail"]["errors"]
    assert any(e.startswith("Row 2:") for e in errors) and any(e.startswith("Row 3:") and "duplicate" in e for e in errors)
    assert any("overlaps" in e for e in errors) and any(e.startswith("Row 6:") for e in errors)
    assert client.get("/emission-factors", headers=h).json() == []             # nothing was written

    ok = client.post("/emission-factors/bulk", headers=h, json={"items": [good, {"kind": "TRANSPORT", "mode": "AIR", "value": "500", "unit": "gCO2e/tkm"}]})
    assert ok.json() == {"created": 2, "updated": 0, "errors": []}
    again = client.post("/emission-factors/bulk", headers=h, json={"items": [{**good, "value": "0.45"}]})
    assert again.json() == {"created": 0, "updated": 1, "errors": []}
    assert client.post("/emission-factors/bulk", headers=h, json={"items": [good], "update_existing": False}).status_code == 422
    values = {(f["kind"], f["category"] or f["mode"]): f["value"] for f in client.get("/emission-factors", headers=h).json()}
    assert values == {("SPEND", "Steel"): D("0.45"), ("TRANSPORT", "AIR"): D("0.5")}


def test_lane_crud_and_bulk_by_name_and_code(client, world):
    h = world["h"]
    lane = _post(client, h, "/supplier-lanes", {"supplier_id": world["cn"]["id"], "location_id": world["dc"]["id"], "mode": "sea", "distance_km": "250.5555"})

    assert (lane["mode"], lane["distance_km"]) == ("SEA", D("250.5555"))
    assert client.post("/supplier-lanes", headers=h, json={"supplier_id": world["cn"]["id"], "location_id": world["dc"]["id"], "mode": "AIR"}).status_code == 409
    assert client.post("/supplier-lanes", headers=h, json={"supplier_id": 999999, "location_id": world["dc"]["id"], "mode": "AIR"}).status_code == 404
    assert client.post("/supplier-lanes", headers=h, json={"supplier_id": world["de"]["id"], "location_id": world["dc"]["id"], "mode": "BOAT"}).status_code == 422
    assert client.patch(f"/supplier-lanes/{lane['id']}", headers=h, json={"distance_km": None}).json()["distance_km"] is None
    assert client.patch(f"/supplier-lanes/{lane['id']}", headers=h, json={"mode": None}).status_code == 422

    bad = client.post("/supplier-lanes/bulk", headers=h, json={"items": [
        {"supplier_name": "beta works", "location_code": "dc1", "mode": "RAIL"},
        {"supplier_name": "Nobody", "location_code": "DC1", "mode": "RAIL"},
        {"supplier_id": world["cn"]["id"], "location_code": "ZZZ", "mode": "RAIL"},
    ]})
    assert bad.status_code == 422 and len(bad.json()["detail"]["errors"]) == 2
    assert len(client.get("/supplier-lanes", headers=h).json()) == 1

    ok = client.post("/supplier-lanes/bulk", headers=h, json={"items": [
        {"supplier_name": "beta works", "location_code": "dc1", "mode": "RAIL", "distance_km": 300},
        {"supplier_id": world["cn"]["id"], "location_id": world["dc"]["id"], "mode": "AIR"},
    ]})
    assert ok.json() == {"created": 1, "updated": 1, "errors": []}
    lanes = {(row["supplier_id"]): row for row in client.get("/supplier-lanes", headers=h).json()}
    assert lanes[world["de"]["id"]]["mode"] == "RAIL" and lanes[world["cn"]["id"]]["mode"] == "AIR"
    assert lanes[world["cn"]["id"]]["distance_km"] is None       # not in the file row... replaced only where given
    assert client.delete(f"/supplier-lanes/{lane['id']}", headers=h).status_code == 204


def test_deleting_a_supplier_removes_its_lanes(client, world):
    h = world["h"]
    spare = _post(client, h, "/suppliers", {"name": "Spare Co", "lead_time": 5, "reliability": 0.9})
    _lane(client, h, spare, world["dc"])

    assert client.delete(f"/suppliers/{spare['id']}", headers=h).status_code in (200, 204)
    assert client.get("/supplier-lanes", headers=h).json() == []


def test_products_take_category_and_weight_from_the_api_and_the_bulk_import(client, world):
    h = world["h"]
    widget = client.get(f"/products/{world['widget']['id']}", headers=h).json()

    assert (widget["category"], widget["weight_kg"]) == ("Widgets", D("2"))       # trimmed; weight kept as given

    patched = client.patch(f"/products/{widget['id']}", headers=h, json={"category": None, "weight_kg": "0.0005"})
    assert (patched.json()["category"], patched.json()["weight_kg"]) == (None, D("0.0005"))
    assert client.patch(f"/products/{widget['id']}", headers=h, json={"weight_kg": 0}).status_code == 422
    assert client.patch(f"/products/{widget['id']}", headers=h, json={"weight_kg": -1}).status_code == 422

    bulk = client.post("/products/bulk", headers=h, json={"items": [
        {"product_code": "W-1", "name": "Widget", "daily_demand": 5, "price": 20, "category": "Fasteners", "weight_kg": "0.25"},
    ]})
    assert bulk.json()["updated"] == 1
    again = client.get(f"/products/{widget['id']}", headers=h).json()
    assert (again["category"], again["weight_kg"]) == ("Fasteners", D("0.25"))

    # A file without the columns leaves them alone.
    client.post("/products/bulk", headers=h, json={"items": [{"product_code": "W-1", "name": "Widget", "daily_demand": 5, "price": 20}]})
    assert client.get(f"/products/{widget['id']}", headers=h).json()["category"] == "Fasteners"


# ------------------------------------------------------------
# Roles and assistant
# ------------------------------------------------------------

def test_viewer_reads_emissions_but_cannot_change_factors_or_lanes(client):
    owner = auth_header(register(client, "Acme", "owner@acme.example.com"))
    client.post("/users", headers=owner, json={"email": "viewer@acme.example.com", "password": PASSWORD, "role": "VIEWER"})
    viewer = auth_header(client.post("/auth/login", json={"email": "viewer@acme.example.com", "password": PASSWORD}).json())
    factor = _transport(client, owner, "SEA", "0.01")

    for path in ("/emissions", "/emissions/export.csv", "/emission-factors", f"/emission-factors/{factor['id']}", "/supplier-lanes"):
        assert client.get(path, headers=viewer).status_code == 200, path

    assert client.post("/emission-factors", headers=viewer, json={"kind": "TRANSPORT", "mode": "AIR", "value": 1}).status_code == 403
    assert client.patch(f"/emission-factors/{factor['id']}", headers=viewer, json={"value": 5}).status_code == 403
    assert client.delete(f"/emission-factors/{factor['id']}", headers=viewer).status_code == 403
    assert client.post("/emission-factors/bulk", headers=viewer, json={"items": [{"kind": "TRANSPORT", "mode": "AIR", "value": 1}]}).status_code == 403
    assert client.post("/supplier-lanes/bulk", headers=viewer, json={"items": [{"supplier_name": "x", "location_code": "y", "mode": "AIR"}]}).status_code == 403
    assert client.get(f"/emission-factors/{factor['id']}", headers=owner).json()["value"] == D("0.01")


def test_assistant_names_the_biggest_emission_sources(client, world):
    h = world["h"]
    _spend(client, h, value="1")
    _order(client, h, world["widget"], world["cn"], world["dc"], 10, 5, "2026-03-10")
    from datetime import timedelta
    recent = date.today() - timedelta(days=5)
    _order(client, h, world["widget"], world["cn"], world["dc"], 10, 5, recent.isoformat())

    result = client.post("/multi-agent", headers=h, json={"query": "What are our biggest emission sources?"}).json()["result"]

    assert result["intent"] == "emissions"
    assert "estimate" in result["response"].lower()
    assert "Alpha Metals" in json.dumps(result["results"], default=str)


def test_default_window_ends_on_the_utc_date_purchase_orders_use(monkeypatch):
    """3.12: orders are dated in UTC, so the default window ends on the UTC date (not the server's local date)."""

    from datetime import datetime

    from core import po_workflow

    monkeypatch.setattr(emissions, "utcnow", lambda: datetime(2026, 10, 30, 0, 30))
    monkeypatch.setattr(po_workflow, "utcnow", lambda: datetime(2026, 10, 30, 0, 30))

    start, end = emissions._check_window(None, None)

    assert end == po_workflow._today() == date(2026, 10, 30)
    assert start == date(2025, 10, 31)
