"""
Business Central connector (feature 2.10). No network: the HTTP transport
(integrations.http._send) is replaced by a fake that answers from the
recorded-style JSON files in tests/fixtures/integrations/business_central
(crafted from the documented API v2.0 response shapes, no customer data).
Waiting is injected, so nothing sleeps.
"""

import json
import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
from cryptography.fernet import Fernet

from core import integrations
from database.models import (
    DemandHistory,
    Integration,
    InventoryLevel,
    Location,
    Product,
    PurchaseOrder,
    Supplier,
)
from database.session import SessionLocal, utcnow
from integrations import http as connector_http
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
from integrations.business_central import BusinessCentralConnector
from tests.test_integrations import company_id, count, counts_of, sync


FIXTURES = Path(__file__).parent / "fixtures" / "integrations" / "business_central"
KEY = Fernet.generate_key().decode()
TENANT = "11111111-1111-1111-1111-111111111111"
COMPANY = "22222222-2222-2222-2222-222222222222"
CLIENT_ID, CLIENT_SECRET = "app-id-1234", "s3cret-VALUE-9876"
API = "https://api.businesscentral.dynamics.com"
BASE = f"/v2.0/production/api/v2.0/companies({COMPANY})"
ITEM_1, ITEM_2 = "c0000000-0000-0000-0000-000000000001", "c0000000-0000-0000-0000-000000000002"
MAIN = "a0000000-0000-0000-0000-000000000001"
VENDOR_1 = "b0000000-0000-0000-0000-000000000001"
OPTIONS = {"tenant_id": TENANT, "environment": "production", "company_id": COMPANY, "inventory_location": "MAIN"}


def day(offset: int):
    """The UTC date `offset` days before today (computed at run time)."""

    return utcnow().date() - timedelta(days=offset)


def load(name: str):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    text = re.sub(r"@D(\d+)@", lambda m: day(int(m.group(1))).isoformat(), text)
    return json.loads(text)


class FakeBC:
    """The fake transport: routes requests to fixtures, records every call, lets tests queue overrides."""

    def __init__(self):
        self.calls = []  # (method, host, path, query dict, headers, body)
        self.queue = []  # responses served before the fixtures: (status, headers, body bytes or dict)
        self.token_calls = 0

    def respond(self, status, body=None, headers=None):
        raw = body if isinstance(body, bytes) else json.dumps(body if body is not None else {}).encode()
        return status, {k.lower(): v for k, v in (headers or {}).items()}, raw

    def __call__(self, method, parts, address, headers, body, timeout, max_bytes):
        query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        self.calls.append((method, parts.hostname, parts.path, query, headers, body))

        if self.queue:
            status, headers, body = self.queue.pop(0)
            return self.respond(status, body, headers)

        if parts.hostname == "login.microsoftonline.com":
            self.token_calls += 1
            return self.respond(200, load("token.json"))

        path = parts.path

        if path == f"{BASE}":
            return self.respond(200, load("company.json"))

        resource = path[len(BASE) + 1:]

        if method == "POST" and resource == "purchaseOrders":
            return self.respond(201, load("purchaseOrder_created.json"))

        if method == "POST" and resource.endswith("/purchaseOrderLines"):
            return self.respond(201, load("purchaseOrderLine_created.json"))

        if method == "DELETE":
            return self.respond(204, b"")

        token = query.get("$skiptoken", "1")
        name = f"{resource}_{token}.json"

        if resource == "locations" and "code eq" in query.get("$filter", ""):
            name = "locations_lookup.json"
        elif resource == "items" and "inventory" in query.get("$select", ""):
            name = "items_stock_1.json"
        elif resource == "salesInvoices" and query.get("$top"):
            name = "salesInvoices_first.json"

        return self.respond(200, load(name))

    def api(self, *, method=None):
        return [c for c in self.calls if c[1] == "api.businesscentral.dynamics.com" and (method is None or c[0] == method)]


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("INTEGRATIONS_ENCRYPTION_KEY", KEY)
    monkeypatch.delenv("INTEGRATIONS_ENCRYPTION_KEY_OLD", raising=False)


@pytest.fixture
def bc(monkeypatch):
    fake = FakeBC()
    sleeps, clock = [], {"now": 1_000_000.0}
    monkeypatch.setattr(connector_http, "_resolve", lambda host, port: "93.184.216.34")
    monkeypatch.setattr(connector_http, "_send", fake)
    monkeypatch.setattr(BusinessCentralConnector, "sleep", staticmethod(sleeps.append))
    monkeypatch.setattr(BusinessCentralConnector, "clock", staticmethod(lambda: clock["now"]))
    return SimpleNamespace(fake=fake, sleeps=sleeps, clock=clock, monkeypatch=monkeypatch)


