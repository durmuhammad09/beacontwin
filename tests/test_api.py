"""
API behaviour tests: data management, analytics and the assistant.
"""

from datetime import date, timedelta

from tests.conftest import seed_company


def test_health_and_docs(client):
    assert client.get("/health").json()["database"] == "ok"
    assert client.get("/openapi.json").status_code == 200


def test_crud_products_and_suppliers(client, company_a):
    data = seed_company(client, company_a, "A")

    updated = client.patch(
        f"/products/{data['safe']['id']}", headers=company_a, json={"inventory": 5}
    )
    assert updated.status_code == 200
    assert updated.json()["inventory"] == 5

    duplicate = client.post(
        "/products",
        headers=company_a,
        # Decimals from the response go back as strings, as a real client would send them.
        json={k: str(data["safe"][k]) for k in ("product_code", "name", "inventory", "daily_demand", "price")},
    )
    assert duplicate.status_code == 409

    # A supplier in use cannot be deleted.
    assert client.delete(f"/suppliers/{data['fast']['id']}", headers=company_a).status_code == 409

    # A product with stock movements keeps its audit trail: it cannot be deleted.
    with_stock = client.delete(f"/products/{data['safe']['id']}", headers=company_a)
    assert with_stock.status_code == 409 and "inventory ledger" in with_stock.text

    # A product that never had stock can be.
    spare = client.post("/products", headers=company_a, json={
        "product_code": "SPARE", "name": "Spare", "daily_demand": 1, "price": 1, "supplier_id": data["fast"]["id"],
    }).json()
    assert client.delete(f"/products/{spare['id']}", headers=company_a).status_code == 204

    listing = client.get("/products", headers=company_a)
    assert listing.headers["X-Total-Count"] == "2"


def test_bulk_import_is_atomic_and_upserts(client, company_a):
    suppliers = client.post(
        "/suppliers/bulk",
        headers=company_a,
        json={"items": [
            {"name": "North", "lead_time": 4, "reliability": 0.95},
            {"name": "South", "lead_time": 9, "reliability": 0.88},
        ]},
    )
    assert suppliers.json() == {"created": 2, "updated": 0, "errors": []}

    bad = client.post(
        "/products/bulk",
        headers=company_a,
        json={"items": [
            {"product_code": "P1", "name": "One", "inventory": 1, "daily_demand": 1, "price": 1, "supplier_name": "north"},
            {"product_code": "P2", "name": "Two", "inventory": 1, "daily_demand": 1, "price": 1, "supplier_name": "Nowhere"},
        ]},
    )
    assert bad.status_code == 422
    assert client.get("/products", headers=company_a).json() == []

    good = client.post(
        "/products/bulk",
        headers=company_a,
        json={"items": [
            {"product_code": "P1", "name": "One", "inventory": 1, "daily_demand": 1, "price": 1, "supplier_name": "north"},
            {"product_code": "P2", "name": "Two", "inventory": 1, "daily_demand": 1, "price": 1, "supplier_name": "SOUTH"},
        ]},
    )
    assert good.json()["created"] == 2

    again = client.post(
        "/products/bulk",
        headers=company_a,
        json={"items": [
            {"product_code": "P1", "name": "One v2", "inventory": 9, "daily_demand": 1, "price": 1},
        ]},
    )
    assert again.json() == {"created": 0, "updated": 1, "errors": []}


def test_demand_history_drives_forecast_and_daily_demand(client, company_a):
    data = seed_company(client, company_a, "A")
    product_id = data["safe"]["id"]
    today = date.today()

    points = [
        {"date": (today - timedelta(days=27 - i)).isoformat(), "quantity": 30 + (i % 7)}
        for i in range(28)
    ]

    upload = client.put(
        f"/products/{product_id}/demand-history",
        headers=company_a,
        json={"points": points},
    )
    assert upload.json()["created"] == 28

    product = client.get(f"/products/{product_id}", headers=company_a).json()
    assert 30 <= product["daily_demand"] <= 37

    forecast = client.get(f"/products/{product_id}/forecast?days=7", headers=company_a).json()
    assert forecast["method"] == "holt_winters"
    assert len(forecast["forecast"]) == 7
    assert len(forecast["history"]) == 28

    bulk = client.post(
        "/demand-history/bulk",
        headers=company_a,
        json={"items": [{"product_code": "A-002", "date": today.isoformat(), "quantity": 5}]},
    )
    assert bulk.json()["created"] == 1

    unknown = client.post(
        "/demand-history/bulk",
        headers=company_a,
        json={"items": [{"product_code": "NOPE", "date": today.isoformat(), "quantity": 5}]},
    )
    assert unknown.status_code == 422


