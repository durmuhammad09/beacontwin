"""
ERP connector framework (2.9): connector interface and registry, the CSV
connector end to end, idempotent re-sync, incremental cursors, partial
failure reporting, credential encryption, path safety, one running sync per
integration, roles, tenant isolation, the scheduled sync and the HTTP helper.

No network: the CSV connector reads fixtures (tests/fixtures/integrations),
the HTTP helper is tested with replaced transport functions.
"""

import os
import shutil
import subprocess
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.exc import IntegrityError

import worker
from core import integration_sync, integrations, webhooks
from database.models import (
    DemandHistory,
    Integration,
    InventoryLevel,
    InventoryTransaction,
    Location,
    Product,
    PurchaseOrder,
    Supplier,
    SyncRun,
    WebhookDelivery,
)
from database.session import SessionLocal, utcnow
from integrations import http as connector_http
from integrations import registry
from integrations.base import (
    BadRecord,
    Connector,
    ConnectorAuthError,
    ConnectorError,
    ExternalProduct,
    FieldSpec,
    NotSupported,
    Page,
    TestResult,
)
from integrations.csv_connector import CsvConnector, resolve_folder
from tests.conftest import PASSWORD, auth_header, seed_company


FIXTURES = Path(__file__).parent / "fixtures" / "integrations" / "acme"
KEY = Fernet.generate_key().decode()
OLD_KEY = Fernet.generate_key().decode()
SECRET = "tok-very-secret-0123456789"
PEPPER = "test-pepper-0123456789-0123456789-abcdef"

ENTITIES = ("locations", "suppliers", "products", "inventory", "demand", "purchase_orders")


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    root = tmp_path / "csv_root"
    root.mkdir()
    monkeypatch.setenv("INTEGRATIONS_CSV_ROOT", str(root))
    monkeypatch.setenv("INTEGRATIONS_ENCRYPTION_KEY", KEY)
    monkeypatch.delenv("INTEGRATIONS_ENCRYPTION_KEY_OLD", raising=False)
    monkeypatch.setenv("API_KEY_PEPPER", PEPPER)
    return root


@pytest.fixture
def csv_root(env):
    return env


def company_id(client, headers) -> int:
    return client.get("/auth/me", headers=headers).json()["company_id"]


def demand_csv(days_ago=(3, 2, 1), extra=""):
    """Order lines (two lines for the first day), dated relative to today."""

    today = date.today()
    lines = ["product_external_id,location_external_id,date,quantity,updated_at"]
    first = today - timedelta(days=days_ago[0])
    lines += [f"P1,L1,{first},10,2026-01-10", f"P1,L1,{first},5,2026-01-10"]
    lines += [f"P1,L1,{today - timedelta(days=d)},{4 + d},2026-01-10" for d in days_ago[1:]]
    lines += [f"P2,L1,{first},7,2026-01-12"]
    return "\n".join(lines) + "\n" + extra


def drop(root, cid, folder="acme", **overrides):
    """Copy the fixture files into <root>/<company id>/<folder>; overrides: file name -> text (None: omit)."""

    target = root / str(cid) / folder
    target.mkdir(parents=True, exist_ok=True)

    for source in FIXTURES.glob("*.csv"):
        shutil.copy(source, target / source.name)

    (target / "demand.csv").write_text(demand_csv(), encoding="utf-8")

    for name, text in overrides.items():
        path = target / f"{name}.csv"

        if text is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(text, encoding="utf-8")

    return target


def make(client, headers, name="Acme ERP", folder="acme", **settings):
    options = {"folder": folder} if folder else {}
    response = client.post("/integrations", headers=headers, json={
        "type": "csv", "name": name, "settings": {"options": options, **settings},
    })
    assert response.status_code == 201, response.text
    return response.json()


def sync(client, headers, integration_id):
    """Sync now and return the finished run (the background task has run when the call returns)."""

    response = client.post(f"/integrations/{integration_id}/sync", headers=headers)
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "RUNNING"
    runs = client.get(f"/integrations/{integration_id}/runs", headers=headers).json()
    assert runs[0]["id"] == response.json()["id"]
    return runs[0]


def count(model, **filters):
    with SessionLocal() as db:
        return db.query(model).filter_by(**filters).count()


def counts_of(run):
    return {entity: run["counts"][entity] for entity in run["counts"]}


@pytest.fixture
def acme(client, company_a, csv_root):
    cid = company_id(client, company_a)
    drop(csv_root, cid)
    return SimpleNamespace(cid=cid, root=csv_root, integration=make(client, company_a))


# ============================================================
# INTERFACE AND REGISTRY
# ============================================================

class FakeConnector(Connector):
    """In-memory connector with a credential: products only, in pages of PAGE records."""

    type = "fake"
    label = "Fake"
    credential_fields = (FieldSpec("api_token", "API token", required=True, secret=True),)
    option_fields = (FieldSpec("account", "Account"),)
    entity_fields = {"products": (FieldSpec("external_id", required=True), FieldSpec("product_code", required=True), FieldSpec("name"))}

    PAGE = 5
    DATA = []  # list of (external_id, code, name) or BadRecord
    FAIL = None  # an exception to raise on the first read
    CALLS = []

    def test_connection(self):
        if self.credentials.get("api_token") != SECRET:
            raise ConnectorAuthError(f"bad token {self.credentials.get('api_token')}")

        return TestResult(True, "ok", {"account": self.options.get("account")})

    def sync_products(self, since, page):
        FakeConnector.CALLS.append((since, page))

        if FakeConnector.FAIL is not None:
            raise FakeConnector.FAIL

        start = int(page or 0)
        rows = FakeConnector.DATA[start:start + self.PAGE]
        records = [r if isinstance(r, BadRecord) else ExternalProduct(r[0], r[1], r[2]) for r in rows]
        more = start + self.PAGE < len(FakeConnector.DATA)
        return Page(records, str(start + self.PAGE) if more else None, "wm-1")


@pytest.fixture
def fake():
    registry.register(FakeConnector)
    FakeConnector.DATA, FakeConnector.FAIL, FakeConnector.CALLS = [], None, []
    yield FakeConnector
    registry.unregister("fake")


def test_registry_lists_connectors_and_refuses_duplicates(fake):
    assert registry.get("csv") is CsvConnector and registry.get("fake") is FakeConnector
    assert {c.type for c in registry.all_types()} >= {"csv", "fake"}

    with pytest.raises(ValueError):
        registry.get("nope")

    class Other(Connector):
        type = "fake"

    with pytest.raises(ValueError):
        registry.register(Other)

    class Bad(Connector):
        type = "Bad Type!"

    with pytest.raises(ValueError):
        registry.register(Bad)


def test_base_connector_operations_default_to_not_supported():
    base = Connector(company_id=1, credentials={}, options={}, mappings={})

    for method in ("sync_locations", "sync_suppliers", "sync_products", "sync_inventory", "sync_demand", "sync_purchase_orders"):
        with pytest.raises(NotSupported):
            getattr(base, method)(None, None)

    with pytest.raises(NotSupported):
        base.push_purchase_order(None)

    with pytest.raises(NotImplementedError):
        base.test_connection()

    assert base.supports_push is False


def test_map_row_uses_the_mapping_and_blanks_become_none():
    connector = CsvConnector(
        company_id=1, credentials={}, options={}, mappings={"suppliers": {"name": "Vendor Name"}},
    )
    row = connector.map_row("suppliers", {"Vendor Name": "  Acme ", "external_id": "S1", "location": ""})
    assert row["name"] == "Acme" and row["external_id"] == "S1" and row["location"] is None and row["lead_time"] is None


