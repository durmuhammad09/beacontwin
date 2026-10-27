"""
Inventory ledger: every stock change is a ledger row, on_hand is its running
result, transfers are paired, reconcile finds drift, VIEWER cannot move stock.
(Concurrency against real PostgreSQL: tests/test_ledger_concurrency.py.)
"""

import csv
import io
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from tests.conftest import PASSWORD, auth_header, seed_company


def _locations(client, h):
    return {loc["code"]: loc for loc in client.get("/locations", headers=h).json()}


def _level(client, h, product_id, location_id):
    rows = client.get("/inventory-levels", headers=h, params={"product_id": product_id, "location_id": location_id}).json()
    return rows[0]["on_hand"] if rows else Decimal(0)


def _moves(client, h, **params):
    return client.get("/inventory-transactions", headers=h, params=params).json()


def _adjust(client, h, **body):
    return client.post("/inventory-adjustments", headers=h, json=body)


@pytest.fixture
def stocked(client, company_a):
    """A-001 has 1000 at MAIN (opening balance from product creation); a second site TOR exists."""

    data = seed_company(client, company_a, "A")
    tor = client.post("/locations", headers=company_a, json={"code": "TOR", "name": "Toronto", "type": "DC"}).json()
    main = _locations(client, company_a)["MAIN"]
    return {**data, "h": company_a, "main": main, "tor": tor, "p": data["safe"]["id"]}


# ------------------------------------------------------------
# Every change is a ledger row
# ------------------------------------------------------------

def test_opening_stock_is_in_the_ledger(client, stocked):
    rows = _moves(client, stocked["h"], product_id=stocked["p"])

    assert [(r["type"], r["quantity"], r["balance_after"], r["reason_code"]) for r in rows] == [
        ("ADJUSTMENT", 1000, 1000, "OPENING")
    ]
    assert rows[0]["created_by"] is not None


def test_receiving_a_purchase_order_creates_a_receipt(client, stocked):
    h, p = stocked["h"], stocked["p"]
    order = client.post("/purchase-orders", headers=h, json={"product_id": p, "quantity": 250}).json()
    client.patch(f"/purchase-orders/{order['id']}", headers=h, json={"status": "RECEIVED"})

    (receipt,) = _moves(client, h, type="RECEIPT")
    assert (receipt["quantity"], receipt["balance_after"]) == (250, 1250)
    assert (receipt["reference_type"], receipt["reference_id"]) == ("PURCHASE_ORDER", order["id"])
    assert _level(client, h, p, stocked["main"]["id"]) == 1250

    # Receiving twice is refused, so stock is added once.
    assert client.patch(f"/purchase-orders/{order['id']}", headers=h, json={"status": "RECEIVED"}).status_code == 409
    assert len(_moves(client, h, type="RECEIPT")) == 1


def test_adjustments_need_a_reason(client, stocked):
    h, p = stocked["h"], stocked["p"]

    assert _adjust(client, h, product_id=p, quantity=-5).status_code == 422
    assert _adjust(client, h, product_id=p, quantity=-5, reason_code="BROKEN").status_code == 422
    other = _adjust(client, h, product_id=p, quantity=-5, reason_code="OTHER")
    assert other.status_code == 422 and "note is required" in other.text

    ok = _adjust(client, h, product_id=p, quantity=-5, reason_code="DAMAGE", note="Forklift", lot_id="L-42")
    assert ok.status_code == 201, ok.text
    row = ok.json()
    assert (row["type"], row["quantity"], row["balance_after"], row["reason_code"]) == ("ADJUSTMENT", -5, 995, "DAMAGE")
    # The 2.4 field name lot_id is still accepted as input; untracked products keep the code as text.
    assert (row["lot_code"], row["lot_id"], row["note"], row["location_code"]) == ("L-42", None, "Forklift", "MAIN")
    assert row["created_by_email"] == client.get("/auth/me", headers=h).json()["email"]


