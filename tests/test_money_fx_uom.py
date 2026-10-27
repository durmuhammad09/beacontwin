"""
Exact money and quantities, dated FX rates, units of measure, unit cost
and working capital.
"""

import json
from datetime import date, timedelta
from decimal import Decimal

import pytest

from core import currencies, units
from core.money import dec, q2, q4, q_rate
from core.sourcing import round_order_qty
from tests.conftest import seed_company


# ------------------------------------------------------------
# Decimal rounding (pure)
# ------------------------------------------------------------

@pytest.mark.parametrize(
    "value, expected",
    [
        ("2.34565", "2.3457"),     # half up, not to even
        ("2.34575", "2.3458"),
        ("-2.34565", "-2.3457"),   # away from zero
        ("1.00005", "1.0001"),
        ("0.00004", "0.0000"),
        (0.1, "0.1000"),           # floats go through str(): no binary noise
        (12, "12.0000"),
        ("999999999999.99995", "1000000000000.0000"),
    ],
)
def test_q4_commercial_rounding(value, expected):
    assert str(q4(value)) == expected


def test_q2_and_rate_rounding():
    assert str(q2("2.345")) == "2.35"      # banker's rounding would give 2.34
    assert str(q2("2.355")) == "2.36"
    assert str(q_rate("0.00671234567891")) == "0.0067123457"


def test_decimal_arithmetic_is_exact():
    assert dec(0.1) + dec(0.2) == Decimal("0.3")       # 0.1 + 0.2 != 0.3 in float
    assert q4(dec("19.99") * 3) == Decimal("59.97")
    assert dec(None) is None


@pytest.mark.parametrize("bad", ["NaN", "Infinity", float("inf"), "abc", True])
def test_dec_rejects_non_numbers(bad):
    with pytest.raises(ValueError):
        dec(bad)


def test_currency_and_unit_code_lists():
    assert currencies.normalise(" eur ") == "EUR"
    assert currencies.is_valid("JPY") and currencies.is_valid("XCG")
    assert not currencies.is_valid("HRK")    # withdrawn in 2023 (Croatia uses EUR)
    assert not currencies.is_valid("XAU")    # gold is not a pricing currency here

    with pytest.raises(ValueError, match="ISO 4217"):
        currencies.normalise("XYZ")

    assert units.normalise("cs") == "CS"

    with pytest.raises(ValueError, match="unit of measure"):
        units.normalise("CRATE")


def test_whole_purchase_units_rounding_in_base_units():
    # 1 CS = 12 EA, MOQ 10 CS -> 120 EA, multiple 12 EA.
    assert round_order_qty(37, 120, 12)[0] == 120
    assert round_order_qty(125, 120, 12)[0] == 132
    assert round_order_qty(0, 120, 12)[0] == 0


# ------------------------------------------------------------
# Wire format and validation
# ------------------------------------------------------------

def _product(client, h, **fields):
    body = {"product_code": "P-1", "name": "Widget", "daily_demand": 2, "price": "19.99", **fields}
    response = client.post("/products", headers=h, json=body)
    assert response.status_code == 201, response.text
    return response


def test_money_and_quantities_are_exact_strings_on_the_wire(client, company_a):
    response = _product(client, company_a, price="19.990049", daily_demand=2.5, unit_cost="7.12345")
    raw = json.loads(response.text)

    assert raw["price"] == "19.9900"            # 4 places, half up
    assert raw["daily_demand"] == "2.5000"
    assert raw["unit_cost"] == "7.1235"
    assert raw["price_currency"] == raw["cost_currency"] == "USD"
    assert raw["base_uom"] == "EA"

    # Reports send Decimal as strings too; days and ratios stay numbers.
    rows = json.loads(client.get("/inventory-risk", headers=company_a).text)
    assert isinstance(rows[0]["inventory_value"], str) and isinstance(rows[0]["coverage_days"], (int, float, type(None)))


@pytest.mark.parametrize(
    "fields, message",
    [
        ({"price_currency": "XYZ"}, "ISO 4217"),
        ({"cost_currency": "US"}, "ISO 4217"),
        ({"base_uom": "CRATE"}, "unit of measure"),
        ({"price": "-1"}, "greater than or equal"),
        ({"price": "1e13"}, "less than or equal"),
    ],
)
def test_product_codes_and_numbers_are_validated(client, company_a, fields, message):
    response = client.post(
        "/products", headers=company_a, json={"product_code": "P", "name": "N", "daily_demand": 1, "price": 1, **fields}
    )
    assert response.status_code == 422
    assert message in response.text


