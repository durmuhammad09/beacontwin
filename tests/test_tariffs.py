"""
Tariffs (3.6): duty rates (CRUD, validation, overlaps, CSV-style bulk import), customs fields on products and
offers, the tariff what-if scenario, and the assistant intent / tool.

All rates and prices are made-up test numbers, not real tariffs.
"""

from decimal import Decimal

import pytest

from ai import intents
from ai.providers.base import ToolCall
from ai.tools import execute
from core import countries
from database.models import Company
from database.session import SessionLocal
from tests.conftest import PASSWORD, auth_header, register
from tests.test_landed_cost import _post, _rule, _supplier, world  # noqa: F401  (world is a fixture)


D = Decimal


def _scenario(client, h, **body):
    return client.post("/tariff-scenarios/simulate", headers=h, json={"origin_country": "CN", **body})


def _simulate(client, h, **body):
    response = _scenario(client, h, **body)
    assert response.status_code == 200, response.text
    return response.json()


# ------------------------------------------------------------
# Codes
# ------------------------------------------------------------

def test_country_and_hs_code_helpers():
    assert countries.normalise(" cn ") == "CN" and countries.normalise("") is None
    assert countries.normalise_hs("8501.10 20") == "85011020" and countries.normalise_hs_prefix("85") == "85"

    for bad in ("ZZ", "USA", "1"):
        with pytest.raises(ValueError):
            countries.normalise(bad)

    for bad in ("851", "abcd", "12345678901", "85.0"):
        with pytest.raises(ValueError):
            countries.normalise_hs(bad)

    assert countries.find_in_text("tariffs on South Korea and China") == "KR"  # the longest name wins
    assert countries.find_in_text("what if it rises in the us?") is None  # lower-case 'us' is a word, not a country
    assert countries.find_in_text("from the US") == "US"


def test_customs_fields_on_products_and_offers_are_validated(client, world):  # noqa: F811
    h, product, far = world["h"], world["product"], world["far"]

    assert (product["country_of_origin"], product["hs_code"]) == ("CN", "850110")

    for body in ({"country_of_origin": "ZZ"}, {"country_of_origin": "CHN"}, {"hs_code": "12"}, {"hs_code": "85x110"}):
        assert client.patch(f"/products/{product['id']}", headers=h, json=body).status_code == 422, body

    cleared = client.patch(f"/products/{product['id']}", headers=h, json={"country_of_origin": None, "hs_code": None})
    assert cleared.status_code == 200 and (cleared.json()["country_of_origin"], cleared.json()["hs_code"]) == (None, None)

    for body in ({"insurance_percent": 101}, {"freight_per_unit": -1}, {"other_fees_per_unit": -0.01}, {"hs_code": "1"},
                 {"country_of_origin": "QQ"}):
        response = client.patch(f"/supplier-products/{world['far_offer']['id']}", headers=h, json=body)
        assert response.status_code == 422, body

    offer = client.patch(f"/supplier-products/{world['far_offer']['id']}", headers=h,
                         json={"country_of_origin": "vn", "hs_code": "8501 10", "freight_per_unit": "2.5"}).json()
    assert (offer["country_of_origin"], offer["hs_code"], offer["freight_per_unit"]) == ("VN", "850110", D("2.5"))
    assert far["id"] == offer["supplier_id"]