def connector(options=None, mappings=None, credentials=None, page_size=500):
    return BusinessCentralConnector(
        company_id=1, credentials=credentials if credentials is not None else {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET},
        options=dict(OPTIONS if options is None else options), mappings=mappings or {}, page_size=page_size,
    )


def read_all(method, since=None):
    """All pages of a sync_<entity> call: (records, pages)."""

    records, page, pages = [], None, 0

    while True:
        result = method(since, page)
        records += result.records
        pages += 1
        page = result.next_page

        if page is None:
            return records, pages, result


# ============================================================
# AUTHENTICATION
# ============================================================

def test_token_request_uses_client_credentials_and_is_cached(bc):
    conn = connector()
    conn.sync_locations(None, None)
    conn.sync_locations(None, None)

    token_calls = [c for c in bc.fake.calls if c[1] == "login.microsoftonline.com"]
    assert len(token_calls) == 1
    method, _, path, _, headers, body = token_calls[0]
    form = parse_qs(body.decode())
    assert method == "POST" and path == f"/{TENANT}/oauth2/v2.0/token"
    assert form["grant_type"] == ["client_credentials"] and form["scope"] == ["https://api.businesscentral.dynamics.com/.default"]
    assert form["client_id"] == [CLIENT_ID] and form["client_secret"] == [CLIENT_SECRET]

    api_headers = bc.fake.api()[0][4]
    assert api_headers["Authorization"] == "Bearer eyJ0eXAi.FAKE-ACCESS-TOKEN-0001.sig"


def test_token_is_renewed_before_it_expires(bc):
    conn = connector()
    conn.sync_locations(None, None)
    bc.clock["now"] += 3599 - 60  # inside the safety margin of the token's lifetime
    conn.sync_locations(None, None)
    assert bc.fake.token_calls == 2


def test_a_401_gets_one_fresh_token_and_one_retry(bc):
    bc.fake.queue.append((200, {}, load("token.json")))
    bc.fake.queue.append((401, {}, {"error": {"code": "Authentication_InvalidCredentials", "message": "expired"}}))
    result = connector().sync_locations(None, None)

    assert len([c for c in bc.fake.calls if c[1] == "login.microsoftonline.com"]) == 2 and len(result.records) == 1  # the retry succeeded


def test_refused_credentials_stop_the_run_without_echoing_secrets(bc):
    bc.fake.queue.append((401, {}, {"error": "invalid_client", "error_description": f"AADSTS7000215: Invalid client secret {CLIENT_SECRET}"}))

    with pytest.raises(ConnectorAuthError) as raised:
        connector().sync_locations(None, None)

    assert "invalid_client" in str(raised.value)
    assert CLIENT_SECRET not in str(raised.value) and "AADSTS" not in str(raised.value)


def test_missing_credentials_and_forbidden_access_are_auth_errors(bc):
    with pytest.raises(ConnectorAuthError):
        connector(credentials={}).sync_locations(None, None)

    bc.fake.queue.append((200, {}, load("token.json")))
    bc.fake.queue.append((403, {}, load("error_400.json")))

    with pytest.raises(ConnectorAuthError, match="refused access"):
        connector().sync_locations(None, None)


def test_connection_test_names_the_company(bc):
    result = connector().test_connection()
    assert result.ok and "CRONUS International Ltd." in result.message
    assert bc.fake.api()[0][2] == BASE and bc.fake.api()[0][3] == {"$select": "id,name"}


def test_api_errors_carry_only_the_status_and_code(bc):
    bc.fake.queue.append((200, {}, load("token.json")))
    bc.fake.queue.append((400, {}, load("error_400.json")))

    with pytest.raises(ConnectorError) as raised:
        connector().sync_locations(None, None)

    assert "HTTP 400" in str(raised.value) and "Internal_InvalidTableRelation" in str(raised.value)
    assert "customer data" not in str(raised.value)


# ============================================================
# HOSTS, OPTIONS
# ============================================================

