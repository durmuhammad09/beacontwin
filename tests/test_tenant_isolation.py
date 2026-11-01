"""
Company A must never see or change company B's data, through any
endpoint, including the AI assistant.
"""

import json
from decimal import Decimal

import pytest

from tests.conftest import seed_company


@pytest.fixture
def two_companies(client, company_a, company_b):
    a = seed_company(client, company_a, "ALPHA")
    b = seed_company(client, company_b, "BETA")

    # Company B gets a second location with stock, so location-aware
    # endpoints have foreign rows that could leak.
    b["location"] = client.post(
        "/locations", headers=company_b, json={"code": "BETA-DC", "name": "BETA site", "type": "DC"}
    ).json()
    b["main"] = next(loc for loc in client.get("/locations", headers=company_b).json() if loc["code"] == "MAIN")
    client.put(
        "/inventory-levels",
        headers=company_b,
        json={"product_id": b["risky"]["id"], "location_id": b["location"]["id"], "on_hand": 5,
              "reason_code": "OPENING"},
    )

    # ...and a second supplier offer with costs, plus an exchange rate.
    b["offer"] = client.post(
        "/supplier-products",
        headers=company_b,
        json={"supplier_id": b["fast"]["id"], "product_id": b["risky"]["id"], "supplier_sku": "BETA-SKU",
              "unit_cost": 3, "currency": "EUR"},
    ).json()
    client.put("/settings/currency-rates", headers=company_b, json={"rates": [{"currency": "EUR", "rate_to_base": 1.1}]})

    # ...and a lot-tracked product with a lot about to expire (lots, expiry risk).
    b["perishable"] = client.post("/products", headers=company_b, json={
        "product_code": "BETA-PERISH", "name": "BETA perishable", "daily_demand": 1, "price": 2,
        "track_lots": True, "shelf_life_days": 3,
    }).json()
    b["lot_move"] = client.post("/inventory-adjustments", headers=company_b, json={
        "product_id": b["perishable"]["id"], "quantity": 40, "reason_code": "FOUND", "lot_code": "BETA-LOT1",
    }).json()

    # ...and a finished product with a bill of materials (BETA-001 is its component).
    b["finished"] = client.post("/products", headers=company_b, json={
        "product_code": "BETA-FG", "name": "BETA finished", "daily_demand": 5, "price": 50, "product_type": "FINISHED",
    }).json()
    b["bom_line"] = client.post("/boms", headers=company_b, json={
        "parent_product_id": b["finished"]["id"], "component_product_id": b["safe"]["id"], "quantity_per": 2,
    }).json()
    return a, b


LIST_ENDPOINTS = [
    "/products",
    "/suppliers",
    "/inventory-risk",
    "/supplier-risk",
    "/replenishment",
    "/business-intelligence",
    "/purchase-orders",
    "/locations",
    "/inventory-levels",
    "/supplier-products",
    "/supplier-concentration",
    "/fx-rates",
    "/inventory-transactions",
    "/inventory-transactions/export.csv",
    "/transfers",
    "/lots",
    "/lots?in_stock=false",
    "/expiry-risk",
    "/boms",
    "/boms?active_only=true",
    "/billing",
    "/alert-rules",
    "/alerts",
    "/alerts?status=LIVE",
    "/risk-snapshots",
    "/risk-snapshots/summary",
    "/jobs/runs",
    "/forecast-accuracy",
    "/forecast-accuracy/trend",
    "/forecast-models",
    "/api-keys",
    "/webhook-endpoints",
    "/integrations",
    "/integration-types",
    "/v1/integrations",
    "/v1/products",
    "/v1/alerts",
    # 3.1 SSO / SCIM administration (OWNER).
    "/sso/configs",
    "/sso/domains",
    "/sso/scim-tokens",
    "/sso/scim-groups",
    "/sso/enforcement",
    # 3.2 privacy (retention settings: OWNER/ADMIN; deletion status: OWNER).
    "/privacy/settings",
    "/privacy/delete-account",
    # 3.4 supply network map.
    "/network",
    "/network?days=365",
    # 3.5 external risk signals.
    "/external-events",
    "/external-events?active=false",
    "/network/events",
    "/signals/settings",
    "/supplier-risk",
    # 3.6 tariffs and landed cost.
    "/duty-rates",
    "/duty-rates?origin_country=CN",
    "/landed-cost",
    "/v1/duty-rates",
    # 3.7 ESG: emission factors, supplier lanes and the emissions estimate.
    "/emission-factors",
    "/emission-factors?kind=SPEND",
    "/supplier-lanes",
    "/emissions",
    "/emissions?group_by=product",
    "/emissions?group_by=month&period=quarter",
    "/emissions/export.csv",
    "/v1/emission-factors",
    # 3.8 ROI dashboard (the dedicated test is tests/test_roi.py::test_roi_is_isolated_between_companies).
    "/roi/summary",
    "/roi/settings",
    "/roi/report.pdf",
    # 3.9 PO workflow and supplier portal contacts (dedicated test: test_po_workflow_and_supplier_portal_are_isolated).
    "/purchase-orders?status=DRAFT",
    "/purchase-orders/approval-rules",
    "/purchase-orders/approval-settings",
    "/supplier-contacts",
]


def test_forecast_accuracy_is_isolated(client, company_a, company_b, two_companies):
    """B's published forecasts, accuracy, model choices and backtests are invisible and untouchable for A."""

    from datetime import timedelta

    from core import forecast_accuracy as fa
    from database.models import DemandHistory, ProductForecastModel
    from database.session import SessionLocal, utcnow
    from tests.test_forecast_accuracy import company_id, seed_demand

    a, b = two_companies
    a_cid, b_cid = company_id(client, company_a), company_id(client, company_b)
    today = utcnow().date()
    seed_demand(b_cid, b["safe"]["id"], days=60)
    seed_demand(a_cid, a["safe"]["id"], days=60)

    with SessionLocal() as db:
        for cid in (a_cid, b_cid):
            fa.publish(db, cid, today - timedelta(days=7))
            fa.evaluate(db, cid, today)

        db.commit()
        assert db.query(DemandHistory).filter(DemandHistory.company_id == b_cid).count() == 60

    assert client.post("/forecast/backtest", headers=company_b, json={"product_id": b["safe"]["id"], "apply": True}).status_code == 200

    # A sees only its own figures, with no trace of B.
    for path in ("/forecast-accuracy", "/forecast-accuracy/trend", "/forecast-models"):
        assert "BETA" not in client.get(path, headers=company_a).text, path

    own = client.get("/forecast-accuracy", headers=company_a).json()
    assert {w["product_code"] for w in own["worst_products"]} <= {"ALPHA-001", "ALPHA-002"}
    assert client.get("/forecast-models", headers=company_a).json() == []

    # B's ids as product / location filters or backtest targets: 404, nothing stored.
    bp, bl = b["safe"]["id"], b["location"]["id"]
    assert client.get(f"/forecast-accuracy/products/{bp}", headers=company_a).status_code == 404
    assert client.get("/forecast-accuracy", headers=company_a, params={"location_id": bl}).status_code == 404
    assert client.get(f"/forecast-accuracy/products/{a['safe']['id']}", headers=company_a,
                      params={"location_id": bl}).status_code == 404
    assert client.post("/forecast/backtest", headers=company_a, json={"product_id": bp, "apply": True}).status_code == 404
    assert client.post("/forecast/backtest", headers=company_a,
                       json={"product_id": a["safe"]["id"], "location_id": bl}).status_code == 404

    with SessionLocal() as db:
        assert db.query(ProductForecastModel).filter(ProductForecastModel.company_id == a_cid).count() == 0
        assert db.query(ProductForecastModel).filter(ProductForecastModel.company_id == b_cid).count() == 1

    # A company_id in the body is ignored (extra fields never select a tenant).
    refused = client.post("/forecast/backtest", headers=company_a, json={"product_id": bp, "company_id": b_cid})
    assert refused.status_code == 404

    # The assistant only reports the caller's accuracy.
    answer = client.post("/multi-agent", headers=company_a, json={"query": "how accurate are our forecasts?"}).json()["result"]
    assert "BETA" not in json.dumps(answer["results"], default=str)
    other = client.post("/multi-agent", headers=company_a, json={"query": f"forecast accuracy for {b['safe']['product_code']}"}).json()["result"]
    assert "BETA" not in json.dumps(other["results"], default=str) and "BETA" not in other["response"]


