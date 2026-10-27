"""
Public API keys (/v1, X-API-Key) and outbound webhooks.

No network: DNS resolution and the HTTP POST are replaced by recorders,
except one test that posts to a local HTTP server on 127.0.0.1.
"""

import http.server
import json
import random
import threading
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from core import api_keys, webhooks
from database.models import ApiKey, AuditLog, RiskSnapshot, User, WebhookDelivery, WebhookEndpoint
from database.session import SessionLocal, utcnow
from tests.conftest import PASSWORD, auth_header, register, seed_company


PEPPER = "test-pepper-0123456789-0123456789-abcdef"
PUBLIC_IP = "93.184.216.34"
HOOK = "https://hooks.example.com/scdt"


@pytest.fixture(autouse=True)
def pepper(monkeypatch):
    monkeypatch.setenv("API_KEY_PEPPER", PEPPER)
    monkeypatch.delenv("WEBHOOK_ALLOW_HTTP_LOCALHOST", raising=False)


@pytest.fixture
def sent(monkeypatch):
    """Fake DNS (a public address) and record every POST instead of sending it."""

    posts = []
    status = {"code": 200}

    monkeypatch.setattr(webhooks, "_resolve", lambda host, port: [PUBLIC_IP])

    def fake_post(address, parts, body, headers):
        posts.append({"address": address, "host": parts.hostname, "body": body, "headers": headers})
        return status["code"]

    monkeypatch.setattr(webhooks, "_post", fake_post)
    return SimpleNamespace(posts=posts, status=status)


def _key(client, owner, scopes=("read",), name="integration", **extra):
    response = client.post("/api-keys", headers=owner, json={"name": name, "scopes": list(scopes), **extra})
    assert response.status_code == 201, response.text
    return response.json()


def _kh(key: dict) -> dict:
    return {"X-API-Key": key["key"]}


def _endpoint(client, headers, events, url=HOOK):
    response = client.post("/webhook-endpoints", headers=headers, json={"url": url, "events": events})
    assert response.status_code == 201, response.text
    return response.json()


def _company_id(client, headers) -> int:
    return client.get("/auth/me", headers=headers).json()["company_id"]


# ============================================================
# KEYS: hashing, one-time display, lookup, revocation, expiry
# ============================================================

def test_key_is_shown_once_and_only_its_hmac_is_stored(client, company_a):
    created = _key(client, company_a, ["read"])
    key = created["key"]

    assert key.startswith(f"scdt_live_{created['prefix']}_") and len(key) == len("scdt_live_") + 12 + 1 + 43
    assert api_keys.parse_prefix(key) == created["prefix"]
    assert created["status"] == "ACTIVE" and created["scopes"] == ["read"]
    assert created["expires_at"] is not None

    with SessionLocal() as db:
        row = db.query(ApiKey).one()
        assert row.hashed_key == api_keys.hash_key(key) and len(row.hashed_key) == 64
        assert key not in json.dumps([row.hashed_key, row.prefix, row.name])

    listed = client.get("/api-keys", headers=company_a)
    assert listed.status_code == 200
    assert key not in listed.text and "key" not in listed.json()[0]
    assert listed.json()[0]["prefix"] == created["prefix"]

    # The key works; a different pepper (or a changed secret) does not match.
    assert client.get("/products", headers=_kh(created)).status_code == 200
    forged = key[:-1] + ("A" if key[-1] != "A" else "B")
    assert client.get("/products", headers={"X-API-Key": forged}).status_code == 401
    assert client.get("/products", headers={"X-API-Key": "scdt_live_nope"}).status_code == 401


def test_hash_depends_on_the_pepper(monkeypatch):
    key, _ = api_keys.generate()
    first = api_keys.hash_key(key)
    monkeypatch.setenv("API_KEY_PEPPER", PEPPER + "-rotated")
    assert api_keys.hash_key(key) != first


def test_without_a_pepper_keys_are_disabled(client, company_a, monkeypatch):
    key = _key(client, company_a)
    monkeypatch.delenv("API_KEY_PEPPER")

    assert client.post("/api-keys", headers=company_a, json={"name": "x", "scopes": ["read"]}).status_code == 503
    assert client.get("/products", headers=_kh(key)).status_code == 401

    with pytest.raises(RuntimeError):
        api_keys.validate_pepper("too-short")
    with pytest.raises(RuntimeError):
        api_keys.validate_pepper("CHANGE_ME_TO_A_LONG_RANDOM_STRING_PLEASE_0123")