@pytest.mark.parametrize("options", [
    {"tenant_id": "evil.com/../x"}, {"tenant_id": "a b"}, {"tenant_id": "-lead"},
    {"environment": "prod/../../x"}, {"environment": "a?b=c"}, {"company_id": "not-a-guid"}, {"company_id": COMPANY + "\n"}, {"tenant_id": TENANT + "\n"},
    {"company_id": f"{COMPANY}/../x"}, {"inventory_location": "A'; DROP"}, {"demand_history_days": "0"},
    {"demand_history_days": "5000"}, {"demand_history_days": "many"},
])
def test_bad_options_are_refused_when_saved_and_when_used(client, company_a, bc, options):
    with pytest.raises(ValueError):
        BusinessCentralConnector.validate_options(options)

    response = client.post("/integrations", headers=company_a, json={
        "type": "business_central", "name": "BC", "settings": {"options": {**OPTIONS, **options}},
    })
    assert response.status_code == 422

    with pytest.raises(ConnectorError):
        connector({**OPTIONS, **options}).sync_locations(None, None)

    assert bc.fake.calls == []  # nothing was sent anywhere


def test_next_link_to_another_host_is_refused(bc):
    page = load("locations_1.json")
    page["@odata.nextLink"] = "https://evil.example.com" + BASE + "/locations?$skiptoken=1"
    bc.fake.queue.append((200, {}, load("token.json")))
    bc.fake.queue.append((200, {}, page))

    with pytest.raises(ConnectorError, match="another location"):
        connector().sync_locations(None, None)

    assert all(c[1] != "evil.example.com" for c in bc.fake.calls)


@pytest.mark.parametrize("link", [
    "http://api.businesscentral.dynamics.com" + BASE + "/locations?$skiptoken=1",  # not https
    API + "/v2.0/production/api/v2.0/companies(99999999-9999-9999-9999-999999999999)/locations?$skiptoken=1",  # other company
    API + "/v2.0/other-env/api/v2.0/companies(" + COMPANY + ")/locations",  # other environment
    "https://user:pw@api.businesscentral.dynamics.com" + BASE + "/locations",  # credentials in the URL
    "https://api.businesscentral.dynamics.com.evil.example" + BASE + "/locations",  # look-alike host
    "x" * 5000,
])
def test_stored_page_tokens_are_validated_before_use(bc, link):
    with pytest.raises(ConnectorError):
        connector().sync_locations(None, link)

    assert bc.fake.calls == []


# ============================================================
# PAGING, INCREMENTAL, RETRIES
# ============================================================

def test_pages_follow_next_link_and_watermark_is_the_newest_modification(bc):
    conn = connector()
    first = conn.sync_locations(None, None)

    assert [r.code for r in first.records] == ["MAIN"] and first.next_page.startswith(API + BASE + "/locations?")
    assert first.watermark == "2026-03-01T10:15:22.337Z"

    second = conn.sync_locations(None, first.next_page)
    assert second.next_page is None and second.watermark == "2026-03-02T08:00:00.000Z"
    # The record without a code is a BadRecord, the rest continues.
    assert [type(r).__name__ for r in second.records] == ["ExternalLocation", "BadRecord"]
    assert second.records[1].message == "code is required"
    assert bc.fake.api()[0][4]["Prefer"] == "odata.maxpagesize=500"


def test_incremental_filter_is_built_from_the_cursor(bc):
    conn = connector()
    conn.sync_products("2026-03-01T10:15:22.337Z", None)
    conn.sync_suppliers("2026-03-01T10:15:22Z", None)
    conn.sync_locations("garbage", None)  # an unreadable cursor means a full read

    calls = bc.fake.api()
    assert calls[0][3]["$filter"] == "lastModifiedDateTime ge 2026-03-01T10:15:22.337Z and type eq 'Inventory'"
    assert calls[1][3]["$filter"] == "lastModifiedDateTime ge 2026-03-01T10:15:22.000Z"
    assert "$filter" not in calls[2][3]


def test_429_waits_for_retry_after_without_sleeping(bc):
    bc.fake.queue.append((200, {}, load("token.json")))
    bc.fake.queue.append((429, {"Retry-After": "7"}, {"error": {"code": "Application_TooManyRequests"}}))
    result = connector().sync_locations(None, None)

    assert bc.sleeps == [7.0] and len(result.records) == 1
    assert len(bc.fake.api()) == 2


def test_a_persistent_429_becomes_a_clear_error(bc):
    bc.fake.queue.append((200, {}, load("token.json")))
    bc.fake.queue.extend([(429, {"Retry-After": "1"}, {})] * 4)

    with pytest.raises(ConnectorError, match="rate limiting"):
        connector().sync_locations(None, None)

    assert bc.sleeps == [1.0, 1.0, 1.0]


