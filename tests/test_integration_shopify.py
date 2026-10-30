"""
Shopify connector (feature 2.11): OAuth install, webhooks, GraphQL paging and
cost-based throttling, bulk operations, demand netting, nightly reconcile.

No network: the HTTP transport (integrations.http._send) is replaced by a fake
that answers from the fixtures in tests/fixtures/integrations/shopify (crafted
from the documented Admin GraphQL response shapes; no customer data). Waiting
is injected, so nothing sleeps. Dates in the fixtures are relative to today
(@D2@ = two days ago).
"""

import base64
import hashlib
import hmac
import json
import logging
import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from cryptography.fernet import Fernet

from core import integration_sync, integrations, shopify
from database.models import DemandHistory, Integration, InventoryLevel, InventoryTransaction, Location, Product, ShopifyEvent
from database.session import SessionLocal, utcnow
from integrations import http as connector_http
from integrations import shopify as shopify_connector
from integrations.base import BadRecord, ConnectorAuthError, ConnectorError, ExternalDemand, ExternalInventory, ExternalLocation, ExternalProduct
from integrations.shopify import ShopifyConnector
from tests.test_integrations import company_id, count, counts_of, sync


FIXTURES = Path(__file__).parent / "fixtures" / "integrations" / "shopify"
KEY = Fernet.generate_key().decode()
SHOP = "acme-outdoor.myshopify.com"
OTHER_SHOP = "beta-gear.myshopify.com"
CLIENT_ID, SECRET = "client-id-1234", "shpss_client-secret-VALUE-9876"
TOKEN = "shpat_TEST-TOKEN-1234"
RETURN_URL = "https://dashboard.example.com/integrations"
APP_URL = "https://api.example.com"
GRAPHQL = "/admin/api/2026-10/graphql.json"
L1, L2 = "gid://shopify/Location/1", "gid://shopify/Location/2"
I101, I102, I104 = "gid://shopify/InventoryItem/101", "gid://shopify/InventoryItem/102", "gid://shopify/InventoryItem/104"


def day(offset: int):
    """The UTC date `offset` days before today (computed at run time)."""

    return utcnow().date() - timedelta(days=offset)


def load(name: str):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    text = re.sub(r"@D(\d+)@", lambda m: day(int(m.group(1))).isoformat(), text)
    return text


def load_json(name: str):
    return json.loads(load(name))


class FakeShopify:
    """The fake transport: routes requests to fixtures, records every call, lets tests queue overrides."""

    def __init__(self):
        self.calls = []  # (method, host, path, query dict, headers, body bytes)
        self.queue = []  # served before the fixtures: (status, body dict/bytes)
        self.bulk_queries = []  # the query text of every bulk operation started
        self.status_sequence = None  # bulk status fixtures to serve in turn (default: running, done)
        self.last_bulk = None
        self.polls = 0

    @staticmethod
    def respond(status, body):
        raw = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
        return status, {}, raw

    def __call__(self, method, parts, address, headers, body, timeout, max_bytes):
        query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        self.calls.append((method, parts.hostname, parts.path, query, headers, body))

        if self.queue:
            status, content = self.queue.pop(0)
            return self.respond(status, content)

        if parts.hostname not in (SHOP, OTHER_SHOP):  # the bulk download host
            return self.respond(200, load({"products": "variants_bulk.jsonl", "inventory": "inventory_bulk.jsonl", "demand": "orders_bulk.jsonl"}[self.last_bulk]))

        if parts.path == "/admin/oauth/access_token":
            form = {k: v[0] for k, v in parse_qs((body or b"").decode()).items()}
            return self.respond(200, load("token_refresh.json" if form.get("grant_type") == "refresh_token" else "token_exchange.json"))

        assert parts.path == GRAPHQL, parts.path
        return self.respond(200, self.graphql(json.loads(body)))

    def graphql(self, payload):
        q, v = payload["query"], payload.get("variables") or {}

        if "bulkOperationRunQuery" in q:
            text = v["q"]
            self.bulk_queries.append(text)
            self.last_bulk = "products" if "productVariants" in text else "inventory" if "inventoryItems" in text else "demand"
            self.polls = 0
            return load("bulk_run.json")

        if "bulkOperationCancel" in q:
            return json.dumps({"data": {"bulkOperationCancel": {"userErrors": []}}})

        if "... on BulkOperation" in q:
            sequence = self.status_sequence or ["bulk_status_running.json", "bulk_status_done.json"]
            name = sequence[min(self.polls, len(sequence) - 1)]
            self.polls += 1
            return load(name)

        if "webhookSubscriptionCreate" in q:
            return load("webhook_subscription.json")

        if "currentAppInstallation" in q:
            return load("shop.json")

        if "productVariants(" in q:
            return load("variants_2.json" if v.get("after") else "variants_1.json")

        if q.strip() == shopify_connector.Q_CURRENCY:
            return load("currency.json")

        if "locations(" in q:
            return load("locations_2.json" if v.get("after") else "locations_1.json")

        if "... on Order" in q:
            return load("order_lines_more.json")

        if "orders(first" in q and "lineItems" in q:
            if day(2).isoformat() in v["query"]:
                return load("orders_day_2.json" if v.get("after") else "orders_day_1.json")

            return load("orders_d1.json")

        if "orders(first" in q:
            return load("orders_discover.json")

        if "order(id" in q:
            return load("order_day.json")

        raise AssertionError(f"unexpected query: {q[:80]}")

    def api(self, needle=None):
        """GraphQL calls (their query text) whose text contains needle."""

        found = []

        for call in self.calls:
            if call[2] == GRAPHQL:
                text = json.loads(call[5])["query"]

                if needle is None or needle in text:
                    found.append(text)

        return found

    def hosts(self):
        return {c[1] for c in self.calls}


def configure(monkeypatch):
    monkeypatch.setenv("INTEGRATIONS_ENCRYPTION_KEY", KEY)
    monkeypatch.delenv("INTEGRATIONS_ENCRYPTION_KEY_OLD", raising=False)
    monkeypatch.setenv("SHOPIFY_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", SECRET)
    monkeypatch.setenv("SHOPIFY_APP_URL", APP_URL)
    monkeypatch.setenv("SHOPIFY_RETURN_URL", RETURN_URL)
    monkeypatch.delenv("SHOPIFY_API_VERSION", raising=False)
    monkeypatch.delenv("SHOPIFY_SCOPES", raising=False)
    monkeypatch.delenv("SHOPIFY_BULK_DOWNLOAD_HOSTS", raising=False)