def test_integration_types_endpoint_describes_connectors(client, company_a, fake):
    types = {t["type"]: t for t in client.get("/integration-types", headers=company_a).json()}

    assert types["csv"]["available"] is True
    assert types["csv"]["option_fields"][0]["name"] == "folder"
    assert [f["name"] for f in types["csv"]["entities"]["suppliers"]][:2] == ["external_id", "name"]
    assert types["fake"]["credential_fields"][0] == {
        "name": "api_token", "label": "API token", "description": "", "required": True, "secret": True,
    }
    assert list(types["fake"]["entities"]) == ["products"]


def test_csv_connector_is_unavailable_without_a_root(client, company_a, monkeypatch):
    monkeypatch.delenv("INTEGRATIONS_CSV_ROOT")
    csv_type = next(t for t in client.get("/integration-types", headers=company_a).json() if t["type"] == "csv")
    assert csv_type["available"] is False and "INTEGRATIONS_CSV_ROOT" in csv_type["unavailable_reason"]

    response = client.post("/integrations", headers=company_a, json={"type": "csv", "name": "X"})
    assert response.status_code == 422


# ============================================================
# CSV CONNECTOR END TO END
# ============================================================

def test_csv_sync_end_to_end(client, company_a, acme):
    test = client.post(f"/integrations/{acme.integration['id']}/test", headers=company_a).json()
    assert test["ok"] is True and "locations.csv" in test["details"]["files"]

    run = sync(client, company_a, acme.integration["id"])

    assert run["status"] == "SUCCEEDED" and run["errors"] == [] and run["errors_total"] == 0
    assert run["trigger"] == "MANUAL" and run["duration_ms"] is not None and run["finished_at"] is not None
    assert counts_of(run)["locations"] == {"created": 2, "updated": 0, "unchanged": 0, "skipped": 0, "failed": 0}
    assert counts_of(run)["suppliers"]["created"] == 2 and counts_of(run)["products"]["created"] == 2
    assert counts_of(run)["inventory"]["updated"] == 3 and counts_of(run)["purchase_orders"]["created"] == 2
    assert counts_of(run)["demand"]["created"] == 4

    source = f"csv:{acme.integration['id']}"

    with SessionLocal() as db:
        steel = db.query(Product).filter_by(company_id=acme.cid, product_code="STL-001").one()
        assert (steel.external_id, steel.source, steel.base_uom, steel.price, steel.unit_cost) == ("P1", source, "EA", Decimal("25.5"), Decimal("12.25"))
        assert steel.supplier_id == db.query(Supplier).filter_by(company_id=acme.cid, external_id="S1").one().id
        assert db.query(Product).filter_by(company_id=acme.cid, product_code="PLA-002").one().base_uom == "KG"
        assert db.query(Location).filter_by(company_id=acme.cid, code="TOR-DC").one().type == "DC"
        tor = db.query(Location).filter_by(company_id=acme.cid, external_id="L1").one()

        level = db.query(InventoryLevel).filter_by(company_id=acme.cid, product_id=steel.id, location_id=tor.id).one()
        assert level.on_hand == 120
        # Stock moved through the ledger, tagged as an integration movement.
        ledger_rows = db.query(InventoryTransaction).filter_by(company_id=acme.cid, reference_type="INTEGRATION").all()
        assert len(ledger_rows) == 3 and {r.type for r in ledger_rows} == {"ADJUSTMENT"}
        assert all(r.reason_code == "CORRECTION" and r.created_by is None for r in ledger_rows)
        assert steel.inventory == 160  # network total kept in step

        # Order lines were added up per day; the day with two lines is 15.
        first_day = date.today() - timedelta(days=3)
        row = db.query(DemandHistory).filter_by(company_id=acme.cid, product_id=steel.id, location_id=tor.id, date=first_day).one()
        assert row.quantity == 15

        po = db.query(PurchaseOrder).filter_by(company_id=acme.cid, external_id="PO1-10").one()
        assert (po.quantity, po.unit_cost, po.currency, po.status, po.location_id) == (200, Decimal("12.25"), "USD", "SENT", tor.id)
        assert db.query(Integration).one().last_sync_at is not None

    listed = client.get("/integrations", headers=company_a).json()
    assert listed[0]["last_run"]["status"] == "SUCCEEDED" and listed[0]["last_sync_at"] is not None


def test_resync_is_idempotent(client, company_a, acme):
    sync(client, company_a, acme.integration["id"])

    with SessionLocal() as db:
        tables = [Supplier, Product, Location, PurchaseOrder, DemandHistory, InventoryTransaction, InventoryLevel]
        before = [db.query(m).count() for m in tables]

    # Force a full read: cursors cleared (the second run sees every row again).
    with SessionLocal() as db:
        db.query(Integration).update({Integration.cursors: {}})
        db.commit()

    run = sync(client, company_a, acme.integration["id"])

    assert run["status"] == "SUCCEEDED"

    for entity, counts in counts_of(run).items():
        assert counts["created"] == 0 and counts["updated"] == 0 and counts["failed"] == 0, entity
        assert counts["unchanged"] > 0, entity

    with SessionLocal() as db:
        assert [db.query(m).count() for m in tables] == before


def test_second_sync_with_cursors_reads_nothing_new(client, company_a, acme):
    first = sync(client, company_a, acme.integration["id"])
    assert first["status"] == "SUCCEEDED"

    with SessionLocal() as db:
        cursors = db.query(Integration).one().cursors
        assert cursors["products"] == {"since": "2026-01-12T00:00:00"}

    second = sync(client, company_a, acme.integration["id"])
    assert second["status"] == "SUCCEEDED"

    for entity in ("locations", "suppliers", "products", "inventory", "purchase_orders"):
        assert all(v == 0 for v in counts_of(second).get(entity, {}).values()) or entity not in second["counts"], entity


def test_incremental_sync_reads_only_newer_rows(client, company_a, acme):
    sync(client, company_a, acme.integration["id"])
    products = (
        (FIXTURES / "products.csv").read_text()
        + "P3,NEW-003,New Item,EA,9.99,USD,,,S1,RESALE,2026-03-01\n"
    ).replace("Steel Bar", "Steel Bar v2")  # P1 changed, but its updated_at is old: not read
    drop(acme.root, acme.cid, products=products)

    run = sync(client, company_a, acme.integration["id"])

    assert counts_of(run)["products"]["created"] == 1 and counts_of(run)["products"]["updated"] == 0
    assert count(Product, company_id=acme.cid) == 3

    with SessionLocal() as db:
        assert db.query(Product).filter_by(product_code="STL-001").one().name == "Steel Bar"
        assert db.query(Integration).one().cursors["products"] == {"since": "2026-03-01T00:00:00"}

    # Touch P1 with a newer updated_at: it is read and updated.
    products = products.replace("P1,STL-001,Steel Bar v2,EA,25.50,USD,12.25,USD,S1,RESALE,2026-01-10",
                                "P1,STL-001,Steel Bar v2,EA,25.50,USD,12.25,USD,S1,RESALE,2026-04-01")
    drop(acme.root, acme.cid, products=products)
    run = sync(client, company_a, acme.integration["id"])
    assert counts_of(run)["products"]["updated"] == 1 and counts_of(run)["products"]["created"] == 0

    with SessionLocal() as db:
        assert db.query(Product).filter_by(product_code="STL-001").one().name == "Steel Bar v2"