def test_alerts_snapshots_and_jobs_are_isolated(client, company_a, company_b, two_companies, monkeypatch):
    """Rules (with webhook URLs), alerts, snapshots and job runs of B are invisible and untouchable for A."""

    from core import notify
    from database.models import JobRun
    from database.session import SessionLocal

    a, b = two_companies
    posts = []
    monkeypatch.setattr(notify.requests, "post", lambda url, **kw: posts.append(url) or type("R", (), {"status_code": 200})())
    monkeypatch.setenv("JOB_API_COOLDOWN_SECONDS", "0")
    slack = "https://hooks.slack.com/services/TBETA/BBETA/betasecret"

    b_rule = client.post("/alert-rules", headers=company_b, json={
        "name": "BETA stockouts", "type": "STOCKOUT_WITHIN_DAYS", "channel": "SLACK", "webhook_url": slack,
    }).json()
    assert client.post("/jobs/run", headers=company_b, json={}).json()["status"] == "SUCCEEDED"
    b_alerts = client.get("/alerts", headers=company_b).json()
    assert b_alerts and all(x["product_code"].startswith("BETA") for x in b_alerts)
    b_alert = b_alerts[0]["id"]
    assert posts == [slack]

    # A runs its own job: only A is processed, and B's webhook is never called.
    a_run = client.post("/jobs/run", headers=company_a, json={}).json()
    assert a_run["status"] == "SUCCEEDED" and a_run["counts"]["products"] == 2
    assert posts == [slack]

    for path in ("/alert-rules", "/alerts", "/risk-snapshots", "/risk-snapshots/summary", "/jobs/runs"):
        text = client.get(path, headers=company_a).text
        assert "BETA" not in text and "betasecret" not in text, path

    assert {r["id"] for r in client.get("/jobs/runs", headers=company_a).json()}.isdisjoint(
        {r["id"] for r in client.get("/jobs/runs", headers=company_b).json()}
    )

    # Another company's rule and alert cannot be read, changed, tested, acknowledged or resolved.
    rid = b_rule["id"]
    assert client.get(f"/alert-rules/{rid}", headers=company_a).status_code == 404
    assert client.patch(f"/alert-rules/{rid}", headers=company_a, json={"is_active": False}).status_code == 404
    assert client.post(f"/alert-rules/{rid}/test", headers=company_a).status_code == 404
    assert client.delete(f"/alert-rules/{rid}", headers=company_a).status_code == 404
    assert client.get(f"/alerts/{b_alert}", headers=company_a).status_code == 404
    assert client.post(f"/alerts/{b_alert}/acknowledge", headers=company_a).status_code == 404
    assert client.post(f"/alerts/{b_alert}/resolve", headers=company_a).status_code == 404

    # Nor used as filters.
    for params in ({"rule_id": rid}, {"product_id": b["risky"]["id"]}, {"location_id": b["location"]["id"]}):
        assert client.get("/alerts", headers=company_a, params=params).status_code == 404
    assert client.get(f"/risk-snapshots/products/{b['risky']['id']}", headers=company_a).status_code == 404
    assert client.get(f"/risk-snapshots/products/{a['risky']['id']}", headers=company_a,
                      params={"location_id": b["location"]["id"]}).status_code == 404
    assert client.get("/risk-snapshots", headers=company_a, params={"location_id": b["location"]["id"]}).status_code == 404

    # B's users are not valid email recipients for A; company_id in the body is ignored.
    b_company = client.get("/auth/me", headers=company_b).json()["company_id"]
    refused = client.post("/alert-rules", headers=company_a, json={
        "name": "x", "type": "PO_OVERDUE", "channel": "EMAIL", "recipients": ["owner@beta.example.com"],
    })
    assert refused.status_code == 422
    mine = client.post("/alert-rules", headers=company_a, json={
        "name": "mine", "type": "PO_OVERDUE", "company_id": b_company,
    })
    assert mine.status_code == 201
    assert mine.json()["id"] not in {r["id"] for r in client.get("/alert-rules", headers=company_b).json()}

    # B's alert and rule are untouched.
    assert client.get(f"/alerts/{b_alert}", headers=company_b).json()["status"] == "OPEN"
    assert client.get(f"/alert-rules/{rid}", headers=company_b).json()["is_active"] is True

    with SessionLocal() as db:
        assert db.query(JobRun).filter(JobRun.company_id == b_company).count() == 1

    # The assistant only reports the caller's alerts.
    answer = client.post("/multi-agent", headers=company_a, json={"query": "what alerts are open?"}).json()["result"]
    assert "BETA" not in json.dumps(answer["results"], default=str)


def test_bills_of_materials_are_isolated(client, company_a, company_b, two_companies):
    a, b = two_companies
    line = b["bom_line"]["id"]
    finished, component = b["finished"]["id"], b["safe"]["id"]
    assert line is not None

    # Another company's line cannot be read, changed or deleted.
    assert client.get(f"/boms/{line}", headers=company_a).status_code == 404
    assert client.patch(f"/boms/{line}", headers=company_a, json={"quantity_per": 9}).status_code == 404
    assert client.delete(f"/boms/{line}", headers=company_a).status_code == 404

    # Nor used as a filter, a tree, or a where-used target.
    assert client.get("/boms", headers=company_a, params={"parent_id": finished}).status_code == 404
    assert client.get("/boms", headers=company_a, params={"component_id": component}).status_code == 404
    assert client.get(f"/products/{finished}/bom", headers=company_a).status_code == 404
    assert client.get(f"/products/{a['safe']['id']}/bom", headers=company_a,
                      params={"location_id": b["location"]["id"]}).status_code == 404
    assert client.get("/boms/where-used", headers=company_a, params={"component_id": component}).status_code == 404
    assert client.get("/boms/where-used", headers=company_a, params={"supplier_id": b["fast"]["id"]}).status_code == 404

    # Lines can only link the caller's own products.
    own = client.post("/products", headers=company_a, json={
        "product_code": "ALPHA-FG", "name": "Alpha finished", "daily_demand": 1, "price": 1, "product_type": "FINISHED",
    }).json()
    for parent, child in ((own["id"], component), (finished, a["safe"]["id"])):
        made = client.post("/boms", headers=company_a, json={
            "parent_product_id": parent, "component_product_id": child, "quantity_per": 1,
        })
        assert made.status_code == 404

    imported = client.post("/boms/bulk", headers=company_a, json={"items": [
        {"parent_code": "BETA-FG", "component_code": "ALPHA-001", "quantity_per": 1},
        {"parent_code": "ALPHA-FG", "component_code": "BETA-001", "quantity_per": 1},
    ]})
    assert imported.status_code == 422
    assert "BETA-FG" in str(imported.json()) and "BETA-001" in str(imported.json())

    # company_id in the body is ignored; A's own line never shows up for B.
    b_company = client.get("/auth/me", headers=company_b).json()["company_id"]
    mine = client.post("/boms", headers=company_a, json={
        "parent_product_id": own["id"], "component_product_id": a["safe"]["id"], "quantity_per": 1,
        "company_id": b_company,
    })
    assert mine.status_code == 201
    assert mine.json()["id"] not in {r["id"] for r in client.get("/boms", headers=company_b).json()}

    # B's BOM never adds dependent demand to A's products, and its line is untouched.
    a_rows = {r["product_code"]: r for r in client.get("/inventory-risk", headers=company_a).json()}
    assert a_rows["ALPHA-001"]["dependent_demand"] == 1
    b_rows = {r["product_code"]: r for r in client.get("/inventory-risk", headers=company_b).json()}
    assert b_rows["BETA-001"]["dependent_demand"] == 10
    assert client.get(f"/boms/{line}", headers=company_b).json()["quantity_per"] == 2

    for query in ("where is BETA-001 used?", "bill of materials for BETA-FG", "which products are affected by BETA Fast?"):
        result = client.post("/multi-agent", headers=company_a, json={"query": query}).json()["result"]
        assert "BETA" not in json.dumps(result["results"], default=str), query


def test_ledger_and_transfers_are_isolated(client, company_a, company_b, two_companies):
    a, b = two_companies
    b_main, b_dc = b["main"]["id"], b["location"]["id"]

    # Company B moves some stock, so it has transfers and ledger rows of its own.
    b_transfer = client.post("/transfers", headers=company_b, json={
        "product_id": b["safe"]["id"], "from_location_id": b_main, "to_location_id": b_dc, "quantity": 3,
    }).json()
    own_main = next(loc for loc in client.get("/locations", headers=company_a).json() if loc["code"] == "MAIN")["id"]

    # Reading another company's transfer, or filtering by its products / locations.
    assert client.get(f"/transfers/{b_transfer['id']}", headers=company_a).status_code == 404

    for params in ({"product_id": b["safe"]["id"]}, {"location_id": b_dc}):
        assert client.get("/inventory-transactions", headers=company_a, params=params).status_code == 404
        assert client.get("/inventory-transactions/export.csv", headers=company_a, params=params).status_code == 404
        assert client.get("/transfers", headers=company_a, params=params).status_code == 404

    # Moving stock of, from or to another company.
    for method, path, body in (
        ("POST", "/inventory-adjustments", {"product_id": b["safe"]["id"], "quantity": 1, "reason_code": "FOUND"}),
        ("POST", "/inventory-adjustments",
         {"product_id": a["safe"]["id"], "location_id": b_dc, "quantity": 1, "reason_code": "FOUND"}),
        ("POST", "/transfers",
         {"product_id": a["safe"]["id"], "from_location_id": own_main, "to_location_id": b_dc, "quantity": 1}),
        ("POST", "/transfers",
         {"product_id": a["safe"]["id"], "from_location_id": b_main, "to_location_id": own_main, "quantity": 1}),
        ("POST", "/transfers",
         {"product_id": b["safe"]["id"], "from_location_id": own_main, "to_location_id": own_main + 0, "quantity": 1}),
    ):
        response = client.request(method, path, headers=company_a, json=body)
        assert response.status_code in (404, 422), f"{path} {body} -> {response.status_code}"
        assert response.status_code != 201

    # Company B's stock and history are untouched; A's export has none of B's rows.
    b_rows = client.get("/inventory-transactions", headers=company_b, params={"reference_type": "TRANSFER_ORDER"}).json()
    assert len(b_rows) == 2

    # Filters by B's user, transfer or rows only ever search A's own ledger.
    b_user = b_rows[0]["created_by"]
    for params in ({"created_by": b_user}, {"reference_type": "TRANSFER_ORDER", "reference_id": b_transfer["id"]}):
        listed = client.get("/inventory-transactions", headers=company_a, params=params)
        assert listed.status_code == 200 and listed.json() == [] and listed.headers["X-Total-Count"] == "0"
        exported = client.get("/inventory-transactions/export.csv", headers=company_a, params=params).text
        assert len(exported.strip().splitlines()) == 1  # header only
    export = client.get("/inventory-transactions/export.csv", headers=company_a).text
    assert "BETA" not in export

    # company_id in the body is ignored: the adjustment lands in A.
    b_company = client.get("/auth/me", headers=company_b).json()["company_id"]
    made = client.post("/inventory-adjustments", headers=company_a, json={
        "product_id": a["safe"]["id"], "quantity": 2, "reason_code": "FOUND", "company_id": b_company,
    })
    assert made.status_code == 201
    assert made.json()["id"] not in {r["id"] for r in client.get("/inventory-transactions", headers=company_b).json()}