def install_fake(monkeypatch):
    fake = FakeShopify()
    sleeps, clock = [], {"now": 1_000_000.0}
    monkeypatch.setattr(connector_http, "_resolve", lambda host, port: "93.184.216.34")
    monkeypatch.setattr(connector_http, "_send", fake)
    monkeypatch.setattr(ShopifyConnector, "sleep", staticmethod(sleeps.append))
    monkeypatch.setattr(ShopifyConnector, "clock", staticmethod(lambda: clock["now"]))
    return SimpleNamespace(fake=fake, sleeps=sleeps, clock=clock, monkeypatch=monkeypatch)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    configure(monkeypatch)


@pytest.fixture
def shop(monkeypatch):
    return install_fake(monkeypatch)


def connector(options=None, credentials=None, mappings=None, page_size=500):
    return ShopifyConnector(
        company_id=1, credentials={"access_token": TOKEN} if credentials is None else credentials,
        options={"shop": SHOP, **(options or {})}, mappings=mappings or {}, page_size=page_size,
    )


def make(client, headers, name="Acme Shopify", shop_domain=SHOP, token=True, **options):
    body = {"type": "shopify", "name": name, "settings": {"options": {"shop": shop_domain, **options}}}

    if token:
        body["credentials"] = {"access_token": TOKEN}

    response = client.post("/integrations", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def read_all(method, since=None):
    records, page, pages = [], None, 0

    while True:
        result = method(since, page)
        records += result.records
        pages += 1
        page = result.next_page

        if page is None:
            return records, pages, result


def sign_query(params: dict, secret: str = SECRET) -> dict:
    message = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    return {**params, "hmac": hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()}


def sign_body(body: bytes, secret: str = SECRET) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


def start_install(client, headers, integration_id):
    response = client.post(f"/integrations/{integration_id}/shopify/install", headers=headers)
    assert response.status_code == 200, response.text
    url = urlsplit(response.json()["authorize_url"])
    return url, {k: v[0] for k, v in parse_qs(url.query).items()}


def callback(client, state, shop_domain=SHOP, code="one-time-code-123", secret=SECRET, extra=None, sign=True):
    params = {"code": code, "shop": shop_domain, "state": state, "timestamp": "1760000000", **(extra or {})}
    params = {k: v for k, v in params.items() if v is not None}
    response = client.get("/shopify/oauth/callback", params=sign_query(params, secret) if sign else params, follow_redirects=False)
    assert response.status_code == 303
    return response, parse_qs(urlsplit(response.headers["location"]).query)


def webhook(client, topic, payload=None, *, shop_domain=SHOP, webhook_id="wh-1", secret=SECRET, body=None, headers=None):
    raw = body if body is not None else json.dumps(payload if payload is not None else {}).encode()
    sent = {
        "X-Shopify-Hmac-Sha256": sign_body(raw, secret), "X-Shopify-Topic": topic, "X-Shopify-Shop-Domain": shop_domain,
        "X-Shopify-Webhook-Id": webhook_id, "Content-Type": "application/json",
    }
    sent.update(headers or {})
    return client.post("/shopify/webhooks", content=raw, headers={k: v for k, v in sent.items() if v is not None})


def decrypted(integration_id):
    with SessionLocal() as db:
        return integrations.decrypt_credentials(db.get(Integration, integration_id))


def demand_rows():
    with SessionLocal() as db:
        return {
            (row.date, p.product_code): Decimal(row.quantity)
            for row, p in db.query(DemandHistory, Product).join(Product, Product.id == DemandHistory.product_id)
        }


def stock_rows():
    with SessionLocal() as db:
        return {
            (p.product_code, loc.code): Decimal(level.on_hand)
            for level, p, loc in db.query(InventoryLevel, Product, Location)
            .join(Product, Product.id == InventoryLevel.product_id).join(Location, Location.id == InventoryLevel.location_id)
        }


@pytest.fixture
def synced(client, company_a, shop):
    """An integration with credentials that has been synced once (locations, products, stock, demand)."""

    integration = make(client, company_a)
    run = sync(client, company_a, integration["id"])
    return SimpleNamespace(integration=integration, run=run, shop=shop, headers=company_a)


# ============================================================
# CONFIGURATION AND VALIDATION
# ============================================================

def test_api_version_is_the_checked_stable_version_and_can_be_overridden(monkeypatch):
    assert shopify_connector.api_version() == "2026-10"
    monkeypatch.setenv("SHOPIFY_API_VERSION", "2026-07")
    assert shopify_connector.api_version() == "2026-07"
    monkeypatch.setenv("SHOPIFY_API_VERSION", "2026-13")

    with pytest.raises(ConnectorError):
        shopify_connector.api_version()

    with pytest.raises(RuntimeError):
        shopify.validate_env()


@pytest.mark.parametrize("domain, valid", [
    ("acme-outdoor.myshopify.com", True), ("a1.myshopify.com", True), ("a.myshopify.com.evil.com", False),
    ("evil.com", False), ("-a.myshopify.com", False), ("A.myshopify.com", False), ("a.myshopify.com/x", False),
    ("https://a.myshopify.com", False), ("a b.myshopify.com", False), ("", False), (None, False), ("myshopify.com", False),
    ("a.myshopify.com\n", False), ("a@b.myshopify.com", False),
])
def test_shop_domain_validation(domain, valid):
    assert shopify_connector.valid_shop(domain) is valid


def test_throttle_wait_is_computed_from_cost_and_restore_rate():
    assert shopify_connector.throttle_wait(600, 100, 100) == 5.0
    assert shopify_connector.throttle_wait(600, 590, 100) == 0.1
    assert shopify_connector.throttle_wait(50, 100, 100) == 0.0
    assert shopify_connector.throttle_wait(1000, 0, 1) == shopify_connector.MAX_THROTTLE_WAIT


def test_connector_is_listed_and_needs_the_app_credentials(client, company_a, monkeypatch):
    types = {t["type"]: t for t in client.get("/integration-types", headers=company_a).json()}
    assert types["shopify"]["available"] is True
    assert [f["name"] for f in types["shopify"]["credential_fields"]] == ["access_token", "refresh_token", "token_expires_at"]
    assert set(types["shopify"]["entities"]) == {"locations", "products", "inventory", "demand"}

    monkeypatch.delenv("SHOPIFY_CLIENT_SECRET")
    types = {t["type"]: t for t in client.get("/integration-types", headers=company_a).json()}
    assert types["shopify"]["available"] is False
    response = client.post("/integrations", headers=company_a, json={"type": "shopify", "name": "x", "settings": {"options": {"shop": SHOP}}})
    assert response.status_code == 422


def test_options_are_validated(client, company_a):
    for options in ({"shop": "evil.com"}, {"shop": SHOP, "demand_location": "abc"}, {"shop": SHOP, "reconcile_demand_days": "0"}):
        response = client.post("/integrations", headers=company_a, json={"type": "shopify", "name": "x", "settings": {"options": options}})
        assert response.status_code == 422, options

    make(client, company_a, name="ok", demand_location="gid://shopify/Location/1", reconcile_demand_days="14")


# ============================================================
# OAUTH INSTALL
# ============================================================

def test_install_returns_the_authorize_url_with_scopes_redirect_and_a_stored_state(client, company_a, shop):
    integration = make(client, company_a, token=False)
    url, query = start_install(client, company_a, integration["id"])

    assert (url.scheme, url.hostname, url.path) == ("https", SHOP, "/admin/oauth/authorize")
    assert query["client_id"] == CLIENT_ID
    assert query["scope"] == "read_products,read_inventory,read_orders,read_locations"
    assert query["redirect_uri"] == f"{APP_URL}/shopify/oauth/callback"
    assert "grant_options[]" not in query  # an offline token
    assert len(query["state"]) >= 32

    # Only a hash of the state is stored, bound to company and integration.
    with SessionLocal() as db:
        row = db.query(ShopifyEvent).one()
        assert (row.kind, row.integration_id, row.company_id) == ("OAUTH_STATE", integration["id"], company_id(client, company_a))
        assert row.key == hashlib.sha256(query["state"].encode()).hexdigest() and query["state"] not in json.dumps(row.data)
        assert row.data["shop"] == SHOP

    assert client.post(f"/integrations/{integration['id']}/shopify/install", headers=company_a).json()["expires_in"] == 600


def test_install_needs_an_own_shopify_integration_with_a_free_shop(client, company_a, company_b, shop, monkeypatch):
    mine = make(client, company_a, token=False)
    theirs = make(client, company_b, name="Beta", shop_domain=OTHER_SHOP, token=False)
    csv = client.post("/integrations", headers=company_a, json={"type": "shopify", "name": "no shop", "settings": {}})
    assert csv.status_code == 201

    assert client.post(f"/integrations/{theirs['id']}/shopify/install", headers=company_a).status_code == 404
    assert client.post(f"/integrations/{csv.json()['id']}/shopify/install", headers=company_a).status_code == 422
    assert client.post("/integrations/99999/shopify/install", headers=company_a).status_code == 404

    # The same shop in another company: refused, without saying whose it is.
    twin = make(client, company_b, name="Twin", shop_domain=SHOP, token=False)
    response = client.post(f"/integrations/{twin['id']}/shopify/install", headers=company_b)
    assert response.status_code == 409 and "company" not in response.text.lower()
    assert client.post(f"/integrations/{mine['id']}/shopify/install", headers=company_a).status_code == 409

    monkeypatch.delenv("SHOPIFY_APP_URL")
    assert client.post(f"/integrations/{theirs['id']}/shopify/install", headers=company_b).status_code == 503


def test_viewer_cannot_start_an_install(client, company_a):
    owner = company_a
    integration = make(client, owner, token=False)
    from tests.conftest import PASSWORD, auth_header

    client.post("/users", headers=owner, json={"email": "viewer@acme.example.com", "password": PASSWORD, "role": "VIEWER"})
    viewer = auth_header(client.post("/auth/login", json={"email": "viewer@acme.example.com", "password": PASSWORD}).json())
    assert client.post(f"/integrations/{integration['id']}/shopify/install", headers=viewer).status_code == 403


def test_callback_exchanges_the_code_stores_the_token_and_redirects_without_it(client, company_a, shop, caplog):
    caplog.set_level(logging.DEBUG)
    integration = make(client, company_a, token=False)
    _, query = start_install(client, company_a, integration["id"])
    response, result = callback(client, query["state"])

    assert response.headers["location"].startswith(RETURN_URL)
    assert result == {"shopify": ["connected"], "integration_id": [str(integration["id"])], "webhooks": ["ok"]}
    assert "shpat_" not in response.headers["location"] and "FAKE" not in response.headers["location"]

    exchange = [c for c in shop.fake.calls if c[2] == "/admin/oauth/access_token"]
    assert len(exchange) == 1 and exchange[0][1] == SHOP
    form = parse_qs(exchange[0][5].decode())
    assert form["code"] == ["one-time-code-123"] and form["client_secret"] == [SECRET] and form["expiring"] == ["1"]

    stored = decrypted(integration["id"])
    assert stored["access_token"] == "shpat_FAKE-ACCESS-0001" and stored["refresh_token"] == "shprt_FAKE-REFRESH-0001"
    assert int(stored["token_expires_at"]) > 0
    read = client.get(f"/integrations/{integration['id']}", headers=company_a)
    assert read.json()["credential_fields_set"] == ["access_token", "refresh_token", "token_expires_at"]
    assert "FAKE" not in read.text and read.json()["status"] == "ACTIVE"

    # The six webhook topics were subscribed to our endpoint.
    subscribed = [json.loads(c[5])["variables"] for c in shop.fake.calls if c[2] == GRAPHQL and b"webhookSubscriptionCreate" in c[5]]
    assert len(subscribed) == 6 and {s["sub"]["uri"] for s in subscribed} == {f"{APP_URL}/shopify/webhooks"}
    # (the test client's HTTP library, httpx or httpx2, logs its own request URLs; the server code must not log secrets itself)
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name not in {"httpx", "httpx2"})
    assert "shpat_" not in ours and "shprt_" not in ours and "one-time-code" not in ours and SECRET not in ours

    with SessionLocal() as db:
        assert db.query(ShopifyEvent).filter_by(kind="OAUTH_STATE").count() == 0  # consumed


