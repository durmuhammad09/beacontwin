"""
NetSuite connector (feature 2.10). No network: the HTTP transport
(integrations.http._send) is replaced by a fake that answers SuiteQL and
record requests from the JSON files in tests/fixtures/integrations/netsuite
(crafted from the documented SuiteQL response shape, no customer data).
Waiting and the clock are injected, so nothing sleeps.
"""

import base64
import json
import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from database.models import Integration, InventoryLevel, Location, Product, PurchaseOrder, Supplier
from database.session import SessionLocal, utcnow
from integrations import http as connector_http
from integrations import netsuite
from integrations.base import (
    BadRecord,
    ConnectorAuthError,
    ConnectorError,
    ExternalDemand,
    ExternalInventory,
    ExternalLocation,
    ExternalProduct,
    ExternalPurchaseOrder,
    ExternalSupplier,
    OutboundPurchaseOrder,
)
from integrations.netsuite import NetSuiteConnector
from tests.test_integration_bc import day, read_all
from tests.test_integrations import company_id, counts_of, sync


FIXTURES = Path(__file__).parent / "fixtures" / "integrations" / "netsuite"
KEY = Fernet.generate_key().decode()
HOST = "1234567-sb1.suitetalk.api.netsuite.com"
TBA = {"consumer_key": "ck-0123456789", "consumer_secret": "cs-SECRET-0123", "token_id": "tk-0123456789", "token_secret": "ts-SECRET-0123"}
OPTIONS = {"account_id": "1234567_SB1", "auth_method": "tba"}


def load(name: str):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    text = re.sub(r"@D(\d+)@", lambda m: day(int(m.group(1))).isoformat(), text)
    return json.loads(text)


class FakeNS:
    """The fake transport: SuiteQL by the text of the query, record calls, queued overrides."""

    def __init__(self):
        self.calls = []  # (method, host, path, query dict, headers, body)
        self.queue = []
        self.token_calls = 0
        self.put_location = True

    def respond(self, status, body=None, headers=None):
        raw = body if isinstance(body, bytes) else json.dumps(body if body is not None else {}).encode()
        return status, {k.lower(): v for k, v in (headers or {}).items()}, raw

    def __call__(self, method, parts, address, headers, body, timeout, max_bytes):
        query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        self.calls.append((method, parts.hostname, parts.path, query, headers, body))

        if self.queue:
            status, response_headers, content = self.queue.pop(0)
            return self.respond(status, content, response_headers)

        if parts.path == netsuite.OAUTH_ENDPOINT:
            self.token_calls += 1
            return self.respond(200, load("token.json"))

        if parts.path == netsuite.SUITEQL_PATH:
            sql = json.loads(body)["q"]
            offset = query.get("offset", "0")

            if "FROM currency" in sql:
                return self.respond(200, {"items": [{"links": [], "id": "1"}], "hasMore": True, "count": 1, "offset": 0})

            if "MIN(t.trandate)" in sql:
                return self.respond(200, load("demand_first.json"))

            kinds = (
                ("FROM location", "locations"), ("FROM vendor", "vendors"), ("FROM item", "items"),
                ("inventorynumber n", "inventory_lots"), ("FROM inventorybalance", "inventory"), ("'CustInvc'", "demand"),
                ("'PurchOrd'", "purchase_orders"),
            )
            kind = next(name for text, name in kinds if text in sql)
            return self.respond(200, load(f"{kind}_{offset}.json"))

        if method == "PUT" and "/purchaseOrder/eid:" in parts.path:
            location = {"Location": f"https://{HOST}/services/rest/record/v1/purchaseOrder/9100"} if self.put_location else {}
            return self.respond(204, b"", location)

        if method == "GET" and "/purchaseOrder/eid:" in parts.path:
            return self.respond(200, {"id": "9100"})

        return self.respond(404, {})

    def api(self, method=None):
        return [c for c in self.calls if c[1] == HOST and (method is None or c[0] == method)]

    def queries(self):
        return [json.loads(c[5])["q"] for c in self.api("POST") if c[2] == netsuite.SUITEQL_PATH]


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("INTEGRATIONS_ENCRYPTION_KEY", KEY)
    monkeypatch.delenv("INTEGRATIONS_ENCRYPTION_KEY_OLD", raising=False)


@pytest.fixture
def ns(monkeypatch):
    fake = FakeNS()
    sleeps, clock = [], {"now": 1_700_000_000.0}
    monkeypatch.setattr(connector_http, "_resolve", lambda host, port: "93.184.216.34")
    monkeypatch.setattr(connector_http, "_send", fake)
    monkeypatch.setattr(NetSuiteConnector, "sleep", staticmethod(sleeps.append))
    monkeypatch.setattr(NetSuiteConnector, "clock", staticmethod(lambda: clock["now"]))
    return SimpleNamespace(fake=fake, sleeps=sleeps, clock=clock, monkeypatch=monkeypatch)