def test_manual_stock_edit_is_an_adjustment_with_a_reason(client, stocked):
    h, p, main = stocked["h"], stocked["p"], stocked["main"]["id"]

    missing = client.put("/inventory-levels", headers=h, json={"product_id": p, "on_hand": 900})
    assert missing.status_code == 422 and "reason_code is required" in missing.text
    assert _level(client, h, p, main) == 1000

    edit = client.put("/inventory-levels", headers=h, json={"product_id": p, "on_hand": 900, "reason_code": "LOSS"})
    assert edit.status_code == 200 and edit.json()["on_hand"] == 900
    latest = _moves(client, h, product_id=p)[0]
    assert (latest["type"], latest["quantity"], latest["reason_code"], latest["reference_type"]) == (
        "ADJUSTMENT", -100, "LOSS", "MANUAL"
    )

    # Reservations are settings, not movements: no ledger row.
    client.put("/inventory-levels", headers=h, json={"product_id": p, "reserved": 10})
    assert len(_moves(client, h, product_id=p)) == 2


def test_stock_never_goes_negative(client, stocked):
    h, p = stocked["h"], stocked["p"]

    shipped = _adjust(client, h, product_id=p, type="SHIPMENT", quantity=1001)
    assert shipped.status_code == 409 and "Not enough stock" in shipped.text
    assert _level(client, h, p, stocked["main"]["id"]) == 1000
    assert len(_moves(client, h, product_id=p)) == 1  # nothing written

    ok = _adjust(client, h, product_id=p, type="SHIPMENT", quantity=1000, reference_type="SALES_ORDER", reference_id=77)
    assert ok.status_code == 201 and ok.json()["quantity"] == -1000 and ok.json()["balance_after"] == 0
    assert _adjust(client, h, product_id=p, type="SHIPMENT", quantity=-3).status_code == 422


def test_count_records_the_difference(client, stocked):
    h, p = stocked["h"], stocked["p"]

    counted = _adjust(client, h, product_id=p, type="COUNT", counted_quantity=960, reason_code="LOSS")
    assert (counted.json()["quantity"], counted.json()["balance_after"]) == (-40, 960)

    # A count that matches is still recorded: the count itself is the audit fact.
    same = _adjust(client, h, product_id=p, type="COUNT", counted_quantity=960, reason_code="CORRECTION")
    assert (same.json()["quantity"], same.json()["balance_after"]) == (0, 960)

    assert _adjust(client, h, product_id=p, type="COUNT", quantity=5, reason_code="LOSS").status_code == 422


def test_running_balance_matches_on_hand(client, stocked):
    h, p = stocked["h"], stocked["p"]

    for quantity in (-50, 20, -70):
        _adjust(client, h, product_id=p, quantity=quantity, reason_code="CORRECTION")

    rows = list(reversed(_moves(client, h, product_id=p)))
    running = Decimal(0)

    for row in rows:
        running += row["quantity"]
        assert row["balance_after"] == running

    assert running == _level(client, h, p, stocked["main"]["id"]) == 900


def test_future_dates_are_refused(client, stocked):
    future = (datetime.utcnow() + timedelta(days=2)).isoformat()
    response = _adjust(client, stocked["h"], product_id=stocked["p"], quantity=1, reason_code="FOUND", occurred_at=future)
    assert response.status_code == 422 and "future" in response.text

    ancient = _adjust(client, stocked["h"], product_id=stocked["p"], quantity=1, reason_code="FOUND",
                      occurred_at="0001-01-01T00:00:00")
    assert ancient.status_code == 422 and "2000" in ancient.text


def test_movement_times_with_an_offset_are_stored_in_utc(client, stocked):
    h, p = stocked["h"], stocked["p"]

    # 09:30 in Berlin summer time is 07:30 UTC (the offset is converted, not cut off).
    made = _adjust(client, h, product_id=p, quantity=1, reason_code="FOUND", occurred_at="2026-07-01T09:30:00+02:00")
    assert made.status_code == 201, made.text
    assert made.json()["occurred_at"].startswith("2026-07-01T07:30:00")

    # Without an offset the time is taken as UTC.
    naive = _adjust(client, h, product_id=p, quantity=1, reason_code="FOUND", occurred_at="2026-07-01T09:30:00")
    assert naive.json()["occurred_at"].startswith("2026-07-01T09:30:00")

    transfer = client.post("/transfers", headers=h, json={
        "product_id": p, "from_location_id": stocked["main"]["id"], "to_location_id": stocked["tor"]["id"],
        "quantity": 1, "occurred_at": "2026-07-01T09:30:00-04:00",
    })
    assert transfer.status_code == 201, transfer.text
    pair = _moves(client, h, reference_type="TRANSFER_ORDER", reference_id=transfer.json()["id"])
    assert {r["occurred_at"][:19] for r in pair} == {"2026-07-01T13:30:00"}


