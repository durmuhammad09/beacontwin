"""
3.10 saved scenarios: persistence, validation per kind, inline vs queued runs, the worker (progress, idempotence,
cancel, stale recovery), comparison, the permission matrix, exports and the AI assistant.
"""

import io
from datetime import timedelta

import pytest
from openpyxl import load_workbook

from core import scenario_export, scenarios, services
from database.models import Scenario
from database.session import SessionLocal, utcnow
from tests.conftest import PASSWORD, auth_header, register, seed_company


@pytest.fixture(autouse=True)
def scenario_env(monkeypatch):
    monkeypatch.setenv("API_KEY_PEPPER", "scenario-pepper-0123456789-abcdefghij")
    monkeypatch.delenv("SCENARIO_INLINE_MAX_PRODUCTS", raising=False)


def _member(client, owner, email, role):
    response = client.post("/users", headers=owner, json={"email": email, "password": PASSWORD, "role": role})
    assert response.status_code == 201, response.text
    return auth_header(client.post("/auth/login", json={"email": email, "password": PASSWORD}).json())


@pytest.fixture
def team(client):
    owner = auth_header(register(client, "Acme", "owner@acme.example.com"))
    data = seed_company(client, owner, "ACME")
    return {
        "owner": owner, "data": data,
        "admin": _member(client, owner, "admin@acme.example.com", "ADMIN"),
        "buyer": _member(client, owner, "buyer@acme.example.com", "BUYER"),
        "buyer2": _member(client, owner, "buyer2@acme.example.com", "BUYER"),
        "viewer": _member(client, owner, "viewer@acme.example.com", "VIEWER"),
    }


SPIKE = {"scenario": "demand_spike", "demand_multiplier": 2, "disruption_days": 10, "horizon_days": 30, "monte_carlo_runs": 20}


def _create(client, headers, name="Base case", **extra):
    body = {"name": name, "scope": "NETWORK", "kind": "SIMULATION", "parameters": {"monte_carlo_runs": 20, "use_forecast": False}}
    body.update(extra)
    return client.post("/scenarios", headers=headers, json=body)


def _ok(response, status=201):
    assert response.status_code == status, response.text
    return response.json()


def _company_id(client, headers):
    return client.get("/auth/me", headers=headers).json()["company_id"]


# ------------------------------------------------------------
# Persistence, validation, inline vs queued
# ------------------------------------------------------------

def test_scenario_is_saved_with_parameters_and_bounded_results(client, team):
    created = _ok(_create(client, team["buyer"], description="  first  ", parameters=SPIKE))

    assert created["status"] == "SUCCEEDED" and created["progress"] == 100
    assert created["parameters"]["demand_multiplier"] == 2 and created["parameters"]["replenish"] is True  # defaults filled
    assert created["description"] == "first" and created["visibility"] == "PRIVATE"
    metrics = created["results"]["metrics"]
    assert metrics["products_simulated"] == 2 and metrics["base_currency"]
    assert 0 <= metrics["stockout_probability_avg"] <= metrics["stockout_probability_max"] <= 1
    assert metrics["lost_units"] > 0 and metrics["lost_value"] is not None and metrics["inventory_value_avg"] is not None
    assert created["results"]["products_total"] == 2 and len(created["results"]["products"]) == 2

    again = _ok(client.get(f"/scenarios/{created['id']}", headers=team["buyer"]), 200)
    assert again["results"] == created["results"] and again["parameters"] == created["parameters"]

    with SessionLocal() as db:
        row = db.get(Scenario, created["id"])
        assert row.company_id == _company_id(client, team["owner"]) and row.status == "SUCCEEDED"
        assert row.finished_at is not None and row.started_at is not None

    listed = _ok(client.get("/scenarios", headers=team["buyer"]), 200)
    assert [s["id"] for s in listed] == [created["id"]] and "results" not in listed[0]