def connector(options=None, credentials=None, mappings=None, page_size=2):
    return NetSuiteConnector(
        company_id=1, credentials=dict(TBA if credentials is None else credentials), options=dict(OPTIONS if options is None else options),
        mappings=mappings or {}, page_size=page_size,
    )


# ============================================================
# OAUTH 1.0a SIGNING (RFC 5849)
# ============================================================

def test_signature_base_string_matches_the_rfc_5849_example():
    # RFC 5849 section 3.4.1.1: a POST with query parameters, a form body and the oauth_* parameters.
    base = netsuite.signature_base_string(
        "POST", "http://example.com/request?b5=%3D%253D&a3=a&c%40=&a2=r%20b",
        [
            ("c2", ""), ("a3", "2 q"), ("oauth_consumer_key", "9djdj82h48djs9d2"), ("oauth_token", "kkk9d7dh3k39sjv7"),
            ("oauth_signature_method", "HMAC-SHA1"), ("oauth_timestamp", "137131201"), ("oauth_nonce", "7d8f3e4a"),
        ],
    )
    assert base == (
        "POST&http%3A%2F%2Fexample.com%2Frequest&a2%3Dr%2520b%26a3%3D2%2520q%26a3%3Da%26b5%3D%253D%25253D%26c%2540%3D"
        "%26c2%3D%26oauth_consumer_key%3D9djdj82h48djs9d2%26oauth_nonce%3D7d8f3e4a%26oauth_signature_method%3DHMAC-SHA1"
        "%26oauth_timestamp%3D137131201%26oauth_token%3Dkkk9d7dh3k39sjv7"
    )


def test_base_uri_is_normalised_and_default_ports_are_dropped():
    params = [("oauth_nonce", "n")]
    assert netsuite.signature_base_string("get", "HTTPS://Example.COM:443/a", params).startswith("GET&https%3A%2F%2Fexample.com%2Fa&")
    assert netsuite.signature_base_string("GET", "https://example.com:8443/a", params).startswith("GET&https%3A%2F%2Fexample.com%3A8443%2Fa&")


def test_hmac_sha256_signature_known_answer():
    # Computed independently (a .NET HMACSHA256 over this base string with the key "cs&ts").
    url = f"https://1234567.suitetalk.api.netsuite.com{netsuite.SUITEQL_PATH}?limit=10&offset=0"
    oauth = [
        ("oauth_consumer_key", "ck"), ("oauth_token", "tk"), ("oauth_signature_method", "HMAC-SHA256"),
        ("oauth_timestamp", "1700000000"), ("oauth_nonce", "abc123"), ("oauth_version", "1.0"),
    ]
    base = netsuite.signature_base_string("POST", url, oauth)

    assert base == (
        "POST&https%3A%2F%2F1234567.suitetalk.api.netsuite.com%2Fservices%2Frest%2Fquery%2Fv1%2Fsuiteql&limit%3D10"
        "%26oauth_consumer_key%3Dck%26oauth_nonce%3Dabc123%26oauth_signature_method%3DHMAC-SHA256%26oauth_timestamp"
        "%3D1700000000%26oauth_token%3Dtk%26oauth_version%3D1.0%26offset%3D0"
    )
    assert netsuite.sign_hmac_sha256(base, "cs", "ts") == "QQ8Kd/+ymBBM/Y4GAMxT4WwFyb4nWoLSlFROb1wnd1Y="

    header = netsuite.tba_header(
        "POST", url, realm="1234567", consumer_key="ck", consumer_secret="cs", token_id="tk", token_secret="ts",
        timestamp="1700000000", nonce="abc123",
    )
    assert header.startswith('OAuth realm="1234567", oauth_consumer_key="ck", oauth_token="tk", oauth_signature_method="HMAC-SHA256"')
    assert 'oauth_signature="QQ8Kd%2F%2BymBBM%2FY4GAMxT4WwFyb4nWoLSlFROb1wnd1Y%3D"' in header  # percent-encoded

def test_secrets_are_not_in_the_header():
    header = netsuite.tba_header(
        "GET", "https://x.suitetalk.api.netsuite.com/a", realm="1", consumer_key="ck", consumer_secret="CONSUMER-SECRET",
        token_id="tk", token_secret="TOKEN-SECRET",
    )
    assert "CONSUMER-SECRET" not in header and "TOKEN-SECRET" not in header


def test_each_request_is_signed_again_with_a_new_nonce(ns):
    ns.fake.queue.append((429, {"Retry-After": "5"}, {}))
    connector().sync_locations(None, None)

    first, second = (c[4]["Authorization"] for c in ns.fake.api())
    nonce = lambda header: re.search(r'oauth_nonce="([^"]+)"', header).group(1)  # noqa: E731
    assert nonce(first) != nonce(second) and ns.sleeps == [5.0]
    assert 'realm="1234567_SB1"' in first and 'oauth_timestamp="1700000000"' in first