def test_imports_report_unknown_codes_by_row(client, company_a):
    seed_company(client, company_a, "A")

    products = client.post("/products/bulk", headers=company_a, json={"items": [
        {"product_code": "OK-1", "name": "Fine", "daily_demand": 1, "price": 1},
        {"product_code": "BAD-1", "name": "Bad", "daily_demand": 1, "price": 1, "price_currency": "XYZ"},
        {"product_code": "BAD-2", "name": "Bad", "daily_demand": 1, "price": 1, "base_uom": "BUCKET"},
    ]})
    assert products.status_code == 422
    fields = {e["field"] for e in products.json()["errors"]}
    assert fields == {"Row 2: price_currency", "Row 3: base_uom"}
    assert client.get("/products", headers=company_a, params={"search": "OK-1"}).json() == []  # atomic

    offers = client.post("/supplier-products/bulk", headers=company_a, json={"items": [
        {"product_code": "A-001", "supplier_name": "A Slow", "currency": "ZZZ"},
        {"product_code": "A-001", "supplier_name": "A Fast", "purchase_uom": "CS"},
    ]})
    assert offers.status_code == 422
    errors = offers.json()["errors"]
    assert {"field": "Row 1: currency", "message": errors[0]["message"]} in errors

    # Valid codes, but buying in cases without saying how many each are in a case.
    offers = client.post("/supplier-products/bulk", headers=company_a, json={"items": [
        {"product_code": "A-001", "supplier_name": "A Fast", "purchase_uom": "CS"},
    ]})
    assert offers.status_code == 422
    assert "Row 1: uom_factor is required" in str(offers.json())

    rates = client.post("/fx-rates/bulk", headers=company_a, json={"items": [
        {"from_currency": "EUR", "to_currency": "USD", "rate": 1.1, "effective_date": "2026-01-01"},
        {"from_currency": "EUR", "to_currency": "EUR", "rate": 1, "effective_date": "2026-01-01"},
        {"from_currency": "ABC", "to_currency": "USD", "rate": 1, "effective_date": "2026-01-01"},
    ]})
    assert rates.status_code == 422
    assert {e["field"] for e in rates.json()["errors"]} == {"Row 2", "Row 3: from_currency"}


def test_base_unit_cannot_change_once_quantities_exist(client, company_a):
    product = _product(client, company_a, base_uom="kg").json()
    assert product["base_uom"] == "KG"

    # No stock or history yet: fine.
    assert client.patch(f"/products/{product['id']}", headers=company_a, json={"base_uom": "G"}).status_code == 200

    client.put("/inventory-levels", headers=company_a, json={"product_id": product["id"], "on_hand": 5, "reason_code": "OPENING"})
    blocked = client.patch(f"/products/{product['id']}", headers=company_a, json={"base_uom": "KG"})
    assert blocked.status_code == 409 and "cannot change" in blocked.text


# ------------------------------------------------------------
# FX by date
# ------------------------------------------------------------

def _rates(client, h, *rows):
    response = client.post("/fx-rates/bulk", headers=h, json={"items": [
        {"from_currency": f, "to_currency": t, "rate": r, "effective_date": d} for f, t, r, d in rows
    ]})
    assert response.status_code == 200, response.text


def _lookup(client, h, frm, on, to=None):
    params = {"from_currency": frm, "on": on}

    if to:
        params["to_currency"] = to

    return client.get("/fx-rates/lookup", headers=h, params=params)


def test_rate_in_effect_on_each_date(client, company_a):
    _rates(client, company_a, ("EUR", "USD", "1.10", "2026-01-01"), ("EUR", "USD", "1.20", "2026-06-01"))

    assert _lookup(client, company_a, "EUR", "2026-03-15").json()["rate"] == Decimal("1.1")
    assert _lookup(client, company_a, "EUR", "2026-06-01").json()["rate"] == Decimal("1.2")
    assert _lookup(client, company_a, "EUR", "2026-12-31").json()["effective_date"] == "2026-06-01"

    # Before the first rate there is no rate: never guessed.
    assert _lookup(client, company_a, "EUR", "2025-12-31").status_code == 404

    # The inverse is derived from the same row.
    inverse = _lookup(client, company_a, "USD", "2026-03-15", to="EUR").json()
    assert (inverse["path"], inverse["rate"]) == ("inverse", Decimal("0.9090909091"))