def test_results_rows_are_capped_but_totals_cover_every_product(monkeypatch):
    rows = [
        {
            "product_id": i, "product_code": f"P{i:04d}", "product_name": "x", "location_id": None, "risk": "LOW",
            "stockout_probability": 0.5, "stockout_day": 3, "fill_rate": 0.9, "lost_units": 1.0, "lost_value": None,
            "inventory_value_avg": None, "inventory_value_end": None, "purchasing": None, "holding": None, "waste_cost": None,
            "cost_total": None, "emissions_tco2e": None, "replenished_units": 0.0, "notes": [],
        }
        for i in range(scenarios.MAX_RESULT_ROWS + 50)
    ]
    plan = {"scenario": "baseline", "disruption_days": 0, "horizon_days": 30, "demand_multiplier": 1.0, "runs": 5, "holding_rate": 20}
    out = scenarios._summarise(rows, 0, len(rows), scenarios.MAX_PRODUCTS, "USD", plan)

    assert out["metrics"]["products_simulated"] == len(rows) and out["metrics"]["lost_units"] == len(rows)
    assert len(out["products"]) == scenarios.MAX_RESULT_ROWS and out["products_truncated"] is True
    assert out["metrics"]["lost_value"] is None and out["metrics"]["emissions_tco2e"] is None  # unknown stays null


@pytest.mark.parametrize("body, status", [
    ({"parameters": {"scenario": "meteor"}}, 422),
    ({"parameters": {"horizon_days": 1}}, 422),
    ({"parameters": {"unknown_field": 1}}, 422),
    ({"parameters": {"monte_carlo_runs": 5000}}, 422),
    ({"scope": "ELSEWHERE"}, 422),
    ({"kind": "TARIFF"}, 422),
    ({"scope": "PRODUCT"}, 422),  # a product scenario needs product_id
    ({"scope": "NETWORK", "product_id": 1}, 422),
    ({"kind": "DISRUPTION", "scope": "NETWORK", "parameters": {}}, 422),  # a disruption needs a node
    ({"kind": "DISRUPTION", "scope": "SUPPLIER", "supplier_id": 1, "parameters": {"days": 0}}, 422),
    ({"visibility": "WORLD"}, 422),
    ({"name": "   "}, 422),
    ({"company_id": 99}, 422),  # never accepted from the body
])
def test_validation_per_kind(client, team, body, status):
    response = _create(client, team["buyer"], **body)
    assert response.status_code == status, response.text

    with SessionLocal() as db:
        assert db.query(Scenario).count() == 0


def test_validation_message_does_not_echo_the_input(client, team):
    response = _create(client, team["buyer"], parameters={"scenario": "SECRET-MARKER-123"})
    assert response.status_code == 422 and "SECRET-MARKER-123" not in response.text


def test_scope_references_must_exist_in_the_company(client, team):
    assert _create(client, team["buyer"], scope="PRODUCT", product_id=999999).status_code == 404
    assert _create(client, team["buyer"], scope="SUPPLIER", supplier_id=999999).status_code == 404
    assert _create(client, team["buyer"], scope="LOCATION", location_id=999999).status_code == 404


def test_disruption_scenario_uses_the_affected_products(client, team):
    supplier = team["data"]["slow"]["id"]
    created = _ok(_create(
        client, team["buyer"], name="Slow supplier down", kind="DISRUPTION", scope="SUPPLIER", supplier_id=supplier,
        parameters={"days": 20, "monte_carlo_runs": 20},
    ))
    assert created["status"] == "SUCCEEDED"
    assert created["results"]["engine"]["scenario"] == "supplier_failure" and created["results"]["engine"]["disruption_days"] == 20
    assert [r["product_code"] for r in created["results"]["products"]] == ["ALPHA-002".replace("ALPHA", "ACME")]
    assert created["results"]["metrics"]["products_in_scope"] == 1


def test_scope_product_supplier_and_draft(client, team):
    product = team["data"]["risky"]["id"]
    one = _ok(_create(client, team["buyer"], name="One", scope="PRODUCT", product_id=product))
    assert one["results"]["metrics"]["products_simulated"] == 1 and one["results"]["products"][0]["product_id"] == product

    by_supplier = _ok(_create(client, team["buyer"], name="By supplier", scope="SUPPLIER", supplier_id=team["data"]["fast"]["id"]))
    assert [r["product_id"] for r in by_supplier["results"]["products"]] == [team["data"]["safe"]["id"]]

    draft = _ok(_create(client, team["buyer"], name="Later", run=False))
    assert draft["status"] == "DRAFT" and draft["results"] is None
    ran = _ok(client.post(f"/scenarios/{draft['id']}/run", headers=team["buyer"]), 200)
    assert ran["status"] == "SUCCEEDED"