# ============================================================
# OAUTH 2.0 CLIENT CREDENTIALS (JWT ASSERTION)
# ============================================================

def pem(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()


def b64d(part):
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def oauth2_credentials(key):
    return {"client_id": "client-abc", "certificate_id": "cert-1", "private_key": pem(key)}


def test_oauth2_token_request_carries_a_verifiable_ps256_assertion(ns):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    conn = connector({**OPTIONS, "auth_method": "oauth2"}, oauth2_credentials(key))
    conn.sync_locations(None, None)
    conn.sync_locations(None, None)

    assert ns.fake.token_calls == 1  # cached
    token_call = next(c for c in ns.fake.calls if c[2] == netsuite.OAUTH_ENDPOINT)
    form = parse_qs(token_call[5].decode())
    assert form["grant_type"] == ["client_credentials"]
    assert form["client_assertion_type"] == ["urn:ietf:params:oauth:client-assertion-type:jwt-bearer"]

    header_part, claims_part, signature = form["client_assertion"][0].split(".")
    header, claims = json.loads(b64d(header_part)), json.loads(b64d(claims_part))
    assert header == {"alg": "PS256", "typ": "JWT", "kid": "cert-1"}
    assert claims["iss"] == "client-abc" and claims["scope"] == ["rest_webservices"]
    assert claims["aud"] == f"https://{HOST}{netsuite.OAUTH_ENDPOINT}" and claims["exp"] - claims["iat"] <= 3600 and claims["iat"] == 1_700_000_000

    key.public_key().verify(
        b64d(signature), f"{header_part}.{claims_part}".encode(),
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH), hashes.SHA256(),
    )
    assert ns.fake.api()[1][4]["Authorization"] == "Bearer eyJraWQi.FAKE-NS-ACCESS-TOKEN-0001.sig"


def test_rs256_and_es256_assertions_verify():
    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwt = netsuite.sign_jwt(pem(rsa_key), "RS256", "c1", {"iss": "x"})
    head, body, signature = jwt.split(".")
    rsa_key.public_key().verify(b64d(signature), f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())

    ec_key = ec.generate_private_key(ec.SECP256R1())
    jwt = netsuite.sign_jwt(pem(ec_key), "ES256", "c1", {"iss": "x"})
    head, body, signature = jwt.split(".")
    raw = b64d(signature)
    assert len(raw) == 64
    ec_key.public_key().verify(
        encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")), f"{head}.{body}".encode(),
        ec.ECDSA(hashes.SHA256()),
    )


def test_a_pem_pasted_into_a_one_line_input_still_works():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    one_line = " ".join(pem(key).split("\n")).strip()  # what a single-line text input leaves of a PEM
    assert "\n" not in one_line

    head, body, signature = netsuite.sign_jwt(one_line, "PS256", "c1", {"iss": "x"}).split(".")
    key.public_key().verify(
        b64d(signature), f"{head}.{body}".encode(),
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH), hashes.SHA256(),
    )


def test_unusable_private_keys_are_refused_without_echoing_them():
    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ec_key = ec.generate_private_key(ec.SECP256R1())

    with pytest.raises(ConnectorAuthError) as raised:
        netsuite.sign_jwt("-----BEGIN PRIVATE KEY-----\nSECRET-GARBAGE\n-----END PRIVATE KEY-----", "PS256", "c", {})

    assert "SECRET-GARBAGE" not in str(raised.value)

    with pytest.raises(ConnectorAuthError, match="RSA"):
        netsuite.sign_jwt(pem(ec_key), "PS256", "c", {})

    with pytest.raises(ConnectorAuthError, match="P-256"):
        netsuite.sign_jwt(pem(rsa_key), "ES256", "c", {})


def test_oauth2_refusal_and_expired_tokens(ns):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    options = {**OPTIONS, "auth_method": "oauth2"}
    ns.fake.queue.append((400, {}, {"error": "invalid_client", "error_description": "secret details"}))

    with pytest.raises(ConnectorAuthError, match="refused the OAuth 2.0 credentials") as raised:
        connector(options, oauth2_credentials(key)).sync_locations(None, None)

    assert "secret details" not in str(raised.value)

    conn = connector(options, oauth2_credentials(key))
    conn.sync_locations(None, None)
    ns.clock["now"] += 3600 - 60  # inside the safety margin of the token's lifetime
    conn.sync_locations(None, None)
    assert ns.fake.token_calls == 2


