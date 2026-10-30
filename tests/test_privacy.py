"""
3.2 privacy: data residency, the company export, account deletion with a
grace period, retention purge and IP masking (core/privacy.py,
api/routers/privacy.py).

The export and deletion checks are driven by the SQLAlchemy metadata, so a
table added later is covered without touching this file.
"""

import io
import json
import zipfile
from decimal import Decimal
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from core import mfa, privacy
from core.errors import AccessRefusedError
from database.models import (
    Alert,
    AlertNotification,
    AlertRule,
    ApiKey,
    AuditLog,
    Base,
    BillingEvent,
    Company,
    CompanyDeletionLog,
    CompanyDomain,
    DemandHistory,
    ForecastAccuracy,
    ForecastAccuracySummary,
    FxRate,
    Integration,
    JobRun,
    PrivacySettings,
    ProductForecastModel,
    PublishedForecast,
    RefreshToken,
    RiskSnapshot,
    RiskSnapshotSummary,
    ScimGroup,
    ScimGroupMember,
    ScimToken,
    ShopifyEvent,
    SsoConfig,
    SsoEvent,
    Subscription,
    SyncRun,
    UsageCounter,
    User,
    WebhookDelivery,
    WebhookEndpoint,
)
from database.session import SessionLocal, utcnow
from tests.conftest import PASSWORD, auth_header, register, seed_company


ALPHA_EMAIL, BETA_EMAIL = "owner@alpha.example.com", "owner@beta.example.com"


# ============================================================
# FIXTURES: two companies with rows in (almost) every table
# ============================================================

def _ids(email: str):
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).one()
        return user.company_id, user.id


def _member(client, owner, email, role):
    assert client.post("/users", headers=owner, json={"email": email, "password": PASSWORD, "role": role}).status_code == 201
    return auth_header(client.post("/auth/login", json={"email": email, "password": PASSWORD}).json())


def _seed_api(client, headers, tag):
    data = seed_company(client, headers, tag)
    main = next(loc for loc in client.get("/locations", headers=headers).json() if loc["code"] == "MAIN")
    dc = client.post("/locations", headers=headers, json={"code": f"{tag}-DC", "name": f"{tag} DC", "type": "DC"}).json()
    client.post("/supplier-products", headers=headers, json={
        "supplier_id": data["fast"]["id"], "product_id": data["risky"]["id"], "supplier_sku": f"{tag}-SKU",
        "unit_cost": 3, "currency": "USD",
    })
    perishable = client.post("/products", headers=headers, json={
        "product_code": f"{tag}-PERISH", "name": f"{tag} perishable", "daily_demand": 1, "price": 2,
        "track_lots": True, "shelf_life_days": 3,
    }).json()
    client.post("/inventory-adjustments", headers=headers, json={
        "product_id": perishable["id"], "quantity": 40, "reason_code": "FOUND", "lot_code": f"{tag}-LOT1",
    })
    finished = client.post("/products", headers=headers, json={
        "product_code": f"{tag}-FG", "name": f"{tag} finished", "daily_demand": 5, "price": 50, "product_type": "FINISHED",
    }).json()
    client.post("/boms", headers=headers, json={
        "parent_product_id": finished["id"], "component_product_id": data["safe"]["id"], "quantity_per": 2,
    })
    client.post("/purchase-orders", headers=headers, json={"product_id": data["safe"]["id"], "quantity": 10})
    client.post("/transfers", headers=headers, json={
        "product_id": data["safe"]["id"], "from_location_id": main["id"], "to_location_id": dc["id"], "quantity": 3,
    })
    return data["safe"]["id"], main["id"]


