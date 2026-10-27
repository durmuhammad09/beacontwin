"""
Multiple stock locations: CRUD, stock levels, per-location and network
views, legacy compatibility.
"""

from datetime import date, timedelta

import pytest

from database.models import DemandHistory
from database.session import SessionLocal
from tests.conftest import seed_company


# ------------------------------------------------------------
# helpers
# ------------------------------------------------------------

def _locations(client, headers):
    return {loc["code"]: loc for loc in client.get("/locations", headers=headers).json()}


def _add_location(client, headers, code, **extra):
    response = client.post(
        "/locations",
        headers=headers,
        json={"code": code, "name": f"{code} site", "type": "DC", **extra},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _set(client, headers, product_id, location_id, **fields):
    response = client.put(
        "/inventory-levels",
        headers=headers,
        # Setting on_hand is a stock adjustment, so it needs a reason.
        json={
            "product_id": product_id, "location_id": location_id,
            **({"reason_code": "CORRECTION"} if "on_hand" in fields else {}), **fields,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _demand(client, headers, product_id, location_id, per_day, days=28, update_daily_demand=False):
    today = date.today()
    points = [{"date": (today - timedelta(days=i + 1)).isoformat(), "quantity": per_day} for i in range(days)]
    response = client.put(
        f"/products/{product_id}/demand-history",
        headers=headers,
        json={"points": points, "location_id": location_id, "update_daily_demand": update_daily_demand},
    )
    assert response.status_code == 200, response.text


@pytest.fixture
def network(client, company_a):
    """
    Widget (A-001, demand 20/day network-wide, supplier lead time 3 days):
        MAIN  1000 on hand, no local demand history
        TOR     30 on hand, 15/day recorded demand  -> 2 days of cover
    """

    data = seed_company(client, company_a, "A")
    main = _locations(client, company_a)["MAIN"]
    tor = _add_location(client, company_a, "TOR", city="Toronto", country="CA", timezone="America/Toronto")

    _set(client, company_a, data["safe"]["id"], tor["id"], on_hand=30)
    _demand(client, company_a, data["safe"]["id"], tor["id"], 15)

    return {**data, "main": main, "tor": tor, "headers": company_a}


# ------------------------------------------------------------
# Locations CRUD
# ------------------------------------------------------------

def test_registration_creates_default_main_location(client, company_a):
    locations = client.get("/locations", headers=company_a).json()

    assert [(loc["code"], loc["is_default"], loc["type"]) for loc in locations] == [("MAIN", True, "WAREHOUSE")]
    assert client.get("/settings", headers=company_a).json()["default_location_id"] == locations[0]["id"]


def test_location_validation(client, company_a):
    created = _add_location(client, company_a, " tor dc ", latitude=43.65, longitude=-79.38)
    assert created["code"] == "TOR-DC"

    assert client.post("/locations", headers=company_a, json={"code": "tor-dc", "name": "Dup"}).status_code == 409

    bad = [
        {"code": "X1", "name": "x", "type": "SHOP"},
        {"code": "X2", "name": "x", "country": "Canada"},
        {"code": "X3", "name": "x", "timezone": "Mars/Olympus"},
        {"code": "X4", "name": "x", "latitude": 95, "longitude": 0},
        {"code": "X5", "name": "x", "latitude": 10},
    ]

    for payload in bad:
        assert client.post("/locations", headers=company_a, json=payload).status_code == 422, payload


def test_default_location_is_protected(client, company_a):
    main = _locations(client, company_a)["MAIN"]

    assert client.patch(f"/locations/{main['id']}", headers=company_a, json={"is_active": False}).status_code == 409
    assert client.delete(f"/locations/{main['id']}", headers=company_a).status_code == 409


def test_delete_location_with_stock_is_refused(client, network):
    h = network["headers"]
    tor = network["tor"]

    response = client.delete(f"/locations/{tor['id']}", headers=h)
    assert response.status_code == 409
    assert "Deactivate" in response.json()["detail"]

    empty = _add_location(client, h, "EMPTY")
    assert client.delete(f"/locations/{empty['id']}", headers=h).status_code == 204


def test_change_default_location(client, network):
    h = network["headers"]

    inactive = _add_location(client, h, "OLD", is_active=False)
    assert client.put("/settings", headers=h, json={"default_location_id": inactive["id"]}).status_code == 409

    assert client.put("/settings", headers=h, json={"default_location_id": network["tor"]["id"]}).status_code == 200
    assert _locations(client, h)["TOR"]["is_default"] is True


def test_location_bulk_import(client, company_a):
    response = client.post(
        "/locations/bulk",
        headers=company_a,
        json={"items": [
            {"code": "NYC", "name": "New York store", "type": "STORE", "country": "US", "timezone": "America/New_York"},
            {"code": "FRA", "name": "Frankfurt DC", "type": "DC", "country": "DE"},
        ]},
    )
    assert response.json() == {"created": 2, "updated": 0, "errors": []}

    bad = client.post(
        "/locations/bulk",
        headers=company_a,
        json={"items": [{"code": "NYC", "name": "a"}, {"code": "nyc", "name": "b"}]},
    )
    assert bad.status_code == 422
    assert "duplicate" in str(bad.json())


# ------------------------------------------------------------
# Stock levels and the deprecated products.inventory
# ------------------------------------------------------------

def test_product_stock_lives_at_default_location(client, company_a):
    data = seed_company(client, company_a, "A")
    levels = client.get("/inventory-levels", headers=company_a, params={"product_id": data["safe"]["id"]}).json()

    assert [(lv["location_code"], lv["on_hand"], lv["available"]) for lv in levels] == [("MAIN", 1000.0, 1000.0)]


def test_products_inventory_is_network_total(client, network):
    h = network["headers"]
    product_id = network["safe"]["id"]

    assert client.get(f"/products/{product_id}", headers=h).json()["inventory"] == 1030

    _set(client, h, product_id, network["tor"]["id"], on_hand=70, reserved=5)
    assert client.get(f"/products/{product_id}", headers=h).json()["inventory"] == 1070


def test_legacy_inventory_write_refused_when_multi_location(client, network):
    h = network["headers"]

    response = client.patch(f"/products/{network['safe']['id']}", headers=h, json={"inventory": 5})
    assert response.status_code == 409
    assert "inventory-levels" in response.json()["detail"]

    # Single-location products still accept the deprecated field.
    ok = client.patch(f"/products/{network['risky']['id']}", headers=h, json={"inventory": 80})
    assert ok.status_code == 200 and ok.json()["inventory"] == 80

    bulk = client.post(
        "/products/bulk",
        headers=h,
        json={"items": [{"product_code": "A-001", "name": "W", "inventory": 1, "daily_demand": 20, "price": 10}]},
    )
    assert bulk.status_code == 422


def test_reserved_cannot_be_negative_and_available_is_net(client, network):
    h = network["headers"]
    level = _set(client, h, network["safe"]["id"], network["tor"]["id"], reserved=12)

    assert (level["on_hand"], level["reserved"], level["available"]) == (30, 12, 18)

    bad = client.put(
        "/inventory-levels",
        headers=h,
        json={"product_id": network["safe"]["id"], "location_id": network["tor"]["id"], "reserved": -1},
    )
    assert bad.status_code == 422


def test_inventory_bulk_import_is_atomic_and_upserts(client, network):
    h = network["headers"]

    bad = client.post(
        "/inventory-levels/bulk",
        headers=h,
        json={"items": [
            {"product_code": "A-001", "location_code": "TOR", "on_hand": 99},
            {"product_code": "NOPE", "location_code": "TOR", "on_hand": 1},
            {"product_code": "A-002", "location_code": "MARS", "on_hand": 1},
        ]},
    )
    assert bad.status_code == 422
    errors = str(bad.json())
    assert "NOPE" in errors and "MARS" in errors

    # Nothing was written.
    tor_level = client.get(
        "/inventory-levels", headers=h, params={"product_id": network["safe"]["id"], "location_id": network["tor"]["id"]}
    ).json()[0]
    assert tor_level["on_hand"] == 30

    good = client.post(
        "/inventory-levels/bulk",
        headers=h,
        json={"items": [
            {"product_code": "A-001", "location_code": "tor", "on_hand": 99, "safety_stock_override": 40},
            {"product_code": "A-002", "location_code": "TOR", "on_hand": 5, "reserved": 2},
        ]},
    )
    assert good.json() == {"created": 1, "updated": 1, "errors": []}
    assert client.get(f"/products/{network['risky']['id']}", headers=h).json()["inventory"] == 55


# ------------------------------------------------------------
# Per-location and network views
# ------------------------------------------------------------

def test_per_location_risk_and_network_aggregation(client, network):
    h = network["headers"]
    rows = {r["product_code"]: r for r in client.get("/inventory-risk", headers=h, params={"breakdown": "all"}).json()}
    widget = rows["A-001"]

    # Network: 1030 available / 20 per day = 51.5 days -> fine...
    assert widget["available"] == 1030
    assert widget["coverage_days"] == 51.5
    assert widget["overall_risk"] == "LOW"

    # ...but Toronto has 2 days of cover against a 3-day lead time.
    sites = {loc["location_code"]: loc for loc in widget["locations"]}
    assert sites["TOR"]["daily_demand"] == 15 and sites["TOR"]["demand_estimated"] is False
    assert sites["TOR"]["coverage_days"] == 2.0
    assert sites["TOR"]["stockout_risk"] == "HIGH"

    # MAIN has no history: it gets the unattributed 20 - 15 = 5/day, flagged.
    assert sites["MAIN"]["daily_demand"] == 5 and sites["MAIN"]["demand_estimated"] is True

    assert widget["imbalance"] is True
    assert widget["locations_at_risk"] == 1

    tor_view = client.get("/inventory-risk", headers=h, params={"location_id": network["tor"]["id"]}).json()
    assert [r["product_code"] for r in tor_view] == ["A-001"]
    assert tor_view[0]["stockout_risk"] == "HIGH" and tor_view[0]["location_code"] == "TOR"


def test_breakdown_modes_keep_network_payload_small(client, network):
    h = network["headers"]

    def widget(mode):
        params = {"breakdown": mode} if mode else {}
        rows = client.get("/inventory-risk", headers=h, params=params).json()
        return next(r for r in rows if r["product_code"] == "A-001")

    # Default: only locations needing attention (TOR), but counts cover all.
    default = widget(None)
    assert [loc["location_code"] for loc in default["locations"]] == ["TOR"]
    assert default["locations_count"] == 2 and default["locations_at_risk"] == 1

    assert {loc["location_code"] for loc in widget("all")["locations"]} == {"MAIN", "TOR"}
    assert "locations" not in widget("none")

    assert client.get("/inventory-risk", headers=h, params={"breakdown": "everything"}).status_code == 422

    replen = client.get("/replenishment", headers=h, params={"breakdown": "none"}).json()
    assert all("locations" not in r for r in replen)


def test_single_location_company_matches_previous_behaviour(client, company_a):
    seed_company(client, company_a, "A")
    rows = {
        r["product_code"]: r
        for r in client.get("/inventory-risk", headers=company_a, params={"breakdown": "all"}).json()
    }

    assert rows["A-002"]["risk"] == "HIGH" and rows["A-002"]["stockout_risk"] == "HIGH"
    assert rows["A-001"]["risk"] == "LOW"
    assert rows["A-001"]["locations"][0]["daily_demand"] == rows["A-001"]["daily_demand"]
    assert rows["A-001"]["imbalance"] is False


def test_replenishment_per_location_and_override(client, network):
    h = network["headers"]
    tor = network["tor"]

    rows = client.get("/replenishment", headers=h, params={"location_id": tor["id"]}).json()
    widget = next(r for r in rows if r["product_code"] == "A-001")
    assert widget["action"] == "REORDER_NOW"
    assert widget["location_code"] == "TOR"

    _set(client, h, network["safe"]["id"], tor["id"], safety_stock_override=100)
    widget = next(
        r for r in client.get("/replenishment", headers=h, params={"location_id": tor["id"]}).json()
        if r["product_code"] == "A-001"
    )
    assert widget["safety_stock"] == 100
    assert widget["reorder_point"] == 15 * 3 + 100
    assert "Safety stock set manually" in " ".join(widget["assumptions"])

    # Network view: OK in total, but one site needs stock.
    network_rows = client.get("/replenishment", headers=h, params={"actionable_only": "true"}).json()
    widget = next(r for r in network_rows if r["product_code"] == "A-001")
    assert widget["locations_to_reorder"] == 1 and widget["locations_count"] == 2
    assert [s["location_code"] for s in widget["locations"]] == ["TOR"]  # default: sites needing action

    full = client.get("/replenishment", headers=h, params={"actionable_only": "true", "breakdown": "all"}).json()
    widget = next(r for r in full if r["product_code"] == "A-001")
    assert {s["location_code"] for s in widget["locations"]} == {"MAIN", "TOR"}


def test_forecast_per_location_vs_network(client, network):
    h = network["headers"]
    product_id = network["safe"]["id"]
    _demand(client, h, product_id, network["main"]["id"], 10)

    tor = client.get(f"/products/{product_id}/forecast", headers=h, params={"days": 3, "location_id": network["tor"]["id"]}).json()
    total = client.get(f"/products/{product_id}/forecast", headers=h, params={"days": 3}).json()

    assert tor["scope"] == "location" and total["scope"] == "network"
    assert tor["history"][0]["quantity"] == 15
    assert total["history"][0]["quantity"] == 25  # 15 + 10 summed per day
    assert len(total["history"]) == 28


def test_simulation_per_location(client, network):
    h = network["headers"]
    body = {"product_id": network["safe"]["id"], "scenario_type": "baseline", "monte_carlo_runs": 0, "replenish": False}

    tor = client.post("/simulate-scenario", headers=h, json={**body, "location_id": network["tor"]["id"]}).json()
    total = client.post("/simulate-scenario", headers=h, json=body).json()

    assert tor["scope"] == "location" and tor["initial_inventory"] == 30
    assert tor["stockout_day"] == 3  # 30 units at 15/day
    assert total["initial_inventory"] == 1030


def test_purchase_order_received_into_its_location(client, network):
    h = network["headers"]
    tor = network["tor"]

    order = client.post(
        "/purchase-orders", headers=h, json={"product_id": network["safe"]["id"], "quantity": 200, "location_id": tor["id"]}
    ).json()
    assert order["location_id"] == tor["id"]

    client.patch(f"/purchase-orders/{order['id']}", headers=h, json={"status": "RECEIVED"})

    level = client.get(
        "/inventory-levels", headers=h, params={"product_id": network["safe"]["id"], "location_id": tor["id"]}
    ).json()[0]
    assert level["on_hand"] == 230
    assert client.get(f"/products/{network['safe']['id']}", headers=h).json()["inventory"] == 1230

    filtered = client.get("/purchase-orders", headers=h, params={"location_id": tor["id"], "status": "RECEIVED"}).json()
    assert [o["id"] for o in filtered] == [order["id"]]


def test_no_new_purchase_orders_to_inactive_location(client, network):
    h = network["headers"]
    tor = network["tor"]
    body = {"product_id": network["safe"]["id"], "quantity": 10, "location_id": tor["id"]}

    open_order = client.post("/purchase-orders", headers=h, json=body).json()
    assert client.patch(f"/locations/{tor['id']}", headers=h, json={"is_active": False}).status_code == 200

    assert client.post("/purchase-orders", headers=h, json=body).status_code == 409

    # Orders already on the way can still be received.
    received = client.patch(f"/purchase-orders/{open_order['id']}", headers=h, json={"status": "RECEIVED"})
    assert received.status_code == 200


def test_concurrent_duplicate_create_is_409_not_500(client, company_a, monkeypatch):
    # Simulate the race: the duplicate pre-check runs before the other
    # request commits, so only the unique constraint catches it.
    from api.routers import locations as locations_router

    _add_location(client, company_a, "RACE")
    monkeypatch.setattr(locations_router, "_code_taken", lambda *args, **kwargs: False)

    response = client.post("/locations", headers=company_a, json={"code": "RACE", "name": "again", "type": "DC"})

    assert response.status_code == 409
    assert "uq_" not in response.text and "RACE" not in response.text
    assert [c for c in _locations(client, company_a) if c == "RACE"] == ["RACE"]


def test_demand_is_unique_per_location_and_bulk_accepts_location_codes(client, network):
    h = network["headers"]
    day = (date.today() - timedelta(days=1)).isoformat()

    response = client.post(
        "/demand-history/bulk",
        headers=h,
        json={"items": [
            {"product_code": "A-001", "location_code": "TOR", "date": day, "quantity": 99},
            {"product_code": "A-001", "date": day, "quantity": 7},
        ], "update_daily_demand": False},
    )
    assert response.json() == {"created": 1, "updated": 1, "errors": []}

    rows = client.get(f"/products/{network['safe']['id']}/demand-history", headers=h, params={"days": 2}).json()
    by_location = {(r["location_id"], r["date"]): r["quantity"] for r in rows}
    assert by_location[(network["tor"]["id"], day)] == 99
    assert by_location[(network["main"]["id"], day)] == 7

    unknown = client.post(
        "/demand-history/bulk",
        headers=h,
        json={"items": [{"product_code": "A-001", "location_code": "MARS", "date": day, "quantity": 1}]},
    )
    assert unknown.status_code == 422


def test_legacy_rows_without_location_count_as_default(client, network):
    h = network["headers"]
    day = date.today() - timedelta(days=2)

    # Simulate a row written by pre-0003 code (no location).
    with SessionLocal() as db:
        db.add(
            DemandHistory(
                company_id=_company_id(client, h),
                product_id=network["risky"]["id"],
                location_id=None,
                date=day,
                quantity=4,
            )
        )
        db.commit()

    main_rows = client.get(
        f"/products/{network['risky']['id']}/demand-history", headers=h, params={"location_id": network["main"]["id"]}
    ).json()
    assert [(r["location_id"], r["quantity"]) for r in main_rows] == [(network["main"]["id"], 4)]


def _company_id(client, headers):
    return client.get("/auth/me", headers=headers).json()["company_id"]


def _ask(client, headers, query):
    response = client.post("/multi-agent", headers=headers, json={"query": query})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def test_assistant_answers_stock_at_a_location(client, network):
    h = network["headers"]

    result = _ask(client, h, "stock of A-001 in Toronto")

    assert result["intent"] == "inventory"
    assert result["product"]["product_code"] == "A-001"
    assert result["location"]["code"] == "TOR"
    assert "30 on hand" in result["response"]
    assert "Network: 1,030 available across 2 location(s)" in result["response"]

    by_code = _ask(client, h, "how much A Widget do we have at TOR?")
    assert by_code["location"]["code"] == "TOR"


def test_assistant_network_answer_flags_short_location(client, network):
    result = _ask(client, network["headers"], "how many A Widget do we have?")

    assert result["location"] is None
    assert "1,030 units" in result["response"]
    assert "short at TOR" in result["response"]


def test_assistant_location_scoped_tools(client, network):
    h = network["headers"]

    reorder = _ask(client, h, "what should I reorder at TOR?")
    assert reorder["intent"] == "replenishment" and reorder["location"]["code"] == "TOR"
    assert [r["product_code"] for r in reorder["results"]["replenishment"]["rows"]] == ["A-001"]

    runout = _ask(client, h, "will A-001 run out in Toronto?")
    assert runout["intent"] == "stockout"
    assert "Stockout risk is HIGH" in runout["response"]

    forecast = _ask(client, h, "forecast A-001 at TOR for 5 days")
    assert forecast["results"]["forecast"]["products"][0]["scope"] == "location"


def test_assistant_does_not_mistake_words_for_locations(client, network):
    h = network["headers"]

    # "main" is an ordinary word; the MAIN code only matches as written.
    assert _ask(client, h, "what is the main risk?")["location"] is None

    # A product named after a city must not select that city's location.
    client.post(
        "/products",
        headers=h,
        json={"product_code": "TB-1", "name": "Toronto Blend", "inventory": 5, "daily_demand": 1, "price": 1},
    )
    result = _ask(client, h, "stock of Toronto Blend")
    assert result["product"]["product_code"] == "TB-1"
    assert result["location"] is None


def test_business_intelligence_has_both_views(client, network):
    h = network["headers"]

    total = client.get("/business-intelligence", headers=h).json()
    assert total["scope"] == "network"
    assert total["kpis"]["locations"] == 2
    assert total["kpis"]["imbalanced_products"] == 1
    sites = {s["location_code"]: s for s in total["by_location"]}
    assert sites["TOR"]["stockout_high"] == 1 and sites["MAIN"]["is_default"] is True
    assert any("rebalancing" in r for r in total["recommendations"])

    tor = client.get("/business-intelligence", headers=h, params={"location_id": network["tor"]["id"]}).json()
    assert tor["scope"] == "location" and "by_location" not in tor
    assert tor["summary"].startswith("At TOR:")
