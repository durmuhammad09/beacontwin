"""
Subscription billing (core.billing, billing/, /billing endpoints).

No network: provider HTTP calls are answered from recorded fixtures in
tests/fixtures/billing, and webhooks are signed here with a test secret.
"""

import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests
from fastapi.routing import APIRoute

from billing import config as billing_config
from billing.base import WebhookVerificationError
from billing.paddle import PaddleProvider
from billing.stripe import StripeProvider
from core import billing
from database.models import BillingEvent, Plan, Product, Subscription, UsageCounter
from database.session import SessionLocal, utcnow
from main import app
from security.dependencies import BILLING_EXEMPT_POSTS, BILLING_EXEMPT_PREFIXES, get_current_user
from tests.conftest import PASSWORD, auth_header, register


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "billing"

PADDLE_SECRET = "pdl_ntfset_test_secret_0123456789"
STRIPE_SECRET = "whsec_test_secret_0123456789"

PADDLE_ENV = {
    "BILLING_PROVIDER": "paddle",
    "PADDLE_ENVIRONMENT": "sandbox",
    "PADDLE_API_KEY": "pdl_sdbx_apikey_test_0123456789",
    "PADDLE_WEBHOOK_SECRET": PADDLE_SECRET,
    "PADDLE_PRICE_STARTER": "pri_starter_recorded",
    "PADDLE_PRICE_GROWTH": "pri_growth_recorded",
}

STRIPE_ENV = {
    "BILLING_PROVIDER": "stripe",
    "STRIPE_API_KEY": "sk_test_0123456789abcdef",
    "STRIPE_WEBHOOK_SECRET": STRIPE_SECRET,
    "STRIPE_PRICE_STARTER": "price_starter_recorded",
    "STRIPE_PRICE_GROWTH": "price_growth_recorded",
}


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# ------------------------------------------------------------
# Helpers (also used by tests/test_tenant_isolation.py)
# ------------------------------------------------------------

def use_env(monkeypatch, env: dict) -> None:
    for name in ("BILLING_PROVIDER", "PADDLE_PRICE_ENTERPRISE", "STRIPE_PRICE_ENTERPRISE"):
        monkeypatch.delenv(name, raising=False)

    for name, value in env.items():
        monkeypatch.setenv(name, value)


def company_id(client, headers) -> int:
    return client.get("/auth/me", headers=headers).json()["company_id"]


def sign_paddle(body: bytes, secret: str = PADDLE_SECRET, ts=None) -> str:
    ts = int(time.time()) if ts is None else ts
    digest = hmac.new(secret.encode(), f"{ts}:".encode() + body, hashlib.sha256).hexdigest()
    return f"ts={ts};h1={digest}"


def sign_stripe(body: bytes, secret: str = STRIPE_SECRET, ts=None) -> str:
    ts = int(time.time()) if ts is None else ts
    digest = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


def paddle_event(
    event_id="evt_1", event_type="subscription.updated", occurred_at="2026-10-17T10:05:00Z",
    subscription_id="sub_01h04vsc0qhwtsbsxh3422wjs4", status="active", company_ref=None, checkout_ref=None,
    customer_id="ctm_01gysfvfy7vqhpzkq8rjmrq7an", price_id="pri_starter_recorded", quantity=1,
    period_end="2030-01-01T00:00:00Z",
) -> dict:
    payload = fixture("paddle_subscription_created.json")
    payload.update(event_id=event_id, event_type=event_type, occurred_at=occurred_at)
    data = payload["data"]
    data.update(id=subscription_id, status=status, customer_id=customer_id)
    data["items"][0]["price"]["id"] = price_id
    data["items"][0]["quantity"] = quantity
    data["current_billing_period"]["ends_at"] = period_end
    data["custom_data"] = {k: v for k, v in (("company_id", company_ref), ("checkout_ref", checkout_ref)) if v}
    return payload


def post_paddle(client, payload, signature=None, body=None):
    body = body if body is not None else json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}

    if signature is not False:
        headers["Paddle-Signature"] = signature or sign_paddle(body)

    return client.post("/billing/webhooks/paddle", content=body, headers=headers)


class FakeResponse:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self.content = json.dumps(body).encode() if body is not None else b""
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