def test_callback_with_a_bad_hmac_does_nothing(client, company_a, shop):
    integration = make(client, company_a, token=False)
    _, query = start_install(client, company_a, integration["id"])

    for kwargs in ({"secret": "wrong-secret"}, {"sign": False}):
        response, result = callback(client, query["state"], **kwargs)
        assert result == {"shopify": ["invalid_request"]}

    # Tampered after signing: the shop changed.
    params = sign_query({"code": "c", "shop": SHOP, "state": query["state"], "timestamp": "1"})
    params["shop"] = OTHER_SHOP
    response = client.get("/shopify/oauth/callback", params=params, follow_redirects=False)
    assert "invalid_request" in response.headers["location"]
    # Two hmac parameters, a repeated parameter.
    response = client.get(f"/shopify/oauth/callback?{urlencode(sign_query({'code': 'c', 'shop': SHOP, 'state': query['state']}))}&code=other", follow_redirects=False)
    assert "invalid_request" in response.headers["location"]

    assert [c for c in shop.fake.calls if c[2] == "/admin/oauth/access_token"] == []
    assert decrypted(integration["id"]) == {}
    with SessionLocal() as db:
        assert db.query(ShopifyEvent).filter_by(kind="OAUTH_STATE").count() == 1  # a forged call does not burn the state


def test_the_state_works_once(client, company_a, shop):
    integration = make(client, company_a, token=False)
    _, query = start_install(client, company_a, integration["id"])
    assert callback(client, query["state"])[1]["shopify"] == ["connected"]
    assert callback(client, query["state"])[1] == {"shopify": ["invalid_request"]}
    assert len([c for c in shop.fake.calls if c[2] == "/admin/oauth/access_token"]) == 1
    assert callback(client, "never-issued-state")[1] == {"shopify": ["invalid_request"]}