def test_partial_failure_is_reported_and_keeps_the_watermark(client, company_a, acme):
    products = (FIXTURES / "products.csv").read_text() + (
        "P3,BAD-003,Bad currency,EA,5,ZZZ,,,S1,RESALE,2026-01-13\n"
        "P4,BAD-004,Bad price,EA,abc,USD,,,S1,RESALE,2026-01-13\n"
        "P5,BAD-005,Unknown supplier,EA,5,USD,,,S99,RESALE,2026-01-13\n"
    )
    drop(acme.root, acme.cid, products=products)

    run = sync(client, company_a, acme.integration["id"])

    assert run["status"] == "PARTIAL"
    assert counts_of(run)["products"] == {"created": 2, "updated": 0, "unchanged": 0, "skipped": 0, "failed": 3}
    assert run["errors_total"] == 3 and {e["external_id"] for e in run["errors"]} == {"P3", "P4", "P5"}
    assert all(e["entity"] == "products" and e["message"] for e in run["errors"])
    assert any("S99" in e["message"] for e in run["errors"])
    # The good records are in; the bad ones are not.
    assert count(Product, company_id=acme.cid) == 2

    with SessionLocal() as db:
        # Failed records keep the watermark where it was, so they are read again.
        assert "products" not in db.query(Integration).one().cursors
        assert db.query(Integration).one().last_sync_at is not None

    again = sync(client, company_a, acme.integration["id"])
    assert counts_of(again)["products"] == {"created": 0, "updated": 0, "unchanged": 2, "skipped": 0, "failed": 3}


def test_run_with_only_failures_is_failed(client, company_a, acme):
    drop(acme.root, acme.cid, locations=None, suppliers=None, products=None, inventory=None, demand=None,
         purchase_orders=None)
    run = sync(client, company_a, acme.integration["id"])
    assert run["status"] == "FAILED" and run["errors_total"] == 6
    assert "was not found" in run["errors"][0]["message"]


def test_bad_rows_in_the_file_are_reported_with_their_id(client, company_a, acme):
    suppliers = "external_id,name,location,lead_time,reliability,updated_at\nS1,Acme Steel,,5,0.95,\nS2,,,9,0.9,\nS3,Far,,999,0.9,\nS4,Odd,,x,0.9,\n"
    drop(acme.root, acme.cid, suppliers=suppliers)
    run = sync(client, company_a, acme.integration["id"])
    assert counts_of(run)["suppliers"]["created"] == 1 and counts_of(run)["suppliers"]["failed"] == 3
    by_id = {e["external_id"]: e["message"] for e in run["errors"] if e["entity"] == "suppliers"}
    assert "name is required" in by_id["S2"] and "lead_time" in by_id["S3"] and "not a number" in by_id["S4"]


def test_mappings_point_our_fields_at_other_columns(client, company_a, csv_root):
    cid = company_id(client, company_a)
    drop(csv_root, cid, suppliers="id,vendor,city,days,score\nV1,Maple Metals,Ottawa,4,0.9\n")
    integration = make(client, company_a, entities=["suppliers"], mappings={"suppliers": {
        "external_id": "id", "name": "vendor", "location": "city", "lead_time": "days", "reliability": "score",
    }})

    run = sync(client, company_a, integration["id"])

    assert run["status"] == "SUCCEEDED" and counts_of(run) == {"suppliers": {"created": 1, "updated": 0, "unchanged": 0, "skipped": 0, "failed": 0}}

    with SessionLocal() as db:
        supplier = db.query(Supplier).filter_by(company_id=cid).one()
        assert (supplier.name, supplier.location, supplier.lead_time, supplier.reliability) == ("Maple Metals", "Ottawa", 4, 0.9)


def test_settings_are_validated_against_the_connector(client, company_a, csv_root):
    def create(settings):
        return client.post("/integrations", headers=company_a, json={"type": "csv", "name": "X", "settings": settings})

    assert create({"mappings": {"nope": {"name": "x"}}}).status_code == 422
    assert create({"mappings": {"suppliers": {"nonsense": "x"}}}).status_code == 422
    assert create({"mappings": {"suppliers": {"name": ""}}}).status_code == 422
    assert create({"entities": ["bogus"]}).status_code == 422
    assert create({"sync_interval_minutes": 5}).status_code == 422
    assert create({"options": {"password": "x"}}).status_code == 422
    assert create({"credential_fields_set": ["x"]}).status_code == 422
    assert create({"unknown": 1}).status_code == 422
    assert create({"locations": "L1"}).status_code == 422

    ok = create({"sync_interval_minutes": 0, "locations": ["L2", "L1"], "options": {"folder": "x"}})
    assert ok.status_code == 201 and ok.json()["settings"]["locations"] == ["L1", "L2"]
    assert "credential_fields_set" not in ok.json()["settings"]
    assert client.post("/integrations", headers=company_a, json={"type": "csv", "name": "x"}).status_code == 409
    assert client.post("/integrations", headers=company_a, json={"type": "nope", "name": "Y"}).status_code == 422


def test_location_include_list_limits_what_is_synced(client, company_a, csv_root):
    cid = company_id(client, company_a)
    drop(csv_root, cid)
    integration = make(client, company_a, locations=["L1"])

    run = sync(client, company_a, integration["id"])

    assert counts_of(run)["locations"] == {"created": 1, "updated": 0, "unchanged": 0, "skipped": 1, "failed": 0}
    assert counts_of(run)["inventory"]["skipped"] == 1 and counts_of(run)["inventory"]["updated"] == 2
    assert count(InventoryTransaction, company_id=cid, reference_type="INTEGRATION") == 2

    with SessionLocal() as db:
        assert db.query(Location).filter_by(company_id=cid, external_id="L2").first() is None


# ============================================================
# ADOPTION, STOCK AND THE LEDGER
# ============================================================

def test_rows_entered_by_hand_are_adopted_not_duplicated(client, company_a, csv_root):
    cid = company_id(client, company_a)
    supplier = client.post("/suppliers", headers=company_a, json={"name": "acme steel", "lead_time": 2, "reliability": 0.5}).json()
    product = client.post("/products", headers=company_a, json={
        "product_code": "STL-001", "name": "Old name", "daily_demand": 1, "price": 1,
    }).json()
    drop(csv_root, cid)
    integration = make(client, company_a)

    run = sync(client, company_a, integration["id"])

    assert counts_of(run)["suppliers"] == {"created": 1, "updated": 1, "unchanged": 0, "skipped": 0, "failed": 0}
    assert counts_of(run)["products"]["updated"] == 1 and counts_of(run)["products"]["created"] == 1

    with SessionLocal() as db:
        adopted = db.get(Supplier, supplier["id"])
        assert (adopted.name, adopted.external_id, adopted.source) == ("Acme Steel", "S1", f"csv:{integration['id']}")
        assert db.get(Product, product["id"]).name == "Steel Bar"
        assert db.query(Supplier).filter_by(company_id=cid).count() == 2


def test_a_row_linked_to_another_system_is_not_taken_over(client, company_a, csv_root):
    cid = company_id(client, company_a)
    product = client.post("/products", headers=company_a, json={
        "product_code": "STL-001", "name": "Theirs", "daily_demand": 1, "price": 1,
    }).json()

    with SessionLocal() as db:
        row = db.get(Product, product["id"])
        row.source, row.external_id = "netsuite:9", "N-1"
        db.commit()

    drop(csv_root, cid)
    run = sync(client, company_a, make(client, company_a)["id"])

    assert run["status"] == "PARTIAL"
    assert counts_of(run)["products"]["failed"] == 1
    assert "already used by another record" in next(e["message"] for e in run["errors"] if e["entity"] == "products")

    with SessionLocal() as db:
        assert db.get(Product, product["id"]).name == "Theirs"


def test_inventory_changes_post_only_the_difference(client, company_a, acme):
    sync(client, company_a, acme.integration["id"])
    inventory = (FIXTURES / "inventory.csv").read_text().replace("P1,L1,120,,2026-01-10", "P1,L1,95,,2026-05-01")
    drop(acme.root, acme.cid, inventory=inventory)

    run = sync(client, company_a, acme.integration["id"])

    assert counts_of(run)["inventory"] == {"created": 0, "updated": 1, "unchanged": 0, "skipped": 0, "failed": 0}

    with SessionLocal() as db:
        steel = db.query(Product).filter_by(product_code="STL-001").one()
        tor = db.query(Location).filter_by(external_id="L1").one()
        rows = (
            db.query(InventoryTransaction)
            .filter_by(company_id=acme.cid, product_id=steel.id, location_id=tor.id, reference_type="INTEGRATION")
            .order_by(InventoryTransaction.id).all()
        )
        assert [(r.quantity, r.balance_after) for r in rows] == [(120, 120), (-25, 95)]
        assert db.query(InventoryLevel).filter_by(product_id=steel.id, location_id=tor.id).one().on_hand == 95

    # Unchanged figures post nothing at all.
    run = sync(client, company_a, acme.integration["id"])
    assert count(InventoryTransaction, company_id=acme.cid, reference_type="INTEGRATION") == 4