def test_incomplete_credentials_are_an_auth_error(ns):
    with pytest.raises(ConnectorAuthError):
        connector(credentials={"consumer_key": "only-this"}).sync_locations(None, None)

    with pytest.raises(ConnectorAuthError):
        connector({**OPTIONS, "auth_method": "oauth2"}, {"client_id": "x"}).sync_locations(None, None)

    with pytest.raises(ConnectorError, match="auth_method"):
        connector({"account_id": "1234567"}).sync_locations(None, None)

    assert ns.fake.calls == []


# ============================================================
# ACCOUNT ID AND HOST
# ============================================================

@pytest.mark.parametrize("account,host", [
    ("1234567", "1234567.suitetalk.api.netsuite.com"), ("1234567_SB1", "1234567-sb1.suitetalk.api.netsuite.com"),
    ("1234567-SB2", "1234567-sb2.suitetalk.api.netsuite.com"), ("TSTDRV1234567", "tstdrv1234567.suitetalk.api.netsuite.com"),
])
def test_account_ids_are_normalised_into_the_host(ns, account, host):
    connector({**OPTIONS, "account_id": account}).sync_locations(None, None)
    assert ns.fake.calls[0][1] == host


@pytest.mark.parametrize("account", [
    "", " ", "evil.com", "1234567.evil.com", "a/b", "a b", "1234567@evil.com", "1234567_SB1_X", "x" * 40, "-1234567", "1234567_",
    "1234567#", "1234567?x=1", "ünï", "1234567\n",
])
def test_bad_account_ids_are_refused_before_anything_is_sent(client, company_a, ns, account):
    with pytest.raises(ValueError):
        NetSuiteConnector.validate_options({"account_id": account})

    with pytest.raises(ConnectorError):
        connector({**OPTIONS, "account_id": account}).sync_locations(None, None)

    assert ns.fake.calls == []
    response = client.post("/integrations", headers=company_a, json={
        "type": "netsuite", "name": "NS", "settings": {"options": {**OPTIONS, "account_id": account}},
    })
    assert response.status_code == 422


@pytest.mark.parametrize("options", [
    {"auth_method": "basic"}, {"jwt_algorithm": "none"}, {"jwt_algorithm": "HS256"}, {"inventory_lots": "maybe"},
    {"subsidiary_id": "1; DROP"}, {"subsidiary_id": "x"}, {"demand_history_days": "0"}, {"demand_history_days": "abc"},
])
def test_bad_options_are_refused(options):
    with pytest.raises(ValueError):
        NetSuiteConnector.validate_options(options)


def test_the_client_only_talks_to_the_account_host(ns):
    connector().sync_locations(None, None)
    assert {c[1] for c in ns.fake.calls} == {HOST}


# ============================================================
# SUITEQL: PAGING, RETRIES, ERRORS
# ============================================================

def test_suiteql_requests_page_with_limit_and_offset(ns):
    conn = connector(page_size=2)
    first = conn.sync_locations(None, None)

    call = ns.fake.api()[0]
    assert call[0] == "POST" and call[2] == netsuite.SUITEQL_PATH and call[3] == {"limit": "2", "offset": "0"}
    assert call[4]["Prefer"] == "transient" and call[4]["Accept"] == "application/json"
    assert json.loads(call[5])["q"].startswith("SELECT id, name, isinactive, lastmodifieddate FROM location")
    assert first.next_page == "2" and len(first.records) == 2

    second = conn.sync_locations(None, first.next_page)
    assert ns.fake.api()[1][3] == {"limit": "2", "offset": "2"} and second.next_page is None


def test_page_size_is_capped_and_the_row_cap_is_explained(ns):
    connector(page_size=5000).sync_locations(None, None)
    assert ns.fake.api()[0][3]["limit"] == "1000"

    with pytest.raises(ConnectorError, match="100,000"):
        connector().sync_locations(None, "100000")

    with pytest.raises(ConnectorError, match="Invalid page token"):
        connector().sync_locations(None, "abc")

    with pytest.raises(ConnectorError, match="Invalid page token"):
        connector().sync_locations(None, "-5")


def test_429_waits_for_retry_after_and_stops_after_the_retries(ns):
    ns.fake.queue.append((429, {"Retry-After": "7"}, {"o:errorDetails": [{"o:errorCode": "CONCURRENCY_LIMIT_EXCEEDED"}]}))
    assert len(connector().sync_locations(None, None).records) == 2
    assert ns.sleeps == [7.0]

    ns.sleeps.clear()
    ns.fake.queue.extend([(429, {"Retry-After": "1"}, {})] * 4)

    with pytest.raises(ConnectorError, match="rate limiting"):
        connector().sync_locations(None, None)

    assert ns.sleeps == [1.0, 1.0, 1.0]


def test_server_errors_are_retried_with_backoff(ns):
    ns.fake.queue.extend([(503, {}, b""), (502, {}, b"")])
    connector().sync_locations(None, None)
    assert len(ns.sleeps) == 2 and all(0.9 <= s <= 2.2 for s in ns.sleeps)