class FakeHttp:
    """Stands in for requests.request: records calls, answers from a queue."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        answer = self.responses.pop(0)

        if isinstance(answer, Exception):
            raise answer

        return answer


def fake_http(monkeypatch, *responses) -> FakeHttp:
    fake = FakeHttp(*responses)
    monkeypatch.setattr("billing.http.requests.request", fake)
    return fake


def subscription_of(cid: int) -> Subscription:
    with SessionLocal() as db:
        sub = db.query(Subscription).filter(Subscription.company_id == cid).one()
        db.expunge(sub)
        return sub


def update_subscription(cid: int, **values) -> None:
    with SessionLocal() as db:
        db.query(Subscription).filter(Subscription.company_id == cid).update(values)
        db.commit()


def start_checkout(client, headers, monkeypatch, plan="STARTER") -> str:
    """Owner opens a checkout; returns the checkout_ref we stored."""

    fake_http(monkeypatch, FakeResponse(201, fixture("paddle_transaction_created.json")))
    response = client.post("/billing/checkout", headers=headers, json={"plan_code": plan})
    assert response.status_code == 200, response.text
    return subscription_of(company_id(client, headers)).checkout_ref


def bind_paddle(client, headers, monkeypatch, **event) -> int:
    """Checkout + the first subscription webhook; returns the company id."""

    cid = company_id(client, headers)
    ref = start_checkout(client, headers, monkeypatch)
    response = post_paddle(client, paddle_event(company_ref=str(cid), checkout_ref=ref, **event))
    assert response.json()["outcome"] == "applied", response.text
    return cid


# ------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------

@pytest.fixture
def paddle(monkeypatch):
    use_env(monkeypatch, PADDLE_ENV)


@pytest.fixture
def owner(paddle, client):
    return auth_header(register(client, "Paying Co", "owner@paying.example.com"))


@pytest.fixture
def tiny(owner, client):
    """The owner's company on a tiny plan: 2 products, 2 locations, 2 users, 2 AI questions."""

    cid = company_id(client, owner)

    with SessionLocal() as db:
        db.add(Plan(code="TINY", name="Tiny", is_public=False, sort_order=99, limits={
            "max_products": 2, "max_locations": 2, "max_users": 2, "ai_queries_per_month": 2,
            "integrations_allowed": False,
        }))
        db.commit()

    update_subscription(cid, plan_code="TINY")
    return owner


def product(code):
    return {"product_code": code, "name": f"Product {code}", "daily_demand": 1, "price": 1}


# ------------------------------------------------------------
# Billing off (the default)
# ------------------------------------------------------------

def test_billing_is_disabled_by_default(client, company_a):
    assert billing_config.load().provider == "none"

    overview = client.get("/billing", headers=company_a).json()
    assert overview["enabled"] is False
    assert (overview["plan"]["code"], overview["status"], overview["read_only"]) == ("UNLIMITED", "active", False)
    assert overview["plan"]["limits"]["max_products"] is None

    # No limits, no metering, no webhook.
    for n in range(4):
        assert client.post("/locations", headers=company_a, json={"code": f"L{n}", "name": "x"}).status_code == 201
    assert client.post("/multi-agent", headers=company_a, json={"query": "show my inventory"}).status_code == 200

    with SessionLocal() as db:
        assert db.query(UsageCounter).count() == 0

    assert client.post("/billing/webhooks/paddle", content=b"{}").status_code == 404
    assert client.post("/billing/checkout", headers=company_a, json={"plan_code": "STARTER"}).status_code == 409


def test_old_companies_without_a_subscription_are_never_limited(paddle, client):
    headers = auth_header(register(client, "Legacy Co", "owner@legacy.example.com"))
    cid = company_id(client, headers)

    with SessionLocal() as db:
        db.query(Subscription).filter(Subscription.company_id == cid).delete()
        db.commit()

    overview = client.get("/billing", headers=headers).json()
    assert (overview["plan"]["code"], overview["read_only"]) == ("UNLIMITED", False)
    assert client.post("/products", headers=headers, json=product("P1")).status_code == 201


# ------------------------------------------------------------
# Configuration
# ------------------------------------------------------------