def test_lot_tracked_products_need_a_lot_code(client, company_a, csv_root):
    cid = company_id(client, company_a)
    client.post("/products", headers=company_a, json={
        "product_code": "STL-001", "name": "Steel", "daily_demand": 1, "price": 1, "track_lots": True,
    })
    drop(csv_root, cid)
    integration = make(client, company_a)

    run = sync(client, company_a, integration["id"])

    assert run["status"] == "PARTIAL"
    inventory_errors = [e for e in run["errors"] if e["entity"] == "inventory"]
    assert len(inventory_errors) == 2 and "tracks lots" in inventory_errors[0]["message"]
    assert counts_of(run)["inventory"]["updated"] == 1  # P2 is not lot-tracked

    # With a lot code the figure is the lot's quantity, posted through the ledger.
    inventory = (FIXTURES / "inventory.csv").read_text().replace("P1,L1,120,,2026-01-10", "P1,L1,120,LOT-A,2026-02-10")
    drop(csv_root, cid, inventory=inventory)
    run = sync(client, company_a, integration["id"])
    assert counts_of(run)["inventory"]["updated"] == 1

    with SessionLocal() as db:
        row = db.query(InventoryTransaction).filter_by(company_id=cid, lot_code="LOT-A").one()
        assert (row.quantity, row.reference_type, row.reference_id) == (120, "INTEGRATION", integration["id"])


def test_integration_reference_type_cannot_be_sent_by_clients(client, company_a):
    seeded = seed_company(client, company_a, "ALPHA")
    response = client.post("/inventory-adjustments", headers=company_a, json={
        "product_id": seeded["safe"]["id"], "type": "SHIPMENT", "quantity": 1, "reference_type": "integration",
    })
    assert response.status_code == 422


def test_demand_is_replaced_never_added(client, company_a, acme):
    sync(client, company_a, acme.integration["id"])
    first_day = date.today() - timedelta(days=3)

    def quantity():
        with SessionLocal() as db:
            product = db.query(Product).filter_by(product_code="STL-001").one()
            return db.query(DemandHistory).filter_by(product_id=product.id, date=first_day).one().quantity

    assert quantity() == 15

    # Same file again (cursor cleared): still 15, not 30.
    with SessionLocal() as db:
        db.query(Integration).update({Integration.cursors: {}})
        db.commit()

    run = sync(client, company_a, acme.integration["id"])
    assert counts_of(run)["demand"]["created"] == 0 and counts_of(run)["demand"]["updated"] == 0
    assert quantity() == 15

    # One of the day's lines changes (newer updated_at): the whole day is added up again.
    text = demand_csv().replace(f"{first_day},5,2026-01-10", f"{first_day},9,2026-06-01")
    drop(acme.root, acme.cid, demand=text)
    run = sync(client, company_a, acme.integration["id"])
    assert counts_of(run)["demand"]["updated"] == 1 and quantity() == 19

    # A future date and an unknown product are row errors.
    bad = demand_csv(extra=f"P1,L1,{date.today() + timedelta(days=2)},3,2026-07-01\nPX,L1,{first_day},3,2026-07-01\n")
    drop(acme.root, acme.cid, demand=bad)
    run = sync(client, company_a, acme.integration["id"])
    assert counts_of(run)["demand"]["failed"] == 2
    assert {e["external_id"] for e in run["errors"]} == {"P1", "PX"}


def test_purchase_orders_follow_the_erp_until_they_leave_open(client, company_a, acme):
    sync(client, company_a, acme.integration["id"])
    orders = (FIXTURES / "purchase_orders.csv").read_text()
    changed = orders.replace("PO1-10,P1,S1,L1,200,12.25,USD,2026-02-01,2026-02-10,OPEN,2026-02-01",
                             "PO1-10,P1,S1,L1,250,12.25,USD,2026-02-01,2026-02-11,OPEN,2026-03-01")
    drop(acme.root, acme.cid, purchase_orders=changed)
    run = sync(client, company_a, acme.integration["id"])
    assert counts_of(run)["purchase_orders"]["updated"] == 1

    with SessionLocal() as db:
        order = db.query(PurchaseOrder).filter_by(external_id="PO1-10").one()
        assert (order.quantity, order.expected_date) == (250, date(2026, 2, 11))
        order.status = "RECEIVED"  # received here (through the ledger)
        db.commit()

    again = changed.replace("OPEN,2026-03-01", "CANCELLED,2026-04-01")
    drop(acme.root, acme.cid, purchase_orders=again)
    run = sync(client, company_a, acme.integration["id"])
    assert counts_of(run)["purchase_orders"]["unchanged"] == 1  # a received order is not reopened or cancelled

    with SessionLocal() as db:
        assert db.query(PurchaseOrder).filter_by(external_id="PO1-10").one().status == "RECEIVED"
        assert db.query(PurchaseOrder).filter_by(external_id="PO1-20").one().status == "SENT"


def test_import_completed_webhook_only_when_data_changed(client, company_a, acme, monkeypatch):
    monkeypatch.setattr(webhooks, "_resolve", lambda host, port: ["93.184.216.34"])
    endpoint = client.post("/webhook-endpoints", headers=company_a, json={
        "url": "https://hooks.example.com/scdt", "events": ["import.completed"],
    })
    assert endpoint.status_code == 201, endpoint.text

    sync(client, company_a, acme.integration["id"])

    with SessionLocal() as db:
        events = db.query(WebhookDelivery).all()
        assert len(events) == 1 and events[0].event == "import.completed"
        assert '"import":"integration:csv"' in events[0].payload

    sync(client, company_a, acme.integration["id"])  # nothing changed

    with SessionLocal() as db:
        assert db.query(WebhookDelivery).count() == 1


# ============================================================
# CREDENTIALS
# ============================================================

def _fake_integration(client, headers, **extra):
    response = client.post("/integrations", headers=headers, json={"type": "fake", "name": "Fake ERP", **extra})
    assert response.status_code == 201, response.text
    return response.json()


def test_credentials_are_encrypted_at_rest_and_never_returned(client, company_a, fake):
    integration = _fake_integration(client, company_a)
    assert integration["credential_fields_set"] == []

    response = client.put(f"/integrations/{integration['id']}/credentials", headers=company_a, json={"credentials": {"api_token": SECRET}})
    assert response.status_code == 200 and response.json()["credential_fields_set"] == ["api_token"]
    assert SECRET not in response.text

    for url in ("/integrations", f"/integrations/{integration['id']}", f"/integrations/{integration['id']}/runs"):
        assert SECRET not in client.get(url, headers=company_a).text

    with SessionLocal() as db:
        row = db.query(Integration).one()
        assert row.credentials_encrypted and SECRET not in row.credentials_encrypted
        assert SECRET not in str(row.settings) and SECRET not in str(row.cursors)
        assert integrations.decrypt_credentials(row) == {"api_token": SECRET}
        # The key is not in the database either.
        assert KEY not in str(row.credentials_encrypted)

    # A token is bound to its row: copied to another integration it does not decrypt.
    other = _fake_integration(client, company_a, name="Second")

    with SessionLocal() as db:
        first, second = db.get(Integration, integration["id"]), db.get(Integration, other["id"])
        second.credentials_encrypted = first.credentials_encrypted

        with pytest.raises(integrations.CredentialsUnreadable):
            integrations.decrypt_credentials(second)

    # Removing the field clears the secret.
    cleared = client.put(f"/integrations/{integration['id']}/credentials", headers=company_a, json={"credentials": {"api_token": ""}})
    assert cleared.json()["credential_fields_set"] == []

    with SessionLocal() as db:
        assert db.get(Integration, integration["id"]).credentials_encrypted is None