def test_error_messages_carry_the_status_and_code_only(ns):
    ns.fake.queue.append((400, {}, load("error_400.json")))

    with pytest.raises(ConnectorError) as raised:
        connector().sync_locations(None, None)

    assert "HTTP 400" in str(raised.value) and "INVALID_PARAMETER" in str(raised.value) and "Contoso" not in str(raised.value)

    ns.fake.queue.append((401, {}, load("error_login.json")))

    with pytest.raises(ConnectorAuthError) as refused:
        connector().sync_locations(None, None)

    assert "INVALID_LOGIN" in str(refused.value) and TBA["token_secret"] not in str(refused.value)


def test_malformed_responses_are_connector_errors(ns):
    ns.fake.queue.append((200, {}, {"unexpected": True}))

    with pytest.raises(ConnectorError, match="unexpected response"):
        connector().sync_locations(None, None)

    ns.fake.queue.append((200, {}, b"<html>not json</html>"))

    with pytest.raises(ConnectorError, match="not valid JSON"):
        connector().sync_locations(None, None)


def test_connection_test(ns):
    result = connector().test_connection()
    assert result.ok and result.details == {"account": "1234567-sb1", "auth_method": "tba"}
    assert ns.fake.api()[0][3]["limit"] == "1"

    ns.fake.queue.append((403, {}, {}))

    with pytest.raises(ConnectorAuthError):
        connector().test_connection()


# ============================================================
# INCREMENTAL
# ============================================================

def test_incremental_filter_is_built_from_the_cursor(ns):
    conn = connector()
    conn.sync_locations("2026-03-05", None)
    conn.sync_suppliers("2026-03-05T10:00:00", None)
    conn.sync_products("2026-03-05'); DROP TABLE x; --", None)  # only the date part ever reaches the query
    conn.sync_locations("garbage", None)
    sql = ns.fake.queries()

    assert sql[0] == "SELECT id, name, isinactive, lastmodifieddate FROM location WHERE lastmodifieddate >= TO_DATE('2026-03-05', 'YYYY-MM-DD') ORDER BY id"
    assert "FROM vendor WHERE lastmodifieddate >= TO_DATE('2026-03-05', 'YYYY-MM-DD')" in sql[1]
    assert "WHERE itemtype IN ('InvtPart', 'Assembly') AND lastmodifieddate >= TO_DATE('2026-03-05', 'YYYY-MM-DD')" in sql[2]
    assert "DROP" not in sql[2] and "WHERE" not in sql[3]


def test_the_watermark_is_yesterday_so_the_next_read_overlaps(ns):
    result = connector().sync_locations(None, None)
    assert result.watermark == (utcnow().date() - timedelta(days=1)).isoformat()


# ============================================================
# MAPPING TO THE External* RECORDS
# ============================================================

def test_locations_suppliers_and_products_are_mapped(ns):
    conn = connector()
    locations, pages, _ = read_all(conn.sync_locations)
    assert pages == 2
    assert locations[:2] == [
        ExternalLocation(external_id="1", code="1", name="Toronto Warehouse", is_active=True),
        ExternalLocation(external_id="2", code="2", name="Halifax Hub", is_active=False),
    ]
    assert isinstance(locations[2], BadRecord) and locations[2].message == "name is required" and locations[2].external_id == "3"

    suppliers, _, _ = read_all(conn.sync_suppliers)
    assert suppliers[:2] == [ExternalSupplier(external_id="501", name="Fabrikam Metals"), ExternalSupplier(external_id="502", name="V-502")]
    assert isinstance(suppliers[2], BadRecord)

    products, _, _ = read_all(conn.sync_products)
    assert products[0] == ExternalProduct(external_id="101", product_code="STL-001", name="Steel Sheet", unit_cost=Decimal("12.25"))
    assert products[1].unit_cost is None  # a cost of 0 means unknown
    assert products[2] == ExternalProduct(external_id="103", product_code="FG-100", name="FG-100", unit_cost=Decimal("30.5"), product_type="FINISHED")
    assert isinstance(products[3], BadRecord) and "unit_cost is not a number" in products[3].message
    assert "itemtype IN ('InvtPart', 'Assembly')" in ns.fake.queries()[-1]


def test_integration_mappings_override_the_default_source_columns(ns):
    conn = connector(mappings={"locations": {"code": "name"}, "suppliers": {"name": "entityid"}})
    assert conn.sync_locations(None, None).records[0].code == "Toronto Warehouse"
    assert conn.sync_suppliers(None, None).records[0].name == "V-501"