@pytest.mark.parametrize("env, message", [
    ({"BILLING_PROVIDER": "paypal"}, "BILLING_PROVIDER"),
    ({**PADDLE_ENV, "PADDLE_API_KEY": ""}, "PADDLE_API_KEY"),
    ({**PADDLE_ENV, "PADDLE_WEBHOOK_SECRET": "CHANGE_ME"}, "PADDLE_WEBHOOK_SECRET"),
    ({**PADDLE_ENV, "PADDLE_ENVIRONMENT": "live"}, "PADDLE_ENVIRONMENT"),
    ({**STRIPE_ENV, "STRIPE_API_KEY": "change_me"}, "STRIPE_API_KEY"),
    ({"BILLING_TRIAL_DAYS": "0"}, "BILLING_TRIAL_DAYS"),
    ({"BILLING_TRIAL_DAYS": "two weeks"}, "BILLING_TRIAL_DAYS"),
    ({"BILLING_RETURN_URL": "javascript:alert(1)"}, "BILLING_RETURN_URL"),
])
def test_unusable_configuration_is_refused(monkeypatch, env, message):
    use_env(monkeypatch, env)

    with pytest.raises(RuntimeError, match=message):
        billing_config.load()


def test_env_example_placeholders_are_refused(monkeypatch):
    example = (Path(__file__).resolve().parent.parent / ".env.example").read_text(encoding="utf-8")
    values = dict(line.split("=", 1) for line in example.splitlines() if "=" in line and not line.startswith("#"))
    assert values["BILLING_PROVIDER"] == "none"

    use_env(monkeypatch, {"BILLING_PROVIDER": "paddle", "PADDLE_API_KEY": values["PADDLE_API_KEY"],
                          "PADDLE_WEBHOOK_SECRET": values["PADDLE_WEBHOOK_SECRET"]})
    with pytest.raises(RuntimeError):
        billing_config.load()


def test_config_maps_prices_to_plans(paddle):
    config = billing_config.load()
    assert config.price_id("STARTER") == "pri_starter_recorded"
    assert config.plan_for_price("pri_growth_recorded") == "GROWTH"
    assert config.plan_for_price("pri_unknown") is None
    assert "apikey" not in repr(config)  # secrets are kept out of repr / logs


# ------------------------------------------------------------
# Trial on registration
# ------------------------------------------------------------

def test_registration_starts_a_14_day_trial(owner, client):
    overview = client.get("/billing", headers=owner).json()

    assert (overview["enabled"], overview["provider"]) == (True, "paddle")
    assert (overview["status"], overview["plan"]["code"], overview["read_only"]) == ("trialing", "GROWTH", False)
    trial_end = datetime.fromisoformat(overview["trial_ends_at"])
    assert timedelta(days=13, hours=23) < trial_end - utcnow() <= timedelta(days=14)

    codes = [p["code"] for p in overview["plans"]]
    assert codes == ["STARTER", "GROWTH", "ENTERPRISE"]  # the internal plan is never offered
    assert {p["code"]: p["purchasable"] for p in overview["plans"]}["ENTERPRISE"] is False


def test_billing_endpoints_are_owner_only(owner, client):
    client.post("/users", headers=owner, json={"email": "admin@paying.example.com", "password": PASSWORD,
                                               "role": "ADMIN"})
    admin = auth_header(client.post("/auth/login", json={"email": "admin@paying.example.com",
                                                         "password": PASSWORD}).json())

    assert client.get("/billing", headers=admin).status_code == 403
    assert client.get("/billing/portal", headers=admin).status_code == 403
    assert client.post("/billing/checkout", headers=admin, json={"plan_code": "STARTER"}).status_code == 403
    assert client.get("/billing").status_code == 401


# ------------------------------------------------------------
# Webhook signatures
# ------------------------------------------------------------

def _rejected(response):
    assert response.status_code == 400, response.text

    with SessionLocal() as db:
        assert db.query(BillingEvent).count() == 0


def test_webhook_with_bad_signature_is_rejected(owner, client):
    payload = paddle_event()
    body = json.dumps(payload).encode()
    _rejected(post_paddle(client, payload, signature=sign_paddle(body, secret="wrong-secret")))


def test_webhook_without_signature_is_rejected(owner, client):
    _rejected(post_paddle(client, paddle_event(), signature=False))


@pytest.mark.parametrize("header", ["garbage", "ts=abc;h1=00", "h1=00", "ts=123", "ts=;h1="])
def test_webhook_with_malformed_signature_is_rejected(owner, client, header):
    _rejected(post_paddle(client, paddle_event(), signature=header))


@pytest.mark.parametrize("offset", [-301, 301, -86400])
def test_webhook_with_stale_or_future_timestamp_is_rejected(owner, client, offset):
    body = json.dumps(paddle_event()).encode()
    _rejected(post_paddle(client, None, body=body, signature=sign_paddle(body, ts=int(time.time()) + offset)))