# ============================================================
# MAPPING TO THE External* RECORDS
# ============================================================

def test_locations_suppliers_and_products_are_mapped(bc):
    conn = connector()
    locations, pages, _ = read_all(conn.sync_locations)
    assert pages == 2
    assert locations[:2] == [
        ExternalLocation(external_id=MAIN, code="MAIN", name="Main Warehouse", country="CA", city="Toronto"),
        ExternalLocation(external_id="a0000000-0000-0000-0000-000000000002", code="EAST", name="East Hub", country="CA", city="Halifax"),
    ]

    suppliers, _, _ = read_all(conn.sync_suppliers)
    assert suppliers[0] == ExternalSupplier(external_id=VENDOR_1, name="Fabrikam Metals", location="Hamilton")

    products, pages, result = read_all(conn.sync_products)
    assert pages == 2
    assert products[0] == ExternalProduct(
        external_id=ITEM_1, product_code="STL-001", name="Steel Sheet", price=Decimal("25.5"), unit_cost=Decimal("12.25"),
    )
    assert products[1].unit_cost is None  # a cost of 0 means unknown
    assert isinstance(products[2], BadRecord) and "price is not a number" in products[2].message
    assert result.watermark == "2026-03-07T00:00:00.000Z"
    items_call = next(c for c in bc.fake.api() if c[2].endswith("/items"))
    assert items_call[3]["$filter"] == "type eq 'Inventory'"


def test_integration_mappings_override_the_default_source_fields(bc):
    conn = connector(mappings={"suppliers": {"name": "number"}, "products": {"base_uom": "baseUnitOfMeasureCode", "name": "number"}})
    assert conn.sync_suppliers(None, None).records[0].name == "10000"
    product = conn.sync_products(None, None).records[0]
    assert product.base_uom == "PCS" and product.name == "STL-001"


def test_inventory_is_credited_to_the_configured_location(bc):
    records, _, result = read_all(connector().sync_inventory)

    assert records[0] == ExternalInventory(product_external_id=ITEM_1, location_external_id=MAIN, on_hand=Decimal("120"))
    assert records[1].on_hand == Decimal("80.5")
    assert isinstance(records[2], BadRecord) and "on_hand is not a number" in records[2].message
    assert result.watermark is None  # a balance is a full snapshot
    lookup = bc.fake.api()[0]
    assert lookup[3]["$filter"] == "code eq 'MAIN'"

    with pytest.raises(ConnectorError, match="inventory_location"):
        connector({k: v for k, v in OPTIONS.items() if k != "inventory_location"}).sync_inventory(None, None)


def test_demand_adds_up_invoice_lines_per_item_location_and_day(bc):
    conn = connector(page_size=2)
    records, pages, _ = read_all(conn.sync_demand)

    good = [r for r in records if isinstance(r, ExternalDemand)]
    assert good == [
        ExternalDemand(product_external_id=ITEM_1, date=day(3), quantity=Decimal("17"), location_external_id=MAIN),
        ExternalDemand(product_external_id=ITEM_2, date=day(3), quantity=Decimal("7"), location_external_id=MAIN),
        ExternalDemand(product_external_id=ITEM_1, date=day(2), quantity=Decimal("4"), location_external_id=None),
    ]
    bad = [r for r in records if isinstance(r, BadRecord)]
    assert len(bad) == 1 and "quantity is not a number" in bad[0].message and pages == 2

    # The first sync reads from the lookback start and only counts posted invoices.
    first = bc.fake.api()[0][3]
    assert first["$filter"].startswith(f"postingDate ge {day(365).isoformat()} and postingDate le {day(0).isoformat()} and ")
    assert "status eq 'Open' or status eq 'Paid'" in first["$filter"]
    assert first["$expand"].startswith("salesInvoiceLines(")


def test_incremental_demand_rereads_whole_days_from_the_earliest_changed_invoice(bc):
    records, _, _ = read_all(connector().sync_demand, since="2026-03-01T00:00:00.000Z")

    probe, full = bc.fake.api()[0][3], bc.fake.api()[1][3]
    assert probe["$filter"] == f"lastModifiedDateTime ge 2026-03-01T00:00:00.000Z and postingDate ge {day(365).isoformat()}"
    assert probe["$top"] == "1" and probe["$orderby"] == "postingDate asc"
    # Everything from that day on is added up again (the day's TOTAL replaces the stored quantity).
    assert full["$filter"].startswith(f"postingDate ge {day(3).isoformat()} and ")
    assert sum(1 for r in records if isinstance(r, ExternalDemand)) == 3