def test_credentials_are_refused_without_an_encryption_key(client, company_a, fake, monkeypatch):
    monkeypatch.delenv("INTEGRATIONS_ENCRYPTION_KEY")
    integration = _fake_integration(client, company_a)

    response = client.put(f"/integrations/{integration['id']}/credentials", headers=company_a, json={"credentials": {"api_token": SECRET}})
    assert response.status_code == 503 and SECRET not in response.text

    created = client.post("/integrations", headers=company_a, json={
        "type": "fake", "name": "With secret", "credentials": {"api_token": SECRET},
    })
    assert created.status_code == 503 and SECRET not in created.text

    with SessionLocal() as db:
        assert db.query(Integration).filter(Integration.credentials_encrypted.isnot(None)).count() == 0
        assert db.query(Integration).count() == 1  # the failed create left nothing behind


def test_credential_fields_are_validated(client, company_a, fake):
    integration = _fake_integration(client, company_a)
    url = f"/integrations/{integration['id']}/credentials"
    assert client.put(url, headers=company_a, json={"credentials": {"nope": "x"}}).status_code == 422
    assert client.put(url, headers=company_a, json={"credentials": {"api_token": "x" * 5000}}).status_code == 422
    assert client.put(url, headers=company_a, json={"credentials": {}}).status_code == 422
    csv = make(client, company_a)
    assert client.put(f"/integrations/{csv['id']}/credentials", headers=company_a, json={"credentials": {"api_token": "x"}}).status_code == 422


def test_key_rotation_reads_with_the_old_key_and_rewrites_with_the_new(client, company_a, fake, monkeypatch):
    integration = _fake_integration(client, company_a, credentials={"api_token": SECRET})

    monkeypatch.setenv("INTEGRATIONS_ENCRYPTION_KEY", OLD_KEY)
    monkeypatch.setenv("INTEGRATIONS_ENCRYPTION_KEY_OLD", KEY)

    with SessionLocal() as db:
        assert integrations.decrypt_credentials(db.get(Integration, integration["id"])) == {"api_token": SECRET}
        assert integrations.reencrypt_all(db) == 1

    monkeypatch.delenv("INTEGRATIONS_ENCRYPTION_KEY_OLD")

    with SessionLocal() as db:
        assert integrations.decrypt_credentials(db.get(Integration, integration["id"])) == {"api_token": SECRET}

    monkeypatch.setenv("INTEGRATIONS_ENCRYPTION_KEY", KEY)  # the old key alone no longer reads it

    with SessionLocal() as db:
        with pytest.raises(integrations.CredentialsUnreadable):
            integrations.decrypt_credentials(db.get(Integration, integration["id"]))

    monkeypatch.setenv("INTEGRATIONS_ENCRYPTION_KEY", "not-a-key")

    with pytest.raises(RuntimeError, match="Fernet"):
        integrations.validate_settings()


def test_connector_errors_never_carry_the_secret(client, company_a, fake):
    integration = _fake_integration(client, company_a, credentials={"api_token": SECRET})
    url = f"/integrations/{integration['id']}"
    FakeConnector.DATA = [("A", "A-1", "Item")]
    FakeConnector.FAIL = ConnectorError(f"GET /items?token={SECRET} failed")

    run = sync(client, company_a, integration["id"])
    assert run["status"] == "FAILED" and SECRET not in str(run) and "***" in run["errors"][0]["message"]

    FakeConnector.FAIL = ConnectorAuthError(f"rejected {SECRET}")
    run = sync(client, company_a, integration["id"])
    assert run["status"] == "FAILED" and SECRET not in str(run)
    assert "refused the credentials" in run["errors"][-1]["message"]

    FakeConnector.FAIL = RuntimeError(SECRET)  # an unexpected error: only its class is recorded
    run = sync(client, company_a, integration["id"])
    assert SECRET not in str(run) and "RuntimeError" in str(run["errors"])

    tested = client.post(f"{url}/test", headers=company_a).json()
    assert tested["ok"] is True

    client.put(f"{url}/credentials", headers=company_a, json={"credentials": {"api_token": "some-other-value"}})
    tested = client.post(f"{url}/test", headers=company_a).json()
    assert tested["ok"] is False and "some-other-value" not in tested["message"] and "***" in tested["message"]


def test_sync_without_required_credentials_fails_cleanly(client, company_a, fake):
    integration = _fake_integration(client, company_a)
    run = sync(client, company_a, integration["id"])
    assert run["status"] == "FAILED" and "Credentials are not set: api_token" in run["errors"][0]["message"]
    assert client.post(f"/integrations/{integration['id']}/test", headers=company_a).json()["ok"] is False


# ============================================================
# FILE SAFETY (the CSV connector)
# ============================================================

def test_resolve_folder_stays_inside_the_company_directory(csv_root, tmp_path):
    (csv_root / "7" / "acme" / "sub").mkdir(parents=True)
    (csv_root / "8" / "other").mkdir(parents=True)

    assert resolve_folder(7, "acme") == (csv_root / "7" / "acme").resolve()
    assert resolve_folder(7, "acme/sub") == (csv_root / "7" / "acme" / "sub").resolve()

    for bad in ("../8/other", "..", "acme/../../8/other", "/etc", "\\Windows", "C:\\Windows", "C:/x", "~", "",
                "  ", "a\x00b", "x" * 300, None, 5):
        with pytest.raises(ConnectorError):
            resolve_folder(7, bad)


def test_resolve_folder_refuses_links_that_leave_the_directory(csv_root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (csv_root / "7").mkdir()
    link = csv_root / "7" / "escape"

    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        if os.name != "nt":
            pytest.skip("symbolic links are not available here")

        # Windows without the symlink privilege: a directory junction escapes the same way.
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)  # noqa: S603, S607 (fixed test arguments)

    with pytest.raises(ConnectorError):
        resolve_folder(7, "escape")

    # A file link out of an allowed folder is refused too.
    folder = csv_root / "7" / "ok"
    folder.mkdir()
    (outside / "secret.csv").write_text("a,b\n1,2\n")

    try:
        os.symlink(outside / "secret.csv", folder / "suppliers.csv")
    except (OSError, NotImplementedError):
        return  # file links need a privilege this machine does not grant

    connector = CsvConnector(company_id=7, credentials={}, options={"folder": "ok"}, mappings={})

    with pytest.raises(ConnectorError, match="not inside"):
        connector.sync_suppliers(None, None)


def test_traversal_through_the_api_is_refused_and_leaks_nothing(client, company_a, company_b, csv_root):
    a, b = company_id(client, company_a), company_id(client, company_b)
    drop(csv_root, b, folder="theirs")
    sync_target = make(client, company_a, name="Probe", folder="../%d/theirs" % b)

    tested = client.post(f"/integrations/{sync_target['id']}/test", headers=company_a).json()
    assert tested["ok"] is False and "relative path" in tested["message"]

    run = sync(client, company_a, sync_target["id"])
    assert run["status"] == "FAILED"
    assert count(Supplier, company_id=a) == 0 and count(Supplier, company_id=b) == 0

    absolute = make(client, company_a, name="Abs", folder=str(csv_root))
    assert client.post(f"/integrations/{absolute['id']}/test", headers=company_a).json()["ok"] is False