def test_webhook_with_tampered_body_is_rejected(owner, client):
    body = json.dumps(paddle_event(status="paused")).encode()
    signature = sign_paddle(body)
    tampered = body.replace(b'"paused"', b'"active"')
    _rejected(post_paddle(client, None, body=tampered, signature=signature))


def test_webhook_for_another_provider_is_not_found(owner, client):
    body = json.dumps(fixture("stripe_subscription_updated.json")).encode()
    response = client.post("/billing/webhooks/stripe", content=body, headers={"Stripe-Signature": sign_stripe(body)})
    assert response.status_code == 404


def test_signature_with_several_h1_values_accepts_the_valid_one():
    provider = PaddleProvider(billing_config.BillingConfig(provider="paddle", webhook_secret=PADDLE_SECRET))
    body = json.dumps(paddle_event()).encode()
    valid = sign_paddle(body)
    rotated = valid.replace("h1=", "h1=" + "0" * 64 + ";h1=")
    assert provider.parse_webhook({"paddle-signature": rotated}, body, time.time()).event_id == "evt_1"


# ------------------------------------------------------------
# Webhook processing: binding, idempotency, ordering
# ------------------------------------------------------------

def test_subscription_webhook_activates_the_plan(owner, client, monkeypatch):
    cid = bind_paddle(client, owner, monkeypatch, quantity=5)

    overview = client.get("/billing", headers=owner).json()
    assert (overview["status"], overview["plan"]["code"], overview["seats"]) == ("active", "STARTER", 5)
    assert overview["has_billing_account"] is True
    # Paid seats raise the plan's included users (Starter: 3).
    assert overview["plan"]["limits"]["max_users"] == 5

    sub = subscription_of(cid)
    assert (sub.provider, sub.provider_subscription_id) == ("paddle", "sub_01h04vsc0qhwtsbsxh3422wjs4")
    assert sub.provider_customer_id == "ctm_01gysfvfy7vqhpzkq8rjmrq7an"
    assert sub.checkout_ref is None  # single use
    assert sub.current_period_end == datetime(2030, 1, 1)


def test_same_event_twice_is_applied_once(owner, client, monkeypatch):
    cid = bind_paddle(client, owner, monkeypatch)

    event = paddle_event(event_id="evt_pause", occurred_at="2026-10-18T00:00:00Z", status="paused")
    assert post_paddle(client, event).json()["outcome"] == "applied"
    update_subscription(cid, status="active")  # e.g. a later manual fix

    # Redelivery of the same event: acknowledged, not applied again.
    second = post_paddle(client, event)
    assert second.status_code == 200 and second.json()["outcome"] == "duplicate"
    assert subscription_of(cid).status == "active"

    with SessionLocal() as db:
        assert db.query(BillingEvent).filter(BillingEvent.event_id == "evt_pause").count() == 1


def test_out_of_order_events_do_not_roll_back_state(owner, client, monkeypatch):
    cid = bind_paddle(client, owner, monkeypatch, occurred_at="2026-10-17T10:05:00Z")

    newer = paddle_event(event_id="evt_new", occurred_at="2026-10-20T00:00:00Z", status="active",
                         price_id="pri_growth_recorded")
    older = paddle_event(event_id="evt_old", occurred_at="2026-10-19T00:00:00Z", status="past_due")

    assert post_paddle(client, newer).json()["outcome"] == "applied"
    assert post_paddle(client, older).json()["outcome"] == "stale"

    sub = subscription_of(cid)
    assert (sub.status, sub.plan_code) == ("active", "GROWTH")

    with SessionLocal() as db:
        assert db.query(BillingEvent).filter(BillingEvent.event_id == "evt_old").one().outcome == "stale"


def test_events_we_do_not_handle_are_recorded_and_ignored(owner, client):
    payload = paddle_event(event_id="evt_txn", event_type="transaction.completed")
    assert post_paddle(client, payload).json()["outcome"] == "ignored"
    assert post_paddle(client, payload).json()["outcome"] == "duplicate"


def test_webhook_needs_our_checkout_reference(owner, client, monkeypatch):
    cid = company_id(client, owner)
    start_checkout(client, owner, monkeypatch)

    # A signed event naming our company, but without (or with a wrong) checkout reference.
    for n, ref in enumerate((None, "guessed-reference")):
        event = paddle_event(event_id=f"evt_forged{n}", company_ref=str(cid), checkout_ref=ref)
        assert post_paddle(client, event).json()["outcome"] == "ignored"

    sub = subscription_of(cid)
    assert (sub.status, sub.provider, sub.provider_subscription_id) == ("trialing", "none", None)