def test_adhoc_forecast_accepts_both_field_names(client, company_a):
    new = client.post("/forecast", headers=company_a, json={"historical_demand": [1, 2, 3, 4], "forecast_days": 3})
    old = client.post("/forecast", headers=company_a, json={"historical_data": [1, 2, 3, 4], "days": 3})

    assert new.status_code == old.status_code == 200
    assert len(new.json()["forecast"]) == 3


def test_purchase_order_lifecycle(client, company_a):
    data = seed_company(client, company_a, "A")
    product = data["risky"]

    order = client.post(
        "/purchase-orders",
        headers=company_a,
        json={"product_id": product["id"], "quantity": 500},
    ).json()

    assert order["status"] == "SENT"  # 3.9: an order placed without approval rules (OPEN before 3.9)
    assert order["expected_date"] == (date.today() + timedelta(days=10)).isoformat()

    received = client.patch(f"/purchase-orders/{order['id']}", headers=company_a, json={"status": "RECEIVED"})
    assert received.json()["status"] == "RECEIVED"

    stock = client.get(f"/products/{product['id']}", headers=company_a).json()["inventory"]
    assert stock == 550

    twice = client.patch(f"/purchase-orders/{order['id']}", headers=company_a, json={"status": "RECEIVED"})
    assert twice.status_code == 409


def test_risk_reports(client, company_a):
    seed_company(client, company_a, "A")

    inventory = {r["product_code"]: r for r in client.get("/inventory-risk", headers=company_a).json()}
    assert inventory["A-002"]["risk"] == "HIGH"           # 2 days of cover
    assert inventory["A-002"]["stockout_risk"] == "HIGH"  # vs 10-day lead time
    assert inventory["A-001"]["risk"] == "LOW"

    suppliers = {r["supplier_name"]: r for r in client.get("/supplier-risk", headers=company_a).json()}
    assert suppliers["A Slow"]["risk"] == "HIGH"
    assert suppliers["A Fast"]["risk"] == "LOW"


def test_settings_change_risk(client, company_a):
    seed_company(client, company_a, "A")

    response = client.put(
        "/settings",
        headers=company_a,
        json={"coverage_high_days": 60, "coverage_medium_days": 90},
    )
    assert response.status_code == 200

    inventory = {r["product_code"]: r for r in client.get("/inventory-risk", headers=company_a).json()}
    assert inventory["A-001"]["risk"] == "HIGH"  # 50 days now counts as HIGH

    invalid = client.put("/settings", headers=company_a, json={"coverage_high_days": 100})
    assert invalid.status_code == 422


def test_replenishment_and_bi(client, company_a):
    seed_company(client, company_a, "A")

    rows = client.get("/replenishment?actionable_only=true", headers=company_a).json()
    assert [r["product_code"] for r in rows] == ["A-002"]
    assert rows[0]["recommended_order_qty"] > 0

    bi = client.get("/business-intelligence", headers=company_a).json()
    assert bi["kpis"]["products"] == 2
    assert bi["kpis"]["reorder_now"] == 1
    assert bi["top_risks"][0]["product_code"] == "A-002"
    assert bi["overall_risk"] == "HIGH"