def test_revoked_expired_and_orphaned_keys_get_401(client, company_a):
    revoked, expired, orphan = (_key(client, company_a, name=n) for n in ("r", "e", "o"))

    assert client.delete(f"/api-keys/{revoked['id']}", headers=company_a).json()["status"] == "REVOKED"
    assert client.get("/products", headers=_kh(revoked)).status_code == 401

    with SessionLocal() as db:
        db.query(ApiKey).filter(ApiKey.id == expired["id"]).update({ApiKey.expires_at: utcnow() - timedelta(seconds=1)})
        db.commit()
    assert client.get("/products", headers=_kh(expired)).status_code == 401
    assert {k["id"]: k["status"] for k in client.get("/api-keys", headers=company_a).json()}[expired["id"]] == "EXPIRED"

    # A key stops working when the user who created it is deactivated.
    assert client.get("/products", headers=_kh(orphan)).status_code == 200
    with SessionLocal() as db:
        db.query(User).update({User.is_active: False})
        db.commit()
    assert client.get("/products", headers=_kh(orphan)).status_code == 401


def test_last_used_is_written_at_most_once_a_minute(client, company_a):
    key = _key(client, company_a)

    client.get("/products", headers=_kh(key))
    with SessionLocal() as db:
        first = db.get(ApiKey, key["id"]).last_used_at
    assert first is not None

    client.get("/products", headers=_kh(key))
    with SessionLocal() as db:
        assert db.get(ApiKey, key["id"]).last_used_at == first


def test_key_and_bearer_together_are_refused(client, company_a):
    key = _key(client, company_a)
    assert client.get("/products", headers={**company_a, **_kh(key)}).status_code == 401


def test_key_management_validation(client, company_a):
    assert client.post("/api-keys", headers=company_a, json={"name": "x", "scopes": ["owner"]}).status_code == 422
    assert client.post("/api-keys", headers=company_a, json={"name": "x", "scopes": []}).status_code == 422
    assert client.post("/api-keys", headers=company_a,
                       json={"name": "x", "scopes": ["read"], "expires_in_days": 5000}).status_code == 422
    assert client.delete("/api-keys/999999", headers=company_a).status_code == 404


# ============================================================
# SCOPES AND ROLES
# ============================================================

def test_read_key_cannot_write(client, company_a):
    key = _key(client, company_a, ["read"])
    assert client.get("/suppliers", headers=_kh(key)).status_code == 200
    response = client.post("/suppliers", headers=_kh(key), json={"name": "S", "lead_time": 3, "reliability": 0.9})
    assert response.status_code == 403


def test_write_key_writes_data_but_not_settings(client, company_a):
    key = _key(client, company_a, ["read", "write"])

    response = client.post("/suppliers", headers=_kh(key), json={"name": "S", "lead_time": 3, "reliability": 0.9})
    assert response.status_code == 201

    assert client.get("/settings", headers=_kh(key)).status_code == 200
    assert client.put("/settings", headers=_kh(key), json={}).status_code == 403
    assert client.post("/alert-rules", headers=_kh(key), json={"name": "r", "type": "PO_OVERDUE"}).status_code == 403
    assert client.post("/jobs/run", headers=_kh(key), json={}).status_code == 403
    assert client.get("/audit-logs", headers=_kh(key)).status_code == 403
    assert client.get("/webhook-endpoints", headers=_kh(key)).status_code == 403


def test_admin_key_changes_settings(client, company_a):
    key = _key(client, company_a, ["admin"])
    assert client.post("/alert-rules", headers=_kh(key), json={"name": "r", "type": "PO_OVERDUE"}).status_code == 201
    assert client.get("/audit-logs", headers=_kh(key)).status_code == 200
    assert client.get("/webhook-endpoints", headers=_kh(key)).status_code == 200