def test_lots_are_isolated(client, company_a, company_b, two_companies):
    a, b = two_companies
    b_lot = b["lot_move"]["lot_id"]
    assert b_lot is not None

    # Another company's lot cannot be read, changed, used as a filter or moved.
    assert client.get(f"/lots/{b_lot}", headers=company_a).status_code == 404
    assert client.patch(f"/lots/{b_lot}", headers=company_a, json={"expiry_date": "2030-01-01"}).status_code == 404
    assert client.get("/inventory-transactions", headers=company_a, params={"lot_id": b_lot}).status_code == 404
    assert client.get("/lots", headers=company_a, params={"product_id": b["perishable"]["id"]}).status_code == 404
    assert client.get("/expiry-risk", headers=company_a, params={"location_id": b["location"]["id"]}).status_code == 404
    assert client.post("/lots", headers=company_a, json={
        "product_id": b["perishable"]["id"], "lot_code": "X",
    }).status_code == 404

    # A's own lot with B's lot code is a different lot; B's stays untouched.
    own = client.post("/products", headers=company_a, json={
        "product_code": "ALPHA-PERISH", "name": "Alpha perishable", "daily_demand": 1, "price": 2, "track_lots": True,
    }).json()
    made = client.post("/inventory-adjustments", headers=company_a, json={
        "product_id": own["id"], "quantity": 5, "reason_code": "FOUND", "lot_code": "BETA-LOT1",
        "expiry_date": "2030-01-01",
    })
    assert made.status_code == 201 and made.json()["lot_id"] != b_lot
    b_view = client.get(f"/lots/{b_lot}", headers=company_b).json()
    assert (b_view["on_hand"], b_view["expiry_date"] != "2030-01-01") == (40, True)

    # The assistant only sees the caller's lots.
    answer = client.post("/multi-agent", headers=company_a, json={"query": "what will expire this month?"}).text
    assert "BETA" not in answer


def test_supplier_offers_are_isolated(client, company_a, company_b, two_companies):
    a, b = two_companies
    foreign = b["offer"]["id"]

    assert client.get(f"/supplier-products/{foreign}", headers=company_a).status_code == 404
    assert client.patch(f"/supplier-products/{foreign}", headers=company_a, json={"unit_cost": 0}).status_code == 404
    assert client.delete(f"/supplier-products/{foreign}", headers=company_a).status_code == 404
    assert client.get(f"/supplier-products/{foreign}", headers=company_b).json()["unit_cost"] == 3

    # Offers can only link the caller's own suppliers and products.
    for body in (
        {"supplier_id": b["fast"]["id"], "product_id": a["safe"]["id"]},
        {"supplier_id": a["fast"]["id"], "product_id": b["safe"]["id"]},
    ):
        assert client.post("/supplier-products", headers=company_a, json=body).status_code == 404

    for params in ({"product_id": b["risky"]["id"]}, {"supplier_id": b["fast"]["id"]}):
        assert client.get("/supplier-products", headers=company_a, params=params).status_code == 404

    own = client.get("/supplier-products", headers=company_a).json()
    assert {o["product_id"] for o in own} == {a["safe"]["id"], a["risky"]["id"]}
    assert foreign not in {o["id"] for o in own}


def test_supplier_offer_bulk_cannot_reach_other_company(client, company_a, two_companies):
    response = client.post("/supplier-products/bulk", headers=company_a, json={"items": [
        {"product_code": "BETA-001", "supplier_name": "ALPHA Fast"},
        {"product_code": "ALPHA-001", "supplier_name": "BETA Slow"},
    ]})

    assert response.status_code == 422
    assert "BETA-001" in str(response.json()) and "BETA Slow" in str(response.json())


def test_supplier_offer_company_id_in_body_is_ignored(client, company_a, company_b, two_companies):
    a, _ = two_companies
    b_company = client.get("/auth/me", headers=company_b).json()["company_id"]

    created = client.post(
        "/supplier-products",
        headers=company_a,
        json={"supplier_id": a["slow"]["id"], "product_id": a["safe"]["id"], "company_id": b_company},
    )
    assert created.status_code == 201
    assert created.json()["id"] not in {o["id"] for o in client.get("/supplier-products", headers=company_b).json()}


def test_currency_rates_and_sourcing_settings_are_isolated(client, company_a, company_b, two_companies):
    assert client.get("/settings/currency-rates", headers=company_a).json()["rates"] == []

    client.put("/settings/currency-rates", headers=company_a, json={"rates": [{"currency": "CAD", "rate_to_base": 0.7}]})
    client.put("/settings", headers=company_a, json={"supplier_selection_rule": "CHEAPEST"})

    assert client.get("/settings/currency-rates", headers=company_b).json()["rates"] == [
        {"currency": "EUR", "rate_to_base": Decimal("1.1")}
    ]
    assert client.get("/settings", headers=company_b).json()["supplier_selection_rule"] == "PREFERRED"


def _global_rate(from_currency, to_currency, rate, day="2020-01-01"):
    """A global (operator-loaded) rate, written the way scripts/load_fx_rates.py does."""

    from datetime import date as _date

    from core import fx
    from database.session import SessionLocal

    with SessionLocal() as db:
        _, _, errors = fx.upsert_rates(db, None, allow_global=True, items=[{
            "from_currency": from_currency, "to_currency": to_currency, "rate": rate,
            "effective_date": _date.fromisoformat(day),
        }])
        assert not errors
        db.commit()


def test_fx_rates_are_isolated_and_global_rates_are_read_only(client, company_a, company_b, two_companies):
    _global_rate("EUR", "GBP", "0.85")

    a_rates = client.get("/fx-rates", headers=company_a).json()
    b_rates = client.get("/fx-rates", headers=company_b).json()

    # Company B's EUR->USD rate never shows up for A; the global row shows for both.
    assert {(r["scope"], r["from_currency"], r["to_currency"]) for r in a_rates} == {("global", "EUR", "GBP")}
    assert ("company", "EUR", "USD") in {(r["scope"], r["from_currency"], r["to_currency"]) for r in b_rates}

    b_own = next(r for r in b_rates if r["scope"] == "company")
    global_row = next(r for r in a_rates if r["scope"] == "global")

    # Nobody deletes another company's rate or a global rate.
    assert client.delete(f"/fx-rates/{b_own['id']}", headers=company_a).status_code == 404
    assert client.delete(f"/fx-rates/{global_row['id']}", headers=company_a).status_code == 404
    assert client.delete(f"/fx-rates/{global_row['id']}", headers=company_b).status_code == 404

    # A's lookup cannot use B's EUR->USD rate.
    assert client.get("/fx-rates/lookup", headers=company_a, params={"from_currency": "EUR"}).status_code == 404

    # Bulk writes land in the caller's company only, even with company_id in the body.
    b_company = client.get("/auth/me", headers=company_b).json()["company_id"]
    written = client.post("/fx-rates/bulk", headers=company_a, json={"items": [
        {"from_currency": "EUR", "to_currency": "USD", "rate": "1.2", "effective_date": "2026-01-01",
         "company_id": b_company},
    ]})
    assert written.status_code == 200
    a_lookup = client.get("/fx-rates/lookup", headers=company_a, params={"from_currency": "EUR"}).json()
    assert (a_lookup["rate"], a_lookup["source"]) == (Decimal("1.2"), "company")

    b_lookup = client.get("/fx-rates/lookup", headers=company_b, params={"from_currency": "EUR"}).json()
    assert b_lookup["rate"] == Decimal("1.1")


def test_company_rate_wins_over_global_rate(client, company_a):
    _global_rate("EUR", "USD", "1.05")
    assert client.get("/fx-rates/lookup", headers=company_a, params={"from_currency": "EUR"}).json()["source"] == "global"

    client.post("/fx-rates/bulk", headers=company_a, json={"items": [
        {"from_currency": "EUR", "to_currency": "USD", "rate": "1.1", "effective_date": "2019-06-01"},
    ]})
    lookup = client.get("/fx-rates/lookup", headers=company_a, params={"from_currency": "EUR"}).json()
    assert (lookup["source"], lookup["rate"]) == ("company", Decimal("1.1"))


def test_location_lists_only_contain_own_ids(client, company_a, two_companies):
    _, b = two_companies
    own = client.get("/locations", headers=company_a).json()
    levels = client.get("/inventory-levels", headers=company_a).json()

    assert {loc["id"] for loc in own}.isdisjoint({b["location"]["id"], b["main"]["id"]})
    assert {lv["location_id"] for lv in levels}.isdisjoint({b["location"]["id"], b["main"]["id"]})
    assert {lv["product_id"] for lv in levels}.isdisjoint({b["safe"]["id"], b["risky"]["id"]})


def test_cannot_use_other_company_locations(client, company_a, two_companies):
    a, b = two_companies
    foreign = b["location"]["id"]

    assert client.get(f"/locations/{foreign}", headers=company_a).status_code == 404
    assert client.patch(f"/locations/{foreign}", headers=company_a, json={"name": "x"}).status_code == 404
    assert client.delete(f"/locations/{foreign}", headers=company_a).status_code == 404

    for path in (
        "/inventory-risk",
        "/replenishment",
        "/business-intelligence",
        "/inventory-levels",
        "/purchase-orders",
        f"/products/{a['safe']['id']}/forecast",
        f"/predict-stockout/{a['safe']['id']}",
        f"/products/{a['safe']['id']}/demand-history",
    ):
        response = client.get(path, headers=company_a, params={"location_id": foreign})
        assert response.status_code == 404, path

    own_product = a["safe"]["id"]

    for method, path, body in (
        ("PUT", "/inventory-levels", {"product_id": own_product, "location_id": foreign, "on_hand": 1}),
        ("POST", "/purchase-orders", {"product_id": own_product, "quantity": 1, "location_id": foreign}),
        ("PUT", f"/products/{own_product}/demand-history",
         {"points": [{"date": "2026-01-01", "quantity": 1}], "location_id": foreign}),
        ("POST", "/simulate-scenario", {"product_id": own_product, "location_id": foreign}),
        ("POST", "/find-alternative-suppliers", {"product_id": own_product, "location_id": foreign}),
        ("PUT", "/settings", {"default_location_id": foreign}),
    ):
        response = client.request(method, path, headers=company_a, json=body)
        assert response.status_code == 404, f"{method} {path} -> {response.status_code}"

    cleared = client.delete(
        f"/products/{own_product}/demand-history", headers=company_a, params={"location_id": foreign}
    )
    assert cleared.status_code == 404