def _seed_orm(cid: int, uid: int, tag: str, product_id: int, location_id: int) -> None:
    """Rows in the tables the API cannot fill without external systems, with recognisable secrets."""

    now = utcnow()
    today = now.date()

    with SessionLocal() as db:
        rule = AlertRule(company_id=cid, name=f"{tag} rule", type="STOCKOUT_WITHIN_DAYS", channel="SLACK",
                         webhook_url=f"https://hooks.slack.test/services/SLACKSECRET-{tag}", created_by=uid)
        db.add(rule)
        db.flush()
        db.add(Alert(company_id=cid, rule_id=rule.id, type="STOCKOUT_WITHIN_DAYS", dedupe_key=f"{tag}-k",
                     product_id=product_id, location_id=location_id, message=f"{tag} alert", status="OPEN"))
        db.add(AlertNotification(company_id=cid, rule_id=rule.id, channel="SLACK", kind="ALERTS", destination="h" * 64,
                                 status="SENT"))
        db.add(RiskSnapshot(company_id=cid, snapshot_date=today, product_id=product_id, on_hand=1, available=1,
                            daily_demand=1, risk="LOW", stockout_risk="LOW", overall_risk="LOW"))
        db.add(RiskSnapshotSummary(company_id=cid, snapshot_date=today, products=1, high_risk=0, medium_risk=0,
                                   stockout_high=0, reorder_now=0, locations_at_risk=0))
        db.add(JobRun(company_id=cid, job="nightly", run_key="2026-01-01", status="SUCCEEDED"))
        db.add(PublishedForecast(company_id=cid, product_id=product_id, generated_on=today, target_date=today,
                                 horizon=1, point=1, lower=0, upper=2, model="mean"))
        db.add(ForecastAccuracy(company_id=cid, product_id=product_id, model="mean", window_days=7, as_of=today,
                                n_points=1, n_nonzero=1, sum_abs_error=0, sum_actual=1, sum_error=0, sum_ape=0, covered=1))
        db.add(ForecastAccuracySummary(company_id=cid, as_of=today, window_days=7, products=1, n_points=1))
        db.add(ProductForecastModel(company_id=cid, product_id=product_id, model="mean", reason=f"{tag} reason"))
        db.add(DemandHistory(company_id=cid, product_id=product_id, location_id=location_id, date=today, quantity=4))
        db.add(ApiKey(company_id=cid, name=f"{tag} key", prefix=f"{tag[:4].lower()}pfx", hashed_key=f"APIKEYHASH-{tag}",
                      scopes=["read"], created_by=uid))
        endpoint = WebhookEndpoint(company_id=cid, url=f"https://hooks.{tag.lower()}.test/x", secret=f"WHSECRET-{tag}",
                                   events=["alert.created"], created_by=uid)
        db.add(endpoint)
        db.flush()
        db.add(WebhookDelivery(company_id=cid, endpoint_id=endpoint.id, delivery_id=str(uuid4()), event="alert.created",
                               event_id=f"{tag}-e", payload="{}", payload_sha256="0" * 64, payload_size=2))
        integration = Integration(company_id=cid, type="csv", name=f"{tag} erp", credentials_encrypted=f"CREDCIPHER-{tag}",
                                  settings={"note": f"{tag} settings"}, cursors={}, created_by=uid)
        db.add(integration)
        db.flush()
        db.add(SyncRun(company_id=cid, integration_id=integration.id, status="SUCCEEDED", triggered_by=uid))
        db.add(ShopifyEvent(company_id=cid, integration_id=integration.id, kind="WEBHOOK", key=f"{tag}-wh"))
        db.add(CompanyDomain(company_id=cid, domain=f"{tag.lower()}.example.com", verification_token=f"DOMAINTOKEN-{tag}",
                             created_by=uid))
        config = SsoConfig(company_id=cid, name=f"{tag} idp", protocol="OIDC", issuer="https://idp.test", client_id="c",
                           client_secret_encrypted=f"SSOCIPHER-{tag}", attribute_mapping={}, created_by=uid)
        db.add(config)
        db.flush()
        db.add(SsoEvent(company_id=cid, sso_config_id=config.id, kind="STATE", key=f"{tag}-state", data={"n": f"NONCE-{tag}"},
                        expires_at=now))
        db.add(ScimToken(company_id=cid, name="t", prefix=f"{tag[:4].lower()}scim", hashed_token=f"SCIMHASH-{tag}",
                         created_by=uid))
        group = ScimGroup(company_id=cid, display_name=f"{tag} group")
        db.add(group)
        db.flush()
        db.add(ScimGroupMember(company_id=cid, group_id=group.id, user_id=uid))
        db.add(UsageCounter(company_id=cid, period="2026-10", metric="ai_queries", count=1))
        db.add(BillingEvent(provider="paddle", event_id=f"{tag}-evt", event_type="x", company_id=cid, outcome="applied"))
        db.add(FxRate(company_id=cid, from_currency="EUR", to_currency="USD", rate=1.1, effective_date=today))
        db.add(PrivacySettings(company_id=cid, ip_mask_after_days=30, updated_by=uid))
        # An audit row of no company that names this company's user (e.g. a system event).
        db.add(AuditLog(company_id=None, user_id=uid, action="SYSTEM", method="POST", path="/x", ip_address="198.51.100.7"))
        user = db.get(User, uid)
        user.mfa_secret_encrypted = f"MFACIPHER-{tag}"
        user.mfa_recovery_code_hashes = f"RECOVERYHASH-{tag}"
        db.commit()