def test_small_scopes_run_inline_large_ones_are_queued(client, team, monkeypatch):
    monkeypatch.setenv("SCENARIO_INLINE_MAX_PRODUCTS", "1")
    inline = _ok(_create(client, team["buyer"], name="Small", scope="PRODUCT", product_id=team["data"]["safe"]["id"]))
    queued = _ok(_create(client, team["buyer"], name="Large"))

    assert inline["status"] == "SUCCEEDED"
    assert queued["status"] == "QUEUED" and queued["total_items"] == 2 and queued["results"] is None and queued["progress"] == 0

    # Not started twice; not exportable until it has finished.
    assert client.post(f"/scenarios/{queued['id']}/run", headers=team["buyer"]).status_code == 409
    assert client.get(f"/scenarios/{queued['id']}/export.pdf", headers=team["buyer"]).status_code == 409
    assert client.get(f"/scenarios/compare?ids={inline['id']},{queued['id']}", headers=team["buyer"]).status_code == 409


# ------------------------------------------------------------
# The worker
# ------------------------------------------------------------

def _queued(client, team, monkeypatch, name="Large"):
    monkeypatch.setenv("SCENARIO_INLINE_MAX_PRODUCTS", "1")
    return _ok(_create(client, team["buyer"], name=name))


def test_worker_runs_a_queued_scenario_with_progress_and_is_idempotent(client, team, monkeypatch):
    monkeypatch.setenv("SCENARIO_PROGRESS_EVERY", "1")
    queued = _queued(client, team, monkeypatch)
    seen = []
    real = services.simulate_product

    def watching(db, company_id, product_id, **kwargs):
        with SessionLocal() as other:
            row = other.get(Scenario, queued["id"])
            seen.append((row.status, row.progress, row.processed_items))

        return real(db, company_id, product_id, **kwargs)

    monkeypatch.setattr(services, "simulate_product", watching)
    counts = scenarios.run_queued(SessionLocal)

    assert counts == {"recovered": 0, "ran": 1, "succeeded": 1, "failed": 0}
    assert seen == [("RUNNING", 0, 0), ("RUNNING", 50, 1)]  # progress is committed as it goes
    done = _ok(client.get(f"/scenarios/{queued['id']}", headers=team["buyer"]), 200)
    assert done["status"] == "SUCCEEDED" and done["progress"] == 100 and done["processed_items"] == 2 and done["attempts"] == 1
    results = done["results"]

    # A second pass finds nothing, and running a finished scenario again changes nothing.
    assert scenarios.run_queued(SessionLocal)["ran"] == 0
    with SessionLocal() as db:
        scenarios.execute(db, queued["id"], done and _company_id(client, team["owner"]))

    assert client.get(f"/scenarios/{queued['id']}", headers=team["buyer"]).json()["results"] == results


def test_claim_is_exclusive(client, team, monkeypatch):
    queued = _queued(client, team, monkeypatch)

    with SessionLocal() as first, SessionLocal() as second:
        assert scenarios.claim_next(first)[0] == queued["id"]
        assert scenarios.claim_next(second) is None  # already RUNNING


def test_cancel_a_queued_scenario(client, team, monkeypatch):
    queued = _queued(client, team, monkeypatch)
    cancelled = _ok(client.post(f"/scenarios/{queued['id']}/cancel", headers=team["buyer"]), 200)

    assert cancelled["status"] == "CANCELLED" and cancelled["finished_at"] is not None
    assert scenarios.run_queued(SessionLocal)["ran"] == 0
    assert client.post(f"/scenarios/{queued['id']}/cancel", headers=team["buyer"]).status_code == 409  # nothing to cancel
    rerun = _ok(client.post(f"/scenarios/{queued['id']}/run", headers=team["buyer"]), 200)  # re-run keeps the parameters
    assert rerun["status"] == "QUEUED" and rerun["parameters"] == queued["parameters"]