def test_incremental_demand_with_no_changed_invoice_reads_nothing_more(bc):
    bc.fake.queue.append((200, {}, load("token.json")))
    bc.fake.queue.append((200, {}, {"value": []}))
    result = connector().sync_demand("2026-03-01T00:00:00.000Z", None)

    assert result.records == [] and result.next_page is None and len(bc.fake.api()) == 1


def test_demand_history_option_sets_the_first_sync_window(bc):
    connector({**OPTIONS, "demand_history_days": "30"}).sync_demand(None, None)
    assert bc.fake.api()[0][3]["$filter"].startswith(f"postingDate ge {day(30).isoformat()} ")


def test_purchase_order_lines_are_mapped_with_status_from_receipts(bc):
    records, pages, result = read_all(connector().sync_purchase_orders)
    lines = [r for r in records if isinstance(r, ExternalPurchaseOrder)]

    assert pages == 2 and [r.external_id for r in lines] == [
        "f1000000-0000-0000-0000-000000000001", "f1000000-0000-0000-0000-000000000002", "f1000000-0000-0000-0000-000000000004",
    ]  # the Comment line is not stock
    first, partly, received = lines
    assert first == ExternalPurchaseOrder(
        external_id="f1000000-0000-0000-0000-000000000001", product_external_id=ITEM_1, quantity=Decimal("200"),
        order_date=day(5), expected_date=day(1), supplier_external_id=VENDOR_1, location_external_id=MAIN,
        unit_cost=Decimal("12.25"), currency=None, status="OPEN",
    )
    assert partly.status == "OPEN" and partly.location_external_id == "a0000000-0000-0000-0000-000000000002"
    assert received.status == "RECEIVED"
    bad = [r for r in records if isinstance(r, BadRecord)]
    assert len(bad) == 1 and "order_date is required" in bad[0].message
    assert result.watermark == "2026-03-13T10:00:00.000Z"
    assert bc.fake.api()[0][3]["$expand"] == "purchaseOrderLines"
    assert bc.fake.api()[0][4]["Prefer"] == "odata.maxpagesize=25"


def test_malformed_responses_are_connector_errors(bc):
    bc.fake.queue.append((200, {}, load("token.json")))
    bc.fake.queue.append((200, {}, {"unexpected": True}))

    with pytest.raises(ConnectorError, match="unexpected response"):
        connector().sync_locations(None, None)


def test_the_access_token_is_never_stored_or_shown(bc):
    conn = connector()
    conn.sync_locations(None, None)
    token = "FAKE-ACCESS-TOKEN-0001"

    assert token not in repr(conn.__dict__.get("credentials")) and token not in json.dumps(conn.options)
    # Only the live object holds it: the credentials dict (what is encrypted at rest) is unchanged.
    assert conn.credentials == {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}


# ============================================================
# END TO END THROUGH THE FRAMEWORK
# ============================================================

def make_bc(client, headers, name="Business Central", options=None, credentials=None):
    response = client.post("/integrations", headers=headers, json={
        "type": "business_central", "name": name, "settings": {"options": options or OPTIONS},
        "credentials": credentials or {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET},
    })
    assert response.status_code == 201, response.text
    return response.json()


def test_types_endpoint_describes_the_connector(client, company_a):
    types = {t["type"]: t for t in client.get("/integration-types", headers=company_a).json()}
    bc_type = types["business_central"]

    assert bc_type["available"] is True and bc_type["supports_push"] is True
    assert {f["name"] for f in bc_type["credential_fields"]} == {"client_id", "client_secret"}
    assert next(f for f in bc_type["credential_fields"] if f["name"] == "client_secret")["secret"] is True
    assert {"tenant_id", "environment", "company_id"} <= {f["name"] for f in bc_type["option_fields"] if f["required"]}
    assert list(bc_type["entities"]) == ["locations", "suppliers", "products", "inventory", "demand", "purchase_orders"]