def test_unknown_price_keeps_the_plan(owner, client, monkeypatch):
    cid = bind_paddle(client, owner, monkeypatch)
    post_paddle(client, paddle_event(event_id="evt_x", occurred_at="2026-10-21T00:00:00Z", price_id="pri_other"))
    assert subscription_of(cid).plan_code == "STARTER"


# ------------------------------------------------------------
# Plan limits
# ------------------------------------------------------------

def test_product_limit(tiny, client):
    assert client.post("/products", headers=tiny, json=product("P1")).status_code == 201
    assert client.post("/products", headers=tiny, json=product("P2")).status_code == 201

    third = client.post("/products", headers=tiny, json=product("P3"))
    assert third.status_code == 402
    assert "Tiny plan includes up to 2 products" in third.json()["detail"]
    assert "upgrade" in third.json()["detail"]

    # Bulk: a new product is refused and nothing is written, updates still work.
    bulk = client.post("/products/bulk", headers=tiny, json={"items": [
        {**product("P1"), "name": "Renamed"}, product("P4"), product("P5"),
    ]})
    assert bulk.status_code == 402 and "this would add 2" in bulk.json()["detail"]
    assert {p["name"] for p in client.get("/products", headers=tiny).json()} == {"Product P1", "Product P2"}

    update = client.post("/products/bulk", headers=tiny, json={"items": [{**product("P1"), "name": "Renamed"}]})
    assert update.status_code == 200 and update.json()["updated"] == 1


def test_location_limit(tiny, client):
    # MAIN counts: one more fits.
    assert client.post("/locations", headers=tiny, json={"code": "DC1", "name": "DC 1"}).status_code == 201
    refused = client.post("/locations", headers=tiny, json={"code": "DC2", "name": "DC 2"})
    assert refused.status_code == 402 and "locations" in refused.json()["detail"]

    bulk = client.post("/locations/bulk", headers=tiny, json={"items": [{"code": "DC3", "name": "x"}]})
    assert bulk.status_code == 402
    assert len(client.get("/locations", headers=tiny).json()) == 2

    assert client.post("/locations/bulk", headers=tiny, json={"items": [{"code": "DC1", "name": "Renamed"}]}).status_code == 200


def test_user_limit_including_reactivation(tiny, client):
    def add(email):
        return client.post("/users", headers=tiny, json={"email": email, "password": PASSWORD, "role": "VIEWER"})

    second = add("two@paying.example.com")
    assert second.status_code == 201
    assert add("three@paying.example.com").status_code == 402

    # Deactivating frees the seat; reactivating needs one.
    assert client.patch(f"/users/{second.json()['id']}", headers=tiny, json={"is_active": False}).status_code == 200
    assert add("three@paying.example.com").status_code == 201
    assert client.patch(f"/users/{second.json()['id']}", headers=tiny, json={"is_active": True}).status_code == 402


def test_ai_query_quota(tiny, client):
    for _ in range(2):
        assert client.post("/multi-agent", headers=tiny, json={"query": "show my inventory"}).status_code == 200

    refused = client.post("/multi-agent", headers=tiny, json={"query": "show my inventory"})
    assert refused.status_code == 402 and "AI analyst questions" in refused.json()["detail"]

    # The refused question is not counted.
    assert client.get("/billing", headers=tiny).json()["usage"]["ai_queries"] == 2


def test_api_calls_are_metered_per_month(owner, client):
    client.get("/products", headers=owner)
    client.get("/locations", headers=owner)

    usage = client.get("/billing", headers=owner).json()["usage"]
    assert usage["period"] == utcnow().strftime("%Y-%m")
    assert usage["api_calls"] >= 3  # register + the two reads (this GET is counted after it answers)
    assert (usage["products"], usage["locations"], usage["users"]) == (0, 1, 1)


def test_usage_counter_increments_atomically(client, owner):
    cid = company_id(client, owner)

    with SessionLocal() as db:
        assert [billing.increment_usage(db, cid, "test_metric", amount=n) for n in (1, 2, 3)] == [1, 3, 6]
        db.commit()
        assert db.query(UsageCounter).filter(UsageCounter.metric == "test_metric").count() == 1