def test_bulk_imports_accept_the_customs_columns(client, world):  # noqa: F811
    h = world["h"]

    products = client.post("/products/bulk", headers=h, json={"items": [
        {"product_code": "W-1", "name": "Widget", "inventory": 0, "daily_demand": 10, "price": 20, "country_of_origin": "DE"},
        {"product_code": "N-1", "name": "New", "inventory": 0, "daily_demand": 1, "price": 5, "hs_code": "7318.15", "country_of_origin": "tw"},
    ]})
    assert products.status_code == 200, products.text
    rows = {p["product_code"]: p for p in client.get("/products", headers=h).json()}
    # Columns missing from the file keep their value (the HS code of W-1).
    assert (rows["W-1"]["country_of_origin"], rows["W-1"]["hs_code"]) == ("DE", "850110")
    assert (rows["N-1"]["country_of_origin"], rows["N-1"]["hs_code"]) == ("TW", "731815")

    bad = client.post("/products/bulk", headers=h, json={"items": [
        {"product_code": "N-2", "name": "Bad", "inventory": 0, "daily_demand": 1, "price": 5, "hs_code": "no"},
    ]})
    assert bad.status_code == 422

    offers = client.post("/supplier-products/bulk", headers=h, json={"items": [
        {"product_code": "W-1", "supplier_name": "Far East Co", "freight_per_unit": 3, "insurance_percent": 1.5,
         "other_fees_per_unit": 0.25, "country_of_origin": "VN", "hs_code": "8501.20"},
    ]})
    assert offers.status_code == 200, offers.text
    offer = next(o for o in client.get("/supplier-products", headers=h).json() if o["supplier_name"] == "Far East Co")
    assert (offer["freight_per_unit"], offer["insurance_percent"], offer["other_fees_per_unit"]) == (D("3"), D("1.5"), D("0.25"))
    # Terms not in the file keep their values.
    assert offer["unit_cost"] == D("10") and (offer["country_of_origin"], offer["hs_code"]) == ("VN", "850120")


def test_destination_country_setting(client, company_a):
    assert client.get("/settings", headers=company_a).json()["default_destination_country"] is None
    assert client.get("/settings", headers=company_a).json()["duty_basis"] == "CIF"

    assert client.put("/settings", headers=company_a, json={"default_destination_country": "zz"}).status_code == 422
    set_ = client.put("/settings", headers=company_a, json={"default_destination_country": "ca"})
    assert set_.json()["default_destination_country"] == "CA"
    assert client.put("/settings", headers=company_a, json={"default_destination_country": ""}).json()["default_destination_country"] is None


# ------------------------------------------------------------
# Duty rates
# ------------------------------------------------------------

def test_duty_rate_crud_and_normalisation(client, company_a):
    created = client.post("/duty-rates", headers=company_a, json={
        "hs_code_prefix": "8501.10", "origin_country": "cn", "destination_country": "us", "rate_percent": "7.5",
        "effective_from": "2026-01-01", "note": "  test   rate ",
    })
    assert created.status_code == 201, created.text
    rate = created.json()
    assert (rate["hs_code_prefix"], rate["origin_country"], rate["destination_country"]) == ("850110", "CN", "US")
    assert (rate["rate_percent"], rate["effective_to"], rate["note"]) == (D("7.5"), None, "test rate")
    assert '"rate_percent":"7.5000"' in created.text.replace(" ", "")  # exact decimal string on the wire

    assert client.get(f"/duty-rates/{rate['id']}", headers=company_a).json()["id"] == rate["id"]
    patched = client.patch(f"/duty-rates/{rate['id']}", headers=company_a, json={"rate_percent": 9, "effective_to": "2026-12-31", "note": None})
    assert (patched.json()["rate_percent"], patched.json()["effective_to"], patched.json()["note"]) == (D("9"), "2026-12-31", None)
    assert client.delete(f"/duty-rates/{rate['id']}", headers=company_a).status_code == 204
    assert client.get(f"/duty-rates/{rate['id']}", headers=company_a).status_code == 404
    assert client.delete(f"/duty-rates/{rate['id']}", headers=company_a).status_code == 404


@pytest.mark.parametrize(
    "change",
    [
        {"origin_country": "ZZ"}, {"destination_country": "USA"}, {"hs_code_prefix": "8"}, {"hs_code_prefix": "85a1"},
        {"hs_code_prefix": "12345678901"}, {"rate_percent": -1}, {"rate_percent": 1001}, {"rate_percent": "abc"},
        {"destination_country": "CN"}, {"effective_from": "2026-05-01", "effective_to": "2026-04-30"}, {"effective_from": "May"},
    ],
)
def test_duty_rate_validation(client, company_a, change):
    body = {"hs_code_prefix": "8501", "origin_country": "CN", "destination_country": "US", "rate_percent": 5, **change}
    assert client.post("/duty-rates", headers=company_a, json=body).status_code == 422
    assert client.get("/duty-rates", headers=company_a).json() == []