def test_an_expired_state_is_refused(client, company_a, shop):
    integration = make(client, company_a, token=False)
    _, query = start_install(client, company_a, integration["id"])

    with SessionLocal() as db:
        db.query(ShopifyEvent).update({ShopifyEvent.created_at: utcnow() - timedelta(minutes=11)})
        db.commit()

    assert callback(client, query["state"])[1] == {"shopify": ["expired"]}
    assert [c for c in shop.fake.calls if c[2] == "/admin/oauth/access_token"] == []
    assert decrypted(integration["id"]) == {}


def test_the_callback_shop_must_be_valid_and_match_the_integration(client, company_a, shop):
    integration = make(client, company_a, token=False)

    for bad in ("evil.com", "acme-outdoor.myshopify.com.evil.com"):
        _, query = start_install(client, company_a, integration["id"])
        assert callback(client, query["state"], shop_domain=bad)[1] == {"shopify": ["invalid_request"]}

    # A correctly signed callback for ANOTHER shop cannot use this integration's state.
    _, query = start_install(client, company_a, integration["id"])
    assert callback(client, query["state"], shop_domain=OTHER_SHOP)[1] == {"shopify": ["invalid_request"]}
    assert [c for c in shop.fake.calls if c[2] == "/admin/oauth/access_token"] == []
    assert decrypted(integration["id"]) == {}


def test_declined_refused_and_underscoped_installs_store_nothing(client, company_a, shop):
    integration = make(client, company_a, token=False)

    _, query = start_install(client, company_a, integration["id"])
    assert callback(client, query["state"], code=None)[1] == {"shopify": ["denied"]}

    _, query = start_install(client, company_a, integration["id"])
    shop.fake.queue.append((400, {"error": "invalid_request"}))
    assert callback(client, query["state"])[1] == {"shopify": ["failed"]}

    _, query = start_install(client, company_a, integration["id"])
    shop.fake.queue.append((200, load("token_exchange_missing_scope.json")))
    assert callback(client, query["state"])[1] == {"shopify": ["scopes"]}
    assert decrypted(integration["id"]) == {}


def test_a_reinstall_replaces_the_tokens_and_reactivates(client, company_a, shop):
    integration = make(client, company_a)
    client.patch(f"/integrations/{integration['id']}", headers=company_a, json={"status": "PAUSED"})
    _, query = start_install(client, company_a, integration["id"])
    assert callback(client, query["state"])[1]["shopify"] == ["connected"]
    assert decrypted(integration["id"])["access_token"] == "shpat_FAKE-ACCESS-0001"
    assert client.get(f"/integrations/{integration['id']}", headers=company_a).json()["status"] == "ACTIVE"


# ============================================================
# GRAPHQL, TOKENS, THROTTLING
# ============================================================

def test_locations_page_and_map(shop):
    records, pages, _ = read_all(connector().sync_locations)

    assert pages == 2
    assert [r.external_id for r in records] == [L1, "gid://shopify/Location/9", L2]
    assert isinstance(records[0], ExternalLocation) and (records[0].code, records[0].country, records[0].city) == ("SHOPIFY-1", "US", "Newark")
    assert records[1].name == "SHOPIFY-9"  # a nameless location falls back to its code
    assert (records[2].is_active, records[2].country) == (False, "CA")

    call = shop.fake.calls[0]
    assert call[1] == SHOP and call[2] == GRAPHQL and call[4]["X-Shopify-Access-Token"] == TOKEN
    assert json.loads(shop.fake.calls[1][5])["variables"]["after"] == "LOCCURSOR1"


def test_a_throttled_answer_waits_the_time_the_cost_needs_and_retries(shop):
    shop.fake.queue.append((200, load("throttled.json")))
    shop.fake.queue.append((200, load("shop.json")))
    data = connector().graphql(shopify_connector.Q_SHOP, cost=600)

    assert data["shop"]["name"] == "Acme Outdoor"
    # requested 600, 100 available, restore 100/s: wait 5 s, once.
    assert shop.sleeps == [5.0]


def test_the_bucket_is_respected_before_a_query_is_sent(shop):
    c = connector()
    shop.fake.queue.append((200, {"data": {"shop": {"name": "x"}}, "extensions": {"cost": {"throttleStatus": {"maximumAvailable": 1000, "currentlyAvailable": 10, "restoreRate": 100}}}}))
    c.graphql(shopify_connector.Q_SHOP, cost=10)
    assert shop.sleeps == []

    shop.fake.queue.append((200, load("shop.json")))
    c.graphql(shopify_connector.Q_SHOP, cost=110)  # 10 left, 110 needed, 100/s: 1 s
    assert shop.sleeps == [1.0]


def test_endless_throttling_gives_up(shop):
    shop.fake.queue.extend([(200, load("throttled.json"))] * 10)

    with pytest.raises(ConnectorError, match="keeps throttling"):
        connector().graphql(shopify_connector.Q_SHOP, cost=600)

    assert len(shop.sleeps) == shopify_connector.MAX_THROTTLE_RETRIES


def test_graphql_errors_are_short_and_without_the_query(shop):
    shop.fake.queue.append((200, load("access_denied.json")))

    with pytest.raises(ConnectorAuthError) as raised:
        connector().graphql(shopify_connector.Q_SHOP)

    assert "scope" in str(raised.value) and "orders field" not in str(raised.value)

    for status in (401, 403, 402):
        shop.fake.queue.append((status, {}))

        with pytest.raises(ConnectorAuthError):
            connector().graphql(shopify_connector.Q_SHOP)

    shop.fake.queue.append((500, {}))
    shop.fake.queue.extend([(500, {})] * 5)

    with pytest.raises(ConnectorError, match="HTTP 500"):
        connector().graphql(shopify_connector.Q_SHOP)


def test_an_expired_token_is_refreshed_and_handed_to_the_store(shop):
    c = connector(credentials={"access_token": "old-token-1111", "refresh_token": "old-refresh-2222", "token_expires_at": str(int(shop.clock["now"]) + 30)})
    stored = []
    c.on_credentials_changed = stored.append
    data = c.graphql(shopify_connector.Q_SHOP)

    assert data["shop"]["name"] == "Acme Outdoor"
    refresh = parse_qs(shop.fake.calls[0][5].decode())
    assert shop.fake.calls[0][2] == "/admin/oauth/access_token"
    assert refresh["grant_type"] == ["refresh_token"] and refresh["refresh_token"] == ["old-refresh-2222"]
    assert shop.fake.calls[1][4]["X-Shopify-Access-Token"] == "shpat_FAKE-ACCESS-0003"
    assert stored[0]["refresh_token"] == "shprt_FAKE-REFRESH-0003"
    assert int(stored[0]["token_expires_at"]) == int(shop.clock["now"]) + 3600