def test_cancel_a_running_scenario_stops_it_at_the_next_progress_step(client, team, monkeypatch):
    monkeypatch.setenv("SCENARIO_PROGRESS_EVERY", "1")
    queued = _queued(client, team, monkeypatch)
    real = services.simulate_product
    calls = []

    def cancelling(db, company_id, product_id, **kwargs):
        calls.append(product_id)

        if len(calls) == 1:  # the user cancels while the first product is being simulated
            row = db.get(Scenario, queued["id"])
            scenarios.cancel(db, row)
            assert db.get(Scenario, queued["id"]).cancel_requested is True

        return real(db, company_id, product_id, **kwargs)

    monkeypatch.setattr(services, "simulate_product", cancelling)
    scenarios.run_queued(SessionLocal)
    done = client.get(f"/scenarios/{queued['id']}", headers=team["buyer"]).json()

    assert done["status"] == "CANCELLED" and done["results"] is None and len(calls) == 1


def test_stale_running_scenarios_are_requeued_then_failed(client, team, monkeypatch):
    queued = _queued(client, team, monkeypatch)

    def make_stale(attempts):
        with SessionLocal() as db:
            db.query(Scenario).filter(Scenario.id == queued["id"]).update({
                "status": "RUNNING", "attempts": attempts, "updated_at": utcnow() - timedelta(hours=3), "results": None,
            })
            db.commit()

    make_stale(1)
    counts = scenarios.run_queued(SessionLocal)
    assert counts["recovered"] == 1 and counts["ran"] == 1 and counts["succeeded"] == 1
    assert client.get(f"/scenarios/{queued['id']}", headers=team["buyer"]).json()["attempts"] == 2

    make_stale(scenarios.max_attempts())
    assert scenarios.run_queued(SessionLocal)["ran"] == 0
    failed = client.get(f"/scenarios/{queued['id']}", headers=team["buyer"]).json()
    assert failed["status"] == "FAILED" and failed["error"] == "WorkerStopped"

    # A fresh heartbeat is left alone.
    with SessionLocal() as db:
        db.query(Scenario).filter(Scenario.id == queued["id"]).update({"status": "RUNNING", "updated_at": utcnow()})
        db.commit()
        assert scenarios.recover_stale(db) == {"requeued": 0, "failed": 0}


def test_a_taken_over_run_cannot_overwrite_the_newer_one(client, team, monkeypatch):
    queued = _queued(client, team, monkeypatch)
    company = _company_id(client, team["owner"])

    with SessionLocal() as db:
        scenarios.claim_next(db)
        assert scenarios._finish(db, queued["id"], company, attempt=99, status="SUCCEEDED", results={"x": 1}, error=None) is False
        assert db.get(Scenario, queued["id"]).status == "RUNNING"


def test_a_failing_run_is_recorded_without_details(client, team, monkeypatch):
    queued = _queued(client, team, monkeypatch)

    def boom(db, scenario):
        raise RuntimeError("secret detail that must not be stored")

    monkeypatch.setattr(scenarios, "select_items", boom)
    assert scenarios.run_queued(SessionLocal)["failed"] == 1
    failed = client.get(f"/scenarios/{queued['id']}", headers=team["buyer"]).json()
    assert failed["status"] == "FAILED" and failed["error"] == "RuntimeError" and "secret" not in str(failed)


def test_worker_job_is_registered(monkeypatch):
    import worker
    from core import jobs

    assert jobs.SCENARIOS in jobs.WORKER_JOBS
    monkeypatch.setattr(scenarios, "run_queued", lambda factory, now=None, limit=20: {"ran": 0, "recovered": 0, "failed": 0})
    assert worker.run_scenarios(utcnow()) == {"ran": 0, "recovered": 0, "failed": 0}
    assert worker.run_once(jobs.SCENARIOS) == 0


# ------------------------------------------------------------
# Comparison
# ------------------------------------------------------------

def _three(client, team):
    base = _ok(_create(client, team["buyer"], name="Baseline", parameters={"scenario": "baseline", "monte_carlo_runs": 20, "use_forecast": False}))
    spike = _ok(_create(client, team["buyer"], name="Spike", parameters={**SPIKE, "use_forecast": False}))
    fail = _ok(_create(client, team["buyer"], name="Failure", parameters={"scenario": "supplier_failure", "disruption_days": 0, "monte_carlo_runs": 20, "use_forecast": False}))
    return base, spike, fail