def test_simulation_endpoint(client, company_a):
    data = seed_company(client, company_a, "A")

    response = client.post(
        "/simulate-scenario",
        headers=company_a,
        json={
            "product_id": data["safe"]["id"],
            "scenario_type": "supplier_failure",
            "disruption_days": 0,  # 0 = disrupted for the whole horizon
            "horizon_days": 60,
            "monte_carlo_runs": 50,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["scenario"] == "supplier_failure"
    assert body["stockout_day"] == 51  # 1000 units / 20 per day, no resupply
    assert body["impact"]["additional_lost_sales"] > 0
    assert len(body["bands"]) == 60

    invalid = client.post(
        "/simulate-scenario",
        headers=company_a,
        json={"product_id": data["safe"]["id"], "scenario_type": "meteor"},
    )
    assert invalid.status_code == 422


def test_alternative_suppliers_excludes_current(client, company_a):
    data = seed_company(client, company_a, "A")

    def alternatives():
        return client.post(
            "/find-alternative-suppliers",
            headers=company_a,
            json={"product_id": data["risky"]["id"]},
        ).json()

    # Only suppliers that actually offer the product are alternatives.
    body = alternatives()
    assert body["current_supplier"]["supplier_name"] == "A Slow"
    assert body["alternative_suppliers"] == []
    assert "No other supplier" in body["message"]

    client.post(
        "/supplier-products",
        headers=company_a,
        json={"supplier_id": data["fast"]["id"], "product_id": data["risky"]["id"], "unit_cost": 4},
    )

    body = alternatives()
    assert [s["supplier_name"] for s in body["alternative_suppliers"]] == ["A Fast"]
    assert body["message"] is None


def test_network_replenishment_counts_open_orders_for_every_product(client, company_a):
    # Regression: the report context once loaded open orders (and demand
    # variability) for only one product in whole-company reports.
    data = seed_company(client, company_a, "A")
    days = [(date.today() - timedelta(days=i + 1)).isoformat() for i in range(10)]

    for key, quantity in (("safe", 111), ("risky", 222)):
        # Recent demand history is what triggered the bug.
        client.put(
            f"/products/{data[key]['id']}/demand-history",
            headers=company_a,
            json={"points": [{"date": d, "quantity": 20} for d in days], "update_daily_demand": False},
        )
        response = client.post(
            "/purchase-orders", headers=company_a, json={"product_id": data[key]["id"], "quantity": quantity}
        )
        assert response.status_code == 201

    rows = {r["product_id"]: r for r in client.get("/replenishment", headers=company_a).json()}

    assert rows[data["safe"]["id"]]["on_order"] == 111
    assert rows[data["risky"]["id"]]["on_order"] == 222


def test_assistant_intents(client, company_a):
    data = seed_company(client, company_a, "A")

    def ask(query):
        response = client.post("/multi-agent", headers=company_a, json={"query": query})
        assert response.status_code == 200
        return response.json()["result"]

    assert ask("hi")["intent"] == "casual"
    assert ask("how many A Widget do I have?")["product"]["id"] == data["safe"]["id"]
    assert ask("when will we run out of stock?")["intent"] == "stockout"
    assert ask("which supplier is risky?")["intent"] == "supplier"
    assert ask("what should I reorder?")["intent"] == "replenishment"
    assert ask("what should we do?")["intent"] == "planning"
    assert ask("forecast A-001 for 10 days")["results"]["forecast"]["forecast_days"] == 10

    simulation = ask("what if supplier for A-001 is delayed 20 days?")
    assert simulation["intent"] == "simulation"
    assert simulation["results"]["simulation"]["scenario"] == "supplier_delay"
    assert simulation["results"]["simulation"]["disruption_days"] == 20

    # A Fast only becomes an alternative once it offers the product.
    assert ask("alternative supplier for A Gadget")["results"]["alternatives"]["alternative_suppliers"] == []
    client.post(
        "/supplier-products",
        headers=company_a,
        json={"supplier_id": data["fast"]["id"], "product_id": data["risky"]["id"]},
    )
    alternatives = ask("alternative supplier for A Gadget")
    assert alternatives["results"]["alternatives"]["alternative_suppliers"][0]["supplier_name"] == "A Fast"

    assert ask("tell me a joke")["intent"] == "unknown"


def test_validation_errors_are_descriptive(client, company_a):
    response = client.post("/suppliers", headers=company_a, json={"name": "X", "lead_time": -1, "reliability": 2})

    assert response.status_code == 422
    fields = {e["field"] for e in response.json()["errors"]}
    assert {"lead_time", "reliability"} <= fields