def test_duty_rate_periods_cannot_overlap_for_the_same_key(client, company_a):
    first = _rule(client, company_a, effective_from="2026-01-01", effective_to="2026-06-30")
    body = {"hs_code_prefix": "8501", "origin_country": "CN", "destination_country": "US", "rate_percent": 3}

    for window in ({"effective_from": "2026-06-30"}, {}, {"effective_from": "2025-01-01", "effective_to": "2026-01-01"}):
        assert client.post("/duty-rates", headers=company_a, json={**body, **window}).status_code == 409, window

    # The next period, another prefix, another origin and another destination are all fine.
    second = _rule(client, company_a, rate=3, effective_from="2026-07-01")
    _rule(client, company_a, prefix="850110", rate=3)
    _rule(client, company_a, origin="VN", rate=3)
    _rule(client, company_a, destination="CA", rate=3)

    stretched = client.patch(f"/duty-rates/{first['id']}", headers=company_a, json={"effective_to": "2026-07-15"})
    assert stretched.status_code == 409
    assert client.patch(f"/duty-rates/{second['id']}", headers=company_a, json={"rate_percent": 4}).status_code == 200
    # Changing the key can also collide.
    moved = client.patch(f"/duty-rates/{second['id']}", headers=company_a, json={"effective_from": "2026-06-01"})
    assert moved.status_code == 409


def test_duty_rate_list_filters(client, company_a):
    _rule(client, company_a, prefix="8501", origin="CN", destination="US", rate=1, effective_to="2026-12-31")
    _rule(client, company_a, prefix="8501", origin="CN", destination="US", rate=2, effective_from="2027-01-01")
    _rule(client, company_a, prefix="8708", origin="MX", destination="CA", rate=3)

    def ids(**params):
        response = client.get("/duty-rates", headers=company_a, params=params)
        assert response.status_code == 200
        return sorted(r["rate_percent"] for r in response.json()), response.headers["X-Total-Count"]

    assert ids() == ([D(1), D(2), D(3)], "3")
    assert ids(origin_country="CN") == ([D(1), D(2)], "2")
    assert ids(destination_country="CA") == ([D(3)], "1")
    assert ids(hs_code_prefix="87") == ([D(3)], "1")
    assert ids(active_on="2026-06-01")[0] == [D(1), D(3)]
    assert ids(active_on="2027-06-01")[0] == [D(2), D(3)]
    assert client.get("/duty-rates", headers=company_a, params={"origin_country": "ZZ"}).status_code == 422


def test_bulk_import_creates_updates_and_reports_rows(client, company_a):
    first = client.post("/duty-rates/bulk", headers=company_a, json={"items": [
        {"hs_code_prefix": "8501", "origin_country": "CN", "destination_country": "US", "rate_percent": 5, "note": "keep me", "effective_to": "2026-12-31"},
        {"hs_code_prefix": "8501", "origin_country": "CN", "destination_country": "US", "rate_percent": 8, "effective_from": "2027-01-01"},
    ]})
    assert first.status_code == 200 and first.json() == {"created": 2, "updated": 0, "errors": []}

    # Same keys again: updated; columns not in the file (note, dates) keep their values.
    again = client.post("/duty-rates/bulk", headers=company_a, json={"items": [
        {"hs_code_prefix": "8501", "origin_country": "CN", "destination_country": "US", "rate_percent": 6},
        {"hs_code_prefix": "8708", "origin_country": "MX", "destination_country": "US", "rate_percent": 1},
    ]})
    assert again.json() == {"created": 1, "updated": 1, "errors": []}
    rows = client.get("/duty-rates", headers=company_a, params={"hs_code_prefix": "8501"}).json()
    assert sorted((r["rate_percent"], r["note"]) for r in rows) == [(D(6), "keep me"), (D(8), None)]

    refused = client.post("/duty-rates/bulk", headers=company_a, json={"update_existing": False, "items": [
        {"hs_code_prefix": "8708", "origin_country": "MX", "destination_country": "US", "rate_percent": 2},
    ]})
    assert refused.status_code == 422 and "already exists" in str(refused.json())