def test_csv_file_limits(csv_root, monkeypatch):
    import integrations.csv_connector as module

    folder = csv_root / "1" / "f"
    folder.mkdir(parents=True)
    (folder / "suppliers.csv").write_text("external_id,name\n" + "S,x\n" * 5)
    connector = CsvConnector(company_id=1, credentials={}, options={"folder": "f"}, mappings={})

    monkeypatch.setattr(module, "MAX_ROWS", 3)
    with pytest.raises(ConnectorError, match="more than"):
        connector.sync_suppliers(None, None)

    monkeypatch.setattr(module, "MAX_ROWS", 100)
    monkeypatch.setattr(module, "MAX_FILE_BYTES", 10)
    with pytest.raises(ConnectorError, match="larger than"):
        CsvConnector(company_id=1, credentials={}, options={"folder": "f"}, mappings={}).sync_suppliers(None, None)

    (folder / "locations.csv").write_bytes(b"\xff\xfe\x00bad")
    monkeypatch.setattr(module, "MAX_FILE_BYTES", 1000)
    with pytest.raises(ConnectorError, match="UTF-8"):
        CsvConnector(company_id=1, credentials={}, options={"folder": "f"}, mappings={}).sync_locations(None, None)


# ============================================================
# ONE RUNNING SYNC, BOUNDS, PAGING
# ============================================================

def test_a_second_sync_is_refused_while_one_runs(client, company_a, acme):
    with SessionLocal() as db:
        integration = db.get(Integration, acme.integration["id"])
        running = integration_sync.claim(db, integration, "MANUAL", None)
        running_id = running.id

        with pytest.raises(integration_sync.ConflictError):
            integration_sync.claim(db, db.get(Integration, acme.integration["id"]), "SCHEDULED")

    response = client.post(f"/integrations/{acme.integration['id']}/sync", headers=company_a)
    assert response.status_code == 409
    assert client.delete(f"/integrations/{acme.integration['id']}", headers=company_a).status_code == 409

    # A run whose worker died is replaced after the stale limit.
    with SessionLocal() as db:
        db.query(SyncRun).filter_by(id=running_id).update({SyncRun.started_at: utcnow() - timedelta(hours=5)})
        db.commit()

    run = sync(client, company_a, acme.integration["id"])
    assert run["status"] == "SUCCEEDED"

    with SessionLocal() as db:
        old = db.get(SyncRun, running_id)
        assert old.status == "FAILED" and "stopped unexpectedly" in old.errors[0]["message"]


def test_the_database_allows_one_running_run_per_integration(client, company_a, acme):
    with SessionLocal() as db:
        db.add(SyncRun(company_id=acme.cid, integration_id=acme.integration["id"], status="RUNNING", trigger="MANUAL", started_at=utcnow(), errors_total=0))
        db.commit()
        db.add(SyncRun(company_id=acme.cid, integration_id=acme.integration["id"], status="RUNNING", trigger="MANUAL", started_at=utcnow(), errors_total=0))

        with pytest.raises(IntegrityError):
            db.commit()


def test_run_budget_stops_the_run_and_the_next_one_resumes(client, company_a, fake, monkeypatch):
    monkeypatch.setenv("INTEGRATIONS_MAX_RECORDS_PER_RUN", "10")
    integration = _fake_integration(client, company_a, credentials={"api_token": SECRET})
    FakeConnector.DATA = [(f"E{i}", f"C-{i:02d}", f"Item {i}") for i in range(23)]

    first = sync(client, company_a, integration["id"])

    assert first["status"] == "PARTIAL" and counts_of(first)["products"]["created"] == 10
    assert "run limit" in first["errors"][-1]["message"]

    with SessionLocal() as db:
        cursor = db.query(Integration).one().cursors["products"]
        assert cursor["page"] == "10" and cursor["next_since"] == "wm-1" and "since" not in cursor

    second = sync(client, company_a, integration["id"])
    assert counts_of(second)["products"]["created"] == 10 and second["status"] == "PARTIAL"

    with SessionLocal() as db:
        assert db.query(Integration).one().cursors["products"]["page"] == "20"

    third = sync(client, company_a, integration["id"])
    assert counts_of(third)["products"]["created"] == 3 and third["status"] == "SUCCEEDED"
    assert count(Product) == 23

    with SessionLocal() as db:
        assert db.query(Integration).one().cursors["products"] == {"since": "wm-1"}

    # The next read starts from the stored watermark.
    sync(client, company_a, integration["id"])
    assert FakeConnector.CALLS[-1][0] == "wm-1"


def test_oversized_and_repeating_pages_are_refused(client, company_a, fake):
    integration = _fake_integration(client, company_a, credentials={"api_token": SECRET})
    FakeConnector.DATA = [(f"E{i}", f"C-{i}", "x") for i in range(6000)]
    FakeConnector.PAGE = 6000

    try:
        run = sync(client, company_a, integration["id"])
        assert run["status"] == "FAILED" and "more than" in run["errors"][0]["message"]

        FakeConnector.PAGE = 5
        FakeConnector.DATA = [(f"E{i}", f"C-{i}", "x") for i in range(7)]
        original = FakeConnector.sync_products
        FakeConnector.sync_products = lambda self, since, page: Page(
            [ExternalProduct("E1", "C-1", "x")], "same", None
        )
        run = sync(client, company_a, integration["id"])
        assert run["status"] == "PARTIAL" and "same page twice" in run["errors"][0]["message"]
    finally:
        FakeConnector.PAGE = 5
        FakeConnector.sync_products = original


def test_bad_records_from_a_connector_are_counted_as_failed(client, company_a, fake):
    integration = _fake_integration(client, company_a, credentials={"api_token": SECRET})
    FakeConnector.DATA = [("A", "A-1", "Good"), BadRecord("B", "price is not a number"), ("C", "C-1", "Good too")]

    run = sync(client, company_a, integration["id"])

    assert run["status"] == "PARTIAL" and counts_of(run)["products"] == {"created": 2, "updated": 0, "unchanged": 0, "skipped": 0, "failed": 1}
    assert run["errors"] == [{"entity": "products", "external_id": "B", "message": "price is not a number"}]


def test_errors_are_capped(client, company_a, fake):
    integration = _fake_integration(client, company_a, credentials={"api_token": SECRET})
    FakeConnector.PAGE = 100
    FakeConnector.DATA = [BadRecord(f"B{i}", "bad") for i in range(120)]

    try:
        run = sync(client, company_a, integration["id"])
    finally:
        FakeConnector.PAGE = 5

    assert len(run["errors"]) == 50 and run["errors_total"] == 120 and run["status"] == "FAILED"


# ============================================================
# ROLES AND API KEYS
# ============================================================

def _member(client, owner, email, role):
    assert client.post("/users", headers=owner, json={"email": email, "password": PASSWORD, "role": role}).status_code == 201
    return auth_header(client.post("/auth/login", json={"email": email, "password": PASSWORD}).json())


def test_viewers_read_but_cannot_manage(client, company_a, acme):
    viewer = _member(client, company_a, "viewer@alpha.example.com", "VIEWER")
    admin = _member(client, company_a, "admin@alpha.example.com", "ADMIN")
    integration_id = acme.integration["id"]

    assert client.get("/integrations", headers=viewer).status_code == 200
    assert client.get(f"/integrations/{integration_id}", headers=viewer).status_code == 200
    assert client.get(f"/integrations/{integration_id}/runs", headers=viewer).status_code == 200
    assert client.get("/integration-types", headers=viewer).status_code == 200

    for method, url, body in (
        ("POST", "/integrations", {"type": "csv", "name": "V"}),
        ("PATCH", f"/integrations/{integration_id}", {"name": "V"}),
        ("PUT", f"/integrations/{integration_id}/credentials", {"credentials": {"a": "b"}}),
        ("DELETE", f"/integrations/{integration_id}", None),
        ("POST", f"/integrations/{integration_id}/test", None),
        ("POST", f"/integrations/{integration_id}/sync", None),
    ):
        assert client.request(method, url, headers=viewer, json=body).status_code == 403, (method, url)

    # ADMIN manages integrations.
    assert client.patch(f"/integrations/{integration_id}", headers=admin, json={"name": "Renamed", "status": "PAUSED"}).json()["status"] == "PAUSED"
    assert sync(client, admin, integration_id)["status"] == "SUCCEEDED"
    assert count(SyncRun) == 1