def test_company_id_in_body_is_ignored(client, company_a, company_b, two_companies):
    a, b = two_companies
    b_company = client.get("/auth/me", headers=company_b).json()["company_id"]

    created = client.post(
        "/locations",
        headers=company_a,
        json={"code": "SNEAK", "name": "Sneaky", "type": "DC", "company_id": b_company},
    )
    assert created.status_code == 201
    assert "SNEAK" in {loc["code"] for loc in client.get("/locations", headers=company_a).json()}
    assert "SNEAK" not in {loc["code"] for loc in client.get("/locations", headers=company_b).json()}

    level = client.put(
        "/inventory-levels",
        headers=company_a,
        json={"product_id": a["safe"]["id"], "on_hand": 7, "reason_code": "CORRECTION", "company_id": b_company},
    )
    assert level.status_code == 200
    assert a["safe"]["id"] not in {lv["product_id"] for lv in client.get("/inventory-levels", headers=company_b).json()}


@pytest.mark.parametrize(
    "query",
    [
        "stock of BETA-001 at BETA-DC",
        "what should I reorder at BETA-DC?",
        "inventory risk in BETA site",
    ],
)
def test_assistant_cannot_reach_other_company_locations(client, company_a, two_companies, query):
    # Company A gets a second site so location matching is active.
    client.post("/locations", headers=company_a, json={"code": "ALPHA-DC", "name": "ALPHA site", "type": "DC"})

    result = client.post("/multi-agent", headers=company_a, json={"query": query}).json()["result"]

    assert result["location"] is None or not result["location"]["code"].startswith("BETA")
    assert "BETA" not in json.dumps(result["results"], default=str)


def test_cannot_set_stock_for_other_company_product(client, company_a, two_companies):
    a, b = two_companies

    response = client.put(
        "/inventory-levels", headers=company_a, json={"product_id": b["risky"]["id"], "on_hand": 999}
    )
    assert response.status_code == 404

    assert client.get(
        "/inventory-levels", headers=company_a, params={"product_id": b["risky"]["id"]}
    ).status_code == 404


def test_bulk_imports_cannot_reach_other_company_codes(client, company_a, two_companies):
    response = client.post(
        "/inventory-levels/bulk",
        headers=company_a,
        json={"items": [{"product_code": "BETA-001", "location_code": "BETA-DC", "on_hand": 1}]},
    )
    assert response.status_code == 422
    assert "BETA-001" in str(response.json()) and "BETA-DC" in str(response.json())

    demand = client.post(
        "/demand-history/bulk",
        headers=company_a,
        json={"items": [{"product_code": "ALPHA-001", "location_code": "BETA-DC", "date": "2026-01-01", "quantity": 1}]},
    )
    assert demand.status_code == 422

    # Same code in two companies is allowed and stays separate.
    mine = client.post("/locations/bulk", headers=company_a, json={"items": [{"code": "BETA-DC", "name": "mine"}]})
    assert mine.json()["created"] == 1


@pytest.mark.parametrize("path", LIST_ENDPOINTS)
def test_lists_only_contain_own_company(client, company_a, two_companies, path):
    response = client.get(path, headers=company_a)

    assert response.status_code == 200
    assert "BETA" not in response.text


def test_cannot_read_other_company_records(client, company_a, two_companies):
    _, b = two_companies

    product_id = b["risky"]["id"]
    supplier_id = b["slow"]["id"]

    assert client.get(f"/products/{product_id}", headers=company_a).status_code == 404
    assert client.get(f"/suppliers/{supplier_id}", headers=company_a).status_code == 404
    assert client.get(f"/predict-stockout/{product_id}", headers=company_a).status_code == 404
    assert client.get(f"/products/{product_id}/forecast", headers=company_a).status_code == 404
    assert client.get(f"/products/{product_id}/demand-history", headers=company_a).status_code == 404

    assert client.post(
        "/simulate-scenario",
        headers=company_a,
        json={"product_id": product_id, "scenario_type": "baseline"},
    ).status_code == 404

    assert client.post(
        "/find-alternative-suppliers",
        headers=company_a,
        json={"product_id": product_id},
    ).status_code == 404


def test_cannot_modify_other_company_records(client, company_a, two_companies):
    _, b = two_companies

    assert client.patch(
        f"/products/{b['risky']['id']}", headers=company_a, json={"inventory": 0}
    ).status_code == 404

    assert client.delete(f"/suppliers/{b['slow']['id']}", headers=company_a).status_code == 404

    assert client.post(
        "/purchase-orders",
        headers=company_a,
        json={"product_id": b["risky"]["id"], "quantity": 10},
    ).status_code == 404


def test_cannot_attach_other_company_supplier(client, company_a, two_companies):
    _, b = two_companies

    response = client.post(
        "/products",
        headers=company_a,
        json={
            "product_code": "X-1",
            "name": "Sneaky",
            "inventory": 1,
            "daily_demand": 1,
            "price": 1,
            "supplier_id": b["fast"]["id"],
        },
    )

    assert response.status_code == 400


@pytest.mark.parametrize(
    "query",
    [
        "show my inventory",
        "which supplier is risky?",
        "what should I reorder?",
        "what should we do?",
        "When will BETA Gadget run out?",
        "forecast demand",
        "who sells BETA Gadget?",
        "cheapest supplier for BETA-002",
        "which products are single-sourced?",
        "supplier concentration",
        "recent stock movements",
        "show transfers",
        "stock history of BETA-001",
        "what will expire this month?",
        "which lots of BETA-PERISH expire soon?",
        "where is BETA-001 used?",
        "bill of materials for BETA-FG",
        "which products are affected by BETA Slow?",
    ],
)
def test_assistant_only_uses_own_company(client, company_a, two_companies, query):
    response = client.post("/multi-agent", headers=company_a, json={"query": query})

    assert response.status_code == 200
    result = response.json()["result"]

    # The query itself is echoed back, so inspect only the data returned.
    assert "BETA" not in json.dumps(result["results"], default=str)
    assert result["product"] is None or "BETA" not in result["product"]["name"]


def test_same_names_allowed_in_different_companies(client, company_a, company_b):
    payload = {"name": "Shared Name", "lead_time": 2, "reliability": 0.95}

    assert client.post("/suppliers", headers=company_a, json=payload).status_code == 201
    assert client.post("/suppliers", headers=company_b, json=payload).status_code == 201
    assert client.post("/suppliers", headers=company_a, json=payload).status_code == 409


def test_audit_log_records_company(client, company_a, two_companies):
    client.get("/products", headers=company_a)

    logs = client.get("/audit-logs", headers=company_a)

    assert logs.status_code == 200
    paths = [entry["path"] for entry in logs.json()]
    assert "/products" in paths


def test_billing_is_isolated(client, monkeypatch):
    """Another company's subscription is never visible, and its webhooks never change ours."""

    from tests.test_billing import (
        PADDLE_ENV,
        bind_paddle,
        company_id,
        paddle_event,
        post_paddle,
        start_checkout,
        subscription_of,
        use_env,
    )
    from tests.conftest import auth_header, register

    use_env(monkeypatch, PADDLE_ENV)
    a = auth_header(register(client, "Alpha Billing", "owner@alpha-billing.example.com"))
    b = auth_header(register(client, "Beta Billing", "owner@beta-billing.example.com"))
    a_id, b_id = company_id(client, a), company_id(client, b)

    bind_paddle(client, a, monkeypatch)
    b_ref = start_checkout(client, b, monkeypatch)

    # B sees only its own trial, none of A's provider ids.
    b_view = client.get("/billing", headers=b)
    assert b_view.json()["status"] == "trialing" and b_view.json()["has_billing_account"] is False
    assert "sub_01h04vsc0qhwtsbsxh3422wjs4" not in b_view.text and "ctm_" not in b_view.text

    # A's subscription events that name company B are refused, as is B's id with A's subscription.
    for n, event in enumerate((
        paddle_event(event_id="evt_iso1", occurred_at="2026-10-25T00:00:00Z", status="canceled",
                     company_ref=str(b_id)),
        paddle_event(event_id="evt_iso2", subscription_id="sub_other", company_ref=str(b_id),
                     checkout_ref="not-bs-reference", status="paused"),
        paddle_event(event_id="evt_iso3", subscription_id="sub_other2", company_ref=str(a_id), checkout_ref=b_ref,
                     status="paused"),
    )):
        assert post_paddle(client, event).json()["outcome"] == "ignored", n

    assert subscription_of(a_id).status == "active"
    b_sub = subscription_of(b_id)
    assert (b_sub.status, b_sub.provider_subscription_id) == ("trialing", None)

    # B's portal never opens A's billing account.
    assert client.get("/billing/portal", headers=b).status_code == 409


def test_llm_tools_and_streaming_are_isolated(client, company_a, company_b, two_companies, monkeypatch):
    """
    Hosted-LLM tool calls run with the caller's company only: B's codes, names and a
    company_id in the model's arguments never reach B's data, in /multi-agent or the
    /multi-agent/stream endpoint.
    """

    from ai.providers import http
    from tests.test_ai_providers import (
        ANTHROPIC_ENV,
        anthropic_text,
        anthropic_tool,
        events,
        fake_http,
        streamed,
        use_ai,
    )

    b_id = client.get("/auth/me", headers=company_b).json()["company_id"]
    use_ai(monkeypatch, ANTHROPIC_ENV)
    monkeypatch.setattr(http, "_sleep", lambda seconds: None)
    question = "How much BETA-001 do we have and what should I reorder?"
    calls = [
        ("inventory", {"product": "BETA-001", "company_id": b_id}),
        ("bom", {"product": "BETA-FG", "company_id": b_id}),
        ("bom", {"supplier": "BETA Slow"}),
        ("expiry", {"product": "BETA-PERISH"}),
        ("replenishment", {"company_id": b_id}),
        ("sourcing", {"product": "BETA-002", "mode": "cheapest"}),
    ]

    for endpoint in ("/multi-agent", "/multi-agent/stream"):
        answers = [anthropic_tool(name, args, f"toolu_{n}") for n, (name, args) in enumerate(calls[:3])]
        answers.append(anthropic_text("Nothing found for that product."))
        fake = fake_http(monkeypatch, *(answers if endpoint == "/multi-agent" else [streamed(a) for a in answers]))
        response = client.post(endpoint, headers=company_a, json={"query": question})
        assert response.status_code == 200
        result = response.json()["result"] if endpoint == "/multi-agent" else events(response)[-1][1]["result"]

        assert result["provider"] == "anthropic" and len(result["llm"]["tools_used"]) == 3, endpoint
        sent = fake.sent()
        for secret in ("BETA Widget", "BETA Gadget", "BETA finished", "BETA perishable", "BETA-LOT1", "BETA-SKU", "BETA site"):
            assert secret not in sent, (endpoint, secret)
        assert "No product 'BETA-001'" in sent and "No supplier 'BETA Slow'" in sent
        assert "BETA" not in json.dumps(result["results"], default=str)

    fake = fake_http(
        monkeypatch,
        *[anthropic_tool(name, args, f"toolu_{n}") for n, (name, args) in enumerate(calls[3:])],
        anthropic_text("Nothing found."),
    )
    client.post("/multi-agent", headers=company_a, json={"query": question})
    assert "BETA perishable" not in fake.sent() and "BETA-SKU" not in fake.sent()