def test_comparison_aligns_metrics_and_shows_deltas_against_the_first(client, team):
    base, spike, fail = _three(client, team)
    result = _ok(client.get(f"/scenarios/compare?ids={base['id']},{spike['id']},{fail['id']}", headers=team["buyer"]), 200)

    assert result["baseline_id"] == base["id"] and [s["name"] for s in result["scenarios"]] == ["Baseline", "Spike", "Failure"]
    keys = [m["key"] for m in result["metrics"]]
    assert keys == [
        "stockout_probability_avg", "stockout_probability_max", "lost_units", "lost_value", "inventory_value_avg",
        "inventory_value_end", "cost_total", "emissions_tco2e",
    ]
    lost = next(m for m in result["metrics"] if m["key"] == "lost_units")
    assert len(lost["values"]) == len(lost["delta"]) == len(lost["delta_percent"]) == 3
    assert lost["delta"][0] is None and lost["lower_is_better"] is True
    assert lost["delta"][1] == pytest.approx(lost["values"][1] - lost["values"][0], abs=0.01)
    assert lost["delta"][1] > 0 and lost["delta"][2] > 0  # both disruptions lose more than the baseline

    probability = next(m for m in result["metrics"] if m["key"] == "stockout_probability_avg")
    assert probability["values"][2] >= probability["values"][0]
    assert result["base_currency"] and any("estimate" in n.lower() for n in result["notes"])

    reordered = _ok(client.get(f"/scenarios/compare?ids={spike['id']},{base['id']}", headers=team["buyer"]), 200)
    assert reordered["baseline_id"] == spike["id"]
    assert next(m for m in reordered["metrics"] if m["key"] == "lost_units")["delta"][1] < 0


def test_comparison_limits_and_refusals(client, team):
    base, spike, fail = _three(client, team)
    five = [base["id"], spike["id"], fail["id"]] + [_ok(_create(client, team["buyer"], name=f"Extra {i}"))["id"] for i in range(2)]

    def compare(ids, headers=None):
        return client.get("/scenarios/compare", params={"ids": ",".join(str(i) for i in ids)}, headers=headers or team["buyer"])

    assert compare(five[:4]).status_code == 200
    assert compare(five).status_code == 422  # at most four
    assert compare([base["id"]]).status_code == 422
    assert compare([base["id"], base["id"]]).status_code == 422
    assert client.get("/scenarios/compare?ids=a,b", headers=team["buyer"]).status_code == 422
    assert compare([base["id"], 999999]).status_code == 404
    draft = _ok(_create(client, team["buyer"], name="Draft", run=False))
    assert compare([base["id"], draft["id"]]).status_code == 409

    # Private scenarios of another user are as good as missing; shared ones compare; managers see all.
    assert compare([base["id"], spike["id"]], team["buyer2"]).status_code == 404
    assert compare([base["id"], spike["id"]], team["admin"]).status_code == 200
    _ok(client.patch(f"/scenarios/{base['id']}", headers=team["buyer"], json={"visibility": "COMPANY"}), 200)
    assert compare([base["id"], spike["id"]], team["buyer2"]).status_code == 404  # spike is still private
    _ok(client.patch(f"/scenarios/{spike['id']}", headers=team["buyer"], json={"visibility": "COMPANY"}), 200)
    assert compare([base["id"], spike["id"]], team["viewer"]).status_code == 200


def test_comparison_refuses_other_companies_scenarios(client, team):
    base = _ok(_create(client, team["buyer"], name="Mine"))
    other_owner = auth_header(register(client, "Other Co", "owner@other.example.com"))
    seed_company(client, other_owner, "OTHER")
    theirs = _ok(_create(client, other_owner, name="Theirs", visibility="COMPANY"))

    assert client.get(f"/scenarios/compare?ids={base['id']},{theirs['id']}", headers=team["owner"]).status_code == 404
    assert client.get(f"/scenarios/compare?ids={theirs['id']},{base['id']}", headers=other_owner).status_code == 404


# ------------------------------------------------------------
# Permissions
# ------------------------------------------------------------