def test_api_keys_need_the_admin_scope_to_manage_integrations(client, company_a, acme):
    def key(scopes):
        response = client.post("/api-keys", headers=company_a, json={"name": "k" + "".join(scopes), "scopes": scopes})
        assert response.status_code == 201, response.text
        return {"X-API-Key": response.json()["key"]}

    read, write, admin = key(["read"]), key(["read", "write"]), key(["read", "write", "admin"])
    integration_id = acme.integration["id"]

    for headers in (read, write, admin):
        assert client.get("/v1/integrations", headers=headers).status_code == 200
        assert client.get(f"/v1/integrations/{integration_id}/runs", headers=headers).status_code == 200

    for headers in (read, write):
        assert client.post("/v1/integrations", headers=headers, json={"type": "csv", "name": "Z"}).status_code == 403
        assert client.post(f"/v1/integrations/{integration_id}/sync", headers=headers).status_code == 403
        assert client.patch(f"/v1/integrations/{integration_id}", headers=headers, json={"name": "Z"}).status_code == 403
        assert client.put(f"/v1/integrations/{integration_id}/credentials", headers=headers, json={"credentials": {"a": "b"}}).status_code == 403
        assert client.delete(f"/v1/integrations/{integration_id}", headers=headers).status_code == 403

    assert count(SyncRun) == 0
    # The admin scope acts as the key's creator, who is the owner here.
    assert client.post(f"/v1/integrations/{integration_id}/sync", headers=admin).status_code == 202


def test_plans_without_integrations_cannot_create_or_sync(client, company_a, acme, monkeypatch):
    from core import billing

    monkeypatch.setattr(billing, "enabled", lambda: True)
    monkeypatch.setattr(billing, "entitlements", lambda db, cid, lock=False: SimpleNamespace(
        limits={"integrations_allowed": False}, read_only=False, plan_name="Starter"))
    monkeypatch.setattr(billing, "get_subscription", lambda db, cid, lock=False: None)
    monkeypatch.setattr(billing, "assert_writable", lambda db, cid: None)

    assert client.post("/integrations", headers=company_a, json={"type": "csv", "name": "N"}).status_code == 402
    assert client.post(f"/integrations/{acme.integration['id']}/sync", headers=company_a).status_code == 402
    assert client.post(f"/integrations/{acme.integration['id']}/test", headers=company_a).status_code == 402
    assert client.get("/integrations", headers=company_a).status_code == 200  # reading stays possible

    # The scheduled sync skips such a company.
    with SessionLocal() as db:
        db.query(Integration).update({Integration.settings: {**db.query(Integration).one().settings, "sync_interval_minutes": 15}})
        db.commit()

    result = integration_sync.run_due(SessionLocal)
    assert result["skipped"] == 1 and count(SyncRun) == 0


# ============================================================
# TENANT ISOLATION
# ============================================================

def test_integrations_are_isolated_between_companies(client, company_a, company_b, csv_root):
    a_id, b_id = company_id(client, company_a), company_id(client, company_b)
    drop(csv_root, a_id)
    drop(csv_root, b_id, folder="beta")
    theirs = make(client, company_b, name="Beta ERP", folder="beta")
    mine = make(client, company_a, name="Acme ERP")

    # The same name in two companies is fine.
    assert make(client, company_b, name="Acme ERP", folder="beta")["id"] != mine["id"]

    sync(client, company_b, theirs["id"])
    b_rows = {m.__name__: count(m, company_id=b_id) for m in (Supplier, Product, Location, PurchaseOrder, DemandHistory, InventoryTransaction)}
    assert all(b_rows.values())

    for method, url, body in (
        ("GET", f"/integrations/{theirs['id']}", None),
        ("PATCH", f"/integrations/{theirs['id']}", {"name": "Hijacked"}),
        ("PUT", f"/integrations/{theirs['id']}/credentials", {"credentials": {"a": "b"}}),
        ("POST", f"/integrations/{theirs['id']}/test", None),
        ("POST", f"/integrations/{theirs['id']}/sync", None),
        ("GET", f"/integrations/{theirs['id']}/runs", None),
        ("DELETE", f"/integrations/{theirs['id']}", None),
    ):
        response = client.request(method, url, headers=company_a, json=body)
        assert response.status_code == 404, (method, url, response.text)

    listed = client.get("/integrations", headers=company_a).text
    assert "Beta" not in listed and "beta" not in listed

    # A's sync touches only A's rows.
    run = sync(client, company_a, mine["id"])
    assert run["status"] == "SUCCEEDED"
    assert {m.__name__: count(m, company_id=b_id) for m in (Supplier, Product, Location, PurchaseOrder, DemandHistory, InventoryTransaction)} == b_rows
    assert count(Product, company_id=a_id) == 2

    with SessionLocal() as db:
        beta = db.get(Integration, theirs["id"])
        assert beta.name == "Beta ERP" and beta.company_id == b_id


def test_external_ids_are_unique_per_company_and_source(client, company_a, company_b):
    a_id, b_id = company_id(client, company_a), company_id(client, company_b)

    with SessionLocal() as db:
        # The same source and external id in two companies: fine.
        for cid in (a_id, b_id):
            db.add(Supplier(company_id=cid, name="S", lead_time=1, reliability=0.9, source="csv:1", external_id="X"))

        db.commit()
        # Rows entered by hand (NULL external id) never collide.
        for name in ("h1", "h2"):
            db.add(Supplier(company_id=a_id, name=name, lead_time=1, reliability=0.9))

        db.commit()
        # The same pair twice in one company: refused.
        db.add(Supplier(company_id=a_id, name="Dup", lead_time=1, reliability=0.9, source="csv:1", external_id="X"))

        with pytest.raises(IntegrityError):
            db.commit()

        db.rollback()
        # A different source may reuse the id; source and id are set together.
        db.add(Supplier(company_id=a_id, name="Other source", lead_time=1, reliability=0.9, source="csv:2", external_id="X"))
        db.commit()
        db.add(Supplier(company_id=a_id, name="Half", lead_time=1, reliability=0.9, source="csv:3"))

        with pytest.raises(IntegrityError):
            db.commit()


def test_deleting_an_integration_keeps_the_data_unlinked(client, company_a, acme):
    sync(client, company_a, acme.integration["id"])
    assert client.delete(f"/integrations/{acme.integration['id']}", headers=company_a).status_code == 204

    with SessionLocal() as db:
        assert db.query(Integration).count() == 0 and db.query(SyncRun).count() == 0
        assert db.query(Product).filter_by(company_id=acme.cid).count() == 2
        assert db.query(Product).filter(Product.source.isnot(None)).count() == 0
        assert db.query(PurchaseOrder).filter(PurchaseOrder.external_id.isnot(None)).count() == 0

    # A new integration adopts the unlinked rows instead of duplicating them.
    run = sync(client, company_a, make(client, company_a, name="Again")["id"])
    assert run["status"] == "SUCCEEDED" and count(Product, company_id=acme.cid) == 2 and count(Supplier, company_id=acme.cid) == 2


# ============================================================
# SCHEDULED SYNC (worker)
# ============================================================