SECRETS = ("SLACKSECRET", "APIKEYHASH", "WHSECRET", "CREDCIPHER", "DOMAINTOKEN", "SSOCIPHER", "SCIMHASH", "MFACIPHER",
           "RECOVERYHASH", "NONCE-", "argon2")


@pytest.fixture
def world(client):
    alpha = auth_header(register(client, "Alpha Traders", ALPHA_EMAIL))
    beta = auth_header(register(client, "Beta Imports", BETA_EMAIL))
    admin = _member(client, alpha, "admin@alpha.example.com", "ADMIN")
    viewer = _member(client, alpha, "viewer@alpha.example.com", "VIEWER")
    _member(client, beta, "admin@beta.example.com", "ADMIN")

    out = {"alpha": alpha, "beta": beta, "admin": admin, "viewer": viewer}

    for key, headers, email, tag in (("a", alpha, ALPHA_EMAIL, "ALPHA"), ("b", beta, BETA_EMAIL, "BETA")):
        product_id, location_id = _seed_api(client, headers, tag)
        cid, uid = _ids(email)
        _seed_orm(cid, uid, tag, product_id, location_id)
        out[f"{key}_cid"], out[f"{key}_uid"] = cid, uid

    return out


def _count(db, table, column, company_id) -> int:
    return db.execute(select(func.count()).select_from(table).where(column == company_id)).scalar()


def _snapshot(company_id: int) -> dict:
    with SessionLocal() as db:
        return {t.name: _count(db, t, c, company_id) for t, c in privacy.company_tables()}


# ============================================================
# EXPORT
# ============================================================