def test_cross_rate_through_eur(client, company_a):
    _rates(client, company_a, ("GBP", "EUR", "1.15", "2026-01-01"), ("EUR", "USD", "1.10", "2026-02-01"))

    cross = _lookup(client, company_a, "GBP", "2026-03-01").json()
    assert (cross["path"], cross["rate"]) == ("via EUR", Decimal("1.265"))
    assert cross["effective_date"] == "2026-01-01"  # the older of the two legs


def test_purchase_orders_convert_at_their_order_date(client, company_a):
    data = seed_company(client, company_a, "A")
    _rates(client, company_a, ("EUR", "USD", "1.10", "2026-01-01"), ("EUR", "USD", "1.50", "2026-06-01"))

    order = client.post("/purchase-orders", headers=company_a, json={
        "product_id": data["safe"]["id"], "quantity": 100, "unit_cost": "10", "currency": "EUR",
        "order_date": "2026-02-01", "expected_date": "2026-03-01",
    })
    assert order.status_code == 201
    assert (order.json()["unit_cost"], order.json()["currency"]) == (Decimal("10"), "EUR")

    # 100 x 10 EUR at the February rate (1.10), not today's (1.50).
    kpis = client.get("/business-intelligence", headers=company_a).json()["kpis"]
    assert kpis["open_order_value"] == Decimal("1100")
    assert kpis["open_orders_cost_estimated"] == 0

    half = client.post("/purchase-orders", headers=company_a, json={
        "product_id": data["safe"]["id"], "quantity": 1, "unit_cost": "10",
    })
    assert half.status_code == 422  # unit_cost without currency


ECB_SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
  <gesmes:subject>Reference rates</gesmes:subject>
  <Cube>
    <Cube time="2026-10-15"><Cube currency="USD" rate="1.0921"/><Cube currency="JPY" rate="162.35"/></Cube>
    <Cube time="2026-10-14"><Cube currency="USD" rate="1.0905"/></Cube>
  </Cube>