def test_system_reference_types_cannot_be_sent(client, stocked):
    h, p = stocked["h"], stocked["p"]

    for reserved in ("PURCHASE_ORDER", "transfer_order", "IMPORT", "Migration"):
        response = _adjust(client, h, product_id=p, type="SHIPMENT", quantity=1, reference_type=reserved, reference_id=1)
        assert response.status_code == 422, reserved

    assert _adjust(client, h, product_id=p, type="SHIPMENT", quantity=1, reference_type="SO; DROP").status_code == 422

    ok = _adjust(client, h, product_id=p, type="SHIPMENT", quantity=1, reference_type="sales_order", reference_id=9)
    assert ok.status_code == 201 and ok.json()["reference_type"] == "SALES_ORDER"
    assert _moves(client, h, reference_type="PURCHASE_ORDER") == []


def test_locking_rereads_a_stock_row_this_session_already_loaded(client, stocked):
    """A stale copy in the session must not be the base of a movement (lost update)."""

    from core import ledger
    from database.models import InventoryLevel
    from database.session import SessionLocal

    h, p, main = stocked["h"], stocked["p"], stocked["main"]["id"]
    company_id = client.get("/auth/me", headers=h).json()["company_id"]

    with SessionLocal() as db:
        level = db.query(InventoryLevel).filter_by(company_id=company_id, product_id=p, location_id=main).one()
        assert level.on_hand == 1000

        # Another request receives 50 and commits meanwhile.
        with SessionLocal() as other:
            ledger.post(other, company_id, p, main, "RECEIPT", 50, user_id=None)
            other.commit()

        row = ledger.post(db, company_id, p, main, "SHIPMENT", -10, user_id=None)
        db.commit()
        assert row.balance_after == 1040

    assert _level(client, h, p, main) == 1040

    with SessionLocal() as db:
        assert ledger.reconcile(db, company_id) == []


def test_deadlocks_are_reported_as_a_retryable_conflict(client, stocked, monkeypatch):
    """PostgreSQL aborts one side of a deadlock; the client gets 409 'retry', not 500."""

    from sqlalchemy.exc import OperationalError

    from api.routers import inventory_ledger

    class Deadlock(Exception):
        pgcode = "40P01"

    def deadlocked(*args, **kwargs):
        raise OperationalError("UPDATE inventory_levels ...", {}, Deadlock())

    monkeypatch.setattr(inventory_ledger.ledger, "transfer", deadlocked)
    response = client.post("/transfers", headers=stocked["h"], json={
        "product_id": stocked["p"], "from_location_id": stocked["main"]["id"], "to_location_id": stocked["tor"]["id"],
        "quantity": 1,
    })
    assert response.status_code == 409 and "Please retry" in response.text
    assert "inventory_levels" not in response.text


# ------------------------------------------------------------
# Transfers
# ------------------------------------------------------------

def test_transfer_creates_a_matched_pair(client, stocked):
    h, p, main, tor = stocked["h"], stocked["p"], stocked["main"]["id"], stocked["tor"]["id"]

    response = client.post("/transfers", headers=h, json={
        "product_id": p, "from_location_id": main, "to_location_id": tor, "quantity": 300, "note": "Rebalance",
    })
    assert response.status_code == 201, response.text
    transfer = response.json()

    pair = _moves(client, h, reference_type="TRANSFER_ORDER", reference_id=transfer["id"])
    by_type = {r["type"]: r for r in pair}
    assert set(by_type) == {"TRANSFER_OUT", "TRANSFER_IN"}
    assert by_type["TRANSFER_OUT"]["quantity"] == -300 and by_type["TRANSFER_OUT"]["location_id"] == main
    assert by_type["TRANSFER_IN"]["quantity"] == 300 and by_type["TRANSFER_IN"]["location_id"] == tor

    assert (_level(client, h, p, main), _level(client, h, p, tor)) == (700, 300)
    # The network total is unchanged by a transfer.
    assert client.get(f"/products/{p}", headers=h).json()["inventory"] == 1000

    assert client.get(f"/transfers/{transfer['id']}", headers=h).json()["quantity"] == 300
    assert [t["id"] for t in client.get("/transfers", headers=h, params={"location_id": tor}).json()] == [transfer["id"]]