def test_end_to_end_sync_is_idempotent(client, company_a, bc):
    integration = make_bc(client, company_a)
    assert integration["credential_fields_set"] == ["client_id", "client_secret"]
    assert CLIENT_SECRET not in json.dumps(client.get("/integrations", headers=company_a).json())

    test = client.post(f"/integrations/{integration['id']}/test", headers=company_a).json()
    assert test["ok"] is True and "CRONUS" in test["message"]

    cid = company_id(client, company_a)
    run = sync(client, company_a, integration["id"])
    counts = counts_of(run)

    assert run["status"] == "PARTIAL"  # the bad records are reported, everything else is imported
    # MAIN adopts the company's default location of the same code; EAST is new; the one without a code fails.
    assert counts["locations"]["created"] == 1 and counts["locations"]["updated"] == 1 and counts["locations"]["failed"] == 1
    assert counts["suppliers"]["created"] == 2 and counts["products"]["created"] == 2 and counts["products"]["failed"] == 1
    assert counts["inventory"]["updated"] == 2 and counts["inventory"]["failed"] == 1
    assert counts["demand"]["created"] == 3 and counts["demand"]["failed"] == 1  # the line with a bad quantity
    assert counts["purchase_orders"]["created"] == 3 and counts["purchase_orders"]["failed"] == 1
    assert CLIENT_SECRET not in json.dumps(run)

    source = f"business_central:{integration['id']}"

    with SessionLocal() as db:
        steel = db.query(Product).filter_by(company_id=cid, product_code="STL-001").one()
        assert (steel.external_id, steel.source, steel.price, steel.unit_cost) == (ITEM_1, source, Decimal("25.5"), Decimal("12.25"))
        main = db.query(Location).filter_by(company_id=cid, external_id=MAIN).one()
        assert db.query(InventoryLevel).filter_by(company_id=cid, product_id=steel.id, location_id=main.id).one().on_hand == 120
        assert db.query(DemandHistory).filter_by(company_id=cid, product_id=steel.id, location_id=main.id, date=day(3)).one().quantity == 17
        po = db.query(PurchaseOrder).filter_by(company_id=cid, external_id="f1000000-0000-0000-0000-000000000001").one()
        assert (po.quantity, po.unit_cost, po.status, po.location_id) == (200, Decimal("12.25"), "SENT", main.id)
        assert db.query(PurchaseOrder).filter_by(company_id=cid, external_id="f1000000-0000-0000-0000-000000000004").one().status == "RECEIVED"
        cursors = db.query(Integration).one().cursors
        assert cursors["suppliers"] == {"since": "2026-03-04T09:30:00.250Z"}

        tables = [Supplier, Product, Location, PurchaseOrder, DemandHistory, InventoryLevel]
        before = [db.query(m).count() for m in tables]

    # A second sync is incremental for the clean entities and changes nothing.
    bc.fake.calls.clear()
    again = sync(client, company_a, integration["id"])

    assert counts_of(again)["suppliers"]["created"] == 0 and counts_of(again)["suppliers"]["updated"] == 0
    assert counts_of(again)["suppliers"]["unchanged"] == 2
    vendors = [c for c in bc.fake.api() if c[2].endswith("/vendors")]
    assert vendors[0][3]["$filter"] == "lastModifiedDateTime ge 2026-03-04T09:30:00.250Z"

    for entity, entity_counts in counts_of(again).items():
        assert entity_counts["created"] == 0 and entity_counts["updated"] == 0, entity

    with SessionLocal() as db:
        assert [db.query(m).count() for m in tables] == before


def test_a_company_cannot_sync_with_a_missing_secret(client, company_a, bc):
    integration = make_bc(client, company_a, credentials={"client_id": CLIENT_ID})
    run = sync(client, company_a, integration["id"])

    assert run["status"] == "FAILED" and "client_secret" in json.dumps(run["errors"])
    assert bc.fake.calls == []


# ============================================================
# PUSH: DRAFT PURCHASE ORDERS
# ============================================================

@pytest.fixture
def synced(client, company_a, bc):
    integration = make_bc(client, company_a)
    sync(client, company_a, integration["id"])
    cid = company_id(client, company_a)

    with SessionLocal() as db:
        ids = SimpleNamespace(
            product=db.query(Product).filter_by(company_id=cid, external_id=ITEM_1).one().id,
            supplier=db.query(Supplier).filter_by(company_id=cid, external_id=VENDOR_1).one().id,
            location=db.query(Location).filter_by(company_id=cid, external_id=MAIN).one().id,
        )

    bc.fake.calls.clear()
    return SimpleNamespace(integration=integration, cid=cid, **vars(ids))