def test_bulk_import_is_all_or_nothing(client, company_a):
    _rule(client, company_a, prefix="8501", rate=5, effective_from="2026-01-01", effective_to="2026-12-31")
    before = client.get("/duty-rates", headers=company_a).json()

    bad = client.post("/duty-rates/bulk", headers=company_a, json={"items": [
        {"hs_code_prefix": "9001", "origin_country": "CN", "destination_country": "US", "rate_percent": 5},   # fine
        {"hs_code_prefix": "8501", "origin_country": "CN", "destination_country": "US", "rate_percent": 5, "effective_from": "2026-12-01"},  # overlaps
        {"hs_code_prefix": "9003", "origin_country": "CN", "destination_country": "US", "rate_percent": 5},
        {"hs_code_prefix": "9003", "origin_country": "CN", "destination_country": "US", "rate_percent": 6},   # duplicate in file
        {"hs_code_prefix": "9004", "origin_country": "CN", "destination_country": "US", "rate_percent": 1, "effective_to": "2026-06-30"},
        {"hs_code_prefix": "9004", "origin_country": "CN", "destination_country": "US", "rate_percent": 2, "effective_from": "2026-06-30"},  # overlaps row 6
    ]})
    assert bad.status_code == 422
    errors = bad.json()["detail"]["errors"]
    text = " ".join(errors)
    assert "Row 2" in text and "overlaps" in text
    assert "Row 4" in text and "duplicate" in text and "Row 6" in text and len(errors) == 3
    assert client.get("/duty-rates", headers=company_a).json() == before

    # Schema problems (an invalid country or rate) are reported by row index too, with nothing written.
    invalid = client.post("/duty-rates/bulk", headers=company_a, json={"items": [
        {"hs_code_prefix": "9001", "origin_country": "XX", "destination_country": "US", "rate_percent": 5},
    ]})
    assert invalid.status_code == 422 and "Row 1: origin_country" in str(invalid.json())
    assert client.get("/duty-rates", headers=company_a).json() == before


# ------------------------------------------------------------
# Tariff scenario
# ------------------------------------------------------------

def test_percentage_points_scenario_deltas_margin_and_switch(client, world):  # noqa: F811
    h = world["h"]
    _rule(client, h, rate=10)

    result = _simulate(client, h, increase_percent_points=25)
    assert (result["mode"], result["origin_country"], result["destination_country"], result["base_currency"]) == (
        "percentage_points", "CN", "US", "USD")
    assert (result["increase_percent_points"], result["rate_multiplier"]) == (D(25), None)
    assert result["warnings"] == [] and result["truncated"] is False

    (row,) = result["rows"]
    # 10% + 25 points = 35% of the customs value 11.22 = 3.927
    assert (row["duty_rate_before"], row["duty_rate_after"]) == (D(10), D(35))
    assert (row["landed_before"], row["landed_after"], row["delta_per_unit"]) == (D("12.842"), D("15.647"), D("2.805"))
    assert row["delta_percent"] == pytest.approx(21.84, abs=0.01)
    assert row["annual_demand"] == D(3650) and row["annual_cost_delta"] == D("10238.25")

    # Margin = price 20 - landed cost.
    assert (row["price"], row["margin_before"], row["margin_after"]) == (D(20), D("7.158"), D("4.353"))
    assert row["margin_percent_before"] == pytest.approx(35.79, abs=0.01) and row["margin_percent_after"] == pytest.approx(21.77, abs=0.01)
    assert row["annual_margin_delta"] == D("-10238.25")

    # Near Co (13.00, from Mexico) was dearer before and is cheaper after: a newly cheaper alternative.
    switch = row["switch"]
    assert (switch["supplier_name"], switch["landed_before"], switch["landed_after"]) == ("Near Co", D(13), D(13))
    assert switch["newly_cheaper"] is True and switch["saving_per_unit"] == D("2.647") and switch["annual_saving"] == D("9661.55")

    summary = result["summary"]
    assert (summary["skus_considered"], summary["skus_affected"], summary["skus_with_cheaper_alternative"]) == (1, 1, 1)
    assert (summary["annual_cost_before"], summary["annual_cost_after"], summary["annual_cost_delta"]) == (
        D("46873.3"), D("57111.55"), D("10238.25"))
    assert (summary["annual_margin_before"], summary["annual_margin_after"], summary["annual_margin_delta"]) == (
        D("26126.7"), D("15888.45"), D("-10238.25"))
    assert summary["annual_saving_if_switched"] == D("9661.55")