def test_scheduled_sync_respects_each_integrations_interval(client, company_a, acme):
    integration_id = acme.integration["id"]
    now = utcnow()

    first = integration_sync.run_due(SessionLocal, now=now)
    assert first["due"] == 1 and first["SUCCEEDED"] == 1

    with SessionLocal() as db:
        run = db.query(SyncRun).one()
        assert run.trigger == "SCHEDULED" and run.triggered_by is None

    assert integration_sync.run_due(SessionLocal, now=now + timedelta(hours=1))["due"] == 0
    assert integration_sync.run_due(SessionLocal, now=now + timedelta(hours=25))["due"] == 1
    assert count(SyncRun) == 2

    # Manual-only and paused integrations are never scheduled; a shorter interval is honoured.
    client.patch(f"/integrations/{integration_id}", headers=company_a, json={"settings": {
        "options": {"folder": "acme"}, "sync_interval_minutes": 0}})
    assert integration_sync.run_due(SessionLocal, now=now + timedelta(days=9))["due"] == 0
    client.patch(f"/integrations/{integration_id}", headers=company_a, json={"settings": {
        "options": {"folder": "acme"}, "sync_interval_minutes": 15}})
    assert integration_sync.run_due(SessionLocal, now=utcnow() + timedelta(minutes=20))["due"] == 1
    client.patch(f"/integrations/{integration_id}", headers=company_a, json={"status": "PAUSED"})
    assert integration_sync.run_due(SessionLocal, now=utcnow() + timedelta(days=30))["due"] == 0
    assert integration_sync.run_due(SessionLocal, now=utcnow() + timedelta(days=30), force=False)["due"] == 0


def test_worker_run_once_syncs_integrations(client, company_a, company_b, acme, capsys):
    other = company_id(client, company_b)
    drop(acme.root, other)
    make(client, company_b, name="Beta ERP")

    assert worker.run_once("integrations", company_id=acme.cid) == 0
    assert "SUCCEEDED" in capsys.readouterr().out
    assert count(SyncRun, company_id=acme.cid) == 1 and count(SyncRun, company_id=other) == 0

    assert worker.run_once("integrations", force=True) == 0
    assert count(SyncRun, company_id=other) == 1
    assert worker.main(["run-once", "--job", "integrations", "--company", str(acme.cid), "--force"]) == 0


def test_worker_tick_runs_due_syncs_without_failing_the_loop(client, company_a, acme, monkeypatch):
    settings = {"hour": 23, "minute": 59, "poll": 60}
    monkeypatch.setattr(worker, "is_due", lambda now, h, m: False)
    worker.tick(utcnow(), settings)
    assert count(SyncRun, company_id=acme.cid) == 1

    monkeypatch.setattr(integration_sync, "run_due", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    assert worker.sync_integrations(utcnow()) == {}


# ============================================================
# THE HTTP HELPER (no network)
# ============================================================

class FakeSend:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, parts, address, headers, body, timeout, max_bytes):
        self.calls.append((method, parts.geturl(), address, dict(headers), body))
        item = self.responses.pop(0)

        if isinstance(item, Exception):
            raise item

        return item


@pytest.fixture
def net(monkeypatch):
    monkeypatch.setattr(connector_http, "_resolve", lambda host, port: "93.184.216.34")
    sleeps = []
    return SimpleNamespace(sleeps=sleeps, sleep=sleeps.append, monkeypatch=monkeypatch)


def _use(net, *responses):
    send = FakeSend(*responses)
    net.monkeypatch.setattr(connector_http, "_send", send)
    return send


def _get(net, url="https://api.example.com/items", **kwargs):
    return connector_http.request("GET", url, allowed_hosts=["*.example.com"], sleep=net.sleep, **kwargs)


def test_http_helper_retries_429_and_5xx_honouring_retry_after(net):
    send = _use(net, (429, {"retry-after": "7"}, b""), (503, {}, b""), (200, {}, b'{"ok": true}'))

    response = _get(net, params={"page": 2})

    assert response.ok and response.json() == {"ok": True}
    assert len(send.calls) == 3 and send.calls[0][1] == "https://api.example.com/items?page=2"
    assert net.sleeps[0] == 7 and 0.9 <= net.sleeps[1] <= 1.1 * 2  # Retry-After first, then backoff
    assert send.calls[0][3]["User-Agent"] == connector_http.USER_AGENT


def test_http_helper_returns_the_last_failure_after_the_retries(net):
    _use(net, *[(500, {}, b"boom")] * 4)
    response = _get(net, retries=3)
    assert response.status == 500 and not response.ok and len(net.sleeps) == 3


def test_http_helper_retries_connection_errors_then_raises(net):
    _use(net, *[connector_http.HttpError("Connection to api.example.com failed (ConnectTimeoutError).")] * 3)

    with pytest.raises(connector_http.HttpError, match="failed"):
        _get(net, retries=2)

    assert len(net.sleeps) == 2


def test_http_helper_caps_the_retry_wait():
    assert connector_http.retry_wait(1, "9999") == connector_http.MAX_RETRY_WAIT
    assert connector_http.retry_wait(9, None, rng=lambda: 0.5) == connector_http.BACKOFF_CAP
    assert connector_http.retry_wait(1, "garbage", rng=lambda: 0.5) == 1.0
    http_date = (datetime.utcnow() + timedelta(seconds=20)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    assert 15 <= connector_http.retry_wait(1, http_date) <= 21


def test_http_helper_only_follows_redirects_within_the_host(net):
    send = _use(net, (302, {"location": "/v2/items"}, b""), (200, {}, b"[]"))
    assert _get(net).ok and send.calls[1][1] == "https://api.example.com/v2/items"

    _use(net, (302, {"location": "https://evil.example.org/steal"}, b""))
    with pytest.raises(connector_http.HttpError, match="not allowed"):
        _get(net)

    _use(net, (302, {"location": "https://other.example.com/x"}, b""))
    with pytest.raises(connector_http.HttpError, match="another host"):
        _get(net)

    _use(net, *[(302, {"location": "/loop"}, b"")] * 5)
    with pytest.raises(connector_http.HttpError, match="Too many"):
        _get(net)

    # A redirect turns a POST into a GET without the body.
    send = _use(net, (303, {"location": "/done"}, b""), (200, {}, b"{}"))
    connector_http.request("POST", "https://api.example.com/x", allowed_hosts=["api.example.com"], json={"a": 1}, sleep=net.sleep)
    assert send.calls[1][0] == "GET" and send.calls[1][4] is None


@pytest.mark.parametrize("url", [
    "http://api.example.com/x", "https://evil.example.org/x", "https://user:pw@api.example.com/x",
    "ftp://api.example.com/x", "https://example.com/x", "not a url",
])
def test_http_helper_refuses_other_schemes_and_hosts(net, url):
    send = _use(net)

    with pytest.raises(connector_http.HttpError):
        _get(net, url)

    assert send.calls == []


def test_http_helper_blocks_private_addresses(monkeypatch):
    monkeypatch.setattr(connector_http.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("10.0.0.5", 443))])

    with pytest.raises(connector_http.HttpError, match="blocked"):
        connector_http._resolve("api.example.com", 443)

    monkeypatch.setattr(connector_http.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443)), (2, 1, 6, "", ("127.0.0.1", 443))])

    with pytest.raises(connector_http.HttpError, match="blocked"):
        connector_http._resolve("api.example.com", 443)

    monkeypatch.setattr(connector_http.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))])
    assert connector_http._resolve("api.example.com", 443) == "93.184.216.34"


def test_http_helper_response_size_cap(monkeypatch):
    class FakeResponse:
        status = 200
        headers = {"Content-Type": "application/json"}

        def stream(self, size):
            yield b"x" * 600
            yield b"x" * 600

        def release_conn(self):
            pass

    class FakePool:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def urlopen(self, *args, **kwargs):
            assert kwargs["redirect"] is False and kwargs["retries"] is False
            return FakeResponse()

    monkeypatch.setattr(connector_http.urllib3, "HTTPSConnectionPool", FakePool)
    parts = connector_http._check_url("https://api.example.com/x?y=1", ["api.example.com"])

    with pytest.raises(connector_http.ResponseTooLarge):
        connector_http._send("GET", parts, "93.184.216.34", {}, None, (5, 30), 1000)

    status, headers, body = connector_http._send("GET", parts, "93.184.216.34", {}, None, (5, 30), 5000)
    assert status == 200 and len(body) == 1200 and headers["content-type"] == "application/json"