def new_order(cid, product, supplier, location=None, status="SENT", **extra):
    with SessionLocal() as db:
        order = PurchaseOrder(
            company_id=cid, product_id=product, supplier_id=supplier, location_id=location, quantity=Decimal("40"),
            unit_cost=Decimal("11.5"), currency="USD", order_date=day(0), expected_date=utcnow().date() + timedelta(days=9),
            status=status, **extra,
        )
        db.add(order)
        db.commit()
        return order.id


def push(client, headers, integration_id, order_id):
    return client.post(f"/integrations/{integration_id}/push-purchase-order/{order_id}", headers=headers)


def test_push_creates_a_draft_order_with_its_line_and_links_it(client, company_a, bc, synced):
    order_id = new_order(synced.cid, synced.product, synced.supplier, synced.location)
    response = push(client, company_a, synced.integration["id"], order_id)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "integration_id": synced.integration["id"], "purchase_order_id": order_id,
        "external_id": "f1000000-0000-0000-0000-0000000000a1",
    }

    posts = bc.fake.api(method="POST")
    header = json.loads(posts[0][5])
    assert posts[0][2] == f"{BASE}/purchaseOrders" and header["vendorId"] == VENDOR_1
    assert header["orderDate"] == day(0).isoformat()
    line = json.loads(posts[1][5])
    assert posts[1][2] == f"{BASE}/purchaseOrders(f0000000-0000-0000-0000-0000000000a1)/purchaseOrderLines"
    assert line == {
        "lineType": "Item", "itemId": ITEM_1, "quantity": 40.0, "expectedReceiptDate": (utcnow().date() + timedelta(days=9)).isoformat(),
        "directUnitCost": 11.5, "locationId": MAIN,
    }

    with SessionLocal() as db:
        row = db.get(PurchaseOrder, order_id)
        assert row.source == f"business_central:{synced.integration['id']}" and row.external_id == "f1000000-0000-0000-0000-0000000000a1"


def test_a_second_push_is_refused_and_sends_nothing(client, company_a, bc, synced):
    order_id = new_order(synced.cid, synced.product, synced.supplier)
    assert push(client, company_a, synced.integration["id"], order_id).status_code == 200
    sent = len(bc.fake.calls)

    again = push(client, company_a, synced.integration["id"], order_id)
    assert again.status_code == 409 and "already linked" in again.json()["detail"]
    assert len(bc.fake.calls) == sent


def test_orders_that_cannot_be_pushed_are_refused(client, company_a, bc, synced):
    base = (synced.cid, synced.product, synced.supplier)
    integration_id = synced.integration["id"]

    closed = new_order(*base, status="RECEIVED")
    assert push(client, company_a, integration_id, closed).status_code == 409

    with SessionLocal() as db:
        outsider_supplier = Supplier(company_id=synced.cid, name="Local Supplier", lead_time=5, reliability=0.9)
        outsider_product = Product(company_id=synced.cid, product_code="LOCAL-1", name="Local", inventory=0, daily_demand=0)
        db.add_all([outsider_supplier, outsider_product])
        db.commit()
        local_supplier, local_product = outsider_supplier.id, outsider_product.id

    no_erp_supplier = new_order(synced.cid, synced.product, local_supplier)
    no_erp_product = new_order(synced.cid, local_product, synced.supplier)
    no_supplier = new_order(synced.cid, synced.product, None)

    for order_id in (no_erp_supplier, no_erp_product, no_supplier):
        response = push(client, company_a, integration_id, order_id)
        assert response.status_code == 422, response.text

    assert push(client, company_a, integration_id, 999999).status_code == 404
    assert bc.fake.api(method="POST") == []


def test_a_failing_line_removes_the_empty_header_and_leaves_the_order_unlinked(client, company_a, bc, synced):
    order_id = new_order(synced.cid, synced.product, synced.supplier)
    bc.fake.queue.append((200, {}, load("token.json")))
    bc.fake.queue.append((201, {}, load("purchaseOrder_created.json")))
    bc.fake.queue.append((400, {}, load("error_400.json")))

    response = push(client, company_a, synced.integration["id"], order_id)

    assert response.status_code == 502 and "removed again" in response.json()["detail"]
    assert "customer data" not in response.text and CLIENT_SECRET not in response.text
    assert [c[0] for c in bc.fake.api() if c[0] in ("POST", "DELETE")] == ["POST", "POST", "DELETE"]
    assert bc.fake.api(method="DELETE")[0][4]["If-Match"] == "*"

    with SessionLocal() as db:
        assert db.get(PurchaseOrder, order_id).external_id is None  # it can be pushed again