def test_multiplier_scenario_differs_from_percentage_points(client, world):  # noqa: F811
    h = world["h"]
    _rule(client, h, rate=10)

    row = _simulate(client, h, rate_multiplier=1.25)["rows"][0]
    # 10% x 1.25 = 12.5% of 11.22 = 1.4025
    assert (row["duty_rate_after"], row["landed_after"], row["delta_per_unit"]) == (D("12.5"), D("13.1225"), D("0.2805"))
    assert row["annual_cost_delta"] == D("1023.825")
    assert row["switch"]["supplier_name"] == "Near Co" and row["switch"]["saving_per_unit"] == D("0.1225")

    # A multiplier cannot create duty where there is none; percentage points can.
    vietnam = _post(client, h, "/products", {
        "product_code": "V-1", "name": "From Vietnam", "daily_demand": 1, "price": 9, "country_of_origin": "VN", "hs_code": "7318.15",
    })
    _post(client, h, "/supplier-products", {
        "supplier_id": world["far"]["id"], "product_id": vietnam["id"], "unit_cost": 4, "is_preferred": True,
    })
    assert _simulate(client, h, rate_multiplier=3, origin_country="VN")["rows"] == []
    added = _simulate(client, h, increase_percent_points=10, origin_country="VN")["rows"][0]
    assert (added["duty_rate_before"], added["duty_rate_after"], added["landed_after"]) == (D(0), D(10), D("4.4"))

    # A cut never goes below zero.
    assert _simulate(client, h, increase_percent_points=-50)["rows"][0]["duty_rate_after"] == D(0)
    assert _simulate(client, h, rate_multiplier=0)["rows"][0]["duty_rate_after"] == D(0)


def test_scenario_uses_the_rate_in_force_on_the_effective_date(client, world):  # noqa: F811
    h = world["h"]
    _rule(client, h, rate=10, effective_to="2026-12-31")
    _rule(client, h, rate=20, effective_from="2027-01-01")

    early = _simulate(client, h, increase_percent_points=5, effective_from="2026-06-01")
    assert (early["effective_from"], early["rows"][0]["duty_rate_before"], early["rows"][0]["duty_rate_after"]) == (
        "2026-06-01", D(10), D(15))

    late = _simulate(client, h, increase_percent_points=5, effective_from="2027-02-01")
    assert (late["rows"][0]["duty_rate_before"], late["rows"][0]["duty_rate_after"]) == (D(20), D(25))
    assert late["rows"][0]["landed_before"] == D("13.964") and late["rows"][0]["landed_after"] == D("14.525")


def test_scenario_filters_by_hs_prefix_and_destination(client, world):  # noqa: F811
    h = world["h"]
    _rule(client, h, rate=10)
    _rule(client, h, destination="CA", rate=20)
    other = _post(client, h, "/products", {
        "product_code": "H-2", "name": "Other goods", "daily_demand": 2, "price": 9, "country_of_origin": "CN", "hs_code": "9999.99",
    })
    _post(client, h, "/supplier-products", {
        "supplier_id": world["far"]["id"], "product_id": other["id"], "unit_cost": 4, "is_preferred": True,
    })

    everything = _simulate(client, h, increase_percent_points=5)
    assert sorted(r["product_code"] for r in everything["rows"]) == ["H-2", "W-1"]

    only_electric = _simulate(client, h, increase_percent_points=5, hs_code_prefix="85.01")
    assert [r["product_code"] for r in only_electric["rows"]] == ["W-1"]
    assert only_electric["hs_code_prefix"] == "8501"

    # The destination is where the goods are received: Canada has its own 20% rule.
    canada = _simulate(client, h, increase_percent_points=5, destination_country="CA", hs_code_prefix="8501")
    assert (canada["destination_country"], canada["rows"][0]["duty_rate_before"], canada["rows"][0]["duty_rate_after"]) == (
        "CA", D(20), D(25))

    # A receiving location's country is used when no destination is given.
    toronto = _post(client, h, "/locations", {"code": "TOR", "name": "Toronto DC", "type": "DC", "country": "CA"})
    at_location = _simulate(client, h, increase_percent_points=5, hs_code_prefix="8501", location_id=toronto["id"])
    assert at_location["destination_country"] == "CA" and at_location["rows"][0]["duty_rate_before"] == D(20)

    # Only goods the company buys from the country are affected.
    assert _simulate(client, h, increase_percent_points=5, origin_country="VN")["rows"] == []