def test_failed_transfers_write_nothing(client, stocked):
    h, p, main, tor = stocked["h"], stocked["p"], stocked["main"]["id"], stocked["tor"]["id"]

    too_much = client.post("/transfers", headers=h, json={
        "product_id": p, "from_location_id": main, "to_location_id": tor, "quantity": 5000,
    })
    assert too_much.status_code == 409
    assert _moves(client, h, reference_type="TRANSFER_ORDER") == []
    assert client.get("/transfers", headers=h).json() == []

    same = client.post("/transfers", headers=h, json={
        "product_id": p, "from_location_id": main, "to_location_id": main, "quantity": 1,
    })
    assert same.status_code == 422

    client.patch(f"/locations/{tor}", headers=h, json={"is_active": False})
    inactive = client.post("/transfers", headers=h, json={
        "product_id": p, "from_location_id": main, "to_location_id": tor, "quantity": 1,
    })
    assert inactive.status_code == 409 and "inactive" in inactive.text


# ------------------------------------------------------------
# Imports
# ------------------------------------------------------------

def test_stock_import_posts_counts_only_for_changes(client, stocked):
    h = stocked["h"]

    response = client.post("/inventory-levels/bulk", headers=h, json={
        "items": [
            {"product_code": "A-001", "location_code": "MAIN", "on_hand": 1000},   # unchanged
            {"product_code": "A-001", "location_code": "TOR", "on_hand": 40},      # new
            {"product_code": "A-002", "location_code": "MAIN", "on_hand": 45},     # was 50
        ],
        "reason_code": "CORRECTION",
        "note": "Quarter-end count",
    })
    assert response.status_code == 200, response.text

    counts = _moves(client, h, type="COUNT")
    assert sorted((r["product_code"], r["location_code"], r["quantity"]) for r in counts) == [
        ("A-001", "TOR", 40), ("A-002", "MAIN", -5),
    ]
    assert {r["note"] for r in counts} == {"Quarter-end count"}

    bad = client.post("/inventory-levels/bulk", headers=h, json={
        "items": [{"product_code": "A-001", "location_code": "MAIN", "on_hand": 1}], "reason_code": "WHATEVER",
    })
    assert bad.status_code == 422


# ------------------------------------------------------------
# Reconcile
# ------------------------------------------------------------

def test_reconcile_finds_and_fixes_drift(client, stocked, monkeypatch, capsys):
    from core import ledger
    from database.models import InventoryLevel
    from database.session import SessionLocal
    from scripts import reconcile_inventory

    h, p, main = stocked["h"], stocked["p"], stocked["main"]["id"]
    company_id = client.get("/auth/me", headers=h).json()["company_id"]

    with SessionLocal() as db:
        assert ledger.reconcile(db, company_id) == []

        # Someone edits the table behind the ledger's back.
        db.query(InventoryLevel).filter(InventoryLevel.product_id == p, InventoryLevel.location_id == main).update(
            {InventoryLevel.on_hand: 1234}
        )
        db.commit()

    monkeypatch.setattr("sys.argv", ["reconcile_inventory", "--company", str(company_id)])
    assert reconcile_inventory.main() == 1
    report = capsys.readouterr().out
    assert "1 difference(s)" in report and "1234" in report and "234" in report

    monkeypatch.setattr("sys.argv", ["reconcile_inventory", "--company", str(company_id), "--fix"])
    assert reconcile_inventory.main() == 1
    assert _level(client, h, p, main) == 1000
    assert client.get(f"/products/{p}", headers=h).json()["inventory"] == 1000

    monkeypatch.setattr("sys.argv", ["reconcile_inventory"])
    assert reconcile_inventory.main() == 0


# ------------------------------------------------------------
# Listing and export
# ------------------------------------------------------------