# ------------------------------------------------------------
# Read-only mode after expiry
# ------------------------------------------------------------

def _signed_in(dependant) -> bool:
    """The route depends on get_current_user (directly or through a role check)."""

    return dependant.call is get_current_user or any(_signed_in(d) for d in dependant.dependencies)


def _write_routes(routes):
    """Every signed-in write route of the live app (FastAPI >= 0.140 nests
    included routers). Public routes such as provider webhooks have no
    company session, so the read-only check does not apply to them."""

    for route in routes:
        if isinstance(route, APIRoute):
            if not _signed_in(route.dependant):
                continue
            for method in sorted(route.methods - {"GET", "HEAD", "OPTIONS"}):
                yield method, route.path
        elif hasattr(route, "original_router"):
            yield from _write_routes(route.original_router.routes)


WRITE_ROUTES = sorted(set(_write_routes(app.routes)))
GUARDED = [r for r in WRITE_ROUTES if not r[1].startswith(BILLING_EXEMPT_PREFIXES) and r[1] not in BILLING_EXEMPT_POSTS]


def test_route_walk_found_the_write_routes():
    assert len(GUARDED) > 30
    assert ("POST", "/products") in GUARDED and ("POST", "/multi-agent") in GUARDED
    assert ("POST", "/billing/checkout") not in GUARDED


@pytest.fixture
def expired(owner, client):
    client.post("/products", headers=owner, json=product("KEEP-1"))
    update_subscription(company_id(client, owner), trial_ends_at=utcnow() - timedelta(minutes=1))
    return owner


@pytest.mark.parametrize("method, path", GUARDED, ids=[f"{m} {p}" for m, p in GUARDED])
def test_every_write_is_refused_after_expiry(expired, client, method, path):
    response = client.request(method, re.sub(r"\{[^}]+\}", "1", path), headers=expired, json={})
    assert response.status_code == 402, f"{method} {path} -> {response.status_code}"
    assert "read-only" in response.json()["detail"]


def test_reads_billing_and_sign_out_still_work_after_expiry(expired, client, monkeypatch):
    overview = client.get("/billing", headers=expired).json()
    assert (overview["status"], overview["read_only"]) == ("expired", True)

    # Data is still there and readable; nothing was deleted.
    assert [p["product_code"] for p in client.get("/products", headers=expired).json()] == ["KEEP-1"]
    assert client.get("/inventory-risk", headers=expired).status_code == 200
    assert client.post("/forecast", headers=expired, json={}).status_code != 402

    # The owner can still pay, and sign out.
    fake_http(monkeypatch, FakeResponse(201, fixture("paddle_transaction_created.json")))
    assert client.post("/billing/checkout", headers=expired, json={"plan_code": "STARTER"}).status_code == 200
    assert client.post("/auth/logout", headers=expired).status_code == 204


def test_paying_after_expiry_lifts_read_only(expired, client, monkeypatch):
    bind_paddle(client, expired, monkeypatch)
    assert client.post("/products", headers=expired, json=product("NEW-1")).status_code == 201


@pytest.mark.parametrize("status, period_end, read_only", [
    ("past_due", "2030-01-01T00:00:00Z", False),   # the provider is still retrying the payment
    ("paused", "2030-01-01T00:00:00Z", True),
    ("canceled", "2030-01-01T00:00:00Z", False),   # canceled, paid period not over yet
    ("canceled", "2020-01-01T00:00:00Z", True),
])
def test_provider_statuses(owner, client, monkeypatch, status, period_end, read_only):
    bind_paddle(client, owner, monkeypatch)
    post_paddle(client, paddle_event(event_id="evt_s", occurred_at="2026-10-21T00:00:00Z", status=status,
                                     period_end=period_end))

    assert client.get("/billing", headers=owner).json()["read_only"] is read_only
    created = client.post("/products", headers=owner, json=product("X1"))
    assert created.status_code == (402 if read_only else 201)

    with SessionLocal() as db:
        assert db.query(Product).count() == (0 if read_only else 1)


# ------------------------------------------------------------
# Checkout and portal (recorded provider answers)
# ------------------------------------------------------------