def test_scenario_limits_rows_but_not_totals(client, world):  # noqa: F811
    h = world["h"]
    _rule(client, h, rate=10)
    other = _post(client, h, "/products", {
        "product_code": "S-2", "name": "Small", "daily_demand": 1, "price": 9, "country_of_origin": "CN", "hs_code": "8501.20",
    })
    _post(client, h, "/supplier-products", {
        "supplier_id": world["far"]["id"], "product_id": other["id"], "unit_cost": 2, "is_preferred": True,
    })

    full = _simulate(client, h, increase_percent_points=5)
    limited = _simulate(client, h, increase_percent_points=5, limit=1)

    assert len(full["rows"]) == 2 and full["truncated"] is False
    assert len(limited["rows"]) == 1 and limited["truncated"] is True
    assert limited["rows"][0]["product_code"] == "W-1"  # largest annual impact first
    assert limited["summary"] == full["summary"]


def test_scenario_warns_about_missing_setup(client, company_a):
    client.put("/settings", headers=company_a, json={"default_destination_country": ""})
    result = _simulate(client, company_a, increase_percent_points=10)

    assert result["rows"] == [] and result["destination_country"] is None
    assert any("destination" in w.lower() for w in result["warnings"])
    assert any("no duty rates" in w.lower() for w in result["warnings"])


@pytest.mark.parametrize(
    "body",
    [
        {}, {"increase_percent_points": 5, "rate_multiplier": 1.1}, {"origin_country": "ZZ", "increase_percent_points": 5},
        {"rate_multiplier": -1}, {"increase_percent_points": 5000}, {"increase_percent_points": 5, "hs_code_prefix": "x"},
        {"increase_percent_points": 5, "limit": 0}, {"increase_percent_points": 5, "limit": 5000},
    ],
)
def test_scenario_validation(client, company_a, body):
    response = client.post("/tariff-scenarios/simulate", headers=company_a, json={"origin_country": "CN", **body})
    assert response.status_code == 422, response.text

    # Origin equal to destination is a valid question (no duty applies to domestic goods).
    same = _scenario(client, company_a, increase_percent_points=5, destination_country="CN")
    assert same.status_code == 200 and same.json()["rows"] == []


def test_scenario_rejects_other_location_and_unknown_ones(client, company_a):
    assert _scenario(client, company_a, increase_percent_points=5, location_id=99999).status_code == 404


def test_viewer_can_run_scenarios_but_not_change_rates(client):
    owner = auth_header(register(client, "Acme", "owner@acme.example.com"))
    client.post("/users", headers=owner, json={"email": "viewer@acme.example.com", "password": PASSWORD, "role": "VIEWER"})
    viewer = auth_header(client.post("/auth/login", json={"email": "viewer@acme.example.com", "password": PASSWORD}).json())

    assert _scenario(client, viewer, increase_percent_points=5).status_code == 200
    assert client.get("/duty-rates", headers=viewer).status_code == 200
    assert client.get("/landed-cost", headers=viewer).status_code == 200

    body = {"hs_code_prefix": "8501", "origin_country": "CN", "destination_country": "US", "rate_percent": 5}
    assert client.post("/duty-rates", headers=viewer, json=body).status_code == 403
    assert client.post("/duty-rates/bulk", headers=viewer, json={"items": [body]}).status_code == 403
    assert client.post("/duty-rates", headers=owner, json=body).status_code == 201


# ------------------------------------------------------------
# Assistant
# ------------------------------------------------------------