@pytest.mark.parametrize("method, path", [
    ("GET", "/users"), ("POST", "/users"), ("PATCH", "/users/1"), ("GET", "/billing"),
    ("POST", "/billing/checkout"), ("GET", "/api-keys"), ("POST", "/api-keys"), ("DELETE", "/api-keys/1"),
    ("GET", "/auth/me"), ("POST", "/auth/change-password"), ("POST", "/auth/logout"),
])
def test_no_key_has_owner_powers(client, company_a, method, path):
    key = _key(client, company_a, ["read", "write", "admin"])
    response = client.request(method, path, headers=_kh(key), json={})
    assert response.status_code == 403, f"{method} {path} -> {response.status_code}"


def test_key_role_is_capped_by_its_creator(client, company_a):
    """An admin key of an owner later demoted to VIEWER only reads."""

    key = _key(client, company_a, ["admin"])

    with SessionLocal() as db:
        db.query(User).update({User.role: "VIEWER"})
        db.commit()

    assert client.get("/suppliers", headers=_kh(key)).status_code == 200
    response = client.post("/suppliers", headers=_kh(key), json={"name": "S", "lead_time": 3, "reliability": 0.9})
    assert response.status_code == 403
    assert api_keys.role_for("admin", "OWNER") == "ADMIN" and api_keys.role_for("write", "VIEWER") == "VIEWER"


def test_admins_cannot_manage_keys(client, company_a):
    client.post("/users", headers=company_a, json={"email": "adm@alpha.example.com", "password": PASSWORD, "role": "ADMIN"})
    admin = auth_header(client.post("/auth/login", json={"email": "adm@alpha.example.com", "password": PASSWORD}).json())
    assert client.post("/api-keys", headers=admin, json={"name": "x", "scopes": ["read"]}).status_code == 403
    assert client.get("/api-keys", headers=admin).status_code == 403


def test_audit_log_records_the_key_id(client, company_a):
    key = _key(client, company_a)
    client.get("/v1/products", headers=_kh(key))

    with SessionLocal() as db:
        row = db.query(AuditLog).filter(AuditLog.path == "/v1/products").one()
        assert json.loads(row.details)["api_key_id"] == key["id"]
        assert row.user_id is not None and row.company_id is not None
        assert key["key"] not in json.dumps([row.details, row.path, row.action])