def test_paddle_checkout_request(owner, client, monkeypatch):
    fake = fake_http(monkeypatch, FakeResponse(201, fixture("paddle_transaction_created.json")))
    response = client.post("/billing/checkout", headers=owner, json={"plan_code": "starter", "seats": 3})

    assert response.json() == {
        "action": "checkout", "url": "https://pay.example.com/checkout?_ptxn=txn_01hv8wptq8987qeep44cyrewp9",
    }
    call = fake.calls[0]
    assert (call["method"], call["url"]) == ("POST", "https://sandbox-api.paddle.com/transactions")
    assert call["allow_redirects"] is False and call["timeout"]
    assert call["headers"]["Authorization"] == f"Bearer {PADDLE_ENV['PADDLE_API_KEY']}"
    assert call["json"]["items"] == [{"price_id": "pri_starter_recorded", "quantity": 3}]

    cid = company_id(client, owner)
    ref = subscription_of(cid).checkout_ref
    assert call["json"]["custom_data"] == {"company_id": str(cid), "checkout_ref": ref}
    assert len(ref) >= 32

    # The company comes from the token, never the body.
    fake = fake_http(monkeypatch, FakeResponse(201, fixture("paddle_transaction_created.json")))
    client.post("/billing/checkout", headers=owner, json={"plan_code": "STARTER", "company_id": cid + 1})
    assert fake.calls[0]["json"]["custom_data"]["company_id"] == str(cid)


def test_checkout_with_a_running_subscription_changes_the_plan(owner, client, monkeypatch):
    bind_paddle(client, owner, monkeypatch)
    fake = fake_http(monkeypatch, FakeResponse(200, {"data": {"id": "sub_01h04vsc0qhwtsbsxh3422wjs4"}}))

    response = client.post("/billing/checkout", headers=owner, json={"plan_code": "GROWTH", "seats": 2})
    assert response.json() == {"action": "plan_changed", "url": None}
    call = fake.calls[0]
    assert (call["method"], call["url"]) == (
        "PATCH", "https://sandbox-api.paddle.com/subscriptions/sub_01h04vsc0qhwtsbsxh3422wjs4",
    )
    assert call["json"]["items"] == [{"price_id": "pri_growth_recorded", "quantity": 2}]


@pytest.mark.parametrize("answer", [
    requests.ConnectionError("down"),
    requests.Timeout("slow"),
    FakeResponse(500, {"error": {"detail": "internal"}}),
    FakeResponse(302, None),
    FakeResponse(200, ["not", "an", "object"]),
    FakeResponse(201, {"data": {"checkout": {"url": "http://insecure.example.com/pay"}}}),
    FakeResponse(201, {"data": {"checkout": {"url": "javascript:alert(1)"}}}),
    FakeResponse(201, {"data": {}}),
])
def test_provider_failures_become_502(owner, client, monkeypatch, answer, caplog):
    fake_http(monkeypatch, answer)
    response = client.post("/billing/checkout", headers=owner, json={"plan_code": "STARTER"})

    assert response.status_code == 502
    assert response.json()["detail"].startswith("The billing provider could not be reached")
    assert PADDLE_ENV["PADDLE_API_KEY"] not in caplog.text


def test_checkout_refuses_unknown_or_unpriced_plans(owner, client):
    assert client.post("/billing/checkout", headers=owner, json={"plan_code": "UNLIMITED"}).status_code == 404
    assert client.post("/billing/checkout", headers=owner, json={"plan_code": "NOPE"}).status_code == 404
    assert client.post("/billing/checkout", headers=owner, json={"plan_code": "ENTERPRISE"}).status_code == 409
    assert client.post("/billing/checkout", headers=owner, json={"plan_code": "STARTER", "seats": 0}).status_code == 422


def test_portal(owner, client, monkeypatch):
    assert client.get("/billing/portal", headers=owner).status_code == 409  # no billing account yet

    bind_paddle(client, owner, monkeypatch)
    fake = fake_http(monkeypatch, FakeResponse(201, fixture("paddle_portal_session.json")))
    response = client.get("/billing/portal", headers=owner)

    assert response.json()["url"].startswith("https://customer-portal.paddle.com/")
    call = fake.calls[0]
    assert call["url"] == "https://sandbox-api.paddle.com/customers/ctm_01gysfvfy7vqhpzkq8rjmrq7an/portal-sessions"
    assert call["json"] == {"subscription_ids": ["sub_01h04vsc0qhwtsbsxh3422wjs4"]}


def test_portal_refuses_unsafe_provider_ids(owner, client, monkeypatch):
    bind_paddle(client, owner, monkeypatch)
    update_subscription(company_id(client, owner), provider_customer_id="../../admin")
    fake = fake_http(monkeypatch)

    assert client.get("/billing/portal", headers=owner).status_code == 502
    assert fake.calls == []