@pytest.mark.parametrize(
    "query, country, change",
    [
        ("what if tariffs on China rise by 25%?", "CN", ("percentage_points", 25.0)),
        ("What if tariffs on Vietnam go up 10 percentage points", "VN", ("percentage_points", 10.0)),
        ("tariffs on Mexico x1.5", "MX", ("multiplier", 1.5)),
        ("what happens if the duty on goods from Germany falls by 5%", "DE", ("percentage_points", -5.0)),
        ("tariffs on the US rise 25% of the current rate", "US", ("multiplier", 1.25)),
    ],
)
def test_tariff_intent_parsing(query, country, change):
    assert intents.detect_intent(query) == "tariff"
    assert countries.find_in_text(query) == country
    assert intents.extract_tariff_change(query) == change


def test_tariff_intent_extras():
    assert intents.extract_hs_prefix("tariffs on China for HS code 8501.10 rise by 5%") == "850110"
    assert intents.extract_hs_prefix("tariffs on China rise by 5%") is None
    assert str(intents.extract_iso_date("from 2027-01-15 tariffs rise")) == "2027-01-15"
    assert intents.extract_iso_date("on 2027-13-45") is None
    # Other questions keep their intents.
    assert intents.detect_intent("which products are affected by BETA Slow?") == "bom"
    assert intents.detect_intent("what if the supplier for P001 is delayed 10 days?") == "simulation"


def test_assistant_answers_a_tariff_question(client, world):  # noqa: F811
    h = world["h"]
    _rule(client, h, rate=10)

    reply = client.post("/multi-agent", headers=h, json={"query": "What if tariffs on China rise by 25%?"})
    assert reply.status_code == 200, reply.text
    result = reply.json()["result"]
    text = result["response"]

    assert result["intent"] == "tariff" and result["agents_used"] == ["tariff"]
    assert "China" in text and "rose by 25 percentage points" in text
    assert "W-1 12.84 -> 15.65 USD per unit" in text and "margin 35.8% -> 21.8%" in text
    assert "rises by 10,238.25 USD" in text and "W-1 from Near Co" in text and "x1.25" in text

    data = result["results"]["tariff"]
    assert data["status"] == "SUCCESS" and data["summary"]["skus_affected"] == 1
    assert data["rows"][0]["delta_per_unit"] == D("2.805")

    relative = client.post("/multi-agent", headers=h, json={"query": "tariffs on China x1.25"}).json()["result"]
    assert "was multiplied by 1.25" in relative["response"]

    nothing = client.post("/multi-agent", headers=h, json={"query": "what if tariffs on Vietnam rise by 5%"}).json()["result"]
    assert "no SKU's landed cost changes" in nothing["response"]


def test_assistant_asks_for_what_is_missing(client, world):  # noqa: F811
    h = world["h"]

    no_country = client.post("/multi-agent", headers=h, json={"query": "what if tariffs rise by 25%?"}).json()["result"]
    assert no_country["results"]["tariff"]["status"] == "NEEDS_COUNTRY"

    no_change = client.post("/multi-agent", headers=h, json={"query": "what if tariffs on China change?"}).json()["result"]
    assert no_change["results"]["tariff"]["status"] == "NEEDS_CHANGE"


def test_tariff_tool_for_the_llm(client, world):  # noqa: F811
    _rule(client, world["h"], rate=10)

    with SessionLocal() as db:
        company_id = db.query(Company.id).scalar()

        ok = execute(db, company_id, ToolCall("1", "tariff", {"country": "china", "increase_percent_points": 25}))
        assert not ok.result.is_error and "W-1" in ok.result.content and ok.raw["summary"]["skus_affected"] == 1

        by_code = execute(db, company_id, ToolCall("2", "tariff", {"country": "CN", "rate_multiplier": 1.25, "hs_code_prefix": "8501"}))
        assert not by_code.result.is_error and by_code.raw["rows"][0]["landed_after"] == D("13.1225")

        for arguments, message in (
            ({"country": "Atlantis", "rate_multiplier": 2}, "Unknown country"),
            ({"country": "China"}, "exactly one"),
            ({"country": "China", "rate_multiplier": 2, "increase_percent_points": 1}, "exactly one"),
            ({"country": "China", "rate_multiplier": 2, "effective_from": "next week"}, "ISO date"),
            ({"rate_multiplier": 2}, "country is required"),
            ({"country": "China", "rate_multiplier": 5000}, "between"),
        ):
            bad = execute(db, company_id, ToolCall("3", "tariff", arguments))
            assert bad.result.is_error and message in bad.result.content, arguments