def test_api_keys_and_webhooks_are_isolated(client, company_a, company_b, two_companies, monkeypatch):
    """A's key never reads B; B's keys, endpoints and deliveries are invisible and untouchable for A."""

    from core import webhooks

    monkeypatch.setenv("API_KEY_PEPPER", "tenant-isolation-pepper-0123456789-abcdef")
    monkeypatch.setattr(webhooks, "_resolve", lambda host, port: ["93.184.216.34"])
    posts = []
    monkeypatch.setattr(webhooks, "_post", lambda address, parts, body, headers: posts.append(parts.hostname) or 200)
    _, b = two_companies

    a_key = client.post("/api-keys", headers=company_a, json={"name": "a", "scopes": ["admin"]}).json()
    b_key = client.post("/api-keys", headers=company_b, json={"name": "b", "scopes": ["read"]}).json()
    b_hook = client.post("/webhook-endpoints", headers=company_b,
                         json={"url": "https://beta.example.com/hook", "events": ["import.completed"]}).json()
    client.post("/webhook-endpoints", headers=company_a,
                json={"url": "https://alpha.example.com/hook", "events": ["import.completed"]})
    a = {"X-API-Key": a_key["key"]}

    for path in ("/v1/products", "/v1/suppliers", "/v1/alerts", "/v1/webhook-endpoints", "/api-keys"):
        response = client.get(path, headers=a if path.startswith("/v1") else company_a)
        assert response.status_code == 200 and "BETA" not in response.text and "beta.example" not in response.text
    assert client.get(f"/v1/products/{b['risky']['id']}", headers=a).status_code == 404
    assert client.get(f"/v1/webhook-endpoints/{b_hook['id']}", headers=a).status_code == 404
    assert client.get(f"/webhook-endpoints/{b_hook['id']}/deliveries", headers=company_a).status_code == 404
    assert client.delete(f"/webhook-endpoints/{b_hook['id']}", headers=company_a).status_code == 404
    assert client.delete(f"/api-keys/{b_key['id']}", headers=company_a).status_code == 404

    # A's import is sent to A's endpoint only.
    client.post("/suppliers/bulk", headers=company_a, json={"items": [{"name": "ALPHA new", "lead_time": 2, "reliability": 0.9}]})
    assert posts == ["alpha.example.com"]


