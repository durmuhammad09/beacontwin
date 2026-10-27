"""
Several suppliers per product: order rounding, supplier selection rules,
offers API, preferred-supplier sync, bulk import, concentration.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from core.money import dec
from core.sourcing import Offer, round_order_qty, select_offer
from tests.conftest import PASSWORD, auth_header, register, seed_company


# ------------------------------------------------------------
# MOQ / order multiple rounding (pure)
# ------------------------------------------------------------

@pytest.mark.parametrize(
    "need, moq, multiple, expected",
    [
        (0, 50, 12, 0),            # nothing needed: no order, whatever the terms
        (-3, None, None, 0),
        (37.4, None, None, 37),    # no terms: whole units, as before
        (37.6, None, None, 38),
        (37, 50, None, 50),        # below MOQ -> MOQ
        (37.2, 10, None, 37),      # above MOQ, no multiple: whole units
        (0.3, 25, None, 25),       # any need at all orders at least the MOQ
        (37, None, 12, 48),        # up to the next multiple
        (36, None, 12, 36),        # already a multiple
        (37, 50, 12, 60),          # MOQ 50 is not a multiple of 12 -> 60
        (61, 50, 12, 72),
        (1.2, None, 0.5, 1.5),     # fractional packs (kg, litres)
        (36.0000000001, None, 12, 36),  # float noise does not add a pack
    ],
)
def test_round_order_qty(need, moq, multiple, expected):
    quantity, _ = round_order_qty(need, moq, multiple)
    assert quantity == expected


def test_rounding_reason_names_the_rule():
    assert round_order_qty(37, 50, None)[1] == "Rounded up from 37.00 to 50 (MOQ 50)"
    assert round_order_qty(37, None, 12)[1] == "Rounded up from 37.00 to 48 (order multiple 12)"
    assert round_order_qty(37, 50, 12)[1] == "Rounded up from 37.00 to 60 (MOQ 50, order multiple 12)"
    assert round_order_qty(36, None, 12)[1] is None
    assert round_order_qty(40, None, None)[1] is None


# ------------------------------------------------------------
# Supplier selection rules (pure)
# ------------------------------------------------------------

def _offer(name, lead, rel, cost=None, currency="USD", base_cost="same", moq=None, multiple=None, preferred=False):
    # Costs and terms are Decimal, as the API builds them.
    cost = dec(cost)
    return Offer(
        id=hash(name) % 1000, product_id=1, supplier_id=hash(name) % 1000, supplier_name=name, supplier_location=None,
        supplier_sku=None, unit_cost=cost, currency=currency,
        unit_cost_base=cost if base_cost == "same" else dec(base_cost),
        lead_time=lead, reliability=rel, moq=dec(moq), order_multiple=dec(multiple), is_preferred=preferred,
        valid_from=None, valid_to=None,
    )


def _evals(*offers, need=100):
    return [{"offer": o, "need": need, "plan": {}} for o in offers]


def _pick(rule, *offers, need=100):
    chosen, reason, _ = select_offer(_evals(*offers, need=need), rule, fallback_need=50)
    return chosen["offer"].supplier_name, reason


def test_preferred_rule_and_fallback():
    pref = _offer("Pref", 10, 0.85, 5, preferred=True)
    fast = _offer("Fast", 3, 0.97, 7)

    assert _pick("PREFERRED", pref, fast) == ("Pref", "Preferred supplier")

    name, reason = _pick("PREFERRED", _offer("Pref", 10, 0.85, 5), fast)
    assert name == "Fast" and reason.startswith("No preferred supplier offer is active")


def test_fastest_rule():
    assert _pick("FASTEST", _offer("Slow", 10, 0.99, 1), _offer("Fast", 3, 0.80, 9))[0] == "Fast"
    # Equal lead time: the more reliable one.
    assert _pick("FASTEST", _offer("A", 5, 0.90), _offer("B", 5, 0.95))[0] == "B"


def test_cheapest_rule_counts_moq_overbuy():
    cheap_unit_big_moq = _offer("BigMOQ", 5, 0.9, 9, moq=500)  # 500 x 9 = 4,500
    dearer_unit = _offer("NoMOQ", 5, 0.9, 10)                    # 100 x 10 = 1,000

    name, reason = _pick("CHEAPEST", cheap_unit_big_moq, dearer_unit, need=100)
    assert name == "NoMOQ"
    assert "1,000.00" in reason and "next: BigMOQ 4,500.00" in reason

    # Needing 600, the MOQ no longer matters and the lower unit cost wins.
    assert _pick("CHEAPEST", cheap_unit_big_moq, dearer_unit, need=600)[0] == "BigMOQ"


def test_cheapest_rule_uses_base_currency_and_skips_unknown_costs():
    usd = _offer("USD 9", 5, 0.9, 9)
    eur = _offer("EUR 8", 5, 0.9, 8, currency="EUR", base_cost=8 * 1.1)   # 8.80 base
    no_rate = _offer("JPY", 5, 0.9, 700, currency="JPY", base_cost=None)  # no rate: not comparable
    unknown = _offer("Unknown", 5, 0.9, None)

    assert _pick("CHEAPEST", usd, eur, no_rate, unknown)[0] == "EUR 8"
    assert no_rate.cost_note == "no exchange rate for JPY"
    assert unknown.cost_note == "unit cost not recorded"

    name, reason = _pick("CHEAPEST", _offer("P", 5, 0.9, preferred=True), _offer("Q", 3, 0.9))
    assert name == "P" and reason.startswith("No offer has a comparable cost")


def test_cheapest_rule_without_current_need_uses_fallback_quantity():
    # Nothing to order now: compare on fallback_need (one review period).
    a = _offer("A", 5, 0.9, 10, moq=100)  # 100 x 10 = 1,000 for 50 needed
    b = _offer("B", 5, 0.9, 12)           # 50 x 12 = 600
    assert _pick("CHEAPEST", a, b, need=0)[0] == "B"


def test_best_score_weights():
    reliable_slow = _offer("Reliable", 20, 0.99, 10)
    fast_cheap_flaky = _offer("Fast", 2, 0.60, 8)

    chosen, reason, evaluations = select_offer(_evals(reliable_slow, fast_cheap_flaky), "BEST_SCORE", 50)
    scores = {e["offer"].supplier_name: e["score"] for e in evaluations}

    # Reliable: 50*0.99 + 30*0 + 20*0.8 = 65.5 ; Fast: 50*0.6 + 30*0.9 + 20*1 = 77.0
    assert scores == {"Reliable": 65.5, "Fast": 77.0}
    assert chosen["offer"].supplier_name == "Fast"
    assert "reliability 50%, speed 30%, cost 20%" in reason


def test_unknown_rule_rejected():
    with pytest.raises(ValueError):
        select_offer(_evals(_offer("A", 1, 1)), "RANDOM", 1)


# ------------------------------------------------------------
# API helpers
# ------------------------------------------------------------

def _offer_api(client, headers, **body):
    response = client.post("/supplier-products", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _offers(client, headers, product_id):
    return client.get("/supplier-products", headers=headers, params={"product_id": product_id}).json()


def _product(client, headers, product_id):
    return client.get(f"/products/{product_id}", headers=headers).json()


@pytest.fixture
def sourced(client, company_a):
    """
    A-002 (Gadget, 50 in stock, 25/day) is bought from Slow (preferred,
    10 days, 0.85) and can also come from Fast (3 days, 0.97).
    """

    data = seed_company(client, company_a, "A")
    offers = _offers(client, company_a, data["risky"]["id"])
    assert [(o["supplier_name"], o["is_preferred"]) for o in offers] == [("A Slow", True)]

    client.patch(f"/supplier-products/{offers[0]['id']}", headers=company_a, json={"unit_cost": 5})
    fast = _offer_api(
        client, company_a,
        supplier_id=data["fast"]["id"], product_id=data["risky"]["id"], unit_cost=7, moq=500, order_multiple=100,
    )
    return {**data, "slow_offer": offers[0], "fast_offer": fast, "h": company_a}


# ------------------------------------------------------------
# Offers API and preferred-supplier sync
# ------------------------------------------------------------

def test_products_with_a_supplier_get_a_preferred_offer(client, company_a):
    data = seed_company(client, company_a, "A")

    offers = _offers(client, company_a, data["safe"]["id"])
    assert len(offers) == 1
    o = offers[0]
    assert (o["supplier_id"], o["is_preferred"], o["unit_cost"], o["currency"]) == (data["fast"]["id"], True, None, "USD")
    assert o["effective_lead_time"] == 3 and o["is_active"]


def test_offer_validation(client, sourced):
    h, data = sourced["h"], sourced

    def post(**body):
        return client.post(
            "/supplier-products", headers=h,
            json={"supplier_id": data["slow"]["id"], "product_id": data["safe"]["id"], **body},
        )

    assert post(currency="US").status_code == 422
    assert post(currency="12$").status_code == 422
    assert post(moq=0).status_code == 422
    assert post(order_multiple=-1).status_code == 422
    assert post(unit_cost=-1).status_code == 422
    assert post(lead_time_days=400).status_code == 422
    assert post(valid_from="2026-05-01", valid_to="2026-04-01").status_code == 422

    created = post(currency="eur")
    assert created.status_code == 201 and created.json()["currency"] == "EUR"


def test_validity_periods_cannot_overlap(client, sourced):
    h, product, supplier = sourced["h"], sourced["safe"]["id"], sourced["slow"]["id"]
    today = date.today()

    first = _offer_api(client, h, supplier_id=supplier, product_id=product, unit_cost=5,
                       valid_from=str(today), valid_to=str(today + timedelta(days=30)))

    overlapping = client.post("/supplier-products", headers=h, json={
        "supplier_id": supplier, "product_id": product, "valid_from": str(today + timedelta(days=30)),
    })
    assert overlapping.status_code == 409

    # The next price period starts the day after: fine.
    _offer_api(client, h, supplier_id=supplier, product_id=product, unit_cost=6,
               valid_from=str(today + timedelta(days=31)))

    # Stretching the first period into the second is refused.
    stretched = client.patch(f"/supplier-products/{first['id']}", headers=h,
                             json={"valid_to": str(today + timedelta(days=40))})
    assert stretched.status_code == 409


def test_making_an_offer_preferred_moves_the_product_supplier(client, sourced):
    h = sourced["h"]
    product = sourced["risky"]["id"]

    response = client.patch(f"/supplier-products/{sourced['fast_offer']['id']}", headers=h, json={"is_preferred": True})
    assert response.status_code == 200 and response.json()["is_preferred"]

    assert _product(client, h, product)["supplier_id"] == sourced["fast"]["id"]
    flags = {o["supplier_name"]: o["is_preferred"] for o in _offers(client, h, product)}
    assert flags == {"A Fast": True, "A Slow": False}

    # Unsetting it leaves the product without a preferred supplier.
    client.patch(f"/supplier-products/{sourced['fast_offer']['id']}", headers=h, json={"is_preferred": False})
    assert _product(client, h, product)["supplier_id"] is None
    assert not any(o["is_preferred"] for o in _offers(client, h, product))


def test_legacy_supplier_id_write_keeps_offers_in_step(client, sourced):
    h = sourced["h"]
    product = sourced["safe"]["id"]  # bought from Fast

    client.patch(f"/products/{product}", headers=h, json={"supplier_id": sourced["slow"]["id"]})

    flags = {o["supplier_name"]: o["is_preferred"] for o in _offers(client, h, product)}
    assert flags == {"A Fast": False, "A Slow": True}


def test_deleting_the_preferred_offer_clears_the_product_supplier(client, sourced):
    h = sourced["h"]

    assert client.delete(f"/supplier-products/{sourced['slow_offer']['id']}", headers=h).status_code == 204
    assert _product(client, h, sourced["risky"]["id"])["supplier_id"] is None
    assert [o["supplier_name"] for o in _offers(client, h, sourced["risky"]["id"])] == ["A Fast"]


def test_deleting_a_supplier_removes_its_offers(client, sourced):
    h = sourced["h"]

    # Fast is the preferred supplier of A-001, so move that first.
    client.patch(f"/products/{sourced['safe']['id']}", headers=h, json={"supplier_id": sourced["slow"]["id"]})
    assert client.delete(f"/suppliers/{sourced['fast']['id']}", headers=h).status_code == 204

    remaining = client.get("/supplier-products", headers=h).json()
    assert {o["supplier_name"] for o in remaining} == {"A Slow"}


# ------------------------------------------------------------
# Bulk import
# ------------------------------------------------------------

def test_bulk_import_creates_updates_and_is_atomic(client, sourced):
    h = sourced["h"]

    bad = client.post("/supplier-products/bulk", headers=h, json={"items": [
        {"product_code": "A-001", "supplier_name": "A Slow", "unit_cost": 3},
        {"product_code": "NOPE", "supplier_name": "A Slow"},
        {"product_code": "A-001", "supplier_name": "Nobody"},
    ]})
    assert bad.status_code == 422
    errors = str(bad.json())
    assert "NOPE" in errors and "Nobody" in errors
    assert {o["supplier_name"] for o in _offers(client, h, sourced["safe"]["id"])} == {"A Fast"}

    good = client.post("/supplier-products/bulk", headers=h, json={"items": [
        {"product_code": "A-001", "supplier_name": "A Slow", "unit_cost": 3, "currency": "CAD", "moq": 10},
        {"product_code": "A-001", "supplier_name": "A Fast", "unit_cost": 4.5},  # updates the existing offer
    ]})
    assert good.status_code == 200, good.text
    assert good.json() == {"created": 1, "updated": 1, "errors": []}

    offers = {o["supplier_name"]: o for o in _offers(client, h, sourced["safe"]["id"])}
    assert (offers["A Slow"]["unit_cost"], offers["A Slow"]["currency"], offers["A Slow"]["moq"]) == (3, "CAD", 10)
    assert offers["A Fast"]["unit_cost"] == 4.5
    # Columns not in the file keep their values.
    assert offers["A Fast"]["is_preferred"] and offers["A Fast"]["currency"] == "USD"


def test_bulk_import_rejects_conflicts(client, sourced):
    h = sourced["h"]

    two_preferred = client.post("/supplier-products/bulk", headers=h, json={"items": [
        {"product_code": "A-001", "supplier_name": "A Slow", "is_preferred": True},
        {"product_code": "A-001", "supplier_name": "A Fast", "is_preferred": True},
    ]})
    assert two_preferred.status_code == 422
    assert "more than one supplier is marked preferred" in str(two_preferred.json())

    overlap = client.post("/supplier-products/bulk", headers=h, json={"items": [
        {"product_code": "A-001", "supplier_name": "A Slow", "valid_from": "2026-01-01", "valid_to": "2026-06-30"},
        {"product_code": "A-001", "supplier_name": "A Slow", "valid_from": "2026-06-01"},
    ]})
    assert overlap.status_code == 422 and "overlaps" in str(overlap.json())

    no_update = client.post("/supplier-products/bulk", headers=h, json={
        "update_existing": False,
        "items": [{"product_code": "A-001", "supplier_name": "A Fast", "unit_cost": 1}],
    })
    assert no_update.status_code == 422 and "already exists" in str(no_update.json())


def test_bulk_import_can_change_the_preferred_supplier(client, sourced):
    h = sourced["h"]

    response = client.post("/supplier-products/bulk", headers=h, json={"items": [
        {"product_code": "A-002", "supplier_name": "A Fast", "is_preferred": True},
    ]})
    assert response.status_code == 200
    assert _product(client, h, sourced["risky"]["id"])["supplier_id"] == sourced["fast"]["id"]


# ------------------------------------------------------------
# Replenishment with supplier selection
# ------------------------------------------------------------

def _replenishment_row(client, h, product_id, **params):
    rows = client.get("/replenishment", headers=h, params={"breakdown": "none", **params}).json()
    return next(r for r in rows if r["product_id"] == product_id)


def test_replenishment_picks_supplier_by_rule_and_rounds_to_its_terms(client, sourced):
    h, product = sourced["h"], sourced["risky"]["id"]

    preferred = _replenishment_row(client, h, product)
    assert preferred["action"] == "REORDER_NOW"
    assert (preferred["supplier_name"], preferred["selection_rule"]) == ("A Slow", "PREFERRED")
    assert preferred["suppliers_considered"] == 2
    assert preferred["order_cost_basis"] == "supplier_cost"
    assert preferred["estimated_order_cost"] == pytest.approx(preferred["recommended_order_qty"] * 5)

    fastest = _replenishment_row(client, h, product, rule="FASTEST")
    assert fastest["supplier_name"] == "A Fast" and fastest["lead_time"] == 3
    # Fast's MOQ 500 / multiple 100 apply to the quantity.
    assert fastest["recommended_order_qty"] >= 500 and fastest["recommended_order_qty"] % 100 == 0
    assert fastest["unrounded_order_qty"] < 500
    assert "MOQ 500" in fastest["rounding_reason"]

    cheapest = _replenishment_row(client, h, product, rule="CHEAPEST")
    assert cheapest["supplier_name"] == "A Slow"  # 5/unit and no MOQ beats 7/unit with MOQ 500
    assert cheapest["selection_reason"].startswith("Cheapest landed cost")

    assert client.get("/replenishment", headers=h, params={"rule": "RANDOM"}).status_code == 422


def test_company_rule_setting_is_the_default(client, sourced):
    h = sourced["h"]

    assert client.put("/settings", headers=h, json={"supplier_selection_rule": "FASTEST"}).status_code == 200
    assert _replenishment_row(client, h, sourced["risky"]["id"])["supplier_name"] == "A Fast"
    assert client.put("/settings", headers=h, json={"supplier_selection_rule": "NOPE"}).status_code == 422


def test_cheapest_converts_currencies_with_company_rates(client, sourced):
    h, product = sourced["h"], sourced["risky"]["id"]

    # Fast: 4 EUR/unit, no MOQ. Without a rate it cannot win on cost.
    client.patch(f"/supplier-products/{sourced['fast_offer']['id']}", headers=h,
                 json={"unit_cost": 4, "currency": "EUR", "moq": None, "order_multiple": None})
    assert _replenishment_row(client, h, product, rule="CHEAPEST")["supplier_name"] == "A Slow"

    # 1 EUR = 1.10 USD -> 4.40 < 5.00
    client.put("/settings/currency-rates", headers=h, json={"rates": [{"currency": "EUR", "rate_to_base": 1.1}]})
    row = _replenishment_row(client, h, product, rule="CHEAPEST")
    assert row["supplier_name"] == "A Fast"
    assert (row["unit_cost"], row["currency"], row["unit_cost_base"], row["base_currency"]) == (
        4, "EUR", Decimal("4.4"), "USD"
    )


def test_expired_offers_are_not_used(client, sourced):
    h = sourced["h"]
    yesterday = str(date.today() - timedelta(days=1))

    client.patch(f"/supplier-products/{sourced['fast_offer']['id']}", headers=h,
                 json={"valid_from": "2020-01-01", "valid_to": yesterday})

    row = _replenishment_row(client, h, sourced["risky"]["id"], rule="FASTEST")
    assert row["supplier_name"] == "A Slow" and row["suppliers_considered"] == 1

    active = client.get("/supplier-products", headers=h, params={"product_id": sourced["risky"]["id"], "active_only": True})
    assert [o["supplier_name"] for o in active.json()] == ["A Slow"]


def test_offer_lead_time_override_drives_risk_and_plan(client, sourced):
    h, product = sourced["h"], sourced["risky"]["id"]

    client.patch(f"/supplier-products/{sourced['slow_offer']['id']}", headers=h, json={"lead_time_days": 1})

    risk = next(r for r in client.get("/inventory-risk", headers=h).json() if r["product_id"] == product)
    assert risk["lead_time"] == 1
    assert _replenishment_row(client, h, product)["lead_time"] == 1


def test_product_without_offers_needs_a_supplier(client, company_a):
    created = client.post("/products", headers=company_a, json={
        "product_code": "LONE", "name": "Lonely", "inventory": 0, "daily_demand": 5, "price": 2,
    }).json()

    row = _replenishment_row(client, company_a, created["id"])
    assert row["action"] == "ASSIGN_SUPPLIER" and row["supplier_name"] is None


# ------------------------------------------------------------
# Alternative sourcing
# ------------------------------------------------------------

def test_alternatives_come_from_offers_with_terms(client, sourced):
    h = sourced["h"]

    body = client.post("/find-alternative-suppliers", headers=h, json={"product_id": sourced["risky"]["id"]}).json()

    assert body["current_supplier"]["supplier_name"] == "A Slow"
    assert body["current_supplier"]["unit_cost"] == 5
    (alt,) = body["alternative_suppliers"]
    assert (alt["supplier_name"], alt["unit_cost"], alt["moq"], alt["order_multiple"]) == ("A Fast", 7, 500, 100)
    assert alt["lead_time_vs_current"] == -7
    assert alt["unit_cost_vs_current"] > 0  # dearer once the MOQ is counted

    filtered = client.post("/find-alternative-suppliers", headers=h,
                           json={"product_id": sourced["risky"]["id"], "max_lead_time": 2}).json()
    assert filtered["alternative_suppliers"] == [] and "meets the filters" in filtered["message"]


# ------------------------------------------------------------
# Concentration
# ------------------------------------------------------------

def test_supplier_concentration(client, sourced):
    h = sourced["h"]

    # A-001: 20/day from Fast at 2   -> 14,600 a year
    # A-002: 25/day from Slow at 5   -> 45,625 a year (Fast also offers it)
    client.patch(f"/supplier-products/{_offers(client, h, sourced['safe']['id'])[0]['id']}", headers=h, json={"unit_cost": 2})

    body = client.get("/supplier-concentration", headers=h).json()
    s = body["summary"]

    assert s["sourced_products"] == 2 and s["products_with_estimated_cost"] == 0
    assert s["total_estimated_annual_spend"] == pytest.approx(60225)
    assert (s["top_supplier_name"], s["top_supplier_spend_share"]) == ("A Slow", pytest.approx(0.7576, abs=1e-4))
    assert s["concentration_risk"] == "HIGH"  # > 50% of spend
    assert s["single_source_skus"] == 1       # A-001: only Fast offers it
    assert s["hhi"] == pytest.approx(75.76 ** 2 + 24.24 ** 2, abs=1)
    assert [p["product_code"] for p in body["single_source_products"]] == ["A-001"]

    rows = {r["supplier_name"]: r for r in client.get("/supplier-risk", headers=h).json()}
    assert rows["A Slow"]["concentration_risk"] == "HIGH"
    assert rows["A Fast"]["products_offered"] == 2 and rows["A Fast"]["products_supplied"] == 1
    assert rows["A Fast"]["single_source_skus"] == 1

    bi = client.get("/business-intelligence", headers=h).json()
    assert bi["supplier_concentration"]["concentration_risk"] == "HIGH"
    assert any("qualify second sources" in r for r in bi["recommendations"])


def test_concentration_estimates_spend_from_price_when_cost_unknown(client, company_a):
    seed_company(client, company_a, "A")

    s = client.get("/supplier-concentration", headers=company_a).json()["summary"]
    assert s["products_with_estimated_cost"] == 2
    # 20*365*10 + 25*365*40
    assert s["total_estimated_annual_spend"] == pytest.approx(73000 + 365000)


def test_concentration_thresholds_are_settings(client, sourced):
    h = sourced["h"]

    bad = client.put("/settings", headers=h, json={"concentration_high_share": 0.2, "concentration_medium_share": 0.4})
    assert bad.status_code == 422

    client.put("/settings", headers=h, json={"concentration_high_share": 0.95, "concentration_medium_share": 0.9})
    assert client.get("/supplier-concentration", headers=h).json()["summary"]["concentration_risk"] == "LOW"


# ------------------------------------------------------------
# Currency rates and settings
# ------------------------------------------------------------

def test_deprecated_currency_rates_endpoint_writes_dated_fx_rates(client, company_a):
    h = company_a

    response = client.put("/settings/currency-rates", headers=h, json={"rates": [
        {"currency": "eur", "rate_to_base": 1.1}, {"currency": "CAD", "rate_to_base": 0.73},
    ]})
    assert response.status_code == 200
    assert response.json() == {"base_currency": "USD", "rates": [
        {"currency": "CAD", "rate_to_base": Decimal("0.73")}, {"currency": "EUR", "rate_to_base": Decimal("1.1")},
    ]}

    # They are ordinary company FX rates, effective today.
    rates = client.get("/fx-rates", headers=h, params={"scope": "company"}).json()
    assert {(r["from_currency"], r["to_currency"], r["effective_date"]) for r in rates} == {
        ("EUR", "USD", str(date.today())), ("CAD", "USD", str(date.today())),
    }

    assert client.put("/settings/currency-rates", headers=h, json={"rates": [
        {"currency": "USD", "rate_to_base": 1}]}).status_code == 422
    assert client.put("/settings/currency-rates", headers=h, json={"rates": [
        {"currency": "EUR", "rate_to_base": 1}, {"currency": "EUR", "rate_to_base": 2}]}).status_code == 422
    assert client.put("/settings/currency-rates", headers=h, json={"rates": [
        {"currency": "EUR", "rate_to_base": 0}]}).status_code == 422
    assert client.put("/settings/currency-rates", headers=h, json={"rates": [
        {"currency": "XYZ", "rate_to_base": 1}]}).status_code == 422

    # Rates are explicit currency pairs now, so the base currency can change;
    # reports then use the inverse rates (USD per EUR -> EUR per USD).
    changed = client.put("/settings", headers=h, json={"base_currency": "eur"})
    assert changed.status_code == 200 and changed.json()["base_currency"] == "EUR"
    assert client.put("/settings", headers=h, json={"base_currency": "ABC"}).status_code == 422

    lookup = client.get("/fx-rates/lookup", headers=h, params={"from_currency": "USD"}).json()
    assert (lookup["to_currency"], lookup["path"]) == ("EUR", "inverse")
    assert lookup["rate"] == Decimal("0.9090909091")


def test_viewer_can_read_but_not_write_sourcing(client):
    owner = auth_header(register(client, "Acme", "owner@acme.example.com"))
    client.post("/users", headers=owner, json={
        "email": "viewer@acme.example.com", "password": PASSWORD, "role": "VIEWER",
    })
    viewer = auth_header(client.post("/auth/login", json={
        "email": "viewer@acme.example.com", "password": PASSWORD,
    }).json())

    assert client.get("/supplier-products", headers=viewer).status_code == 200
    assert client.get("/settings/currency-rates", headers=viewer).status_code == 200
    assert client.get("/supplier-concentration", headers=viewer).status_code == 200
    assert client.put("/settings/currency-rates", headers=viewer, json={"rates": []}).status_code == 403
    assert client.post("/supplier-products/bulk", headers=viewer, json={"items": [
        {"product_code": "X", "supplier_name": "Y"}]}).status_code == 403


# ------------------------------------------------------------
# Number validation (review fix)
# ------------------------------------------------------------

@pytest.mark.parametrize(
    "path, body",
    [
        ("/supplier-products", '{"supplier_id": 1, "product_id": 1, "unit_cost": Infinity}'),
        ("/supplier-products", '{"supplier_id": 1, "product_id": 1, "moq": NaN}'),
        ("/supplier-products", '{"supplier_id": 1, "product_id": 1, "order_multiple": 1e308}'),
        ("/products", '{"product_code": "X", "name": "Y", "daily_demand": 1, "price": Infinity}'),
        ("/products", '{"product_code": "X", "name": "Y", "daily_demand": 1e300, "price": 1}'),
    ],
)
def test_non_finite_and_huge_numbers_are_rejected(client, company_a, path, body):
    # Python's JSON parser accepts Infinity/NaN; once stored they turned
    # every cost report into a 500 for the whole company.
    response = client.post(path, headers={**company_a, "Content-Type": "application/json"}, content=body)
    assert response.status_code == 422


def test_reports_survive_largest_allowed_values(client, sourced):
    h = sourced["h"]
    client.patch(f"/supplier-products/{sourced['fast_offer']['id']}", headers=h,
                 json={"unit_cost": 1e12, "moq": 1e12, "order_multiple": 1e12})

    for path in ("/replenishment?rule=CHEAPEST", "/supplier-concentration", "/business-intelligence"):
        assert client.get(path, headers=h).status_code == 200, path


def test_demo_loader_refuses_plain_http_to_remote_hosts(tmp_path, monkeypatch):
    from scripts.demo_data import load_demo

    (tmp_path / "payloads").mkdir()
    monkeypatch.setattr("sys.argv", ["load_demo", str(tmp_path), "--api", "http://demo.example.com", "--email", "a@example.com"])
    monkeypatch.setattr(load_demo.getpass, "getpass", lambda *_: pytest.fail("password must not be asked for"))
    monkeypatch.delenv("DEMO_PASSWORD", raising=False)

    with pytest.raises(SystemExit, match="plain HTTP"):
        load_demo.main()


# ------------------------------------------------------------
# Assistant
# ------------------------------------------------------------

def _ask(client, h, query):
    response = client.post("/multi-agent", headers=h, json={"query": query})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def test_assistant_sourcing_questions(client, sourced):
    h = sourced["h"]

    who = _ask(client, h, "who sells A Gadget?")
    assert who["intent"] == "sourcing"
    assert "2 supplier(s) offer A Gadget" in who["response"] and "MOQ 500" in who["response"]

    cheapest = _ask(client, h, "cheapest supplier for A-002")
    assert "Cheapest supplier for A Gadget: A Slow" in cheapest["response"]

    fastest = _ask(client, h, "fastest supplier for A-002")
    assert "Fastest supplier for A Gadget: A Fast" in fastest["response"]

    concentration = _ask(client, h, "which products are single-sourced?")
    assert concentration["intent"] == "sourcing"
    assert "only one supplier" in concentration["response"] and "A-001" in concentration["response"]

    client.put("/settings", headers=h, json={"supplier_selection_rule": "FASTEST"})
    reorder = _ask(client, h, "how much should I order of A-002?")
    assert "from A Fast" in reorder["response"] and "MOQ 500" in reorder["response"]