def test_push_is_isolated_between_companies(client, company_a, company_b, bc, synced):
    other_cid = company_id(client, company_b)

    with SessionLocal() as db:
        theirs_product = Product(company_id=other_cid, product_code="B-1", name="B", inventory=0, daily_demand=0)
        theirs_supplier = Supplier(company_id=other_cid, name="B Supplier", lead_time=5, reliability=0.9)
        db.add_all([theirs_product, theirs_supplier])
        db.commit()
        theirs = new_order(other_cid, theirs_product.id, theirs_supplier.id)

    mine = new_order(synced.cid, synced.product, synced.supplier)
    integration_id = synced.integration["id"]

    # Another company's order or integration is simply not found.
    assert push(client, company_a, integration_id, theirs).status_code == 404
    assert push(client, company_b, integration_id, mine).status_code == 404
    assert bc.fake.api(method="POST") == []

    with SessionLocal() as db:
        assert db.get(PurchaseOrder, theirs).external_id is None and db.get(PurchaseOrder, mine).external_id is None


def test_push_needs_the_plan_credentials_and_a_connector_that_can_push(client, company_a, bc, synced, monkeypatch):
    from core import billing

    order_id = new_order(synced.cid, synced.product, synced.supplier)
    integration_id = synced.integration["id"]

    # A CSV integration cannot create orders.
    with SessionLocal() as db:
        csv_row = Integration(company_id=synced.cid, type="csv", name="Files", status="ACTIVE", settings={"credential_fields_set": []}, cursors={})
        db.add(csv_row)
        db.commit()
        csv_id = csv_row.id

    assert push(client, company_a, csv_id, order_id).status_code == 422

    # Credentials removed.
    client.put(f"/integrations/{integration_id}/credentials", headers=company_a, json={"credentials": {"client_secret": ""}})
    assert push(client, company_a, integration_id, order_id).status_code == 422
    client.put(f"/integrations/{integration_id}/credentials", headers=company_a, json={"credentials": {"client_secret": CLIENT_SECRET}})

    # A plan without integrations.
    monkeypatch.setattr(billing, "enabled", lambda: True)
    monkeypatch.setattr(billing, "entitlements", lambda db, cid, lock=False: SimpleNamespace(
        limits={"integrations_allowed": False}, read_only=False, plan_name="Starter"))
    monkeypatch.setattr(billing, "get_subscription", lambda db, cid, lock=False: None)
    monkeypatch.setattr(billing, "assert_writable", lambda db, cid: None)
    assert push(client, company_a, integration_id, order_id).status_code == 402
    assert bc.fake.api(method="POST") == []


def test_viewers_cannot_push(client, company_a, bc, synced):
    from tests.conftest import PASSWORD, auth_header

    created = client.post("/users", headers=company_a, json={"email": "viewer@alpha.example.com", "password": PASSWORD, "role": "VIEWER"})
    assert created.status_code in (200, 201), created.text
    login = client.post("/auth/login", json={"email": "viewer@alpha.example.com", "password": PASSWORD})
    viewer = auth_header(login.json())
    order_id = new_order(synced.cid, synced.product, synced.supplier)

    assert push(client, viewer, synced.integration["id"], order_id).status_code == 403


def test_push_refuses_foreign_ids_before_sending(bc):
    conn = connector()
    order = OutboundPurchaseOrder(
        id=1, product_code="X", quantity=Decimal(1), order_date=day(0), expected_date=day(0), supplier_external_id="10000",
        product_external_id=ITEM_1,
    )

    with pytest.raises(ConnectorError, match="vendor"):
        conn.push_purchase_order(order)

    order.supplier_external_id, order.product_external_id = VENDOR_1, "STL-001"

    with pytest.raises(ConnectorError, match="item"):
        conn.push_purchase_order(order)

    assert bc.fake.calls == []


def test_credentials_stay_encrypted_at_rest(client, company_a, bc):
    integration = make_bc(client, company_a)

    with SessionLocal() as db:
        row = db.get(Integration, integration["id"])
        assert CLIENT_SECRET not in row.credentials_encrypted and CLIENT_SECRET not in json.dumps(row.settings)
        assert integrations.decrypt_credentials(row)["client_secret"] == CLIENT_SECRET

    assert count(Integration) == 1