def test_push_purchase_order_is_isolated(client, company_a, company_b, two_companies, monkeypatch):
    """POST /integrations/{id}/push-purchase-order/{po_id}: another company's integration or order is a 404 and nothing is sent or linked."""

    from datetime import date
    from decimal import Decimal

    from cryptography.fernet import Fernet

    from database.models import PurchaseOrder
    from database.session import SessionLocal
    from integrations import http as connector_http
    from tests.test_integrations import company_id

    monkeypatch.setenv("INTEGRATIONS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    sent = []
    monkeypatch.setattr(connector_http, "_resolve", lambda host, port: "93.184.216.34")
    monkeypatch.setattr(connector_http, "_send", lambda *args: sent.append(args) or (500, {}, b""))
    a, b = two_companies

    def integration(headers):
        response = client.post("/integrations", headers=headers, json={
            "type": "business_central", "name": "BC", "credentials": {"client_id": "id", "client_secret": "secret-value"},
            "settings": {"options": {
                "tenant_id": "11111111-1111-1111-1111-111111111111", "environment": "production",
                "company_id": "22222222-2222-2222-2222-222222222222",
            }},
        })
        assert response.status_code == 201, response.text
        return response.json()["id"]

    a_integration, b_integration = integration(company_a), integration(company_b)

    def order(headers, product_id, supplier_id):
        with SessionLocal() as db:
            row = PurchaseOrder(
                company_id=company_id(client, headers), product_id=product_id, supplier_id=supplier_id, quantity=Decimal("5"),
                order_date=date.today(), expected_date=date.today(), status="SENT",
            )
            db.add(row)
            db.commit()
            return row.id

    a_order = order(company_a, a["safe"]["id"], a["fast"]["id"])
    b_order = order(company_b, b["safe"]["id"], b["fast"]["id"])

    assert client.post(f"/integrations/{a_integration}/push-purchase-order/{b_order}", headers=company_a).status_code == 404
    assert client.post(f"/integrations/{b_integration}/push-purchase-order/{a_order}", headers=company_a).status_code == 404
    assert client.post(f"/integrations/{b_integration}/push-purchase-order/{b_order}", headers=company_a).status_code == 404
    assert client.post(f"/integrations/{a_integration}/push-purchase-order/{a_order}", headers=company_b).status_code == 404
    assert sent == []

    with SessionLocal() as db:
        assert all(row.external_id is None and row.source is None for row in db.query(PurchaseOrder))


def test_shopify_install_and_webhooks_are_isolated(client, company_a, company_b, monkeypatch):
    """
    Shop A's webhooks, install state and callback never touch company B: the company comes from the integration
    the shop domain maps to, never from the request; another company's integration id is a 404.
    """

    from decimal import Decimal

    from database.models import DemandHistory, InventoryLevel, Product, ShopifyEvent
    from database.session import SessionLocal
    from tests import test_integration_shopify as sh
    from tests.test_integrations import company_id, sync

    sh.configure(monkeypatch)
    fake = sh.install_fake(monkeypatch).fake
    cid_a, cid_b = company_id(client, company_a), company_id(client, company_b)
    a = sh.make(client, company_a, name="Shop A", shop_domain=sh.SHOP)
    b = sh.make(client, company_b, name="Shop B", shop_domain=sh.OTHER_SHOP)
    sync(client, company_a, a["id"])
    sync(client, company_b, b["id"])

    def stock(cid):
        with SessionLocal() as db:
            return sorted(
                Decimal(level.on_hand) for level, p in db.query(InventoryLevel, Product)
                .join(Product, Product.id == InventoryLevel.product_id)
                .filter(InventoryLevel.company_id == cid, Product.product_code == "TSHIRT-S")
            )

    def demand(cid):
        with SessionLocal() as db:
            return sorted(Decimal(r.quantity) for r in db.query(DemandHistory).filter(DemandHistory.company_id == cid))

    assert stock(cid_a) and stock(cid_b)
    inventory_b, demand_b = stock(cid_b), demand(cid_b)

    # A's inventory webhook changes A only.
    assert sh.webhook(client, "inventory_levels/update", sh.load_json("webhook_inventory_levels_update.json"), shop_domain=sh.SHOP).json()["outcome"] == "applied"
    assert stock(cid_a) != inventory_b and stock(cid_b) == inventory_b

    # A's order webhook re-adds A's day only (B's totals are poisoned first: any write to them would show).
    with SessionLocal() as db:
        db.query(DemandHistory).filter(DemandHistory.company_id == cid_b).update({DemandHistory.quantity: Decimal(99)})
        db.commit()

    assert sh.webhook(client, "orders/updated", sh.load_json("webhook_orders_updated.json"), webhook_id="iso-1").json()["outcome"] == "queued"
    assert demand(cid_b) == [Decimal(99)] * len(demand_b)
    assert {c[1] for c in fake.calls if b"orders(first" in (c[5] or b"")} == {sh.SHOP}  # B's shop was never queried

    with SessionLocal() as db:
        assert db.query(ShopifyEvent).filter_by(integration_id=a["id"], kind="WEBHOOK").count() == 2
        assert db.query(ShopifyEvent).filter_by(integration_id=b["id"], kind="WEBHOOK").count() == 0

    # Install and callback: another company's integration is a 404, and a state is bound to its own company and shop.
    assert client.post(f"/integrations/{b['id']}/shopify/install", headers=company_a).status_code == 404
    assert client.post(f"/integrations/{a['id']}/shopify/install", headers=company_b).status_code == 404
    _, query = sh.start_install(client, company_a, a["id"])
    assert sh.callback(client, query["state"], shop_domain=sh.OTHER_SHOP)[1] == {"shopify": ["invalid_request"]}
    assert sh.decrypted(b["id"]) == {"access_token": sh.TOKEN}

    # B's shop domain cannot be used to reach A's integration (and the reverse): each shop maps to its own company only.
    # 3.12: app/uninstalled must name its shop in the signed body (as Shopify sends it).
    assert sh.webhook(client, "app/uninstalled", {"myshopify_domain": sh.OTHER_SHOP}, shop_domain=sh.OTHER_SHOP,
                      webhook_id="iso-2").json()["outcome"] == "disconnected"

    with SessionLocal() as db:
        from database.models import Integration

        assert db.get(Integration, a["id"]).status == "ACTIVE" and db.get(Integration, a["id"]).credentials_encrypted is not None
        assert db.get(Integration, b["id"]).status == "PAUSED" and db.get(Integration, b["id"]).credentials_encrypted is None


def test_sso_domains_configs_and_scim_are_isolated(client, company_a, company_b, monkeypatch):
    """
    3.1: B's IdP configs, domains, SCIM tokens and groups are invisible and untouchable for A (404), A's lists never
    show them, and B's SCIM token only ever sees B's users.
    """

    from cryptography.fernet import Fernet

    from core import sso

    monkeypatch.setenv("SSO_ENCRYPTION_KEY", Fernet.generate_key().decode())
    txt = {}
    monkeypatch.setattr(sso, "_resolve_txt", lambda name: txt.get(name, []))

    b_config = client.post("/sso/configs", headers=company_b, json={
        "protocol": "OIDC", "name": "BETA IdP", "issuer": "https://login.beta-idp.test", "client_id": "BETA-client",
        "client_secret": "BETA-secret",
    }).json()
    b_domain = client.post("/sso/domains", headers=company_b, json={"domain": "beta.example.com"}).json()
    txt[b_domain["txt_record_name"]] = [b_domain["txt_record_value"]]
    assert client.post(f"/sso/domains/{b_domain['id']}/verify", headers=company_b).json()["verified"] is True
    b_token = client.post("/sso/scim-tokens", headers=company_b, json={"name": "BETA token"}).json()
    b_scim = {"Authorization": f"Bearer {b_token['token']}"}
    b_user = client.post("/scim/v2/Users", headers=b_scim, json={"userName": "BETA.person@beta.example.com"}).json()
    b_group = client.post("/scim/v2/Groups", headers=b_scim, json={"displayName": "BETA group", "members": [{"value": b_user["id"]}]}).json()

    for path in ("/sso/configs", "/sso/domains", "/sso/scim-tokens", "/sso/scim-groups", "/sso/enforcement"):
        response = client.get(path, headers=company_a)
        assert response.status_code == 200 and "BETA" not in response.text and "beta" not in response.text

    assert client.get(f"/sso/configs/{b_config['id']}", headers=company_a).status_code == 404
    assert client.patch(f"/sso/configs/{b_config['id']}", headers=company_a, json={"is_active": False}).status_code == 404
    assert client.delete(f"/sso/configs/{b_config['id']}", headers=company_a).status_code == 404
    assert client.post(f"/sso/domains/{b_domain['id']}/verify", headers=company_a).status_code == 404
    assert client.delete(f"/sso/domains/{b_domain['id']}", headers=company_a).status_code == 404
    assert client.delete(f"/sso/scim-tokens/{b_token['id']}", headers=company_a).status_code == 404
    assert client.patch(f"/sso/scim-groups/{b_group['id']}", headers=company_a, json={"role": "ADMIN"}).status_code == 404

    # company_id in a body is ignored: the config is created for the caller's company.
    mine = client.post("/sso/configs", headers=company_a, json={
        "protocol": "OIDC", "name": "Alpha IdP", "issuer": "https://login.alpha-idp.test", "client_id": "a",
        "company_id": b_config["id"],
    })
    assert mine.status_code == 201 and len(client.get("/sso/configs", headers=company_b).json()) == 1

    # B's SCIM token lists only B's users.
    users = client.get("/scim/v2/Users", headers=b_scim).json()
    assert {r["userName"] for r in users["Resources"]} == {"owner@beta.example.com", "beta.person@beta.example.com"}
    assert client.get("/sso/configs", headers=company_b).json()[0]["name"] == "BETA IdP"


def test_privacy_export_settings_and_deletion_are_isolated(client, company_a, company_b, two_companies):
    """
    3.2: A's export holds only A's rows; A's retention settings and a pending deletion of A never touch B, and
    company_id in a body is ignored.
    """

    import io
    import zipfile

    response = client.post("/privacy/export", headers=company_a)
    assert response.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    blob = b"".join(archive.read(name) for name in archive.namelist())
    assert b"BETA" not in blob and b"Beta Imports" not in blob and b"owner@beta" not in blob

    assert client.put("/privacy/settings", headers=company_a, json={"alert_retention_days": 90, "company_id": 2}).status_code == 200
    assert client.get("/privacy/settings", headers=company_b).json()["alert_retention_days"] is None

    deletion = client.post("/privacy/delete-account", headers=company_a, json={
        "password": "Str0ngPassword!", "confirmation": "DELETE Alpha Traders", "company_id": 2,
    })
    assert deletion.status_code == 202
    assert client.get("/privacy/delete-account", headers=company_b).json()["pending"] is False
    assert client.get("/products", headers=company_b).status_code == 200
    # B cannot cancel A's deletion (it cancels only its own, which is not pending).
    assert client.post("/privacy/delete-account/cancel", headers=company_b).status_code == 409
    assert client.get("/privacy/delete-account", headers=company_a).json()["pending"] is True


def test_network_map_is_isolated(client, company_a, company_b, two_companies):
    """
    3.4: A's map, node details, disruption runs and geocoding never touch B's suppliers, locations or orders;
    another company's node id is a 404 and a company_id in the body is ignored.
    """

    from datetime import date

    from database.models import PurchaseOrder, Supplier
    from database.session import SessionLocal

    a, b = two_companies
    b_company = client.get("/auth/me", headers=company_b).json()["company_id"]
    client.patch(f"/suppliers/{b['fast']['id']}", headers=company_b, json={"latitude": 10, "longitude": 20})

    with SessionLocal() as db:
        db.add(PurchaseOrder(
            company_id=b_company, product_id=b["safe"]["id"], supplier_id=b["fast"]["id"], location_id=b["location"]["id"],
            quantity=Decimal("9"), order_date=date.today(), expected_date=date.today(), status="SENT",
        ))
        db.commit()

    # A's map has none of it, whatever the window.
    for params in ({}, {"days": 365}):
        mine = client.get("/network", headers=company_a, params=params)
        assert mine.status_code == 200 and "BETA" not in mine.text and "Beta" not in mine.text
        assert {n["ref_id"] for n in mine.json()["nodes"] if n["type"] == "supplier"} == {a["fast"]["id"], a["slow"]["id"]}

    # B's own map is intact.
    theirs = client.get("/network", headers=company_b).json()
    assert any(n["name"] == "BETA Fast" and n["latitude"] == 10 for n in theirs["nodes"])
    assert any(e["kind"] == "lane" and e["quantity"] == 9 for e in theirs["edges"])

    # Node details and disruption: another company's id is a 404 and nothing is simulated.
    for kind, ref in (
        ("supplier", b["fast"]["id"]), ("supplier", b["slow"]["id"]), ("location", b["location"]["id"]), ("location", b["main"]["id"]),
    ):
        assert client.get(f"/network/nodes/{kind}/{ref}", headers=company_a).status_code == 404, (kind, ref)
        assert client.post("/network/disruption", headers=company_a, json={
            "node_type": kind, "node_id": ref, "days": 5,
        }).status_code == 404, (kind, ref)

    # Own node, with B's company id in the body: ignored, A's data only.
    own = client.post("/network/disruption", headers=company_a, json={
        "node_type": "supplier", "node_id": a["slow"]["id"], "days": 5, "monte_carlo_runs": 0, "company_id": b_company,
    })
    assert own.status_code == 200 and "BETA" not in own.text
    assert all(p["product_code"].startswith("ALPHA") for p in own.json()["products"])

    # Geocoding refuses B's ids (a provider is plugged in so the request gets as far as them).
    from core import geocoding

    geocoding.register_provider("fakeiso", lambda: type("P", (), {"name": "fakeiso", "geocode": lambda self, q, c=None: (1.0, 2.0)})())
    import os

    os.environ["GEOCODER"] = "fakeiso"
    geocoding.reset()

    try:
        assert client.post("/network/geocode", headers=company_a, json={"supplier_ids": [b["slow"]["id"]]}).status_code == 404
        assert client.post("/network/geocode", headers=company_a, json={"location_ids": [b["location"]["id"]]}).status_code == 404
    finally:
        del os.environ["GEOCODER"]
        geocoding.reset()

    with SessionLocal() as db:
        assert db.get(Supplier, b["slow"]["id"]).latitude is None


def test_external_signals_are_isolated(client, company_a, company_b, two_companies):
    """3.5: A never sees B's matched events, news items, settings or alerts, and B's event ids are 404 for A (details in test_signals.py)."""

    from datetime import timedelta

    from database.models import ExternalEvent, SignalMatch
    from database.session import SessionLocal, utcnow

    a, b = two_companies
    b_company = client.get("/auth/me", headers=company_b).json()["company_id"]

    with SessionLocal() as db:
        news = ExternalEvent(
            company_id=b_company, provider="rss", external_id="n1", type="NEWS", severity="WARNING", title="BETA Fast strike",
            starts_at=utcnow() - timedelta(hours=1), ends_at=utcnow() + timedelta(days=1), fetched_at=utcnow(),
        )
        public = ExternalEvent(
            provider="gdacs", external_id="FL9", type="DISASTER", severity="CRITICAL", title="Red flood", latitude=1.0,
            longitude=2.0, radius_km=10.0, starts_at=utcnow() - timedelta(hours=1), ends_at=utcnow() + timedelta(days=1),
            fetched_at=utcnow(),
        )
        db.add_all([news, public])
        db.flush()
        db.add_all([
            SignalMatch(company_id=b_company, event_id=news.id, supplier_id=b["fast"]["id"], match_kind="NAME"),
            SignalMatch(company_id=b_company, event_id=public.id, supplier_id=b["slow"]["id"], match_kind="RADIUS", distance_km=3.0),
        ])
        db.commit()
        news_id, public_id = news.id, public.id

    assert client.get("/external-events", headers=company_a, params={"active": False}).json() == []
    assert client.get("/network/events", headers=company_a).json() == []
    assert client.get(f"/external-events/{news_id}", headers=company_a).status_code == 404
    assert client.get(f"/external-events/{public_id}", headers=company_a).status_code == 404
    assert all(r["external_risk_score"] == 0 for r in client.get("/supplier-risk", headers=company_a).json())
    assert client.get(f"/external-events/{news_id}", headers=company_b).status_code == 200
    assert client.get(f"/external-events/{public_id}", headers=company_b).status_code == 200
    assert {r["supplier_id"]: r["external_risk_score"] > 0 for r in client.get("/supplier-risk", headers=company_b).json()} == {
        b["fast"]["id"]: True, b["slow"]["id"]: True,
    }
    assert "BETA" not in client.get("/network", headers=company_a).text


def test_tariffs_and_landed_cost_are_isolated(client, company_a, company_b, two_companies):
    """3.6: A never sees B's duty rates, landed costs or tariff scenarios, and B's ids are 404 for A."""

    a, b = two_companies
    rule = {"hs_code_prefix": "8501", "origin_country": "CN", "destination_country": "US", "rate_percent": 50}
    b_rule = client.post("/duty-rates", headers=company_b, json=rule)
    assert b_rule.status_code == 201
    client.put("/settings", headers=company_b, json={"default_destination_country": "US"})
    client.patch(f"/products/{b['risky']['id']}", headers=company_b, json={"country_of_origin": "CN", "hs_code": "8501.10", "unit_cost": 5})
    client.patch(f"/supplier-products/{b['offer']['id']}", headers=company_b, json={"freight_per_unit": 9})
    rule_id = b_rule.json()["id"]

    # B's duty rate drives B's landed cost and scenario...
    assert client.get("/landed-cost", headers=company_b, params={"product_id": b["risky"]["id"]}).json()[0]["duty_rate_percent"] == 50
    own = client.post("/tariff-scenarios/simulate", headers=company_b, json={"origin_country": "CN", "rate_multiplier": 2})
    assert own.status_code == 200 and own.json()["summary"]["skus_affected"] == 1

    # ...but is invisible and untouchable for A.
    assert client.get("/duty-rates", headers=company_a).json() == []
    assert client.get(f"/duty-rates/{rule_id}", headers=company_a).status_code == 404
    assert client.patch(f"/duty-rates/{rule_id}", headers=company_a, json={"rate_percent": 1}).status_code == 404
    assert client.delete(f"/duty-rates/{rule_id}", headers=company_a).status_code == 404
    assert client.get(f"/duty-rates/{rule_id}", headers=company_b).json()["rate_percent"] == 50

    for params in ({"product_id": b["risky"]["id"]}, {"supplier_id": b["fast"]["id"]}, {"location_id": b["location"]["id"]}):
        assert client.get("/landed-cost", headers=company_a, params=params).status_code == 404, params

    assert "BETA" not in client.get("/landed-cost", headers=company_a).text
    assert client.post("/tariff-scenarios/simulate", headers=company_a, json={
        "origin_country": "CN", "rate_multiplier": 2, "location_id": b["location"]["id"]}).status_code == 404
    mine = client.post("/tariff-scenarios/simulate", headers=company_a, json={"origin_country": "CN", "increase_percent_points": 50})
    assert mine.json()["rows"] == [] and "BETA" not in mine.text

    # A company_id in the body is ignored; the rate belongs to the caller.
    created = client.post("/duty-rates", headers=company_a, json={**rule, "company_id": 999999})
    assert created.status_code == 201
    assert [r["id"] for r in client.get("/duty-rates", headers=company_a).json()] == [created.json()["id"]]
    assert [r["id"] for r in client.get("/duty-rates", headers=company_b).json()] == [rule_id]

    # A's bulk import of the same key does not touch B's rate.
    bulk = client.post("/duty-rates/bulk", headers=company_a, json={"items": [{**rule, "rate_percent": 1}]})
    assert bulk.json() == {"created": 0, "updated": 1, "errors": []}
    assert client.get(f"/duty-rates/{rule_id}", headers=company_b).json()["rate_percent"] == 50

    # The assistant answers from the caller's own data only.
    for headers, expect_beta in ((company_a, False), (company_b, True)):
        result = client.post("/multi-agent", headers=headers, json={"query": "what if tariffs on China rise by 25%?"}).json()["result"]
        assert result["intent"] == "tariff"
        assert ("BETA-002" in json.dumps(result["results"], default=str)) is expect_beta


def test_emissions_factors_lanes_and_estimates_are_isolated(client, company_a, company_b, two_companies):
    """3.7: A never sees B's emission factors, lanes or emissions estimate, and B's ids are 404 for A."""

    a, b = two_companies
    client.patch(f"/products/{b['risky']['id']}", headers=company_b, json={"category": "Gadgets", "weight_kg": 1})
    spend = client.post("/emission-factors", headers=company_b, json={"kind": "SPEND", "category": "Gadgets", "currency": "USD", "value": 2})
    transport = client.post("/emission-factors", headers=company_b, json={"kind": "TRANSPORT", "mode": "ROAD", "value": "0.1"})
    lane = client.post("/supplier-lanes", headers=company_b, json={
        "supplier_id": b["slow"]["id"], "location_id": b["location"]["id"], "mode": "ROAD", "distance_km": 100})
    assert (spend.status_code, transport.status_code, lane.status_code) == (201, 201, 201)
    assert client.post("/purchase-orders", headers=company_b, json={
        "product_id": b["risky"]["id"], "supplier_id": b["slow"]["id"], "location_id": b["location"]["id"], "quantity": 10,
        "unit_cost": 5, "currency": "USD"}).status_code == 201

    # B's data drives B's estimate...
    mine = client.get("/emissions", headers=company_b).json()
    assert mine["totals"]["total_tco2e"] > 0 and [r["name"] for r in mine["rows"]] == ["BETA Slow"]
    assert "BETA Slow" in client.get("/emissions/export.csv", headers=company_b).text

    # ...and is invisible and untouchable for A.
    for path in ("/emission-factors", "/supplier-lanes"):
        assert client.get(path, headers=company_a).json() == []

    for path in ("/emissions", "/emissions?group_by=product", "/emissions/export.csv"):
        text = client.get(path, headers=company_a).text
        assert "BETA" not in text and "Gadgets" not in text, path

    a_totals = client.get("/emissions", headers=company_a).json()
    assert a_totals["rows"] == [] and a_totals["totals"]["total_tco2e"] == 0 and a_totals["factors_defined"] == 0

    factor_id, lane_id = spend.json()["id"], lane.json()["id"]
    assert client.get(f"/emission-factors/{factor_id}", headers=company_a).status_code == 404
    assert client.patch(f"/emission-factors/{factor_id}", headers=company_a, json={"value": 9}).status_code == 404
    assert client.delete(f"/emission-factors/{factor_id}", headers=company_a).status_code == 404
    assert client.get(f"/supplier-lanes/{lane_id}", headers=company_a).status_code == 404
    assert client.patch(f"/supplier-lanes/{lane_id}", headers=company_a, json={"mode": "AIR"}).status_code == 404
    assert client.delete(f"/supplier-lanes/{lane_id}", headers=company_a).status_code == 404
    assert client.get(f"/emission-factors/{factor_id}", headers=company_b).json()["value"] == 2

    # A cannot point a lane at B's supplier or location, by id, name or code.
    own_location = next(loc for loc in client.get("/locations", headers=company_a).json() if loc["code"] == "MAIN")
    assert client.post("/supplier-lanes", headers=company_a, json={
        "supplier_id": b["slow"]["id"], "location_id": own_location["id"], "mode": "ROAD"}).status_code == 404
    assert client.post("/supplier-lanes", headers=company_a, json={
        "supplier_id": a["slow"]["id"], "location_id": b["location"]["id"], "mode": "ROAD"}).status_code == 404
    bulk = client.post("/supplier-lanes/bulk", headers=company_a, json={"items": [
        {"supplier_name": "BETA Slow", "location_code": "MAIN", "mode": "ROAD"},
        {"supplier_name": a["slow"]["name"], "location_code": "BETA-DC", "mode": "ROAD"},
    ]})
    assert bulk.status_code == 422 and len(bulk.json()["detail"]["errors"]) == 2
    assert client.get("/supplier-lanes", headers=company_a).json() == []

    # A company_id in the body is ignored; the same factor in A's table is A's own, B's is unchanged.
    created = client.post("/emission-factors", headers=company_a, json={
        "kind": "SPEND", "category": "Gadgets", "currency": "USD", "value": 7, "company_id": 999999})
    assert created.status_code == 201
    assert [f["id"] for f in client.get("/emission-factors", headers=company_a).json()] == [created.json()["id"]]
    bulk = client.post("/emission-factors/bulk", headers=company_a, json={"items": [
        {"kind": "SPEND", "category": "Gadgets", "currency": "USD", "value": 8}]})
    assert bulk.json() == {"created": 0, "updated": 1, "errors": []}
    assert client.get(f"/emission-factors/{factor_id}", headers=company_b).json()["value"] == 2

    # Switch options and the assistant use the caller's own data only.
    assert client.get(f"/emissions/products/{b['risky']['id']}/switch-options", headers=company_a).status_code == 404
    assert client.get(f"/emissions/products/{a['risky']['id']}/switch-options", headers=company_a, params={"location_id": b["location"]["id"]}).status_code == 404
    assert client.get(f"/emissions/products/{b['risky']['id']}/switch-options", headers=company_b).status_code == 200

    for headers, expect_beta in ((company_a, False), (company_b, True)):
        result = client.post("/multi-agent", headers=headers, json={"query": "what are our biggest emission sources?"}).json()["result"]
        assert result["intent"] == "emissions"
        assert ("BETA Slow" in json.dumps(result["results"], default=str)) is expect_beta


def test_po_workflow_and_supplier_portal_are_isolated(client, company_a, company_b, two_companies):
    """3.9: another company's orders, history, PDF, approval rules and portal contacts are 404; portal tokens too."""

    from core import supplier_portal
    from database.session import SessionLocal

    a, b = two_companies
    body = {"product_id": b["safe"]["id"], "quantity": 3, "unit_cost": 2, "currency": "USD"}
    b_draft = client.post("/purchase-orders", headers=company_b, json={**body, "draft": True}).json()
    b_sent = client.post("/purchase-orders", headers=company_b, json=body).json()
    a_sent = client.post("/purchase-orders", headers=company_a, json={**body, "product_id": a["safe"]["id"]}).json()
    rule = client.post("/purchase-orders/approval-rules", headers=company_b, json={"min_amount": 99999, "required_role": "OWNER"}).json()

    with SessionLocal() as db:
        b_company = client.get("/auth/me", headers=company_b).json()["company_id"]
        a_company = client.get("/auth/me", headers=company_a).json()["company_id"]
        b_contact, b_token = supplier_portal.invite(db, b_company, None, b["fast"]["id"], "rep@beta-fast.example.com")
        a_contact, a_token = supplier_portal.invite(db, a_company, None, a["fast"]["id"], "rep@alpha-fast.example.com")
        db.commit()
        b_contact_id, a_contact_id = b_contact.id, a_contact.id

    for oid in (b_draft["id"], b_sent["id"]):
        assert client.get(f"/purchase-orders/{oid}", headers=company_a).status_code == 404
        assert client.get(f"/purchase-orders/{oid}/events", headers=company_a).status_code == 404
        assert client.get(f"/purchase-orders/{oid}/pdf", headers=company_a).status_code == 404
        assert client.patch(f"/purchase-orders/{oid}", headers=company_a, json={"status": "CANCELLED"}).status_code == 404

        for name, payload in (("submit", {}), ("approve", {}), ("reject", {}), ("send", {}), ("receive", {}),
                              ("close", {}), ("cancel", {}), ("proposal/accept", {}), ("proposal/reject", {}),
                              ("confirm", {"confirmed_date": "2030-01-01"}), ("eta", {"eta": "2030-01-01"})):
            assert client.post(f"/purchase-orders/{oid}/{name}", headers=company_a, json=payload).status_code == 404, name

    assert client.patch(f"/purchase-orders/approval-rules/{rule['id']}", headers=company_a, json={"is_active": False}).status_code == 404
    assert client.delete(f"/purchase-orders/approval-rules/{rule['id']}", headers=company_a).status_code == 404
    assert client.post("/purchase-orders/from-recommendations", headers=company_a, json={"product_ids": [b["risky"]["id"]]}).status_code == 404
    assert client.post("/supplier-contacts", headers=company_a, json={"supplier_id": b["fast"]["id"], "email": "x@y.example.com"}).status_code == 404

    for method, path in (("PATCH", ""), ("POST", "/resend"), ("POST", "/deactivate"), ("DELETE", "")):
        assert client.request(method, f"/supplier-contacts/{b_contact_id}{path}", headers=company_a, json={}).status_code == 404

    assert "beta-fast" not in client.get("/supplier-contacts", headers=company_a).text

    # Portal: each contact sees only its own company's orders for its own supplier.
    b_portal = {"Authorization": "Bearer " + client.post("/portal/auth/accept-invite", json={"token": b_token, "password": "Supplier-Pass-123"}).json()["access_token"]}
    a_portal = {"Authorization": "Bearer " + client.post("/portal/auth/accept-invite", json={"token": a_token, "password": "Supplier-Pass-123"}).json()["access_token"]}
    assert [o["id"] for o in client.get("/portal/purchase-orders", headers=b_portal).json()] == [b_sent["id"]]
    assert [o["id"] for o in client.get("/portal/purchase-orders", headers=a_portal).json()] == [a_sent["id"]]
    assert client.get(f"/portal/purchase-orders/{a_sent['id']}", headers=b_portal).status_code == 404
    assert client.post(f"/portal/purchase-orders/{b_sent['id']}/confirm", headers=a_portal, json={"confirmed_date": "2030-01-01"}).status_code == 404
    assert client.get(f"/portal/purchase-orders/{b_draft['id']}", headers=b_portal).status_code == 404  # drafts never
    assert "BETA" not in client.get("/portal/purchase-orders", headers=a_portal).text
    assert a_contact_id != b_contact_id


def test_saved_scenarios_are_isolated(client, company_a, company_b, two_companies):
    """3.10: another company's scenarios (private or shared), results, exports, runs and assistant answers do not exist."""

    a, b = two_companies
    body = {"name": "Beta plan", "scope": "NETWORK", "kind": "SIMULATION", "visibility": "COMPANY",
            "parameters": {"monte_carlo_runs": 5, "use_forecast": False}}
    b_shared = client.post("/scenarios", headers=company_b, json=body)
    assert b_shared.status_code == 201, b_shared.text
    b_shared = b_shared.json()
    b_private = client.post("/scenarios", headers=company_b, json={**body, "name": "Beta private", "visibility": "PRIVATE"}).json()
    a_own = client.post("/scenarios", headers=company_a, json={**body, "name": "Alpha plan"}).json()

    for sid in (b_shared["id"], b_private["id"]):
        assert client.get(f"/scenarios/{sid}", headers=company_a).status_code == 404
        assert client.get(f"/scenarios/{sid}/export.pdf", headers=company_a).status_code == 404
        assert client.get(f"/scenarios/{sid}/export.xlsx", headers=company_a).status_code == 404
        assert client.patch(f"/scenarios/{sid}", headers=company_a, json={"name": "mine now"}).status_code == 404
        assert client.post(f"/scenarios/{sid}/run", headers=company_a).status_code == 404
        assert client.post(f"/scenarios/{sid}/cancel", headers=company_a).status_code == 404
        assert client.delete(f"/scenarios/{sid}", headers=company_a).status_code == 404
        assert client.get(f"/scenarios/compare?ids={a_own['id']},{sid}", headers=company_a).status_code == 404

    listed = client.get("/scenarios", headers=company_a)
    assert [s["id"] for s in listed.json()] == [a_own["id"]] and "Beta" not in listed.text

    # Another company's product / supplier / location cannot be the scope; company_id in the body is rejected.
    for scope, key, value in (("PRODUCT", "product_id", b["safe"]["id"]), ("SUPPLIER", "supplier_id", b["fast"]["id"]),
                              ("LOCATION", "location_id", b["location"]["id"])):
        response = client.post("/scenarios", headers=company_a, json={**body, "scope": scope, key: value})
        assert response.status_code == 404, (scope, response.text)

    assert client.post("/scenarios", headers=company_a, json={**body, "company_id": 1}).status_code == 422

    # Untouched, and the assistant neither runs, summarises nor lists them for A.
    assert client.get(f"/scenarios/{b_shared['id']}", headers=company_b).json()["status"] == "SUCCEEDED"

    for query in ("summarise scenario Beta plan", "run scenario Beta private", "compare scenarios Alpha plan and Beta plan"):
        result = client.post("/multi-agent", headers=company_a, json={"query": query}).json()["result"]
        assert "Beta" not in result["response"].replace("Beta Imports", ""), query


def test_email_verification_is_isolated(client, monkeypatch):
    """3.12: one owner's confirmation link or resend never confirms, signs in or changes another company's owner."""

    import re

    from core import notify
    from database.models import User
    from database.session import SessionLocal
    from tests.conftest import PASSWORD

    monkeypatch.setenv("REQUIRE_EMAIL_VERIFICATION", "true")
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setenv("SMTP_FROM", "noreply@beacontwin.test")
    sent = []
    monkeypatch.setattr(notify, "send_email", lambda recipients, message, attachments=(): sent.append(message.text()))

    for company, email in (("Alpha Traders", "owner@alpha.example.com"), ("Beta Imports", "owner@beta.example.com")):
        body = {"company_name": company, "email": email, "password": PASSWORD, "accept_terms": True, "company_id": 1}
        assert client.post("/auth/register", json=body).status_code == 202

    alpha_token = re.search(r"verify-email\?token=([A-Za-z0-9_-]+)", sent[0]).group(1)

    def beta():
        with SessionLocal() as db:
            return db.query(User).filter(User.email == "owner@beta.example.com").one()

    beta_hash = beta().email_verification_token_hash
    verified = client.post("/auth/verify-email", json={"token": alpha_token, "company_id": beta().company_id})
    assert verified.status_code == 200
    assert verified.json()["user"]["email"] == "owner@alpha.example.com"
    assert verified.json()["user"]["company_id"] != beta().company_id

    # Beta is still pending, with its own link, and cannot sign in.
    assert beta().email_verified_at is None and beta().email_verification_token_hash == beta_hash
    assert client.post("/auth/login", json={"email": "owner@beta.example.com", "password": PASSWORD}).json()["code"] == "email_unverified"

    # Alpha's (verified) resend does nothing to Beta.
    client.post("/auth/resend-verification", json={"email": "owner@alpha.example.com"})
    assert beta().email_verification_token_hash == beta_hash and len(sent) == 2


def test_recommended_alert_rules_stay_in_the_callers_company(client, company_a, company_b):
    # 3.12: POST /alert-rules/recommended adds rules to the caller's company only.
    added = client.post("/alert-rules/recommended", headers=company_a).json()
    assert added

    assert client.get("/alert-rules", headers=company_b).json() == []
    assert client.post("/alert-rules/recommended", headers=company_b).json() != []
    a_ids = {r["id"] for r in client.get("/alert-rules", headers=company_a).json()}
    b_ids = {r["id"] for r in client.get("/alert-rules", headers=company_b).json()}
    assert a_ids.isdisjoint(b_ids) and a_ids == {r["id"] for r in added}


def test_password_reset_stays_in_the_callers_company(client, company_a, company_b, monkeypatch):
    # 3.12: an owner can reset only their own company's members; a reset token works only for its own user.
    import re

    from core import notify
    from tests.conftest import PASSWORD

    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setenv("SMTP_FROM", "noreply@beacontwin.test")
    sent = []
    monkeypatch.setattr(notify, "send_email", lambda recipients, message, attachments=(): sent.append((list(recipients), message.text())))

    b_member = client.post("/users", headers=company_b, json={"email": "viewer@beta.example.com", "password": PASSWORD, "role": "VIEWER"}).json()["id"]

    assert client.post(f"/users/{b_member}/send-password-reset", headers=company_a).status_code == 404
    assert client.post(f"/users/{b_member}/temporary-password", headers=company_a).status_code == 404
    assert sent == []
    assert client.post("/auth/login", json={"email": "viewer@beta.example.com", "password": PASSWORD}).status_code == 200

    # Alpha's own reset link changes Alpha's password only, whatever else the request carries.
    client.post("/auth/forgot-password", json={"email": "owner@alpha.example.com"})
    token = re.search(r"reset-password\?token=([A-Za-z0-9_-]+)", sent[0][1]).group(1)
    body = {"token": token, "new_password": "Brand-new-passw0rd", "user_id": b_member, "company_id": 2}  # pragma: allowlist secret
    assert client.post("/auth/reset-password", json=body).status_code == 204
    assert client.post("/auth/login", json={"email": "owner@beta.example.com", "password": PASSWORD}).status_code == 200
    assert client.post("/auth/login", json={"email": "viewer@beta.example.com", "password": PASSWORD}).status_code == 200
