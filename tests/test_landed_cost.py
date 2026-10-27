"""
Landed cost (3.6): unit cost + freight + insurance + duty + fees in the base currency, duty rule matching,
offer overrides, missing-data flags, and the "cheapest landed cost" supplier rule.

All rates and prices here are made-up test numbers, not real tariffs.
"""

from decimal import Decimal

import pytest
from sqlalchemy import event

from core.money import dec
from core.sourcing import Offer, select_offer
from database.session import engine


D = Decimal


# ------------------------------------------------------------
# A small trading company: US destination, one product, two suppliers
# ------------------------------------------------------------

def _post(client, h, path, body, status=(200, 201)):
    response = client.post(path, headers=h, json=body)
    assert response.status_code in status, f"{path}: {response.status_code} {response.text}"
    return response.json()


def _rule(client, h, prefix="8501", origin="CN", destination="US", rate=10, **extra):
    return _post(client, h, "/duty-rates", {
        "hs_code_prefix": prefix, "origin_country": origin, "destination_country": destination,
        "rate_percent": rate, **extra,
    })


@pytest.fixture
def world(client, company_a):
    h = company_a
    assert client.put("/settings", headers=h, json={"default_destination_country": "US"}).status_code == 200
    far = _post(client, h, "/suppliers", {"name": "Far East Co", "lead_time": 20, "reliability": 0.9})
    near = _post(client, h, "/suppliers", {"name": "Near Co", "lead_time": 5, "reliability": 0.95})
    product = _post(client, h, "/products", {
        "product_code": "W-1", "name": "Widget", "inventory": 0, "daily_demand": 10, "price": 20,
        "country_of_origin": "CN", "hs_code": "8501.10",
    })
    far_offer = _post(client, h, "/supplier-products", {
        "supplier_id": far["id"], "product_id": product["id"], "unit_cost": 10, "currency": "USD",
        "freight_per_unit": 1, "insurance_percent": 2, "other_fees_per_unit": 0.5, "is_preferred": True,
    })
    near_offer = _post(client, h, "/supplier-products", {
        "supplier_id": near["id"], "product_id": product["id"], "unit_cost": 13, "currency": "USD",
        "country_of_origin": "MX",
    })
    return {"h": h, "far": far, "near": near, "product": product, "far_offer": far_offer, "near_offer": near_offer}


def _supplier(client, h, name):
    return _post(client, h, "/suppliers", {"name": name, "lead_time": 7, "reliability": 0.9})


def _landed(client, w, **params):
    response = client.get("/landed-cost", headers=w["h"], params={"product_id": w["product"]["id"], **params})
    assert response.status_code == 200, response.text
    return {row["supplier_name"]: row for row in response.json()}


# ------------------------------------------------------------
# The maths
# ------------------------------------------------------------

def test_cif_breakdown_and_duty_on_customs_value(client, world):
    _rule(client, world["h"], rate=10)
    row = _landed(client, world)["Far East Co"]

    # unit 10 + freight 1 + insurance 2% of (10 + 1) = 0.22; customs value 11.22; duty 10% = 1.122; fees 0.5
    assert (row["unit_cost"], row["freight"], row["insurance"]) == (D("10"), D("1"), D("0.22"))
    assert (row["customs_value"], row["duty_rate_percent"], row["duty"]) == (D("11.22"), D("10"), D("1.122"))
    assert (row["other_fees"], row["landed_cost"], row["currency"]) == (D("0.5"), D("12.842"), "USD")
    assert (row["origin_country"], row["destination_country"], row["hs_code"]) == ("CN", "US", "850110")
    assert row["flags"] == []
    assert row["landed_cost"] == row["unit_cost"] + row["freight"] + row["insurance"] + row["duty"] + row["other_fees"]


def test_fob_basis_charges_duty_on_the_unit_cost_only(client, world):
    _rule(client, world["h"], rate=10)
    assert client.put("/settings", headers=world["h"], json={"duty_basis": "FOB"}).status_code == 200
    row = _landed(client, world)["Far East Co"]

    assert (row["duty_basis"], row["customs_value"], row["duty"], row["landed_cost"]) == ("FOB", D("10"), D("1"), D("12.72"))
    assert client.put("/settings", headers=world["h"], json={"duty_basis": "DDP"}).status_code == 422


def test_no_duty_rules_means_no_duty(client, world):
    row = _landed(client, world)["Far East Co"]

    assert (row["duty"], row["duty_rate_percent"], row["duty_rule_id"]) == (D("0"), D("0"), None)
    assert row["landed_cost"] == D("11.72")  # 10 + 1 + 0.22 + 0.5
    assert row["flags"] == ["duty_rule_not_found"]