def test_inventory_sums_balances_per_item_and_location(ns):
    records, _, result = read_all(connector().sync_inventory)

    assert records[:3] == [
        ExternalInventory(product_external_id="101", location_external_id="1", on_hand=Decimal("120")),
        ExternalInventory(product_external_id="102", location_external_id="1", on_hand=Decimal("80.5")),
        ExternalInventory(product_external_id="101", location_external_id="2", on_hand=Decimal("15")),
    ]
    assert isinstance(records[3], BadRecord) and result.watermark is None
    assert "GROUP BY b.item, b.location ORDER BY" in ns.fake.queries()[0] and "inventorynumber" not in ns.fake.queries()[0]


def test_inventory_by_lot_is_optional(ns):
    records, _, _ = read_all(connector({**OPTIONS, "inventory_lots": "yes"}).sync_inventory)

    assert records[0].lot_code == "LOT-A" and records[0].on_hand == Decimal("70") and records[1].lot_code is None
    assert "LEFT JOIN inventorynumber n ON n.id = b.inventorynumber" in ns.fake.queries()[0]


def test_demand_is_added_up_by_suiteql_per_item_location_and_day(ns):
    records, _, _ = read_all(connector().sync_demand)

    assert records[:3] == [
        ExternalDemand(product_external_id="101", date=day(3), quantity=Decimal("17"), location_external_id="1"),
        ExternalDemand(product_external_id="102", date=day(3), quantity=Decimal("7"), location_external_id="1"),
        ExternalDemand(product_external_id="101", date=day(2), quantity=Decimal("4"), location_external_id=None),
    ]
    assert isinstance(records[3], BadRecord) and "date is not a date" in records[3].message

    sql = ns.fake.queries()[0]
    assert f"t.trandate >= TO_DATE('{day(365).isoformat()}', 'YYYY-MM-DD')" in sql and f"t.trandate <= TO_DATE('{day(0).isoformat()}'" in sql
    assert "SUM(ABS(tl.quantity))" in sql and "t.type = 'CustInvc'" in sql and "t.voided = 'F'" in sql
    assert "GROUP BY t.trandate, tl.item, tl.location ORDER BY t.trandate, tl.item, tl.location" in sql


def test_incremental_demand_restarts_at_the_earliest_changed_day_and_resumes_on_the_same_day(ns):
    conn = connector()
    first = conn.sync_demand("2026-03-05", None)

    probe, query = ns.fake.queries()[:2]
    assert "MIN(t.trandate)" in probe and "t.lastmodifieddate >= TO_DATE('2026-03-05', 'YYYY-MM-DD')" in probe
    assert f"t.trandate >= TO_DATE('{day(3).isoformat()}'" in query
    assert first.next_page == f"{day(3).isoformat()}|2"

    # A resumed run (a new connector, later) continues with the same first day: no second probe.
    ns.fake.calls.clear()
    second = connector().sync_demand("2026-03-05", first.next_page)
    assert len(ns.fake.queries()) == 1 and f"t.trandate >= TO_DATE('{day(3).isoformat()}'" in ns.fake.queries()[0]
    assert ns.fake.api()[0][3]["offset"] == "2" and second.next_page is None

    with pytest.raises(ConnectorError, match="Invalid page token"):
        connector().sync_demand(None, "bad|token")


def test_incremental_demand_with_no_changed_invoice_reads_nothing_more(ns):
    ns.fake.queue.append((200, {}, load("demand_none.json")))
    result = connector().sync_demand("2026-03-05", None)

    assert result.records == [] and result.next_page is None and len(ns.fake.queries()) == 1


def test_purchase_orders_are_mapped_per_line_with_the_status_letter(ns):
    records, _, _ = read_all(connector().sync_purchase_orders)

    assert records[0] == ExternalPurchaseOrder(
        external_id="9001:1", product_external_id="101", quantity=Decimal("200"), order_date=day(5), expected_date=day(1),
        supplier_external_id="501", location_external_id="1", unit_cost=Decimal("12.25"), currency="USD", status="OPEN",
    )
    assert records[1].external_id == "9001:2" and records[1].status == "OPEN" and records[1].expected_date == day(1)  # falls back to the due date
    assert records[2].external_id == "9002:1" and records[2].status == "RECEIVED" and records[2].currency is None
    assert isinstance(records[3], BadRecord) and "unknown status" in records[3].message and records[3].external_id == "9003"

    sql = ns.fake.queries()[0]
    assert "t.type = 'PurchOrd'" in sql and f"t.trandate >= TO_DATE('{day(365).isoformat()}'" in sql  # first sync: the window
    connector().sync_purchase_orders("2026-03-05", None)
    assert "t.lastmodifieddate >= TO_DATE('2026-03-05'" in ns.fake.queries()[-1] and "t.trandate >=" not in ns.fake.queries()[-1]


def test_status_letters_cover_open_received_and_cancelled():
    assert {PO for PO in netsuite.PO_STATUS.values()} == {"OPEN", "RECEIVED", "CANCELLED"}


# ============================================================
# END TO END THROUGH THE FRAMEWORK
# ============================================================