def test_a_401_refreshes_once_then_stops(shop):
    c = connector(credentials={"access_token": "revoked-1111", "refresh_token": "refresh-2222"})
    shop.fake.queue.append((401, {}))
    assert c.graphql(shopify_connector.Q_SHOP)["shop"]["name"] == "Acme Outdoor"

    shop.fake.queue.extend([(401, {}), (401, {})])

    with pytest.raises(ConnectorAuthError):
        connector(credentials={"access_token": "revoked-1111", "refresh_token": "refresh-2222"}).graphql(shopify_connector.Q_SHOP)

    shop.fake.queue.append((401, {}))

    with pytest.raises(ConnectorAuthError):
        connector().graphql(shopify_connector.Q_SHOP)  # no refresh token: reinstall

    shop.fake.queue.append((400, {"error": "invalid_grant"}))

    with pytest.raises(ConnectorAuthError):
        connector(credentials={"access_token": "t", "refresh_token": "r", "token_expires_at": "1"}).graphql(shopify_connector.Q_SHOP)


def test_a_refreshed_token_survives_in_the_encrypted_credentials(client, company_a, shop):
    integration = make(client, company_a, token=False)
    client.put(f"/integrations/{integration['id']}/credentials", headers=company_a, json={"credentials": {
        "access_token": "old-token-1111", "refresh_token": "old-refresh-2222", "token_expires_at": "1",
    }})
    response = client.post(f"/integrations/{integration['id']}/test", headers=company_a)

    assert response.json()["ok"] is True, response.text
    stored = decrypted(integration["id"])
    assert stored["access_token"] == "shpat_FAKE-ACCESS-0003" and stored["refresh_token"] == "shprt_FAKE-REFRESH-0003"
    assert "FAKE" not in response.text


def test_connection_test_checks_shop_and_scopes(client, company_a, shop):
    integration = make(client, company_a)
    result = client.post(f"/integrations/{integration['id']}/test", headers=company_a).json()
    assert result["ok"] is True and result["details"] == {"shop": "Acme Outdoor", "api_version": "2026-10"}

    shop.fake.queue.append((200, load("shop_missing_scope.json")))
    result = client.post(f"/integrations/{integration['id']}/test", headers=company_a).json()
    assert result["ok"] is False and "read_inventory" in result["message"]


# ============================================================
# BULK OPERATIONS
# ============================================================

def test_products_come_from_a_bulk_operation_one_product_per_variant(shop):
    records, pages, result = read_all(connector(page_size=2).sync_products)

    assert pages == 2
    products = [r for r in records if isinstance(r, ExternalProduct)]
    bad = [r for r in records if isinstance(r, BadRecord)]
    assert [(p.product_code, p.name, p.external_id) for p in products] == [
        ("TSHIRT-S", "T-Shirt - Small", I101), ("TSHIRT-M", "T-Shirt - Medium", I102), ("MUG-1", "Mug", I104),
    ]
    assert (products[0].price, products[0].price_currency, products[0].unit_cost, products[0].cost_currency) == (Decimal("19.99"), "USD", Decimal("6.50"), "USD")
    assert products[1].unit_cost is None  # 0 is unknown
    assert len(bad) == 1 and bad[0].external_id == "gid://shopify/ProductVariant/13" and "no SKU" in bad[0].message

    # Started once, polled until done (waiting through the injected sleeper), downloaded without credentials.
    assert len(shop.fake.bulk_queries) == 1 and "productVariants" in shop.fake.bulk_queries[0]
    assert shop.sleeps == [2.0]
    download = [c for c in shop.fake.calls if c[1] == "storage.googleapis.com"]
    assert len(download) == 1 and "X-Shopify-Access-Token" not in download[0][4] and "Authorization" not in download[0][4]
    assert result.watermark is None  # second page; the first carried it


def test_incremental_products_page_through_the_api(shop):
    records, pages, _ = read_all(connector(page_size=2).sync_products, since="2026-10-01T00:00:00Z")

    assert pages == 2 and shop.fake.bulk_queries == []
    variables = [json.loads(c[5])["variables"] for c in shop.fake.calls if b"productVariants(" in c[5]]
    assert variables[0]["query"] == "updated_at:>='2026-10-01T00:00:00Z'" and variables[1]["after"] == "VARCURSOR1"
    assert [r.product_code for r in records if isinstance(r, ExternalProduct)] == ["TSHIRT-S", "TSHIRT-M", "MUG-1"]


def test_the_bulk_download_host_is_allowlisted(shop):
    shop.fake.status_sequence = ["bulk_status_evil.json"]

    with pytest.raises(ConnectorError, match="not allowed"):
        connector().sync_inventory(None, None)

    assert "evil.example.com" not in shop.fake.hosts()

    # An extra host can be allowed by the operator (never by a tenant).
    shop.monkeypatch.setenv("SHOPIFY_BULK_DOWNLOAD_HOSTS", "evil.example.com")
    shop.fake.last_bulk = "inventory"
    assert connector().sync_inventory(None, None).records

    shop.monkeypatch.setenv("SHOPIFY_BULK_DOWNLOAD_HOSTS", "https://evil.example.com/x")

    with pytest.raises(RuntimeError):
        shopify.validate_env()


def test_bulk_failures_are_reported_safely(shop):
    shop.fake.status_sequence = ["bulk_status_failed.json"]

    with pytest.raises(ConnectorError, match="failed .ACCESS_DENIED"):
        connector().sync_inventory(None, None)

    shop.fake.status_sequence = ["bulk_status_empty.json"]
    assert connector().sync_inventory(None, None).records == []  # nothing matched: no url

    shop.fake.queue.append((200, load("bulk_run_busy.json")))

    with pytest.raises(ConnectorError, match="another bulk operation"):
        connector().sync_inventory(None, None)


def test_a_bulk_operation_that_never_finishes_is_cancelled(shop):
    shop.fake.status_sequence = ["bulk_status_running.json"]

    with pytest.raises(ConnectorError, match="too long"):
        connector().sync_inventory(None, None)

    assert sum(shop.sleeps) >= shopify_connector.BULK_MAX_WAIT and max(shop.sleeps) <= shopify_connector.BULK_POLL_MAX
    assert shop.fake.api("bulkOperationCancel")


def test_bulk_lines_that_are_not_json_are_reported():
    rows = shopify_connector.parse_jsonl(b'{"id": "a"}\nnot json\n[1]\n\n{"id": "b"}\n')
    assert [r.get("id") if isinstance(r, dict) else type(r).__name__ for r in rows] == ["a", "BadRecord", "BadRecord", "b"]