# ------------------------------------------------------------
# Stripe adapter
# ------------------------------------------------------------

def _stripe():
    return StripeProvider(billing_config.BillingConfig(
        provider="stripe", api_key="sk_test_x", webhook_secret=STRIPE_SECRET, return_url="https://app.example.com",
    ))


def test_stripe_webhook_signature_and_parsing():
    body = json.dumps(fixture("stripe_subscription_updated.json")).encode()
    event = _stripe().parse_webhook({"Stripe-Signature": sign_stripe(body)}, body, time.time())

    assert (event.event_id, event.event_type) == ("evt_1RecordedStripeEvent", "customer.subscription.updated")
    sub = event.subscription
    assert (sub.subscription_id, sub.customer_id, sub.status) == ("sub_1RecordedStripeSub", "cus_RecordedCustomer", "active")
    assert (sub.price_id, sub.quantity, sub.company_ref, sub.checkout_ref) == ("price_growth_recorded", 4, "1", "recorded-ref")
    assert sub.current_period_end == datetime.fromtimestamp(1794909600, tz=timezone.utc).replace(tzinfo=None)

    for bad in (sign_stripe(body, secret="other"), sign_stripe(body, ts=int(time.time()) - 600), "t=1", None):
        with pytest.raises(WebhookVerificationError):
            _stripe().parse_webhook({"Stripe-Signature": bad} if bad else {}, body, time.time())

    with pytest.raises(WebhookVerificationError):
        _stripe().parse_webhook({"Stripe-Signature": sign_stripe(body)}, body + b" ", time.time())


@pytest.mark.parametrize("stripe_status, ours", [("unpaid", "expired"), ("incomplete", None), ("canceled", "canceled")])
def test_stripe_status_mapping(stripe_status, ours):
    payload = fixture("stripe_subscription_updated.json")
    payload["data"]["object"]["status"] = stripe_status
    body = json.dumps(payload).encode()
    event = _stripe().parse_webhook({"Stripe-Signature": sign_stripe(body)}, body, time.time())
    assert event.subscription.status == ours


def test_stripe_checkout_and_portal_requests(monkeypatch):
    fake = fake_http(
        monkeypatch,
        FakeResponse(200, fixture("stripe_checkout_session.json")),
        FakeResponse(200, {"id": "bps_1", "url": "https://billing.stripe.com/p/session/test_1"}),
    )
    url = _stripe().create_checkout(company_id=7, price_id="price_growth_recorded", seats=2, checkout_ref="ref123")
    assert url == "https://checkout.stripe.com/c/pay/cs_test_a1recorded"

    call = fake.calls[0]
    assert (call["method"], call["url"], call["allow_redirects"]) == (
        "POST", "https://api.stripe.com/v1/checkout/sessions", False,
    )
    assert call["data"]["subscription_data[metadata][company_id]"] == "7"
    assert call["data"]["subscription_data[metadata][checkout_ref]"] == "ref123"
    assert call["data"]["line_items[0][quantity]"] == "2"
    assert call["data"]["success_url"].startswith("https://app.example.com")

    assert _stripe().create_portal(customer_id="cus_RecordedCustomer").startswith("https://billing.stripe.com/")
    assert fake.calls[1]["data"] == {"customer": "cus_RecordedCustomer", "return_url": "https://app.example.com"}


def test_stripe_end_to_end_webhook(monkeypatch, client):
    use_env(monkeypatch, STRIPE_ENV)
    headers = auth_header(register(client, "Stripe Co", "owner@stripe.example.com"))
    cid = company_id(client, headers)

    fake_http(monkeypatch, FakeResponse(200, fixture("stripe_checkout_session.json")))
    assert client.post("/billing/checkout", headers=headers, json={"plan_code": "GROWTH"}).status_code == 200
    ref = subscription_of(cid).checkout_ref

    payload = fixture("stripe_subscription_updated.json")
    payload["data"]["object"]["metadata"] = {"company_id": str(cid), "checkout_ref": ref}
    body = json.dumps(payload).encode()
    response = client.post("/billing/webhooks/stripe", content=body, headers={"Stripe-Signature": sign_stripe(body)})
    assert response.json()["outcome"] == "applied"

    overview = client.get("/billing", headers=headers).json()
    assert (overview["status"], overview["plan"]["code"], overview["seats"]) == ("active", "GROWTH", 4)