def make_ns(client, headers, name="NetSuite", options=None, credentials=None):
    response = client.post("/integrations", headers=headers, json={
        "type": "netsuite", "name": name, "settings": {"options": options or OPTIONS}, "credentials": credentials or TBA,
    })
    assert response.status_code == 201, response.text
    return response.json()


def test_types_endpoint_describes_the_connector(client, company_a):
    ns_type = next(t for t in client.get("/integration-types", headers=company_a).json() if t["type"] == "netsuite")

    assert ns_type["supports_push"] is True and ns_type["available"] is True
    assert {f["name"] for f in ns_type["credential_fields"] if f["secret"]} == {"consumer_secret", "token_id", "token_secret", "consumer_key", "private_key"}
    assert {f["name"] for f in ns_type["option_fields"] if f["required"]} == {"account_id", "auth_method"}
    assert list(ns_type["entities"]) == ["locations", "suppliers", "products", "inventory", "demand", "purchase_orders"]


def test_end_to_end_sync_is_idempotent(client, company_a, ns):
    integration = make_ns(client, company_a)
    assert integration["credential_fields_set"] == sorted(TBA)
    assert TBA["token_secret"] not in json.dumps(client.get("/integrations", headers=company_a).json())

    test = client.post(f"/integrations/{integration['id']}/test", headers=company_a).json()
    assert test["ok"] is True

    cid = company_id(client, company_a)
    run = sync(client, company_a, integration["id"])
    counts = counts_of(run)

    assert run["status"] == "PARTIAL"
    assert counts["locations"]["created"] == 2 and counts["locations"]["failed"] == 1
    assert counts["suppliers"]["created"] == 2 and counts["suppliers"]["failed"] == 1
    assert counts["products"]["created"] == 3 and counts["products"]["failed"] == 1
    assert counts["inventory"]["updated"] == 3 and counts["inventory"]["failed"] == 1
    assert counts["demand"]["created"] == 3 and counts["demand"]["failed"] == 1
    assert counts["purchase_orders"]["created"] == 3 and counts["purchase_orders"]["failed"] == 1
    assert all(secret not in json.dumps(run) for secret in TBA.values())

    source = f"netsuite:{integration['id']}"

    with SessionLocal() as db:
        steel = db.query(Product).filter_by(company_id=cid, product_code="STL-001").one()
        assert (steel.external_id, steel.source, steel.unit_cost) == ("101", source, Decimal("12.25"))
        assert db.query(Product).filter_by(company_id=cid, product_code="FG-100").one().product_type == "FINISHED"
        toronto = db.query(Location).filter_by(company_id=cid, external_id="1").one()
        assert db.query(InventoryLevel).filter_by(company_id=cid, product_id=steel.id, location_id=toronto.id).one().on_hand == 120
        po = db.query(PurchaseOrder).filter_by(company_id=cid, external_id="9001:1").one()
        assert (po.quantity, po.unit_cost, po.currency, po.status) == (200, Decimal("12.25"), "USD", "SENT")
        assert db.query(PurchaseOrder).filter_by(company_id=cid, external_id="9002:1").one().status == "RECEIVED"
        assert db.query(Integration).one().cursors == {}  # every entity had failed records: all are read again next time

        tables = [Supplier, Product, Location, PurchaseOrder, InventoryLevel]
        before = [db.query(m).count() for m in tables]

    again = sync(client, company_a, integration["id"])

    for entity, entity_counts in counts_of(again).items():
        assert entity_counts["created"] == 0 and entity_counts["updated"] == 0, entity

    with SessionLocal() as db:
        assert [db.query(m).count() for m in tables] == before


def test_a_company_cannot_sync_with_incomplete_credentials(client, company_a, ns):
    integration = make_ns(client, company_a, credentials={"consumer_key": "only"})
    run = sync(client, company_a, integration["id"])

    assert run["status"] == "FAILED" and ns.fake.calls == []


# ============================================================
# PUSH
# ============================================================

@pytest.fixture
def synced(client, company_a, ns):
    integration = make_ns(client, company_a, options={**OPTIONS, "subsidiary_id": "3"})
    sync(client, company_a, integration["id"])
    cid = company_id(client, company_a)

    with SessionLocal() as db:
        ids = SimpleNamespace(
            product=db.query(Product).filter_by(company_id=cid, external_id="101").one().id,
            supplier=db.query(Supplier).filter_by(company_id=cid, external_id="501").one().id,
            location=db.query(Location).filter_by(company_id=cid, external_id="1").one().id,
        )

    ns.fake.calls.clear()
    return SimpleNamespace(integration=integration, cid=cid, **vars(ids))


def new_order(cid, product, supplier, location=None, status="SENT"):
    with SessionLocal() as db:
        order = PurchaseOrder(
            company_id=cid, product_id=product, supplier_id=supplier, location_id=location, quantity=Decimal("40"),
            unit_cost=Decimal("11.5"), currency="USD", order_date=day(0), expected_date=utcnow().date() + timedelta(days=9), status=status,
        )
        db.add(order)
        db.commit()
        return order.id