def test_inventory_is_available_per_location_and_skips_untracked_and_skuless_items(shop):
    records, _, _ = read_all(connector().sync_inventory)

    good = [r for r in records if isinstance(r, ExternalInventory)]
    assert [(r.product_external_id, r.location_external_id, r.on_hand) for r in good] == [
        (I101, L1, Decimal(50)), (I101, L2, Decimal(10)), (I102, L1, Decimal(0)),  # -3 oversold: 0
    ]
    assert len([r for r in records if isinstance(r, BadRecord)]) == 1  # a level without an "available" quantity
    assert "inventoryItems" in shop.fake.bulk_queries[0] and 'names: ["available"]' in shop.fake.bulk_queries[0]


def totals(records):
    return {(r.date, r.product_external_id): r.quantity for r in records if isinstance(r, ExternalDemand)}


EXPECTED_DEMAND = {(day(2), I101): Decimal(4), (day(2), I102): Decimal(2), (day(1), I102): Decimal(0), (day(1), I104): Decimal(4)}


def test_demand_nets_cancelled_test_and_refunded_quantities(shop):
    records, _, _ = read_all(connector().sync_demand)

    # 101 on day 2: 3 + 1 (2 ordered, 1 refunded) + 0 (cancelled order). 102 day 1: only a cancelled order: 0, replacing any earlier total.
    # The test order and the lines without a SKU or variant add nothing.
    assert totals(records) == EXPECTED_DEMAND
    assert all(r.location_external_id is None for r in records)
    assert "processed_at" in shop.fake.bulk_queries[0] and day(365).isoformat() in shop.fake.bulk_queries[0]


def test_demand_is_booked_to_the_demand_location_option(shop):
    records, _, _ = read_all(connector({"demand_location": "2"}).sync_demand)
    assert {r.location_external_id for r in records} == {L2}


def test_paged_orders_give_the_same_totals_as_bulk(shop):
    records = connector().demand_for_days([day(2), day(1)])

    # Day 2 reads a second page of orders and a second page of lines of one order.
    assert totals(records) == EXPECTED_DEMAND
    assert len(shop.fake.api("... on Order")) == 1