def _export(client, headers) -> zipfile.ZipFile:
    response = client.post("/privacy/export", headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert "attachment" in response.headers["content-disposition"]
    return zipfile.ZipFile(io.BytesIO(response.content))


def test_export_is_complete_and_holds_no_secrets(client, world):
    archive = _export(client, world["alpha"])
    names = set(archive.namelist())
    manifest = json.loads(archive.read("manifest.json"))
    cid = world["a_cid"]
    counts = _snapshot(cid)

    # Every table holding company rows is exported (or listed as excluded), with matching counts.
    for table, _ in privacy.company_tables():
        if table.name in privacy.EXPORT_EXCLUDED_TABLES:
            assert manifest["excluded_tables"][table.name]["rows"] == counts[table.name]
            assert f"json/{table.name}.json" not in names
            continue

        rows = json.loads(archive.read(f"json/{table.name}.json"))
        csv_lines = archive.read(f"csv/{table.name}.csv").decode("utf-8").strip().splitlines()
        assert len(rows) == manifest["tables"][table.name], table.name

        if table.name == "audit_logs":  # the export request itself is audited after the file was written
            assert counts[table.name] - 2 <= len(rows) < counts[table.name]
        else:
            assert len(rows) == counts[table.name], table.name

        assert len(csv_lines) - 1 >= len(rows), table.name  # header + rows (a value may hold a newline)
        assert all(row.get("company_id", cid) == cid for row in rows), table.name

    assert json.loads(archive.read("json/companies.json"))[0]["name"] == "Alpha Traders"

    # Seeded coverage: these tables really had rows to export.
    for name in ("users", "suppliers", "products", "locations", "inventory_levels", "inventory_transactions", "lots",
                 "lot_levels", "boms", "supplier_products", "purchase_orders", "transfer_orders", "demand_history",
                 "audit_logs", "alerts", "alert_rules", "api_keys", "webhook_endpoints", "integrations", "sso_configs",
                 "scim_tokens", "scim_group_members", "company_domains", "fx_rates", "privacy_settings"):
        assert manifest["tables"][name] >= 1, name

    # Nothing secret, nothing of the other company.
    blob = b"".join(archive.read(name) for name in names)

    for secret in SECRETS:
        assert secret.encode() not in blob, secret

    assert b"BETA" not in blob and b"Beta Imports" not in blob and BETA_EMAIL.encode() not in blob
    users = json.loads(archive.read("json/users.json"))
    assert {u["password_hash"] for u in users} == {privacy.REDACTED}
    assert users[0]["email"].endswith("@alpha.example.com")
    assert "password_hash" in manifest["redacted_columns"]["users"]
    assert json.loads(archive.read("json/alert_rules.json"))[0]["webhook_url"] == privacy.REDACTED
    assert json.loads(archive.read("json/integrations.json"))[0]["settings"] == {"note": "ALPHA settings"}

    # Audited, without personal data; the temporary file is gone.
    with SessionLocal() as db:
        row = db.query(AuditLog).filter(AuditLog.action == "PRIVACY_EXPORT").one()
        assert row.company_id == cid and "@" not in (row.details or "")


def test_export_csv_neutralises_spreadsheet_formulas():
    """Synced or user-typed text such as '=HYPERLINK(...)' must not run when the owner opens the CSV in Excel."""

    for text in ("=HYPERLINK(\"http://x\",\"y\")", "+1+1", "-2+3", "@SUM(A1)", "\tcmd", "\rcmd"):
        assert privacy._csv_value(text) == "'" + text

    assert privacy._csv_value("Hex Bolt M8") == "Hex Bolt M8"
    assert privacy._csv_value(-5) == -5 and privacy._csv_value(Decimal("-1.5")) == "-1.5"  # numbers stay numbers
    assert privacy._csv_value({"a": "=x"}) == '{"a":"=x"}'


def test_export_and_deletion_are_owner_only_and_never_an_api_key(client, world, monkeypatch):
    monkeypatch.setenv("API_KEY_PEPPER", "privacy-test-pepper-0123456789-abcdef-xyz")
    key = client.post("/api-keys", headers=world["alpha"], json={"name": "k", "scopes": ["admin"]}).json()["key"]

    for headers in (world["admin"], world["viewer"], {"X-API-Key": key}):
        assert client.post("/privacy/export", headers=headers).status_code == 403
        assert client.post("/privacy/delete-account", headers=headers, json={
            "password": PASSWORD, "confirmation": "DELETE Alpha Traders"}).status_code == 403
        assert client.get("/privacy/delete-account", headers=headers).status_code == 403
        assert client.put("/privacy/settings", headers=headers, json={"ip_mask_after_days": 7}).status_code == 403

    assert client.get("/privacy/settings", headers=world["admin"]).status_code == 200
    assert client.get("/privacy/settings", headers=world["viewer"]).status_code == 403
    assert client.get("/privacy/settings", headers={"X-API-Key": key}).status_code == 403
    assert client.post("/privacy/export", headers=world["alpha"]).status_code == 200


# ============================================================
# ACCOUNT DELETION
# ============================================================

def _delete(client, headers, **body):
    payload = {"password": PASSWORD, "confirmation": "DELETE Alpha Traders", **body}
    return client.post("/privacy/delete-account", headers=headers, json=payload)


def test_deletion_needs_password_mfa_and_the_exact_phrase(client, world, monkeypatch):
    h = world["alpha"]
    assert _delete(client, h, confirmation="DELETE Beta Imports").status_code == 422
    assert _delete(client, h, confirmation="delete alpha traders").status_code == 422
    assert _delete(client, h, password="Wrong-password-1").status_code == 400

    with SessionLocal() as db:
        db.get(User, world["a_uid"]).mfa_enabled_at = utcnow()
        db.commit()

    monkeypatch.setattr(mfa, "verify_second_factor", lambda db, user, code, recovery: code == "123456")
    assert _delete(client, h).status_code == 400  # MFA on: a code is required
    assert _delete(client, h, code="654321").status_code == 400

    response = _delete(client, h, code="123456")
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["pending"] and body["grace_days"] == 30 and body["backup_retention_days"] == 35
    assert "BACKUP_RETENTION_DAYS" in body["backup_note"] and body["backups_expire_at"]

    with SessionLocal() as db:
        actions = {a for (a,) in db.query(AuditLog.action).filter(AuditLog.company_id == world["a_cid"])}
        assert {"ACCOUNT_DELETION_REAUTH_FAILED", "ACCOUNT_DELETION_SCHEDULED"} <= actions

    assert _delete(client, h, code="123456").status_code == 409  # already scheduled


def test_pending_deletion_locks_the_company_until_cancelled(client, world, monkeypatch):
    monkeypatch.setenv("API_KEY_PEPPER", "privacy-test-pepper-0123456789-abcdef-xyz")
    key = {"X-API-Key": client.post("/api-keys", headers=world["alpha"], json={"name": "k", "scopes": ["read"]}).json()["key"]}
    assert client.get("/v1/products", headers=key).status_code == 200
    assert _delete(client, world["alpha"]).status_code == 202

    # Everyone but the owner is out: tokens, sign-in, API keys.
    assert client.get("/products", headers=world["admin"]).status_code == 403
    assert client.get("/products", headers=world["viewer"]).status_code == 403
    assert client.post("/auth/login", json={"email": "admin@alpha.example.com", "password": PASSWORD}).status_code == 403
    assert client.get("/v1/products", headers=key).status_code == 403

    # The owner signs in, reads and exports, but cannot change data.
    owner = client.post("/auth/login", json={"email": ALPHA_EMAIL, "password": PASSWORD})
    assert owner.status_code == 200
    h = auth_header(owner.json())
    assert client.get("/products", headers=h).status_code == 200
    assert client.post("/suppliers", headers=h, json={"name": "New", "lead_time": 2, "reliability": 0.9}).status_code == 403
    assert client.post("/privacy/export", headers=h).status_code == 200
    assert client.get("/privacy/delete-account", headers=h).json()["pending"] is True

    # The other company is unaffected; the nightly risk job skips the locked one.
    assert client.get("/products", headers=world["beta"]).status_code == 200
    from core import jobs

    with SessionLocal() as db:
        assert jobs.active_company_ids(db) == [world["b_cid"]]

    cancelled = client.post("/privacy/delete-account/cancel", headers=h)
    assert cancelled.status_code == 200 and cancelled.json()["pending"] is False
    assert client.post("/privacy/delete-account/cancel", headers=h).status_code == 409
    assert client.get("/products", headers=world["admin"]).status_code == 200
    assert client.get("/v1/products", headers=key).status_code == 200


def test_hard_delete_after_grace_removes_every_company_row(client, world):
    a, b = world["a_cid"], world["b_cid"]
    b_before = _snapshot(b)
    a_before = _snapshot(a)
    assert _delete(client, world["alpha"]).status_code == 202
    now = utcnow()

    with SessionLocal() as db:
        a_users = [uid for (uid,) in db.query(User.id).filter(User.company_id == a)]
        assert db.query(RefreshToken).filter(RefreshToken.user_id.in_(a_users)).count() >= 1

    # Inside the grace period nothing happens.
    result = privacy.run(SessionLocal, now=now + timedelta(days=29))
    assert result["status"] == "SUCCEEDED" and result["deleted_companies"] == 0
    still = _snapshot(a)
    assert {k: v for k, v in still.items() if k != "audit_logs"} == {k: v for k, v in a_before.items() if k != "audit_logs"}

    result = privacy.run(SessionLocal, now=now + timedelta(days=31))
    assert result["status"] == "SUCCEEDED" and result["deleted_companies"] == 1, result

    with SessionLocal() as db:
        assert db.get(Company, a) is None

        # Every table that references companies: nothing left of A, B untouched.
        for table in Base.metadata.sorted_tables:
            columns = [c for c in table.columns if any(fk.column.table.name == "companies" for fk in c.foreign_keys)]

            for column in columns:
                assert _count(db, table, column, a) == 0, table.name

        # Tables without a company column that point at A's users (refresh tokens; audit rows of no company).
        assert db.query(RefreshToken).filter(RefreshToken.user_id.in_(a_users)).count() == 0
        assert db.query(AuditLog).filter(AuditLog.user_id.in_(a_users)).count() == 0

        log = db.query(CompanyDeletionLog).filter(CompanyDeletionLog.former_company_id == a).one()
        assert log.total_rows == sum(log.row_counts.values()) and log.row_counts["products"] == a_before["products"]
        assert log.billing_status == "NOT_NEEDED" and log.backups_expire_at > log.deleted_at
        text = json.dumps({c.name: str(getattr(log, c.name)) for c in CompanyDeletionLog.__table__.columns})
        assert "alpha" not in text.lower() and "@" not in text

    after = _snapshot(b)
    # B's rows are all still there (B's own audit log grows with B's requests only).
    assert {k: v for k, v in after.items() if k != "audit_logs"} == {k: v for k, v in b_before.items() if k != "audit_logs"}
    assert client.post("/auth/login", json={"email": BETA_EMAIL, "password": PASSWORD}).status_code == 200
    assert client.post("/auth/login", json={"email": ALPHA_EMAIL, "password": PASSWORD}).status_code == 401

    # The day's run is recorded once; running again is a no-op.
    assert privacy.run(SessionLocal, now=now + timedelta(days=31))["status"] == "ALREADY_DONE"


def test_hard_delete_cancels_the_billing_subscription_best_effort(client, world, monkeypatch):
    import billing

    calls = []

    class FakeProvider:
        name = "paddle"

        def cancel_subscription(self, *, subscription_id):
            calls.append(subscription_id)

    with SessionLocal() as db:
        for cid in (world["a_cid"], world["b_cid"]):
            sub = db.query(Subscription).filter(Subscription.company_id == cid).first()

            if sub is None:
                pytest.skip("billing plans are not seeded in this configuration")

            sub.provider, sub.provider_subscription_id, sub.status = "paddle", f"sub_{cid}", "active"

        db.commit()

    monkeypatch.setattr(billing, "get_provider", lambda config=None: FakeProvider())

    with SessionLocal() as db:
        assert privacy.hard_delete_company(db, world["a_cid"]).billing_status == "CANCELLED"

    assert calls == [f"sub_{world['a_cid']}"]

    def broken():
        raise RuntimeError("provider down")

    monkeypatch.setattr(billing, "get_provider", lambda config=None: broken())

    with SessionLocal() as db:
        log = privacy.hard_delete_company(db, world["b_cid"])
        assert log.billing_status == "MANUAL" and log.billing_reference == f"paddle:sub_{world['b_cid']}"


# ============================================================
# RETENTION AND IP MASKING
# ============================================================

@pytest.mark.parametrize("value, masked", [
    ("203.0.113.77", "203.0.113.0/24"),
    ("2001:db8:1234:5678::9", "2001:db8:1234::/48"),
    ("::ffff:198.51.100.23", "198.51.100.0/24"),
    ("203.0.113.0/24", "203.0.113.0/24"),
    ("testclient", None),
    ("", None),
    (None, None),
])
def test_mask_ip(value, masked):
    assert privacy.mask_ip(value) == masked


def test_settings_validation_and_roles(client, world):
    h = world["alpha"]
    current = client.get("/privacy/settings", headers=h).json()
    assert current["ip_mask_after_days"] == 30 and current["audit_log_retention_days"] is None
    assert current["region"] == privacy.deployment_region() and current["minimums"]["demand_history_retention_days"] >= 90

    for body in ({"audit_log_retention_days": 30}, {"demand_history_retention_days": 30}, {"alert_retention_days": 7},
                 {"ip_mask_after_days": 400}, {"audit_log_retention_days": 100, "ip_mask_after_days": 200}):
        assert client.put("/privacy/settings", headers=h, json=body).status_code == 422, body

    ok = client.put("/privacy/settings", headers=h, json={"audit_log_retention_days": 365, "alert_retention_days": 90})
    assert ok.status_code == 200 and ok.json()["audit_log_retention_days"] == 365
    assert client.put("/privacy/settings", headers=h, json={"audit_log_retention_days": None}).json()["audit_log_retention_days"] is None
    assert client.put("/privacy/settings", headers=world["admin"], json={"alert_retention_days": 60}).status_code == 403
    assert client.get("/privacy/settings", headers=world["beta"]).json()["alert_retention_days"] is None  # isolated


def test_retention_purge_and_masking(client, world):
    a, b = world["a_cid"], world["b_cid"]
    now = utcnow()
    old, recent = now - timedelta(days=400), now - timedelta(days=5)

    with SessionLocal() as db:
        for cid in (a, b):
            product_id = db.query(DemandHistory.product_id).filter(DemandHistory.company_id == cid).first()[0]
            rule_id = db.query(AlertRule.id).filter(AlertRule.company_id == cid).scalar()

            for when, ip in ((old, "203.0.113.77"), (recent, "203.0.113.78"), (now - timedelta(days=60), "2001:db8:1:2::5")):
                db.add(AuditLog(company_id=cid, action="GET /x", method="GET", path="/x", ip_address=ip,
                                user_agent="Mozilla/5.0 test", created_at=when))

            db.add(DemandHistory(company_id=cid, product_id=product_id, date=old.date(), quantity=1))
            db.add(Alert(company_id=cid, rule_id=rule_id, type="STOCKOUT_WITHIN_DAYS", dedupe_key="old",
                         message="old", status="RESOLVED", resolved_at=old))
            db.add(Alert(company_id=cid, rule_id=rule_id, type="STOCKOUT_WITHIN_DAYS", dedupe_key="old-open",
                         message="old open", status="OPEN", created_at=old))
            db.add(AlertNotification(company_id=cid, rule_id=rule_id, channel="SLACK", kind="ALERTS",
                                     destination="d" * 64, status="SENT", attempted_at=old))

        db.add(AuditLog(company_id=None, action="LOGIN_FAILED", method="POST", path="/auth/login", ip_address="192.0.2.9",
                        details='{"email": "someone@example.com"}', created_at=now - timedelta(days=45)))
        db.commit()

    assert client.put("/privacy/settings", headers=world["alpha"], json={
        "audit_log_retention_days": 365, "demand_history_retention_days": 365, "alert_retention_days": 90,
        "ip_mask_after_days": 30,
    }).status_code == 200

    with SessionLocal() as db:
        counts = privacy.purge_company(db, a, now)
        assert counts["audit_logs"] == 1 and counts["demand_history"] == 1 and counts["alerts"] == 1
        assert counts["alert_notifications"] == 1 and counts["ips_masked"] >= 1
        assert privacy.purge_company(db, a, now)["ips_masked"] == 0  # idempotent

        ips = {r.ip_address: r.user_agent for r in db.query(AuditLog).filter(AuditLog.company_id == a, AuditLog.path == "/x")}
        assert ips == {"203.0.113.78": "Mozilla/5.0 test", "2001:db8:1::/48": None}
        assert db.query(Alert).filter(Alert.company_id == a, Alert.dedupe_key == "old-open").count() == 1  # open: kept

        # B keeps everything (its settings: keep forever); its old IPs are masked by its own default (30 days).
        privacy.purge_company(db, b, now)
        assert db.query(AuditLog).filter(AuditLog.company_id == b, AuditLog.path == "/x").count() == 3
        assert db.query(Alert).filter(Alert.company_id == b, Alert.dedupe_key == "old").count() == 1

        system = privacy.purge_system(db, now)
        assert system["ips_masked"] == 1
        row = db.query(AuditLog).filter(AuditLog.action == "LOGIN_FAILED").one()
        assert row.ip_address == "192.0.2.0/24" and row.details is None and row.user_agent is None


# ============================================================
# DATA RESIDENCY
# ============================================================

def test_registration_stamps_the_region_and_foreign_companies_are_refused(client, monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_REGION", "eu")
    tokens = register(client, "Euro GmbH", "owner@euro.example.com")
    headers = auth_header(tokens)

    with SessionLocal() as db:
        company = db.query(Company).filter(Company.name == "Euro GmbH").one()
        assert company.region == "eu"

    assert client.get("/products", headers=headers).status_code == 200

    # The same database seen from the North America stack: the EU company is never served.
    monkeypatch.setenv("DEPLOYMENT_REGION", "na")
    assert client.get("/products", headers=headers).status_code == 403
    login = client.post("/auth/login", json={"email": "owner@euro.example.com", "password": PASSWORD})
    assert login.status_code == 403 and "region" in login.json()["detail"]
    assert client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 403

    from core import jobs

    with SessionLocal() as db:
        assert company.id not in jobs.active_company_ids(db)
        with pytest.raises(AccessRefusedError):
            privacy.hard_delete_company(db, company.id)

    monkeypatch.setenv("DEPLOYMENT_REGION", "EU!")

    with pytest.raises(RuntimeError):
        privacy.validate_env()


def test_privacy_job_from_the_worker_cli(client, world, capsys):
    import worker

    assert worker.main(["run-once", "--job", "privacy"]) == 0
    assert worker.main(["run-once", "--job", "privacy"]) == 0
    assert "ALREADY_DONE" in capsys.readouterr().out

    with SessionLocal() as db:
        assert db.query(JobRun).filter(JobRun.job == "privacy", JobRun.company_id.is_(None)).one().status == "SUCCEEDED"


def test_backup_prune_rotates_old_files(tmp_path):
    import os
    import time

    from scripts.backup_db import prune_backups

    old, new = tmp_path / "backup_old.scdtbk", tmp_path / "backup_new.scdtbk"

    for path in (old, new):
        path.write_bytes(b"x")

    os.utime(old, (time.time() - 40 * 86400,) * 2)
    assert prune_backups(tmp_path, 35) == [old]
    assert new.exists() and not old.exists()