def test_permission_matrix(client, team):
    mine = _ok(_create(client, team["buyer"], name="Buyer private"))
    path = f"/scenarios/{mine['id']}"

    # Who can see a private scenario: its creator and OWNER / ADMIN; everyone else gets 404.
    for who, expected in (("buyer", 200), ("admin", 200), ("owner", 200), ("buyer2", 404), ("viewer", 404)):
        assert client.get(path, headers=team[who]).status_code == expected, who

    assert [s["id"] for s in client.get("/scenarios", headers=team["buyer2"]).json()] == []
    assert [s["id"] for s in client.get("/scenarios", headers=team["admin"]).json()] == [mine["id"]]

    # Not visible means not changeable either (404, not 403: nothing is revealed).
    for method, suffix in (("PATCH", ""), ("DELETE", ""), ("POST", "/run"), ("POST", "/cancel")):
        assert client.request(method, path + suffix, headers=team["buyer2"], json={}).status_code == 404

    # Sharing is read-only for colleagues.
    shared = _ok(client.patch(path, headers=team["buyer"], json={"visibility": "COMPANY", "name": "Shared"}), 200)
    assert shared["visibility"] == "COMPANY" and shared["name"] == "Shared"

    for who in ("buyer2", "viewer", "admin", "owner"):
        assert client.get(path, headers=team[who]).status_code == 200, who

    for who in ("buyer2", "viewer"):
        for method, suffix in (("PATCH", ""), ("DELETE", ""), ("POST", "/run"), ("POST", "/cancel")):
            expected = 403
            assert client.request(method, path + suffix, headers=team[who], json={}).status_code == expected, (who, method, suffix)

    assert client.get(path + "/export.pdf", headers=team["viewer"]).status_code == 200  # read-only users may export

    # VIEWER can never create; ADMIN and OWNER can manage anybody's scenario.
    assert _create(client, team["viewer"], name="Nope").status_code == 403
    _ok(client.patch(path, headers=team["admin"], json={"name": "Renamed by admin"}), 200)
    _ok(client.post(path + "/run", headers=team["owner"]), 200)
    assert client.delete(path, headers=team["admin"]).status_code == 204
    assert client.get(path, headers=team["buyer"]).status_code == 404


def test_only_the_creator_or_a_manager_changes_a_shared_scenario_and_running_ones_resist_deletion(client, team, monkeypatch):
    queued = _queued(client, team, monkeypatch)
    path = f"/scenarios/{queued['id']}"
    assert client.patch(path, headers=team["buyer2"], json={"name": "x"}).status_code == 404  # private: invisible
    with SessionLocal() as db:
        scenarios.claim_next(db)

    assert client.delete(path, headers=team["buyer"]).status_code == 409  # cancel first
    assert client.post(path + "/run", headers=team["buyer"]).status_code == 409


def test_api_keys_follow_their_scope_and_supplier_tokens_are_refused(client, team):
    from core import supplier_portal

    read = client.post("/api-keys", headers=team["owner"], json={"name": "r", "scopes": ["read"]}).json()
    write = client.post("/api-keys", headers=team["owner"], json={"name": "w", "scopes": ["write"]}).json()
    shared = _ok(_create(client, team["buyer"], name="Shared", visibility="COMPANY"))
    private = _ok(_create(client, team["buyer"], name="Private"))

    reader, writer = {"X-API-Key": read["key"]}, {"X-API-Key": write["key"]}
    assert client.get("/scenarios", headers=reader).status_code == 200
    assert [s["id"] for s in client.get("/scenarios", headers=reader).json()] == [shared["id"]]  # a read key is a VIEWER
    assert client.get(f"/scenarios/{private['id']}", headers=reader).status_code == 404
    assert _create(client, reader, name="Via read key").status_code == 403
    assert client.post(f"/scenarios/{shared['id']}/run", headers=reader).status_code == 403

    # A write key acts as the OWNER who created it, capped to ADMIN: it can create (its own scenario).
    made = _ok(_create(client, writer, name="Via write key"))
    assert made["status"] == "SUCCEEDED"

    # Supplier-portal tokens are a different principal: no company route accepts them.
    company = _company_id(client, team["owner"])

    with SessionLocal() as db:
        _, token = supplier_portal.invite(db, company, None, team["data"]["fast"]["id"], "rep@acme-fast.example.com")
        db.commit()

    portal = {"Authorization": "Bearer " + client.post("/portal/auth/accept-invite", json={"token": token, "password": "Supplier-Pass-123"}).json()["access_token"]}

    for method, url in (("GET", "/scenarios"), ("POST", "/scenarios"), ("GET", f"/scenarios/{shared['id']}"),
                        ("GET", f"/scenarios/compare?ids={shared['id']},{made['id']}"), ("GET", f"/scenarios/{shared['id']}/export.pdf")):
        assert client.request(method, url, headers=portal, json={}).status_code == 401, (method, url)