</gesmes:Envelope>"""


def test_ecb_parser_and_its_safety_checks(tmp_path):
    from scripts.load_fx_rates import parse_csv, parse_ecb_xml

    rows = parse_ecb_xml(ECB_SAMPLE)
    assert {(r["from_currency"], r["to_currency"], r["rate"], r["effective_date"]) for r in rows} == {
        ("EUR", "USD", "1.0921", date(2026, 10, 15)),
        ("EUR", "JPY", "162.35", date(2026, 10, 15)),
        ("EUR", "USD", "1.0905", date(2026, 10, 14)),
    }

    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>'
    with pytest.raises(ValueError, match="DOCTYPE"):
        parse_ecb_xml(bomb)

    with pytest.raises(ValueError, match="No rates"):
        parse_ecb_xml(b"<Envelope><Cube/></Envelope>")

    csv_file = tmp_path / "rates.csv"
    csv_file.write_text("from_currency,to_currency,rate,effective_date\nGBP,EUR,1.15,2026-01-02\n", encoding="utf-8")
    assert parse_csv(csv_file) == [
        {"from_currency": "GBP", "to_currency": "EUR", "rate": "1.15", "effective_date": date(2026, 1, 2)}
    ]

    csv_file.write_text("from_currency,to_currency,rate,effective_date\nGBP,EUR,1.15,02/01/2026\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Line 2"):
        parse_csv(csv_file)


def test_global_rates_validate_every_row():
    from core import fx
    from database.session import SessionLocal

    with SessionLocal() as db:
        created, _, errors = fx.upsert_rates(db, None, allow_global=True, items=[
            {"from_currency": "EUR", "to_currency": "USD", "rate": "1.09", "effective_date": date(2026, 1, 1)},
            {"from_currency": "EUR", "to_currency": "QQQ", "rate": "1", "effective_date": date(2026, 1, 1)},
            {"from_currency": "EUR", "to_currency": "GBP", "rate": "-1", "effective_date": date(2026, 1, 1)},
        ])
        db.rollback()

    assert created == 0 and len(errors) == 2


def test_global_rates_need_the_operator_flag():
    # Review fix: a missing company id in an API path must not write shared rates.
    from core import fx
    from database.session import SessionLocal

    with SessionLocal() as db, pytest.raises(PermissionError):
        fx.upsert_rates(db, None, [
            {"from_currency": "EUR", "to_currency": "USD", "rate": "1.1", "effective_date": date(2026, 1, 1)},
        ])


def test_ecb_fetch_refuses_redirects(monkeypatch):
    from scripts import load_fx_rates

    class Redirect:
        is_redirect = True

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    calls = {}

    def fake_get(url, **kwargs):
        calls.update(kwargs)
        return Redirect()

    monkeypatch.setattr(load_fx_rates.requests, "get", fake_get)

    with pytest.raises(ValueError, match="redirected"):
        load_fx_rates.fetch(load_fx_rates.ECB_URLS["daily"])

    assert calls["allow_redirects"] is False and calls["timeout"]

    with pytest.raises(ValueError, match="Only the ECB"):
        load_fx_rates.fetch("http://example.com/rates.xml")


@pytest.mark.parametrize(
    "path, body",
    [
        ("/purchase-orders", {"product_id": 1, "quantity": "0.00001"}),
        ("/fx-rates/bulk", {"items": [
            {"from_currency": "EUR", "to_currency": "USD", "rate": "1e-12", "effective_date": "2026-01-01"},
        ]}),
    ],
)
def test_positive_values_must_not_round_to_zero(client, company_a, path, body):
    # Review fix: 0.00001 passed "> 0" and was then stored as 0.
    seed_company(client, company_a, "A")
    response = client.post(path, headers=company_a, json=body)

    assert response.status_code == 422 and "rounds to zero" in response.text


# ------------------------------------------------------------
# Units of measure in replenishment
# ------------------------------------------------------------

@pytest.fixture
def case_pack(client, company_a):
    """
    A-002 (Gadget, 50 EA in stock, 25 EA/day) is bought from Slow in cases:
    1 CS = 12 EA, MOQ 10 CS, 120.00 USD per case (= 10.00 per each).
    """

    data = seed_company(client, company_a, "A")
    offer = client.get("/supplier-products", headers=company_a, params={"product_id": data["risky"]["id"]}).json()[0]
    response = client.patch(f"/supplier-products/{offer['id']}", headers=company_a, json={
        "purchase_uom": "CS", "uom_factor": 12, "moq": 10, "unit_cost": "120",
    })
    assert response.status_code == 200, response.text
    return {**data, "offer": response.json(), "h": company_a}


def test_offer_terms_are_per_purchase_unit(client, case_pack):
    offer = case_pack["offer"]
    assert (offer["base_uom"], offer["purchase_uom"], offer["uom_factor"]) == ("EA", "CS", Decimal("12"))
    assert (offer["moq"], offer["unit_cost"]) == (Decimal("10"), Decimal("120"))


def test_replenishment_plans_in_base_units_and_orders_whole_cases(client, case_pack):
    h = case_pack["h"]
    rows = client.get("/replenishment", headers=h, params={"breakdown": "none"}).json()
    row = next(r for r in rows if r["product_id"] == case_pack["risky"]["id"])

    qty = row["recommended_order_qty"]
    assert row["action"] == "REORDER_NOW"
    assert row["base_uom"] == "EA" and row["purchase_uom"] == "CS"
    assert qty >= 120 and qty % 12 == 0                     # MOQ 10 CS, whole cases
    assert row["recommended_purchase_qty"] == qty / 12
    assert row["unit_cost_base"] == Decimal("10")           # 120 per case / 12
    assert row["estimated_order_cost"] == qty * 10          # exact
    assert row["unrounded_order_qty"] <= qty


def test_purchase_order_captures_cost_per_base_unit(client, case_pack):
    h = case_pack["h"]
    order = client.post("/purchase-orders", headers=h, json={
        "product_id": case_pack["risky"]["id"], "quantity": 120,
    }).json()

    assert (order["unit_cost"], order["currency"]) == (Decimal("10"), "USD")


def test_offer_unit_validation(client, case_pack):
    h, offer = case_pack["h"], case_pack["offer"]

    same_unit = client.patch(f"/supplier-products/{offer['id']}", headers=h, json={"purchase_uom": "EA", "uom_factor": 6})
    assert same_unit.status_code == 422 and "must be 1" in same_unit.text

    # Switching to another purchase unit must restate the factor (review fix:
    # the old factor used to carry over silently).
    switched = client.patch(f"/supplier-products/{offer['id']}", headers=h, json={"purchase_uom": "PK"})
    assert switched.status_code == 422 and "uom_factor is required" in switched.text

    assert client.patch(f"/supplier-products/{offer['id']}", headers=h, json={"uom_factor": 0}).status_code == 422
    assert client.patch(f"/supplier-products/{offer['id']}", headers=h, json={"purchase_uom": "CRATE"}).status_code == 422


# ------------------------------------------------------------
# Unit cost, inventory value, working capital
# ------------------------------------------------------------

def _risk_row(client, h, product_id):
    return next(r for r in client.get("/inventory-risk", headers=h).json() if r["product_id"] == product_id)


def test_inventory_value_uses_cost_not_price(client, company_a):
    data = seed_company(client, company_a, "A")  # A-001: 1000 on hand, price 10
    product = data["safe"]["id"]

    # No cost recorded anywhere: valued at price, and flagged.
    row = _risk_row(client, company_a, product)
    assert (row["value_basis"], row["inventory_value"]) == ("price", Decimal("10000"))

    # Supplier offer cost.
    offer = client.get("/supplier-products", headers=company_a, params={"product_id": product}).json()[0]
    client.patch(f"/supplier-products/{offer['id']}", headers=company_a, json={"unit_cost": "6.5"})
    row = _risk_row(client, company_a, product)
    assert (row["value_basis"], row["inventory_value"]) == ("supplier_cost", Decimal("6500"))

    # The product's own standard cost wins.
    client.patch(f"/products/{product}", headers=company_a, json={"unit_cost": "4.25"})
    row = _risk_row(client, company_a, product)
    assert (row["value_basis"], row["unit_cost_base"]) == ("standard_cost", Decimal("4.25"))
    assert row["inventory_value"] == Decimal("4250")
    assert row["inventory_value_at_price"] == Decimal("10000")


def test_costs_in_another_currency_convert_at_todays_rate(client, company_a):
    data = seed_company(client, company_a, "A")
    product = data["safe"]["id"]
    client.patch(f"/products/{product}", headers=company_a, json={"unit_cost": "4", "cost_currency": "EUR"})

    # No EUR rate: the standard cost cannot be used; falls back to price.
    assert _risk_row(client, company_a, product)["value_basis"] == "price"

    _rates(client, company_a, ("EUR", "USD", "1.25", str(date.today() - timedelta(days=1))))
    row = _risk_row(client, company_a, product)
    assert (row["value_basis"], row["unit_cost_base"], row["inventory_value"]) == (
        "standard_cost", Decimal("5"), Decimal("5000")
    )


def test_working_capital_is_stock_at_cost_plus_open_orders(client, company_a):
    data = seed_company(client, company_a, "A")  # A-001: 1000 on hand, A-002: 50 on hand
    client.patch(f"/products/{data['safe']['id']}", headers=company_a, json={"unit_cost": "4"})
    client.patch(f"/products/{data['risky']['id']}", headers=company_a, json={"unit_cost": "20"})
    client.post("/purchase-orders", headers=company_a, json={
        "product_id": data["risky"]["id"], "quantity": 100, "unit_cost": "18", "currency": "USD",
    })

    kpis = client.get("/business-intelligence", headers=company_a).json()["kpis"]

    assert kpis["total_inventory_value"] == Decimal("5000")        # 1000 x 4 + 50 x 20
    assert kpis["open_order_value"] == Decimal("1800")             # 100 x 18
    assert kpis["working_capital"] == Decimal("6800")
    assert kpis["total_inventory_value_at_price"] == Decimal("12000")  # 1000 x 10 + 50 x 40
    assert kpis["products_valued_at_price"] == 0
    assert kpis["base_currency"] == "USD"