def test_incremental_demand_adds_up_the_days_of_changed_orders_again(shop):
    since = (utcnow() - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    records, _, result = read_all(connector().sync_demand, since=since)

    assert totals(records) == EXPECTED_DEMAND and shop.fake.bulk_queries == []
    discover = [json.loads(c[5])["variables"]["query"] for c in shop.fake.calls if c[2] == GRAPHQL and b"createdAt processedAt updatedAt" in c[5]]
    assert discover and f"updated_at:>='{since}'" in discover[0]


def test_incremental_demand_with_nothing_changed_reads_nothing(shop):
    shop.fake.queue.append((200, load("orders_discover_empty.json")))
    page = connector().sync_demand((utcnow() - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"), None)
    assert page.records == [] and page.next_page is None and page.watermark


def test_many_changed_days_switch_to_one_bulk_operation(shop, monkeypatch):
    monkeypatch.setattr(shopify_connector, "PER_DAY_LIMIT", 1)
    records, _, _ = read_all(connector().sync_demand, since=(utcnow() - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert totals(records) == EXPECTED_DEMAND and len(shop.fake.bulk_queries) == 1


def test_a_reconcile_reads_a_short_window_not_the_whole_history(shop):
    c = connector({"reconcile_demand_days": "10"})
    c.full_reconcile = True
    c.sync_demand(None, None)

    assert day(9).isoformat() in shop.fake.bulk_queries[0] and day(10).isoformat() not in shop.fake.bulk_queries[0]
    assert shopify_connector.reconcile_days({}) == 30


def test_mappings_can_point_our_fields_at_other_source_fields(shop):
    c = connector(mappings={"locations": {"code": "name"}})
    records, _, _ = read_all(c.sync_locations)
    assert records[0].code == "Main Warehouse"


# ============================================================
# SYNC THROUGH THE ENGINE
# ============================================================

def test_full_sync_end_to_end(synced):
    run = synced.run
    counts = counts_of(run)

    assert run["status"] == "PARTIAL"  # the variant without a SKU is reported, the rest is imported
    assert counts["locations"]["created"] == 3 and counts["products"]["created"] == 3 and counts["products"]["failed"] == 1
    assert counts["demand"]["created"] == 4
    assert (counts["inventory"]["updated"], counts["inventory"]["unchanged"]) == (2, 1)  # TSHIRT-M at 0 is already 0
    assert [e["external_id"] for e in run["errors"]] == ["gid://shopify/ProductVariant/13", "gid://shopify/InventoryLevel/6?inventory_item_id=101"]

    with SessionLocal() as db:
        locations = {loc.code: (loc.name, loc.country, loc.is_active) for loc in db.query(Location).filter(Location.source.isnot(None))}
        assert locations["SHOPIFY-1"] == ("Main Warehouse", "US", True) and locations["SHOPIFY-2"][2] is False
        assert {p.product_code: (p.external_id, p.source) for p in db.query(Product).filter(Product.source.isnot(None))} == {
            "TSHIRT-S": (I101, f"shopify:{synced.integration['id']}"), "TSHIRT-M": (I102, f"shopify:{synced.integration['id']}"),
            "MUG-1": (I104, f"shopify:{synced.integration['id']}"),
        }

    levels = stock_rows()
    assert levels[("TSHIRT-S", "SHOPIFY-1")] == 50 and levels[("TSHIRT-S", "SHOPIFY-2")] == 10
    assert demand_rows() == {(d, "TSHIRT-S" if i == I101 else "TSHIRT-M" if i == I102 else "MUG-1"): q for (d, i), q in EXPECTED_DEMAND.items()}

    with SessionLocal() as db:
        assert db.query(InventoryTransaction).filter_by(reference_type="INTEGRATION").count() >= 2


def test_a_second_sync_changes_nothing(client, synced):
    transactions = count(InventoryTransaction)
    before = demand_rows(), stock_rows()
    run = sync(client, synced.headers, synced.integration["id"])

    for entity in ("locations", "products", "inventory", "demand"):
        assert run["counts"][entity]["created"] == 0 and run["counts"][entity]["updated"] == 0, entity

    assert (demand_rows(), stock_rows()) == before and count(InventoryTransaction) == transactions
    # The second sync is incremental for products and demand.
    # First sync: variants, stock, orders. Second: stock again (always complete) and the variants again, because the
    # variant without a SKU failed in the first and a failure keeps the watermark; orders are incremental (paged).
    assert len(synced.shop.fake.bulk_queries) == 3 + 2


def test_demand_replaces_the_day_it_never_adds(client, synced):
    with SessionLocal() as db:
        row = db.query(DemandHistory).join(Product, Product.id == DemandHistory.product_id).filter(
            Product.product_code == "TSHIRT-S", DemandHistory.date == day(2)).one()
        row.quantity = Decimal(99)
        db.commit()

    synced.shop.fake.queue.clear()
    sync(client, synced.headers, synced.integration["id"])  # incremental: day 2 is added up again
    assert demand_rows()[(day(2), "TSHIRT-S")] == 4


def test_the_manual_full_flag_ignores_the_cursors(client, synced):
    bulk = len(synced.shop.fake.bulk_queries)
    response = client.post(f"/integrations/{synced.integration['id']}/sync?full=true", headers=synced.headers)
    assert response.status_code == 202
    assert len(synced.shop.fake.bulk_queries) == bulk + 3  # variants, stock and orders in bulk again, orders for the short window
    assert day(29).isoformat() in synced.shop.fake.bulk_queries[-1] and day(30).isoformat() not in synced.shop.fake.bulk_queries[-1]


def test_the_worker_runs_one_full_reconcile_a_day(client, synced):
    bulk = len(synced.shop.fake.bulk_queries)
    now = utcnow().replace(hour=5, minute=0, second=0, microsecond=0)

    early = integration_sync.run_due(SessionLocal, now=now.replace(hour=1))
    assert early["due"] == 0

    first = integration_sync.run_due(SessionLocal, now=now)
    assert first["due"] == 1 and len(synced.shop.fake.bulk_queries) == bulk + 3
    assert integration_sync.run_due(SessionLocal, now=now)["due"] == 0  # once a day

    with SessionLocal() as db:
        assert db.get(Integration, synced.integration["id"]).cursors["_reconcile"]["at"][:10] == utcnow().date().isoformat()

    assert integration_sync.run_due(SessionLocal, now=now + timedelta(days=1))["due"] == 1


def test_a_paused_integration_is_not_reconciled_and_a_new_one_syncs_normally_first(client, company_a, shop):
    integration = make(client, company_a)
    now = utcnow().replace(hour=5)
    assert integration_sync.run_due(SessionLocal, now=now)["due"] == 1  # never synced: the normal first sync
    assert shop.fake.bulk_queries and day(365).isoformat() in shop.fake.bulk_queries[-1]  # full history, not the short window

    client.patch(f"/integrations/{integration['id']}", headers=company_a, json={"status": "PAUSED"})
    assert integration_sync.run_due(SessionLocal, now=now + timedelta(days=2))["due"] == 0


# ============================================================
# WEBHOOKS
# ============================================================

def test_inventory_update_posts_through_the_ledger(client, synced):
    transactions = count(InventoryTransaction)
    payload = load_json("webhook_inventory_levels_update.json")
    response = webhook(client, "inventory_levels/update", payload, webhook_id="wh-inv-1")

    assert response.status_code == 200 and response.json() == {"received": True, "outcome": "applied"}
    assert stock_rows()[("TSHIRT-S", "SHOPIFY-1")] == 42
    assert count(InventoryTransaction) == transactions + 1

    with SessionLocal() as db:
        latest = db.query(InventoryTransaction).order_by(InventoryTransaction.id.desc()).first()
        assert (latest.reference_type, latest.type) == ("INTEGRATION", "ADJUSTMENT")

    # The same delivery again, and the same figure under a new id: no second posting.
    assert webhook(client, "inventory_levels/update", payload, webhook_id="wh-inv-1").json()["outcome"] == "duplicate"
    assert webhook(client, "inventory_levels/update", payload, webhook_id="wh-inv-2").json()["outcome"] == "applied"
    assert count(InventoryTransaction) == transactions + 1


def test_inventory_for_an_item_that_is_not_synced_is_acknowledged_and_ignored(client, synced):
    payload = {**load_json("webhook_inventory_levels_update.json"), "inventory_item_id": 99999}
    assert webhook(client, "inventory_levels/update", payload).json()["outcome"] == "not_synced"
    assert webhook(client, "inventory_levels/update", {"inventory_item_id": 101, "location_id": 1, "available": None}, webhook_id="x").json()["outcome"] == "ignored"
    assert stock_rows()[("TSHIRT-S", "SHOPIFY-1")] == 50


def test_signature_is_checked_in_full_before_anything_happens(client, synced):
    payload = load_json("webhook_inventory_levels_update.json")
    raw = json.dumps(payload).encode()
    tampered = json.dumps({**payload, "available": 5000}).encode()

    cases = [
        webhook(client, "inventory_levels/update", body=raw, secret="not-the-secret"),
        webhook(client, "inventory_levels/update", body=tampered, headers={"X-Shopify-Hmac-Sha256": sign_body(raw)}),
        webhook(client, "inventory_levels/update", body=raw, headers={"X-Shopify-Hmac-Sha256": None}),
        webhook(client, "inventory_levels/update", body=raw, headers={"X-Shopify-Hmac-Sha256": ""}),
        webhook(client, "inventory_levels/update", body=raw, headers={"X-Shopify-Hmac-Sha256": "not-base64-at-all!!"}),
        webhook(client, "inventory_levels/update", body=b"not json", secret="nope"),
    ]
    assert [r.status_code for r in cases] == [401] * 6
    assert stock_rows()[("TSHIRT-S", "SHOPIFY-1")] == 50
    assert count(ShopifyEvent, kind="WEBHOOK") == 0  # nothing was remembered either


def test_a_valid_signature_over_garbage_is_a_400_not_a_crash(client, synced):
    assert webhook(client, "inventory_levels/update", body=b"{not json").status_code == 400
    assert webhook(client, "inventory_levels/update", body=b"[1, 2]").status_code == 400
    assert webhook(client, "inventory_levels/update", {}, shop_domain="evil.com").status_code == 400
    assert webhook(client, "inventory_levels/update", {}, webhook_id=None).status_code == 400
    assert webhook(client, "something/else", {}).json()["outcome"] == "ignored"


def test_a_webhook_without_server_configuration_is_refused(client, synced, monkeypatch):
    monkeypatch.delenv("SHOPIFY_CLIENT_SECRET")
    assert webhook(client, "inventory_levels/update", {}).status_code == 503


def test_unknown_shop_is_a_404_and_touches_nothing(client, synced):
    response = webhook(client, "inventory_levels/update", load_json("webhook_inventory_levels_update.json"), shop_domain=OTHER_SHOP)
    assert response.status_code == 404 and SHOP not in response.text and OTHER_SHOP not in response.text
    assert count(ShopifyEvent, kind="WEBHOOK") == 0


def test_an_oversized_body_is_refused(client, synced):
    big = b'{"x": "' + b"a" * (shopify.MAX_WEBHOOK_BYTES + 10) + b'"}'
    assert webhook(client, "orders/updated", body=big).status_code == 413


def test_order_updates_replace_the_day_idempotently(client, synced):
    with SessionLocal() as db:
        for row in db.query(DemandHistory).filter(DemandHistory.date == day(2)):
            row.quantity = Decimal(99)
        db.commit()

    payload = load_json("webhook_orders_updated.json")
    response = webhook(client, "orders/updated", payload, webhook_id="wh-ord-1")
    assert response.status_code == 200 and response.json()["outcome"] == "queued"
    after = demand_rows()
    assert after[(day(2), "TSHIRT-S")] == 4 and after[(day(2), "TSHIRT-M")] == 2  # recomputed, not 99 and not 99 + 4

    # Replays (same id: dropped; new id, e.g. orders/cancelled for the same order: same totals) never add up.
    assert webhook(client, "orders/updated", payload, webhook_id="wh-ord-1").json()["outcome"] == "duplicate"
    assert webhook(client, "orders/cancelled", payload, webhook_id="wh-ord-2").json()["outcome"] == "queued"
    assert webhook(client, "orders/create", payload, webhook_id="wh-ord-3").json()["outcome"] == "queued"
    assert demand_rows() == after


def test_a_refund_event_looks_up_the_orders_day(client, synced):
    with SessionLocal() as db:
        row = db.query(DemandHistory).join(Product, Product.id == DemandHistory.product_id).filter(
            Product.product_code == "TSHIRT-S", DemandHistory.date == day(2)).one()
        row.quantity = Decimal(50)
        db.commit()

    response = webhook(client, "refunds/create", load_json("webhook_refunds_create.json"), webhook_id="wh-ref-1")
    assert response.json()["outcome"] == "queued"
    assert synced.shop.fake.api("order(id")
    assert demand_rows()[(day(2), "TSHIRT-S")] == 4


def test_order_events_for_a_broken_connection_do_not_fail_the_webhook(client, synced):
    synced.shop.fake.queue.extend([(500, {})] * 8)
    response = webhook(client, "orders/updated", load_json("webhook_orders_updated.json"), webhook_id="wh-ord-9")
    assert response.status_code == 200  # processed (and failed) in the background; the nightly reconcile repairs it


def test_app_uninstalled_wipes_the_token_and_disconnects(client, synced, caplog):
    integration_id = synced.integration["id"]
    assert decrypted(integration_id)["access_token"] == TOKEN
    response = webhook(client, "app/uninstalled", {"id": 1, "domain": SHOP, "myshopify_domain": SHOP}, webhook_id="wh-un-1")
    assert response.json()["outcome"] == "disconnected"

    with SessionLocal() as db:
        row = db.get(Integration, integration_id)
        assert row.credentials_encrypted is None and row.status == "PAUSED" and row.cursors == {}
        assert row.settings[integrations.CREDENTIAL_NAMES_KEY] == []
        assert db.query(Product).filter(Product.source.isnot(None)).count() == 3  # the synced data stays

    shown = client.get(f"/integrations/{integration_id}", headers=synced.headers).json()
    assert shown["credential_fields_set"] == [] and shown["status"] == "PAUSED"

    # Later events of the shop are acknowledged and ignored; a manual sync says why it cannot run.
    assert webhook(client, "orders/updated", load_json("webhook_orders_updated.json"), webhook_id="wh-un-2").json()["outcome"] == "ignored"
    run = sync(client, synced.headers, integration_id)
    assert run["status"] == "FAILED" and "access_token" in run["errors"][-1]["message"]


def test_gdpr_compliance_webhooks_are_acknowledged(client, synced):
    for topic in ("customers/data_request", "customers/redact", "shop/redact"):
        body = json.dumps({"shop_domain": SHOP, "customer": {"id": 1}, "orders_requested": [1]}).encode()
        assert webhook(client, topic, body=body, webhook_id=f"gdpr-{topic}").json()["outcome"] == "acknowledged"
        assert webhook(client, topic, body=body, secret="wrong").status_code == 401
        # A shop we do not know is acknowledged too (there is nothing to erase, and Shopify must not retry).
        other = json.dumps({"shop_domain": OTHER_SHOP, "customer": {"id": 1}}).encode()
        assert webhook(client, topic, body=other, shop_domain=OTHER_SHOP).status_code == 200

    # shop/redact makes sure the token is gone.
    with SessionLocal() as db:
        assert db.get(Integration, synced.integration["id"]).credentials_encrypted is None
        assert db.query(Product).filter(Product.source.isnot(None)).count() == 3


def test_destructive_webhooks_must_name_the_same_shop_in_the_signed_body(client, synced):
    """The shop header is not signed: a replayed signed body pointed at another shop's header is refused."""

    replayed = json.dumps({"shop_domain": OTHER_SHOP}).encode()
    assert webhook(client, "shop/redact", body=replayed, webhook_id="gdpr-x").json()["outcome"] == "shop_mismatch"
    assert webhook(client, "shop/redact", body=b"{}", webhook_id="gdpr-y").status_code == 400
    assert webhook(client, "app/uninstalled", {"id": 1, "myshopify_domain": OTHER_SHOP}, webhook_id="un-x").status_code == 400

    with SessionLocal() as db:  # nothing was disconnected
        assert db.get(Integration, synced.integration["id"]).credentials_encrypted is not None


def test_a_paused_integration_ignores_data_webhooks_without_remembering_them(client, synced):
    client.patch(f"/integrations/{synced.integration['id']}", headers=synced.headers, json={"status": "PAUSED"})
    response = webhook(client, "inventory_levels/update", load_json("webhook_inventory_levels_update.json"))
    assert response.json()["outcome"] == "ignored" and count(ShopifyEvent, kind="WEBHOOK") == 0
    assert stock_rows()[("TSHIRT-S", "SHOPIFY-1")] == 50


def test_a_shop_connected_twice_is_never_guessed(client, company_a, company_b, shop):
    make(client, company_a)
    make(client, company_b, name="Twin")  # allowed to be created; the install of the second is refused (409 above)
    response = webhook(client, "inventory_levels/update", load_json("webhook_inventory_levels_update.json"))
    assert response.status_code == 404


def test_deleting_the_integration_deletes_its_webhook_memory(client, synced):
    webhook(client, "inventory_levels/update", load_json("webhook_inventory_levels_update.json"))
    assert count(ShopifyEvent) == 1
    assert client.delete(f"/integrations/{synced.integration['id']}", headers=synced.headers).status_code == 204
    assert count(ShopifyEvent) == 0


def test_old_webhook_ids_are_purged(client, synced, monkeypatch):
    webhook(client, "inventory_levels/update", load_json("webhook_inventory_levels_update.json"), webhook_id="old")

    with SessionLocal() as db:
        db.query(ShopifyEvent).update({ShopifyEvent.created_at: utcnow() - timedelta(days=8)})
        db.commit()

    monkeypatch.setattr(shopify.secrets, "randbelow", lambda n: 0)
    webhook(client, "inventory_levels/update", load_json("webhook_inventory_levels_update.json"), webhook_id="new")

    with SessionLocal() as db:
        assert [e.key for e in db.query(ShopifyEvent)] == ["new"]