# ------------------------------------------------------------
# Exports
# ------------------------------------------------------------

def test_pdf_and_excel_exports(client, team):
    created = _ok(_create(client, team["buyer"], name="Q4 plan", description="=cmd|' /C calc'!A0", parameters=SPIKE))
    pdf = client.get(f"/scenarios/{created['id']}/export.pdf", headers=team["buyer"])

    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF") and b"Q4 plan" in pdf.content and "attachment" in pdf.headers["content-disposition"]

    xlsx = client.get(f"/scenarios/{created['id']}/export.xlsx", headers=team["buyer"])
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"
    book = load_workbook(io.BytesIO(xlsx.content))
    assert book.sheetnames == ["Summary", "Parameters", "Products"]
    assert book["Summary"]["B1"].value == "Q4 plan"
    assert [c.value for c in book["Products"][1]][:3] == ["product_code", "product_name", "risk"]
    assert book["Products"].max_row == 3  # header + 2 products
    assert any(row[0].value == "demand_multiplier" for row in book["Parameters"].iter_rows(min_row=2))

    assert client.get("/scenarios/999999/export.pdf", headers=team["buyer"]).status_code == 404
    assert client.get(f"/scenarios/{created['id']}/export.xlsx", headers=team["buyer2"]).status_code == 404


def test_excel_cells_that_look_like_formulas_are_neutralised(client, team):
    for text in ("=1+1", "+SUM(A1)", "-2+3", "@cmd", "\tTAB", "\rCR"):
        assert scenario_export.safe_cell(text) == "'" + text

    assert scenario_export.safe_cell("Widget") == "Widget" and scenario_export.safe_cell(5) == 5

    # End to end: a product whose name is a formula.
    client.post("/products", headers=team["owner"], json={
        "product_code": "EVIL-1", "name": "=HYPERLINK(\"http://evil.example\",\"x\")", "inventory": 1, "daily_demand": 5, "price": 3,
        "supplier_id": team["data"]["fast"]["id"],
    })
    created = _ok(_create(client, team["buyer"], name="=Boom", scope="PRODUCT", product_id=_product_id(client, team, "EVIL-1")))
    book = load_workbook(io.BytesIO(client.get(f"/scenarios/{created['id']}/export.xlsx", headers=team["buyer"]).content))

    assert book["Summary"]["B1"].value == "'=Boom"
    assert book["Products"]["B2"].value.startswith("'=HYPERLINK")
    assert all(not (isinstance(c.value, str) and c.value.startswith("=")) for sheet in book for row in sheet.iter_rows() for c in row)


def _product_id(client, team, code):
    return next(p["id"] for p in client.get("/products", headers=team["owner"]).json() if p["product_code"] == code)


# ------------------------------------------------------------
# The AI assistant
# ------------------------------------------------------------