def test_longest_prefix_wins_and_rules_are_dated(client, world):
    h = world["h"]
    chapter = _rule(client, h, prefix="85", rate=4, effective_to="2026-12-31")
    heading = _rule(client, h, prefix="8501", rate=10, effective_to="2026-12-31")
    line = _rule(client, h, prefix="850110", rate=6, effective_from="2027-01-01")

    before = _landed(client, world, on="2026-06-01")["Far East Co"]
    assert (before["duty_rule_id"], before["duty_rate_percent"]) == (heading["id"], D("10"))  # 8501 beats 85

    after = _landed(client, world, on="2027-01-01")["Far East Co"]
    assert (after["duty_rule_id"], after["duty_rate_percent"]) == (line["id"], D("6"))

    # After the last period of the shorter prefixes only the line rule remains; before it, none of 850110.
    assert chapter["id"] != heading["id"]
    assert _landed(client, world, on="2026-12-31")["Far East Co"]["duty_rule_id"] == heading["id"]


def test_origin_and_destination_must_match_the_rule(client, world):
    h = world["h"]
    _rule(client, h, rate=10)
    _rule(client, h, origin="MX", rate=3)               # not the offer's origin for Far East
    _rule(client, h, destination="CA", rate=50)          # another destination

    rows = _landed(client, world)
    assert rows["Far East Co"]["duty_rate_percent"] == D("10")
    assert rows["Near Co"]["duty_rate_percent"] == D("3")  # offer origin MX overrides the product's CN


def test_offer_origin_and_hs_code_override_the_product(client, world):
    h = world["h"]
    _rule(client, h, prefix="8501", rate=10)
    _rule(client, h, prefix="9999", origin="MX", rate=7)
    client.patch(f"/supplier-products/{world['near_offer']['id']}", headers=h, json={"hs_code": "9999.00"})

    near = _landed(client, world)["Near Co"]
    assert (near["origin_country"], near["hs_code"], near["duty_rate_percent"]) == ("MX", "999900", D("7"))
    # The product's own values still apply to the offer without overrides.
    far = _landed(client, world)["Far East Co"]
    assert (far["origin_country"], far["hs_code"]) == ("CN", "850110")


def test_goods_from_the_destination_country_pay_no_duty(client, world):
    _rule(client, world["h"], rate=10)
    assert client.put("/settings", headers=world["h"], json={"default_destination_country": "CN"}).status_code == 200

    row = _landed(client, world)["Far East Co"]
    assert (row["destination_country"], row["duty"]) == ("CN", D("0"))


def test_destination_is_the_receiving_locations_country(client, world):
    h = world["h"]
    _rule(client, h, rate=10)
    _rule(client, h, destination="CA", rate=20)
    toronto = _post(client, h, "/locations", {"code": "TOR", "name": "Toronto DC", "type": "DC", "country": "CA"})
    no_country = _post(client, h, "/locations", {"code": "XYZ", "name": "No country", "type": "DC"})

    at_toronto = _landed(client, world, location_id=toronto["id"])["Far East Co"]
    assert (at_toronto["destination_country"], at_toronto["duty_rate_percent"]) == ("CA", D("20"))

    # A location without a country falls back to the company default (US).
    fallback = _landed(client, world, location_id=no_country["id"])["Far East Co"]
    assert (fallback["destination_country"], fallback["duty_rate_percent"]) == ("US", D("10"))


def test_missing_data_is_flagged_not_guessed(client, world):
    h = world["h"]
    bare = _post(client, h, "/products", {"product_code": "BARE", "name": "Bare", "daily_demand": 1, "price": 5})
    far_id = world["far"]["id"]
    _post(client, h, "/supplier-products", {"supplier_id": far_id, "product_id": bare["id"], "unit_cost": 4})
    _post(client, h, "/supplier-products", {"supplier_id": world["near"]["id"], "product_id": bare["id"]})
    _post(client, h, "/supplier-products", {
        "supplier_id": _supplier(client, h, "Yen Co")["id"], "product_id": world["product"]["id"], "unit_cost": 5,
        "currency": "JPY", "valid_from": "2030-01-01",
    })
    rows = client.get("/landed-cost", headers=h, params={"product_id": bare["id"]}).json()
    by_supplier = {r["supplier_name"]: r for r in rows}

    priced = by_supplier["Far East Co"]
    assert priced["landed_cost"] == D("4") and priced["duty"] == D("0")
    assert {"origin_country_missing", "hs_code_missing"} <= set(priced["flags"])

    no_cost = by_supplier["Near Co"]
    assert no_cost["landed_cost"] is None and "unit_cost_missing" in no_cost["flags"]

    # No exchange rate: no total (never a guessed 1:1).
    jpy = client.get("/landed-cost", headers=h, params={"product_id": world["product"]["id"], "on": "2030-02-01"}).json()
    yen = next(r for r in jpy if r["offer_currency"] == "JPY")
    assert yen["landed_cost"] is None and "fx_rate_missing" in yen["flags"]

    # No destination anywhere: flagged, no duty.
    client.put("/settings", headers=h, json={"default_destination_country": ""})
    row = _landed(client, world)["Far East Co"]
    assert "destination_country_missing" in row["flags"] and row["destination_country"] is None