def test_filters_and_paging(client, stocked):
    h, p = stocked["h"], stocked["p"]

    for quantity in (1, 2, 3):
        _adjust(client, h, product_id=p, quantity=quantity, reason_code="FOUND")

    _adjust(client, h, product_id=p, type="SHIPMENT", quantity=1)

    page = client.get("/inventory-transactions", headers=h, params={"product_id": p, "limit": 2, "offset": 1})
    assert page.headers["X-Total-Count"] == "5"
    assert [r["quantity"] for r in page.json()] == [3, 2]  # newest first

    types = _moves(client, h, product_id=p, type=["SHIPMENT", "ADJUSTMENT"])
    assert len(types) == 5

    # occurred_at is stored in UTC, so the date filters are UTC dates too.
    today = datetime.now(timezone.utc).date().isoformat()
    assert len(_moves(client, h, date_from=today, date_to=today)) >= 5
    assert _moves(client, h, date_to="2000-01-01") == []
    assert client.get("/inventory-transactions", headers=h, params={"date_from": today, "date_to": "2000-01-01"}).status_code == 422


def test_csv_export(client, stocked):
    h, p = stocked["h"], stocked["p"]
    _adjust(client, h, product_id=p, quantity=-1, reason_code="OTHER", note='=HYPERLINK("http://evil")')

    response = client.get("/inventory-transactions/export.csv", headers=h, params={"product_id": p})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]

    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert len(rows) == 2
    assert rows[0]["note"].startswith("'=")          # spreadsheet formula neutralised
    assert rows[0]["quantity"] == "-1.0000"           # numbers stay numbers
    assert rows[0]["product_code"] == "A-001"


def test_assistant_answers_from_the_ledger(client, stocked):
    h = stocked["h"]
    client.post("/transfers", headers=h, json={
        "product_id": stocked["p"], "from_location_id": stocked["main"]["id"], "to_location_id": stocked["tor"]["id"],
        "quantity": 12,
    })

    def ask(query):
        return client.post("/multi-agent", headers=h, json={"query": query}).json()["result"]

    moves = ask("recent stock movements of A-001")
    assert moves["intent"] == "movements"
    assert "transfer in of 12 A-001 at TOR" in moves["response"]

    transfers = ask("show transfers")
    assert {m["type"] for m in transfers["results"]["movements"]["movements"]} == {"TRANSFER_IN", "TRANSFER_OUT"}


# ------------------------------------------------------------
# Roles and deletion
# ------------------------------------------------------------

def test_viewer_can_read_movements_but_not_move_stock(client, stocked):
    owner = stocked["h"]
    client.post("/users", headers=owner, json={"email": "viewer@acme.example.com", "password": PASSWORD, "role": "VIEWER"})
    viewer = auth_header(client.post("/auth/login", json={"email": "viewer@acme.example.com", "password": PASSWORD}).json())
    p, main, tor = stocked["p"], stocked["main"]["id"], stocked["tor"]["id"]

    assert _adjust(client, viewer, product_id=p, quantity=-1, reason_code="DAMAGE").status_code == 403
    assert client.put("/inventory-levels", headers=viewer, json={"product_id": p, "on_hand": 1, "reason_code": "LOSS"}).status_code == 403
    assert client.post("/transfers", headers=viewer, json={
        "product_id": p, "from_location_id": main, "to_location_id": tor, "quantity": 1,
    }).status_code == 403
    assert client.post("/inventory-levels/bulk", headers=viewer, json={
        "items": [{"product_code": "A-001", "location_code": "MAIN", "on_hand": 1}],
    }).status_code == 403

    rows = _moves(client, viewer, product_id=p)
    assert rows and rows[0]["created_by_email"] is None  # no colleague emails for viewers
    export = client.get("/inventory-transactions/export.csv", headers=viewer)
    assert export.status_code == 200
    assert client.get("/auth/me", headers=owner).json()["email"] not in export.text
    assert _level(client, owner, p, main) == 1000


def test_audit_trail_cannot_be_deleted(client, stocked):
    h = stocked["h"]

    product = client.delete(f"/products/{stocked['p']}", headers=h)
    assert product.status_code == 409 and "inventory ledger" in product.text

    # TOR got stock and gave it back: empty now, but its history stays.
    client.post("/transfers", headers=h, json={
        "product_id": stocked["p"], "from_location_id": stocked["main"]["id"], "to_location_id": stocked["tor"]["id"],
        "quantity": 5,
    })
    client.post("/transfers", headers=h, json={
        "product_id": stocked["p"], "from_location_id": stocked["tor"]["id"], "to_location_id": stocked["main"]["id"],
        "quantity": 5,
    })
    location = client.delete(f"/locations/{stocked['tor']['id']}", headers=h)
    assert location.status_code == 409 and "inventory ledger" in location.text