def _ask(client, headers, text):
    response = client.post("/multi-agent", headers=headers, json={"query": text})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def test_assistant_summarises_and_runs_a_saved_scenario(client, team, monkeypatch):
    created = _ok(_create(client, team["buyer"], name="Port closure", visibility="COMPANY", parameters=SPIKE))

    result = _ask(client, team["buyer"], "Summarise scenario Port closure")
    assert result["intent"] == "saved_scenario" and result["results"]["saved_scenario"]["status"] == "SUCCESS"
    assert "Port closure" in result["response"] and "stockout probability" in result["response"]
    assert result["results"]["saved_scenario"]["scenario"]["id"] == created["id"]

    rerun = _ask(client, team["buyer"], "run scenario port closure")
    assert rerun["results"]["saved_scenario"]["status"] == "SUCCESS" and "stockout probability" in rerun["response"]

    # A colleague (and a viewer) can read it but not run it.
    assert "stockout probability" in _ask(client, team["viewer"], "summarize the scenario Port closure")["response"]
    refused = _ask(client, team["viewer"], "run scenario Port closure")
    assert refused["results"]["saved_scenario"]["status"] == "FORBIDDEN"
    assert _ask(client, team["buyer2"], "run scenario Port closure")["results"]["saved_scenario"]["status"] == "FORBIDDEN"

    # A large scope is queued, not run inside the chat request.
    monkeypatch.setenv("SCENARIO_INLINE_MAX_PRODUCTS", "1")
    big = _ok(_create(client, team["buyer"], name="Whole network", run=False))
    answer = _ask(client, team["buyer"], "run scenario Whole network")
    assert answer["results"]["saved_scenario"]["status"] == "QUEUED" and "queued" in answer["response"]
    assert client.get(f"/scenarios/{big['id']}", headers=team["buyer"]).json()["status"] == "QUEUED"
    assert _ask(client, team["buyer"], "run scenario Whole network")["results"]["saved_scenario"]["status"] == "BUSY"
    assert "queued" in _ask(client, team["buyer"], "summarise scenario Whole network")["response"]


def test_assistant_only_sees_scenarios_the_user_may_see(client, team):
    _ok(_create(client, team["buyer"], name="Secret plan"))
    other_owner = auth_header(register(client, "Other Co", "owner@other.example.com"))
    seed_company(client, other_owner, "OTHER")
    _ok(_create(client, other_owner, name="Other plan", visibility="COMPANY"))

    for headers in (team["buyer2"], team["viewer"]):
        answer = _ask(client, headers, "summarise scenario Secret plan")
        assert answer["results"]["saved_scenario"]["status"] == "NO_SCENARIOS" and "Secret" not in answer["response"].replace("scenario Secret plan", "")

    assert _ask(client, team["admin"], "summarise scenario Secret plan")["results"]["saved_scenario"]["status"] == "SUCCESS"
    foreign = _ask(client, team["owner"], "summarise scenario Other plan")
    assert foreign["results"]["saved_scenario"]["status"] == "NEEDS_SCENARIO" and "Other plan" not in foreign["response"].split("Name one of")[-1]


def test_assistant_compares_named_scenarios(client, team):
    base, spike, _ = _three(client, team)
    answer = _ask(client, team["buyer"], "compare scenarios Baseline and Spike")
    saved = answer["results"]["saved_scenario"]

    assert saved["status"] == "SUCCESS" and "Baseline" in answer["response"] and "Spike" in answer["response"]
    assert saved["comparison"]["baseline_id"] == base["id"] and len(saved["comparison"]["scenarios"]) == 2
    assert _ask(client, team["buyer"], "compare scenarios Baseline")["results"]["saved_scenario"]["status"] == "NEEDS_SCENARIOS"
    assert _ask(client, team["buyer2"], "compare scenarios Baseline and Spike")["results"]["saved_scenario"]["status"] == "NEEDS_SCENARIOS"
    assert spike["id"]


def test_the_simulation_intent_is_unchanged_and_the_llm_tool_is_user_bound(client, team):
    from ai import intents, tools
    from ai.providers.base import ToolCall

    assert intents.detect_intent("what if our supplier is delayed by 5 days") == "simulation"
    assert intents.detect_intent("run a scenario where demand doubles") != "saved_scenario"
    assert intents.saved_scenario_action("Re-run the scenario Foo") == "run"
    _ok(_create(client, team["buyer"], name="Tool plan"))

    with SessionLocal() as db:
        company = _company_id(client, team["owner"])
        mine = scenarios.Viewer(user_id=db.query(Scenario).first().created_by, role="BUYER")
        other = scenarios.Viewer(user_id=mine.user_id + 1000, role="BUYER")
        call = ToolCall(id="1", name="scenario", arguments={"name": "Tool plan", "company_id": 999})
        ok = tools.execute(db, company, call, mine)
        assert not ok.result.is_error and ok.raw["status"] == "SUCCESS"
        assert tools.execute(db, company, call, other).raw["status"] == "NO_SCENARIOS"
        assert tools.execute(db, company, call).result.is_error  # no signed-in user, no scenarios