def test_standard_cost_stands_in_for_an_offer_without_a_cost(client, world):
    h = world["h"]
    product = _post(client, h, "/products", {
        "product_code": "STD", "name": "Standard", "daily_demand": 1, "price": 9, "unit_cost": 3, "cost_currency": "USD",
        "supplier_id": world["near"]["id"],
    })
    rows = client.get("/landed-cost", headers=h, params={"product_id": product["id"]}).json()

    assert rows[0]["landed_cost"] == D("3") and rows[0]["cost_basis"] == "standard_cost"
    assert "standard_cost_used" in rows[0]["flags"]


def test_fx_rate_in_effect_on_the_date_converts_every_part(client, world):
    h = world["h"]
    _post(client, h, "/fx-rates/bulk", {"items": [
        {"from_currency": "EUR", "to_currency": "USD", "rate": "1.10", "effective_date": "2026-01-01"},
        {"from_currency": "EUR", "to_currency": "USD", "rate": "1.20", "effective_date": "2026-06-01"},
    ]})
    _rule(client, h, rate=10)
    offer = _post(client, h, "/supplier-products", {
        "supplier_id": _supplier(client, h, "Euro Co")["id"], "product_id": world["product"]["id"], "unit_cost": 10,
        "currency": "EUR",
        "freight_per_unit": 1, "country_of_origin": "CN", "valid_from": "2026-01-01", "valid_to": "2026-12-31",
    })

    def landed_on(day):
        rows = client.get("/landed-cost", headers=h, params={"product_id": world["product"]["id"], "on": day}).json()
        return next(r for r in rows if r["offer_id"] == offer["id"])

    spring, summer = landed_on("2026-03-01"), landed_on("2026-07-01")
    assert (spring["fx_rate"], spring["unit_cost"], spring["freight"]) == (D("1.1"), D("11"), D("1.1"))
    assert (summer["fx_rate"], summer["unit_cost"], summer["freight"]) == (D("1.2"), D("12"), D("1.2"))
    # customs value 13.2 x 10%
    assert (summer["customs_value"], summer["duty"], summer["landed_cost"]) == (D("13.2"), D("1.32"), D("14.52"))


def test_purchase_unit_costs_are_converted_to_base_units_and_rounded_half_up(client, world):
    h = world["h"]
    _rule(client, h, rate=7.5)
    product = _post(client, h, "/products", {
        "product_code": "CASE", "name": "Cased", "daily_demand": 1, "price": 9, "country_of_origin": "CN", "hs_code": "850110",
    })
    _post(client, h, "/supplier-products", {
        "supplier_id": world["far"]["id"], "product_id": product["id"], "purchase_uom": "CS", "uom_factor": 3,
        "unit_cost": 10, "freight_per_unit": 1.5, "other_fees_per_unit": 0.01,
    })
    row = client.get("/landed-cost", headers=h, params={"product_id": product["id"]}).json()[0]

    # Per base unit: 3.3333 + 0.5 (+ 0 insurance); duty 7.5% of 3.8333 = 0.28749750 -> 0.2875 (half up); fees 0.0033
    assert (row["unit_cost"], row["freight"], row["insurance"]) == (D("3.3333"), D("0.5"), D("0"))
    assert (row["customs_value"], row["duty"], row["other_fees"]) == (D("3.8333"), D("0.2875"), D("0.0033"))
    assert row["landed_cost"] == D("3.3333") + D("0.5") + D("0.2875") + D("0.0033")


def test_report_uses_a_fixed_number_of_queries(client, world):
    h = world["h"]
    _rule(client, h, rate=10)

    def count_queries(limit):
        statements = []

        def record(conn, cursor, statement, *args):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            assert client.get("/landed-cost", headers=h, params={"limit": limit}).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", record)

        return len(statements)

    small = count_queries(1)

    items = [
        {"product_code": f"B-{i}", "name": f"Bulk {i}", "inventory": 0, "daily_demand": 1, "price": 10,
         "country_of_origin": "CN", "hs_code": "850110", "supplier_name": "Far East Co"}
        for i in range(40)
    ]
    _post(client, h, "/products/bulk", {"items": items})
    _post(client, h, "/supplier-products/bulk", {"items": [
        {"product_code": f"B-{i}", "supplier_name": "Far East Co", "unit_cost": 5 + i} for i in range(40)
    ]})

    assert len(client.get("/landed-cost", headers=h, params={"limit": 100}).json()) >= 40
    assert count_queries(100) == small