def test_per_key_rate_limit(client, company_a, monkeypatch):
    from limits import parse
    from limits.storage import MemoryStorage
    from limits.strategies import FixedWindowRateLimiter

    from security import middleware

    one, two = _key(client, company_a, name="one"), _key(client, company_a, name="two")
    monkeypatch.setattr(middleware, "API_KEY_RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(middleware, "API_KEY_RATE_LIMIT", parse("3/minute"))
    # The limiter holds its storage weakly: keep a strong reference.
    storage = MemoryStorage()
    monkeypatch.setattr(middleware, "_api_key_storage", storage)
    monkeypatch.setattr(middleware, "_api_key_window", FixedWindowRateLimiter(storage))

    codes = [client.get("/locations", headers=_kh(one)).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    # Another key has its own budget.
    assert client.get("/locations", headers=_kh(two)).status_code == 200
    assert middleware.rate_limit_key(SimpleNamespace(state=SimpleNamespace(api_key_prefix="abc"))) == "api-key:abc"


def test_billing_plan_without_integrations_gets_402(client, company_a, monkeypatch):
    from core import billing

    key = _key(client, company_a)
    monkeypatch.setattr(billing, "enabled", lambda: True)
    monkeypatch.setattr(billing, "entitlements", lambda db, cid, lock=False: SimpleNamespace(
        limits={"integrations_allowed": False}, read_only=False, plan_name="Starter"))
    assert client.get("/products", headers=_kh(key)).status_code == 402

    monkeypatch.setattr(billing, "entitlements", lambda db, cid, lock=False: SimpleNamespace(
        limits={"integrations_allowed": True}, read_only=False, plan_name="Growth"))
    monkeypatch.setattr(billing, "get_subscription", lambda db, cid, lock=False: None)
    assert client.get("/products", headers=_kh(key)).status_code == 200


# ============================================================
# /v1 AND ITS DOCS
# ============================================================

def test_v1_serves_the_public_api(client, company_a):
    seed_company(client, company_a, "ALPHA")
    key = _key(client, company_a, ["read", "write"])

    v1 = client.get("/v1/products", headers=_kh(key))
    assert v1.status_code == 200 and v1.json() == client.get("/products", headers=company_a).json()
    assert client.get("/v1/products", headers=company_a).status_code == 200  # a bearer token works too
    assert client.get("/v1/products").status_code == 401
    created = client.post("/v1/suppliers", headers=_kh(key), json={"name": "V1", "lead_time": 2, "reliability": 0.9})
    assert created.status_code == 201

    # Not part of the public API.
    for path in ("/v1/users", "/v1/auth/me", "/v1/api-keys", "/v1/billing", "/v1/multi-agent"):
        assert client.get(path, headers=_kh(key)).status_code in (404, 405), path

    # Old unversioned paths still work for the dashboard.
    assert client.get("/products", headers=_kh(key)).status_code == 200


def test_v1_openapi_lists_only_public_endpoints_with_api_key_scheme(client):
    spec = client.get("/v1/openapi.json")
    assert spec.status_code == 200
    spec = spec.json()
    paths = set(spec["paths"])

    assert {"/products", "/purchase-orders/{order_id}", "/webhook-endpoints", "/alerts"} <= paths
    assert not any(p.startswith(("/users", "/auth", "/billing", "/api-keys", "/multi-agent")) for p in paths)
    assert spec["components"]["securitySchemes"]["ApiKey"] == {
        "type": "apiKey", "in": "header", "name": "X-API-Key",
        "description": spec["components"]["securitySchemes"]["ApiKey"]["description"],
    }
    assert {"ApiKey": []} in spec["paths"]["/products"]["get"]["security"]

    docs = client.get("/v1/docs")
    assert docs.status_code == 200 and "/v1/openapi.json" in docs.text
    assert "cdn.jsdelivr.net" in docs.headers["content-security-policy"]


# ============================================================
# WEBHOOKS: signatures, URLs, SSRF
# ============================================================

def test_signature_round_trip_and_tampering():
    body = b'{"id":"evt_1"}'
    header = webhooks.sign("whsec_x", 1_700_000_000, body)

    assert header.startswith("t=1700000000,v1=")
    assert webhooks.verify_signature("whsec_x", header, body, now=1_700_000_100)
    assert not webhooks.verify_signature("whsec_x", header, body + b" ", now=1_700_000_100)
    assert not webhooks.verify_signature("whsec_y", header, body, now=1_700_000_100)
    assert not webhooks.verify_signature("whsec_x", header, body, now=1_700_000_000 + 301)  # replay
    assert not webhooks.verify_signature("whsec_x", "garbage", body)
    assert not webhooks.verify_signature("whsec_x", None, body)


@pytest.mark.parametrize("url", [
    "http://hooks.example.com/x", "https://user:pw@hooks.example.com/x", "https://10.0.0.5/x",
    "https://127.0.0.1/x", "https://169.254.169.254/latest/meta-data", "https://[::1]/x", "https://localhost/x",
    "https://intranet/x", "https://db.internal/x", "ftp://hooks.example.com/x", "https://hooks.example.com/a b",
    "https://100.64.0.1/x", "https://[::ffff:10.0.0.1]/x",
])
def test_unsafe_urls_are_refused(url):
    with pytest.raises(ValueError):
        webhooks.validate_url(url)


def test_http_localhost_only_with_the_dev_flag(monkeypatch):
    with pytest.raises(ValueError):
        webhooks.validate_url("http://127.0.0.1:8080/hook")

    monkeypatch.setenv("WEBHOOK_ALLOW_HTTP_LOCALHOST", "true")
    assert webhooks.validate_url("http://127.0.0.1:8080/hook")
    with pytest.raises(ValueError):
        webhooks.validate_url("http://hooks.example.com/hook")


@pytest.mark.parametrize("addresses", [["10.0.0.7"], ["192.168.1.2"], [PUBLIC_IP, "172.16.0.1"], ["fe80::1"], ["::1"]])
def test_dns_resolving_to_private_addresses_is_blocked(monkeypatch, addresses):
    monkeypatch.setattr(webhooks, "_resolve", lambda host, port: addresses)
    calls = []
    monkeypatch.setattr(webhooks, "_post", lambda *a: calls.append(a) or 200)

    with pytest.raises(webhooks.UnsafeDestination):
        webhooks.resolve_destination(HOOK)

    endpoint = SimpleNamespace(url=HOOK, secret="whsec_x")
    delivery = SimpleNamespace(payload="{}", event="alert.created", delivery_id="d")
    with pytest.raises(webhooks.DeliveryError):
        webhooks.send(endpoint, delivery, utcnow())
    assert calls == []


def test_connects_to_the_checked_address(monkeypatch, sent):
    parts, address = webhooks.resolve_destination(HOOK)
    assert address == PUBLIC_IP and parts.hostname == "hooks.example.com"


class _Recorder(http.server.BaseHTTPRequestHandler):
    received = []
    status = 302

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).received.append((dict(self.headers), body))
        self.send_response(type(self).status)
        self.send_header("Location", "http://169.254.169.254/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def test_real_post_is_signed_and_never_follows_redirects(monkeypatch):
    monkeypatch.setenv("WEBHOOK_ALLOW_HTTP_LOCALHOST", "true")
    server = http.server.HTTPServer(("127.0.0.1", 0), _Recorder)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _Recorder.received = []

    try:
        url = f"http://127.0.0.1:{server.server_port}/hook?x=1"
        endpoint = SimpleNamespace(url=url, secret="whsec_local")
        delivery = SimpleNamespace(payload='{"id":"evt_1"}', event="import.completed", delivery_id="del-1")
        now = utcnow()

        assert webhooks.send(endpoint, delivery, now) == 302  # reported as a failure by attempt()
        assert len(_Recorder.received) == 1  # the redirect was not followed

        headers, body = _Recorder.received[0]
        assert body == b'{"id":"evt_1"}'
        assert headers["X-SCDT-Event"] == "import.completed" and headers["X-SCDT-Delivery"] == "del-1"
        assert webhooks.verify_signature("whsec_local", headers["X-SCDT-Signature"], body)
    finally:
        server.shutdown()
        server.server_close()


# ============================================================
# WEBHOOKS: retries, backoff, auto-disable
# ============================================================

def test_backoff_schedule_is_exponential_with_bounded_jitter():
    minutes = [webhooks.nominal_delay(n).total_seconds() / 60 for n in range(1, 8)]
    assert minutes == [1, 3, 9, 27, 81, 243, 720]
    total_hours = sum(minutes) / 60
    assert 15 < total_hours < 24

    rng = random.Random(7)  # noqa: S311  (retry jitter, not a secret)
    for n in range(1, 8):
        delay = webhooks.backoff(n, rng).total_seconds()
        nominal = webhooks.nominal_delay(n).total_seconds()
        assert nominal * 0.9 <= delay <= nominal * 1.1


def _queue(client, owner, events=("import.completed",)):
    endpoint = _endpoint(client, owner, list(events))

    with SessionLocal() as db:
        company_id = db.get(WebhookEndpoint, endpoint["id"]).company_id
        assert webhooks.emit(db, company_id, "import.completed", {"import": "products", "created": 1, "updated": 0}) == 1
        db.commit()
        delivery_id = db.query(WebhookDelivery.id).filter(WebhookDelivery.endpoint_id == endpoint["id"]).scalar()

    return endpoint, delivery_id


def test_failed_attempts_retry_then_give_up(client, company_a, sent, monkeypatch):
    monkeypatch.setenv("WEBHOOK_MAX_ATTEMPTS", "3")
    endpoint, delivery_id = _queue(client, company_a)
    sent.status["code"] = 500
    now = utcnow()

    with SessionLocal() as db:
        assert webhooks.attempt(db, delivery_id, now) == "RETRY"
        row = db.get(WebhookDelivery, delivery_id)
        assert row.attempts == 1 and row.last_status_code == 500 and row.last_error == "HTTP 500"
        first_retry = row.next_attempt_at
        assert timedelta(seconds=54) <= first_retry - now <= timedelta(seconds=66)

        # Not due yet: nothing is sent.
        assert webhooks.attempt(db, delivery_id, now + timedelta(seconds=10)) == "SKIPPED"
        assert webhooks.attempt(db, delivery_id, first_retry) == "RETRY"
        later = db.get(WebhookDelivery, delivery_id).next_attempt_at
        assert timedelta(minutes=2.7) <= later - first_retry <= timedelta(minutes=3.3)
        assert webhooks.attempt(db, delivery_id, later) == "FAILED"
        row = db.get(WebhookDelivery, delivery_id)
        assert row.status == "FAILED" and row.attempts == 3 and row.next_attempt_at is None
        assert db.get(WebhookEndpoint, endpoint["id"]).consecutive_failures == 1

    assert len(sent.posts) == 3
    # Every attempt is signed with the endpoint's secret; the delivery id stays the same.
    assert len({p["headers"]["X-SCDT-Delivery"] for p in sent.posts}) == 1
    assert all(webhooks.verify_signature(endpoint["secret"], p["headers"]["X-SCDT-Signature"], p["body"],
                                         tolerance=10**6) for p in sent.posts)


def test_success_resets_failures_and_records_delivery(client, company_a, sent):
    endpoint, delivery_id = _queue(client, company_a)

    with SessionLocal() as db:
        db.get(WebhookEndpoint, endpoint["id"]).consecutive_failures = 3
        db.commit()
        assert webhooks.attempt(db, delivery_id) == "SUCCEEDED"
        row = db.get(WebhookDelivery, delivery_id)
        assert row.status == "SUCCEEDED" and row.delivered_at is not None and row.last_status_code == 200
        assert db.get(WebhookEndpoint, endpoint["id"]).consecutive_failures == 0
        # Already done: a second sender skips it.
        assert webhooks.attempt(db, delivery_id) == "SKIPPED"

    log = client.get(f"/webhook-endpoints/{endpoint['id']}/deliveries", headers=company_a).json()
    assert log[0]["status"] == "SUCCEEDED" and log[0]["payload_size"] > 0 and len(log[0]["payload_sha256"]) == 64


def test_endpoint_is_disabled_after_consecutive_failed_deliveries(client, company_a, sent, monkeypatch):
    monkeypatch.setenv("WEBHOOK_MAX_ATTEMPTS", "1")
    monkeypatch.setenv("WEBHOOK_DISABLE_AFTER", "2")
    sent.status["code"] = 503
    endpoint = _endpoint(client, company_a, ["import.completed"])
    company_id = _company_id(client, company_a)

    with SessionLocal() as db:
        for n in range(3):
            webhooks.emit(db, company_id, "import.completed", {"import": "products", "created": n, "updated": 0})
        db.commit()

    counts = webhooks.deliver_due(SessionLocal)
    assert counts == {"FAILED": 2, "CANCELLED": 1}

    state = client.get(f"/webhook-endpoints/{endpoint['id']}", headers=company_a).json()
    assert state["is_active"] is False and "2 failed deliveries" in state["disabled_reason"]

    # Disabled endpoints get no new events; re-enabling resets the count.
    with SessionLocal() as db:
        assert webhooks.emit(db, company_id, "import.completed", {"import": "x", "created": 0, "updated": 0}) == 0
    again = client.patch(f"/webhook-endpoints/{endpoint['id']}", headers=company_a, json={"is_active": True}).json()
    assert again["is_active"] is True and again["consecutive_failures"] == 0


def test_ssrf_block_counts_as_a_failed_attempt(client, company_a, monkeypatch, sent):
    endpoint, delivery_id = _queue(client, company_a)
    monkeypatch.setattr(webhooks, "_resolve", lambda host, port: ["10.1.2.3"])

    with SessionLocal() as db:
        assert webhooks.attempt(db, delivery_id) == "RETRY"
        assert db.get(WebhookDelivery, delivery_id).last_error == "Blocked address"
    assert sent.posts == []


def test_secret_shown_once_and_rotation(client, company_a, sent):
    endpoint = _endpoint(client, company_a, ["import.completed"])
    assert endpoint["secret"].startswith("whsec_")
    assert "secret" not in client.get(f"/webhook-endpoints/{endpoint['id']}", headers=company_a).json()
    assert endpoint["secret"] not in client.get("/webhook-endpoints", headers=company_a).text

    rotated = client.post(f"/webhook-endpoints/{endpoint['id']}/rotate-secret", headers=company_a).json()
    assert rotated["secret"] != endpoint["secret"] and rotated["secret_rotated_at"]

    bad = client.post("/webhook-endpoints", headers=company_a, json={"url": "https://10.0.0.1/x", "events": ["risk.changed"]})
    assert bad.status_code == 422 and "10.0.0.1" not in bad.text
    assert client.post("/webhook-endpoints", headers=company_a,
                       json={"url": HOOK, "events": ["user.deleted"]}).status_code == 422


def test_viewer_cannot_manage_webhooks(client, company_a):
    client.post("/users", headers=company_a, json={"email": "v@alpha.example.com", "password": PASSWORD, "role": "VIEWER"})
    viewer = auth_header(client.post("/auth/login", json={"email": "v@alpha.example.com", "password": PASSWORD}).json())
    assert client.get("/webhook-endpoints", headers=viewer).status_code == 403
    assert client.post("/webhook-endpoints", headers=viewer, json={"url": HOOK, "events": ["risk.changed"]}).status_code == 403


# ============================================================
# EVENTS: one per hook
# ============================================================

def _payloads(sent, event):
    return [json.loads(p["body"]) for p in sent.posts if p["headers"]["X-SCDT-Event"] == event]


def test_purchase_order_received_is_sent_right_after_the_request(client, company_a, sent):
    seeded = seed_company(client, company_a, "ALPHA")
    _endpoint(client, company_a, ["purchase_order.received"])
    order = client.post("/purchase-orders", headers=company_a, json={
        "product_id": seeded["safe"]["id"], "quantity": 40, "expected_date": date.today().isoformat(),
    }).json()

    assert client.patch(f"/purchase-orders/{order['id']}", headers=company_a, json={"status": "RECEIVED"}).status_code == 200

    (event,) = _payloads(sent, "purchase_order.received")
    assert event["type"] == "purchase_order.received" and event["id"].startswith("evt_")
    assert event["data"]["purchase_order_id"] == order["id"]
    assert event["data"]["product_code"] == "ALPHA-001" and event["data"]["quantity"] == "40.0000"
    assert sent.posts[0]["host"] == "hooks.example.com" and sent.posts[0]["address"] == PUBLIC_IP
    assert "owner@alpha" not in json.dumps(event)

    with SessionLocal() as db:
        assert db.query(WebhookDelivery).one().status == "SUCCEEDED"


def test_import_completed(client, company_a, sent):
    _endpoint(client, company_a, ["import.completed"])
    response = client.post("/products/bulk", headers=company_a, json={"items": [
        {"product_code": "IMP-1", "name": "Imported", "daily_demand": 1, "price": 2},
    ]})
    assert response.status_code == 200, response.text

    (event,) = _payloads(sent, "import.completed")
    assert event["data"] == {"import": "products", "created": 1, "updated": 0}

    # A failed (rolled back) import sends nothing.
    client.post("/products/bulk", headers=company_a, json={"items": [
        {"product_code": "IMP-2", "name": "x", "daily_demand": 1, "price": 2, "supplier_id": 999999},
    ]})
    assert len(_payloads(sent, "import.completed")) == 1


def test_alert_created_and_not_sent_twice(client, company_a, sent, monkeypatch):
    monkeypatch.setenv("JOB_API_COOLDOWN_SECONDS", "0")
    seed_company(client, company_a, "ALPHA")
    _endpoint(client, company_a, ["alert.created"])
    client.post("/alert-rules", headers=company_a, json={"name": "stockouts", "type": "STOCKOUT_WITHIN_DAYS"})

    assert client.post("/jobs/run", headers=company_a, json={}).json()["status"] == "SUCCEEDED"
    events = _payloads(sent, "alert.created")
    assert events and {e["data"]["product_code"] for e in events} == {"ALPHA-002"}
    assert set(events[0]["data"]) >= {"alert_id", "rule_id", "severity", "type", "product_id", "location_id"}

    # The same alerts are refreshed, not re-raised: nothing new is sent.
    client.post("/jobs/run", headers=company_a, json={"force": True})
    assert len(_payloads(sent, "alert.created")) == len(events)

    # Emitting an already-emitted event again is a no-op (stable event ids).
    with SessionLocal() as db:
        from database.models import Alert

        alerts = db.query(Alert).all()
        assert webhooks.emit_alerts_created(db, alerts[0].company_id, alerts) == 0


def test_risk_changed_between_snapshots(client, company_a, sent):
    from core import jobs

    seed_company(client, company_a, "ALPHA")
    _endpoint(client, company_a, ["risk.changed"])
    company_id = _company_id(client, company_a)
    today = date.today()

    with SessionLocal() as db:
        jobs.run_company(db, company_id, today=today - timedelta(days=1), trigger="cli")
        # Yesterday ALPHA-001 was HIGH; today's analysis says otherwise.
        rows = db.query(RiskSnapshot).filter(RiskSnapshot.location_id.is_(None)).all()
        safe = next(r for r in rows if r.overall_risk != "HIGH")
        safe.overall_risk = "HIGH"
        db.commit()
        product_id = safe.product_id
        run = jobs.run_company(db, company_id, today=today, trigger="cli")
        assert run.status == "SUCCEEDED" and run.counts["risk_changed_events"] == 1

    webhooks.deliver_due(SessionLocal)
    (event,) = _payloads(sent, "risk.changed")
    assert event["data"]["product_id"] == product_id and event["data"]["previous_risk"] == "HIGH"
    assert event["data"]["snapshot_date"] == today.isoformat()


# ============================================================
# TENANT ISOLATION
# ============================================================

def test_keys_and_webhooks_are_isolated(client, sent):
    a_owner = auth_header(register(client, "Alpha Traders", "owner@alpha.example.com"))
    b_owner = auth_header(register(client, "Beta Imports", "owner@beta.example.com"))
    seed_company(client, a_owner, "ALPHA")
    b = seed_company(client, b_owner, "BETA")

    a_key = _key(client, a_owner, ["admin"])
    b_key = _key(client, b_owner, ["read"])
    a_hook = _endpoint(client, a_owner, ["import.completed"], url="https://alpha.example.com/hook")
    b_hook = _endpoint(client, b_owner, ["import.completed"], url="https://beta.example.com/hook")

    # A's key reads only A, never B's records.
    for path in ("/v1/products", "/v1/suppliers", "/v1/webhook-endpoints", "/products"):
        response = client.get(path, headers=_kh(a_key))
        assert response.status_code == 200 and "BETA" not in response.text and "beta.example" not in response.text
    assert client.get(f"/v1/products/{b['risky']['id']}", headers=_kh(a_key)).status_code == 404

    # B's endpoint and keys are invisible and untouchable for A.
    hid = b_hook["id"]
    assert client.get(f"/v1/webhook-endpoints/{hid}", headers=_kh(a_key)).status_code == 404
    assert client.patch(f"/webhook-endpoints/{hid}", headers=a_owner, json={"is_active": False}).status_code == 404
    assert client.post(f"/webhook-endpoints/{hid}/rotate-secret", headers=a_owner).status_code == 404
    assert client.get(f"/webhook-endpoints/{hid}/deliveries", headers=a_owner).status_code == 404
    assert client.delete(f"/webhook-endpoints/{hid}", headers=a_owner).status_code == 404
    assert client.delete(f"/api-keys/{b_key['id']}", headers=a_owner).status_code == 404
    assert b_key["prefix"] not in client.get("/api-keys", headers=a_owner).text
    assert client.get("/products", headers=_kh(b_key)).status_code == 200  # still valid

    # company_id in the body is ignored.
    b_company = _company_id(client, b_owner)
    own = client.post("/webhook-endpoints", headers=a_owner,
                      json={"url": "https://alpha.example.com/2", "events": ["risk.changed"], "company_id": b_company})
    assert own.status_code == 201
    assert own.json()["id"] not in {e["id"] for e in client.get("/webhook-endpoints", headers=b_owner).json()}

    # B's import goes to B's endpoint only.
    client.post("/products/bulk", headers=b_owner, json={"items": [
        {"product_code": "BETA-NEW", "name": "n", "daily_demand": 1, "price": 1}]})
    assert [p["host"] for p in sent.posts] == ["beta.example.com"]

    with SessionLocal() as db:
        assert db.query(WebhookDelivery).filter(WebhookDelivery.endpoint_id == a_hook["id"]).count() == 0