def push(client, headers, integration_id, order_id):
    return client.post(f"/integrations/{integration_id}/push-purchase-order/{order_id}", headers=headers)


def test_push_upserts_the_record_by_external_key_and_links_the_order(client, company_a, ns, synced):
    order_id = new_order(synced.cid, synced.product, synced.supplier, synced.location)
    response = push(client, company_a, synced.integration["id"], order_id)

    assert response.status_code == 200, response.text
    assert response.json()["external_id"] == "9100:1"

    call = ns.fake.api("PUT")[0]
    assert call[2] == f"/services/rest/record/v1/purchaseOrder/eid:SCDT-{synced.cid}-{order_id}"
    assert json.loads(call[5]) == {
        "entity": {"id": "501"}, "tranDate": day(0).isoformat(), "memo": "Created by Supply Chain Digital Twin",
        "item": {"items": [{
            "item": {"id": "101"}, "quantity": 40.0, "expectedReceiptDate": (utcnow().date() + timedelta(days=9)).isoformat(), "rate": 11.5,
        }]},
        "location": {"id": "1"}, "subsidiary": {"id": "3"},
    }

    with SessionLocal() as db:
        row = db.get(PurchaseOrder, order_id)
        assert row.source == f"netsuite:{synced.integration['id']}" and row.external_id == "9100:1"

    # The same key comes back on the next purchase order sync: it updates this row, it does not duplicate it.
    assert push(client, company_a, synced.integration["id"], order_id).status_code == 409
    assert len(ns.fake.api("PUT")) == 1


def test_push_reads_the_id_back_when_there_is_no_location_header(client, company_a, ns, synced):
    ns.fake.put_location = False
    order_id = new_order(synced.cid, synced.product, synced.supplier)

    assert push(client, company_a, synced.integration["id"], order_id).json()["external_id"] == "9100:1"
    assert ns.fake.api("GET")[0][3] == {"fields": "id"}


def test_push_failures_leave_the_order_unlinked(client, company_a, ns, synced):
    order_id = new_order(synced.cid, synced.product, synced.supplier)
    ns.fake.queue.append((400, {}, load("error_400.json")))
    response = push(client, company_a, synced.integration["id"], order_id)

    assert response.status_code == 502 and "INVALID_PARAMETER" in response.json()["detail"] and "Contoso" not in response.text

    with SessionLocal() as db:
        assert db.get(PurchaseOrder, order_id).external_id is None

    assert push(client, company_a, synced.integration["id"], order_id).status_code == 200  # can be retried


def test_orders_that_cannot_be_pushed_are_refused(client, company_a, ns, synced):
    integration_id = synced.integration["id"]
    assert push(client, company_a, integration_id, new_order(synced.cid, synced.product, synced.supplier, status="CANCELLED")).status_code == 409
    assert push(client, company_a, integration_id, new_order(synced.cid, synced.product, None)).status_code == 422
    assert push(client, company_a, integration_id, 424242).status_code == 404

    with SessionLocal() as db:
        local = Product(company_id=synced.cid, product_code="LOCAL-1", name="Local", inventory=0, daily_demand=0)
        db.add(local)
        db.commit()
        local_id = local.id

    assert push(client, company_a, integration_id, new_order(synced.cid, local_id, synced.supplier)).status_code == 422
    assert ns.fake.api("PUT") == []


def test_push_is_isolated_between_companies(client, company_a, company_b, ns, synced):
    other = company_id(client, company_b)

    with SessionLocal() as db:
        product = Product(company_id=other, product_code="B-1", name="B", inventory=0, daily_demand=0)
        supplier = Supplier(company_id=other, name="B Supplier", lead_time=5, reliability=0.9)
        db.add_all([product, supplier])
        db.commit()
        theirs = new_order(other, product.id, supplier.id)

    mine = new_order(synced.cid, synced.product, synced.supplier)

    assert push(client, company_a, synced.integration["id"], theirs).status_code == 404
    assert push(client, company_b, synced.integration["id"], mine).status_code == 404
    assert ns.fake.api("PUT") == []


def test_push_refuses_non_numeric_ids_before_sending(ns):
    order = OutboundPurchaseOrder(
        id=1, company_id=1, product_code="X", quantity=Decimal(1), order_date=day(0), expected_date=day(0),
        supplier_external_id="501", product_external_id="101'; DROP",
    )

    with pytest.raises(ConnectorError, match="item"):
        connector().push_purchase_order(order)

    order.product_external_id, order.supplier_external_id = "101", "../vendor"

    with pytest.raises(ConnectorError, match="vendor"):
        connector().push_purchase_order(order)

    assert ns.fake.calls == []