def test_landed_cost_filters_are_tenant_scoped(client, world, company_b):
    other = _post(client, company_b, "/suppliers", {"name": "Other", "lead_time": 3, "reliability": 0.9})
    theirs = _post(client, company_b, "/products", {"product_code": "T-1", "name": "Theirs", "daily_demand": 1, "price": 1})

    for params in ({"product_id": theirs["id"]}, {"supplier_id": other["id"]}, {"location_id": 99999}):
        assert client.get("/landed-cost", headers=world["h"], params=params).status_code == 404

    assert client.get("/landed-cost", headers=world["h"], params={"on": "not-a-date"}).status_code == 422


# ------------------------------------------------------------
# Supplier selection: "cheapest landed cost"
# ------------------------------------------------------------

def _offer(name, cost, preferred=False):
    cost = dec(cost)
    return Offer(
        id=hash(name) % 1000, product_id=1, supplier_id=hash(name) % 1000, supplier_name=name, supplier_location=None,
        supplier_sku=None, unit_cost=cost, currency="USD", unit_cost_base=cost, lead_time=5, reliability=0.9,
        moq=None, order_multiple=None, is_preferred=preferred, valid_from=None, valid_to=None,
    )


def test_selection_is_identical_without_freight_or_duty():
    """No landed extras (missing, None or zero) give exactly the pre-3.6 comparison."""

    def run(extra):
        evaluations = [
            {"offer": _offer("A", "5.1234"), "need": 100, "plan": {}, **extra},
            {"offer": _offer("B", "5.2"), "need": 100, "plan": {}, **extra},
        ]
        chosen, reason, evaluated = select_offer(evaluations, "CHEAPEST", 50)
        return chosen["offer"].supplier_name, reason, [(e["compare_cost"], e["effective_unit_cost"], e["score"]) for e in evaluated]

    plain = run({})
    assert plain == run({"landed_extra_base": None}) == run({"landed_extra_base": D("0")})
    assert plain[0] == "A" and plain[2][0][0] == D("512.34")


def test_extras_can_change_the_cheapest_offer():
    cheap_unit = {"offer": _offer("CheapUnit", 5), "need": 100, "plan": {}, "landed_extra_base": D("2.5")}
    dear_unit = {"offer": _offer("DearUnit", 6), "need": 100, "plan": {}, "landed_extra_base": D("0.1")}

    chosen, reason, _ = select_offer([cheap_unit, dear_unit], "CHEAPEST", 50)
    assert chosen["offer"].supplier_name == "DearUnit"  # 6.10 beats 7.50
    assert "610.00" in reason and "next: CheapUnit 750.00" in reason


def _row(client, h, product_id, rule):
    rows = client.get("/replenishment", headers=h, params={"breakdown": "none", "rule": rule}).json()
    return next(r for r in rows if r["product_id"] == product_id)


def test_replenishment_cheapest_rule_is_unchanged_without_landed_data(client, world):
    h = world["h"]
    client.patch(f"/supplier-products/{world['far_offer']['id']}", headers=h,
                 json={"freight_per_unit": None, "insurance_percent": None, "other_fees_per_unit": None})
    row = _row(client, h, world["product"]["id"], "CHEAPEST")

    assert row["supplier_name"] == "Far East Co" and row["unit_cost_base"] == D("10")  # 10 beats 13
    assert row["selection_reason"].startswith("Cheapest landed cost")


def test_replenishment_cheapest_rule_follows_landed_cost(client, world):
    h, product = world["h"], world["product"]["id"]

    # Freight, insurance and fees alone: 11.72 still beats 13.
    assert _row(client, h, product, "CHEAPEST")["supplier_name"] == "Far East Co"

    # A 10% duty makes Far East 12.842: still cheaper than 13...
    rule = _rule(client, h, rate=10)
    assert _row(client, h, product, "CHEAPEST")["supplier_name"] == "Far East Co"

    # ...but a 30% duty makes it 15.086, so the domestic-ish offer wins. The preferred rule is not affected.
    client.patch(f"/duty-rates/{rule['id']}", headers=h, json={"rate_percent": 30})
    assert _row(client, h, product, "CHEAPEST")["supplier_name"] == "Near Co"
    assert _row(client, h, product, "PREFERRED")["supplier_name"] == "Far East Co"


def test_alternative_suppliers_compare_landed_cost(client, world):
    h = world["h"]
    _rule(client, h, rate=30)
    result = client.post("/find-alternative-suppliers", headers=h, json={"product_id": world["product"]["id"]}).json()

    current = result["current_supplier"]
    assert current["supplier_name"] == "Far East Co"
    assert current["landed_extra_base"] == D("1") + D("0.22") + D("3.366") + D("0.5")
    assert current["effective_unit_cost"] > D("15")
