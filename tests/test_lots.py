"""
Lots and expiry: lot-tracked receipts, FEFO shipments and transfers, expired
stock left out of planning, the expiry-risk report (FEFO projection), waste
in the simulation, and products without lot tracking behaving as before.
"""

from datetime import date, timedelta

import pytest

from core.lots import fefo_projection
from core.simulation import SimulationInput, simulate
from tests.conftest import PASSWORD, auth_header, seed_company

# Pure calculations use a fixed day; API tests use the server's day at the
# time they run (never a value captured at import, which goes stale at midnight).
TODAY = date(2026, 3, 10)


def _days(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


@pytest.fixture
def perishable(client, company_a):
    """MILK: lot-tracked, 10-day shelf life, 10 units a day, cost 2. Locations MAIN and TOR."""

    h = company_a
    data = seed_company(client, h, "A")
    tor = client.post("/locations", headers=h, json={"code": "TOR", "name": "Toronto", "type": "DC"}).json()
    locations = {loc["code"]: loc["id"] for loc in client.get("/locations", headers=h).json()}
    milk = client.post("/products", headers=h, json={
        "product_code": "MILK", "name": "Milk 1L", "daily_demand": 10, "price": 3, "unit_cost": 2,
        "supplier_id": data["fast"]["id"], "track_lots": True, "shelf_life_days": 10,
    })
    assert milk.status_code == 201, milk.text
    assert milk.json()["track_lots"] is True and milk.json()["shelf_life_days"] == 10
    return {**data, "h": h, "p": milk.json()["id"], "main": locations["MAIN"], "tor": tor["id"]}


def _receive(client, h, p, lot, qty, expiry=None, location=None):
    body = {"product_id": p, "quantity": qty, "reason_code": "FOUND", "lot_code": lot}

    if expiry:
        body["expiry_date"] = expiry

    if location:
        body["location_id"] = location

    return client.post("/inventory-adjustments", headers=h, json=body)


def _lots(client, h, **params):
    return {lot["lot_code"]: lot for lot in client.get("/lots", headers=h, params=params).json()}


def _reconciled(company_id):
    from core import ledger
    from database.session import SessionLocal

    with SessionLocal() as db:
        return ledger.reconcile(db, company_id) == [] and ledger.reconcile_lots(db, company_id) == []


def _company(client, h):
    return client.get("/auth/me", headers=h).json()["company_id"]


# ------------------------------------------------------------
# FEFO maths (pure)
# ------------------------------------------------------------

def test_fefo_projection_consumes_earliest_expiry_first():
    rows = {r["key"]: r for r in fefo_projection(
        [("late", TODAY + timedelta(days=9), 100), ("soon", TODAY + timedelta(days=4), 100), ("never", None, 50)],
        daily_demand=10, today=TODAY,
    )}

    # "soon" is usable for 5 days (today + 4): 50 used, 50 wasted. Demand then
    # moves on to "late", from day 6 to day 10: 50 used, 50 wasted.
    assert (rows["soon"]["consumed"], rows["soon"]["at_risk"]) == (50, 50)
    assert (rows["late"]["consumed"], rows["late"]["at_risk"]) == (50, 50)
    assert rows["never"]["at_risk"] == 0


def test_fefo_projection_expired_and_zero_demand():
    rows = fefo_projection(
        [("old", TODAY - timedelta(days=1), 30), ("fresh", TODAY + timedelta(days=3), 20)], daily_demand=0, today=TODAY,
    )
    assert [(r["key"], r["at_risk"]) for r in rows] == [("old", 30), ("fresh", 20)]

    plenty = fefo_projection([("a", TODAY + timedelta(days=30), 40)], daily_demand=10, today=TODAY)
    assert plenty[0]["at_risk"] == 0


# ------------------------------------------------------------
# Simulation: waste
# ------------------------------------------------------------

def test_simulation_removes_expired_stock_as_waste():
    # 100 on hand: 50 in a lot usable through day 3, 50 without expiry; demand 10 a day.
    inp = SimulationInput(inventory=100, daily_demand=[10], lead_time=None, horizon_days=10, lots=[(3, 50)])
    result = simulate(inp, runs=0)
    daily = {r["day"]: r for r in result["daily"]}

    assert result["waste"] == 20  # 30 of the lot used on days 1-3, 20 left over
    assert daily[4]["expired"] == 20 and daily[4]["inventory"] == 40
    assert sum(r["expired"] for r in result["daily"]) == 20


def test_simulation_receipts_expire_after_their_shelf_life():
    inp = SimulationInput(
        inventory=0, daily_demand=[5], lead_time=None, horizon_days=8, inbound=[(1, 30)], shelf_life_days=3,
    )
    result = simulate(inp, runs=0)

    # Received day 1, usable days 1-3 (15 used), 15 thrown away on day 4.
    assert result["waste"] == 15
    assert result["stockout_day"] == 4


def test_products_without_expiry_simulate_exactly_as_before():
    base = dict(inventory=60, daily_demand=[8, 12, 9], lead_time=4, reliability=0.8, inbound=[(3, 40)],
                reorder_point=30, order_up_to=90, horizon_days=20, demand_std=2.0)
    old = simulate(SimulationInput(**base), runs=50, seed=7)
    new = simulate(SimulationInput(**base, lots=[], shelf_life_days=None), runs=50, seed=7)

    for key in ("daily", "bands", "stockout_day", "lost_sales", "fill_rate", "stockout_probability", "risk"):
        assert old[key] == new[key], key

    assert new["waste"] == 0 and new["expected_waste"] == 0


# ------------------------------------------------------------
# Lot rules in the ledger
# ------------------------------------------------------------

def test_stock_coming_in_needs_a_lot_and_gets_an_expiry(client, perishable):
    h, p = perishable["h"], perishable["p"]

    no_lot = _receive(client, h, p, None, 100)
    assert no_lot.status_code == 422 and "lot_code is required" in no_lot.text

    made = _receive(client, h, p, "L1", 100)
    assert made.status_code == 201, made.text
    assert made.json()["lot_code"] == "L1" and made.json()["lot_id"] is not None

    lot = _lots(client, h)["L1"]
    assert lot["expiry_date"] == _days(10)  # shelf life from today
    assert (lot["on_hand"], lot["status"], lot["balances"][0]["location_code"]) == (100, "OK", "MAIN")

    # A second receipt into the same lot must not contradict its expiry.
    clash = _receive(client, h, p, "L1", 5, expiry=_days(3))
    assert clash.status_code == 409 and "expires on" in clash.text
    assert _receive(client, h, p, "L1", 5, expiry=_days(10)).status_code == 201

    # Products without lot tracking reject an expiry date (it would be lost).
    plain = client.post("/inventory-adjustments", headers=h, json={
        "product_id": perishable["safe"]["id"], "quantity": 1, "reason_code": "FOUND", "lot_code": "X",
        "expiry_date": _days(5),
    })
    assert plain.status_code == 422


def test_receiving_a_purchase_order_into_a_lot(client, perishable):
    h, p = perishable["h"], perishable["p"]
    order = client.post("/purchase-orders", headers=h, json={"product_id": p, "quantity": 60}).json()

    missing = client.patch(f"/purchase-orders/{order['id']}", headers=h, json={"status": "RECEIVED"})
    assert missing.status_code == 422 and "lot_code" in missing.text
    assert client.get("/purchase-orders", headers=h, params={"status": "OPEN"}).json()[0]["id"] == order["id"]

    received = client.patch(f"/purchase-orders/{order['id']}", headers=h, json={
        "status": "RECEIVED", "lot_code": "PO-LOT", "expiry_date": _days(20),
    })
    assert received.status_code == 200, received.text
    lot = _lots(client, h)["PO-LOT"]
    assert (lot["on_hand"], lot["expiry_date"], lot["supplier_id"]) == (60, _days(20), perishable["fast"]["id"])

    other = client.post("/purchase-orders", headers=h, json={"product_id": p, "quantity": 1}).json()
    assert client.patch(f"/purchase-orders/{other['id']}", headers=h, json={
        "expected_date": _days(5), "lot_code": "X",
    }).status_code == 422


def test_shipments_are_taken_fefo_and_never_from_expired_lots(client, perishable):
    h, p = perishable["h"], perishable["p"]
    _receive(client, h, p, "LATE", 50, expiry=_days(20))
    _receive(client, h, p, "SOON", 30, expiry=_days(5))
    _receive(client, h, p, "OLD", 40, expiry=_days(-2))  # already expired

    shipped = client.post("/inventory-adjustments", headers=h, json={"product_id": p, "type": "SHIPMENT", "quantity": 45})
    assert shipped.status_code == 201, shipped.text
    ids = shipped.headers["X-Transaction-Ids"].split(",")
    assert len(ids) == 2
    rows = client.get("/inventory-transactions", headers=h, params={"product_id": p, "type": "SHIPMENT"}).json()
    assert sorted((r["lot_code"], r["quantity"]) for r in rows) == [("LATE", -15), ("SOON", -30)]
    assert shipped.json()["balance_after"] == 120 - 45

    lots = _lots(client, h)
    assert (lots["SOON"]["on_hand"] if "SOON" in lots else 0, lots["LATE"]["on_hand"], lots["OLD"]["on_hand"]) == (0, 35, 40)

    # Only 35 usable remain (40 more are expired): shipping 36 is refused, nothing written.
    refused = client.post("/inventory-adjustments", headers=h, json={"product_id": p, "type": "SHIPMENT", "quantity": 36})
    assert refused.status_code == 409 and "expired" in refused.text

    # Expired stock is written off by naming the lot.
    write_off = client.post("/inventory-adjustments", headers=h, json={
        "product_id": p, "quantity": -40, "reason_code": "EXPIRY", "lot_code": "OLD",
    })
    assert write_off.status_code == 201 and write_off.json()["balance_after"] == 35
    assert "OLD" not in _lots(client, h)
    assert _reconciled(_company(client, h))


def test_removing_stock_without_a_lot_only_takes_unlotted_stock(client, perishable):
    """Stock from before lot tracking (no lot) may go out without a lot; lot stock may not."""

    h, p = perishable["h"], perishable["p"]
    client.patch(f"/products/{p}", headers=h, json={"track_lots": False})
    client.post("/inventory-adjustments", headers=h, json={"product_id": p, "quantity": 25, "reason_code": "OPENING"})
    client.patch(f"/products/{p}", headers=h, json={"track_lots": True})
    _receive(client, h, p, "L1", 10, expiry=_days(5))

    assert client.post("/inventory-adjustments", headers=h, json={
        "product_id": p, "quantity": -26, "reason_code": "DAMAGE",
    }).status_code == 409
    assert client.post("/inventory-adjustments", headers=h, json={
        "product_id": p, "quantity": -25, "reason_code": "DAMAGE",
    }).status_code == 201

    # FEFO shipments use lots first, then stock without a lot.
    assert _lots(client, h)["L1"]["on_hand"] == 10
    assert _reconciled(_company(client, h))


def test_counts_and_transfers_move_lots(client, perishable):
    h, p, main, tor = perishable["h"], perishable["p"], perishable["main"], perishable["tor"]
    _receive(client, h, p, "A", 40, expiry=_days(4))
    _receive(client, h, p, "B", 40, expiry=_days(8))

    no_lot = client.post("/inventory-adjustments", headers=h, json={
        "product_id": p, "type": "COUNT", "counted_quantity": 70, "reason_code": "LOSS",
    })
    assert no_lot.status_code == 422

    counted = client.post("/inventory-adjustments", headers=h, json={
        "product_id": p, "type": "COUNT", "counted_quantity": 35, "reason_code": "LOSS", "lot_code": "A",
    })
    assert (counted.json()["quantity"], counted.json()["balance_after"]) == (-5, 75)

    # Without a lot, a transfer moves the earliest-expiring lots: all of A (35) and 15 of B.
    moved = client.post("/transfers", headers=h, json={
        "product_id": p, "from_location_id": main, "to_location_id": tor, "quantity": 50,
    })
    assert moved.status_code == 201, moved.text
    assert moved.json()["lot_code"] is None  # several lots

    at_tor = {lot["lot_code"]: lot for lot in client.get("/lots", headers=h, params={"location_id": tor}).json()}
    assert {code: lot["balances"] for code, lot in at_tor.items()}["A"][0]["on_hand"] == 35
    assert next(b["on_hand"] for b in at_tor["B"]["balances"] if b["location_code"] == "TOR") == 15
    assert at_tor["A"]["expiry_date"] == _days(4)  # the lot keeps its expiry

    named = client.post("/transfers", headers=h, json={
        "product_id": p, "from_location_id": main, "to_location_id": tor, "quantity": 5, "lot_code": "B",
    })
    assert named.status_code == 201 and named.json()["lot_code"] == "B"
    assert _reconciled(_company(client, h))


def test_stock_level_import_by_lot(client, perishable):
    h = perishable["h"]

    response = client.post("/inventory-levels/bulk", headers=h, json={"items": [
        {"product_code": "MILK", "location_code": "MAIN", "on_hand": 30, "lot_code": "IMP1", "expiry_date": _days(6)},
        {"product_code": "MILK", "location_code": "MAIN", "on_hand": 20, "lot_code": "IMP2"},
        {"product_code": "A-001", "location_code": "MAIN", "on_hand": 900},
    ]})
    assert response.status_code == 200, response.text
    lots = _lots(client, h)
    assert (lots["IMP1"]["on_hand"], lots["IMP1"]["expiry_date"]) == (30, _days(6))
    assert (lots["IMP2"]["on_hand"], lots["IMP2"]["expiry_date"]) == (20, _days(10))

    bad = client.post("/inventory-levels/bulk", headers=h, json={"items": [
        {"product_code": "MILK", "location_code": "MAIN", "on_hand": 5},
        {"product_code": "A-001", "location_code": "MAIN", "on_hand": 5, "lot_code": "X"},
        {"product_code": "MILK", "location_code": "MAIN", "on_hand": 1, "lot_code": "IMP1"},
        {"product_code": "MILK", "location_code": "MAIN", "on_hand": 2, "lot_code": "IMP1"},
    ]})
    assert bad.status_code == 422
    errors = " ".join(bad.json()["detail"]["errors"])
    assert "Row 1" in errors and "Row 2" in errors and "Row 4: duplicate" in errors
    assert _lots(client, h)["IMP1"]["on_hand"] == 30  # nothing written


def test_lot_tracked_products_refuse_stock_without_lots(client, perishable):
    h = perishable["h"]

    assert client.post("/products", headers=h, json={
        "product_code": "EGGS", "name": "Eggs", "daily_demand": 1, "price": 1, "track_lots": True, "inventory": 5,
    }).status_code == 422
    assert client.patch(f"/products/{perishable['p']}", headers=h, json={"inventory": 50}).status_code == 422
    assert client.put("/inventory-levels", headers=h, json={
        "product_id": perishable["p"], "on_hand": 50, "reason_code": "FOUND",
    }).status_code == 422

    bulk = client.post("/products/bulk", headers=h, json={"items": [
        {"product_code": "MILK", "name": "Milk 1L", "daily_demand": 10, "price": 3, "inventory": 5},
        {"product_code": "CHEESE", "name": "Cheese", "daily_demand": 1, "price": 9, "track_lots": True,
         "shelf_life_days": 60},
    ]})
    assert bulk.status_code == 422 and "Row 1" in str(bulk.json())

    ok = client.post("/products/bulk", headers=h, json={"items": [
        {"product_code": "CHEESE", "name": "Cheese", "daily_demand": 1, "price": 9, "track_lots": True,
         "shelf_life_days": 60},
        {"product_code": "MILK", "name": "Milk 1L", "daily_demand": 10, "price": 3},  # tracking kept
    ]})
    assert ok.status_code == 200, ok.text
    products = {x["product_code"]: x for x in client.get("/products", headers=h).json()}
    assert (products["CHEESE"]["track_lots"], products["CHEESE"]["shelf_life_days"]) == (True, 60)
    assert products["MILK"]["track_lots"] is True and products["MILK"]["shelf_life_days"] == 10


# ------------------------------------------------------------
# Planning and reports
# ------------------------------------------------------------

def test_expired_lots_are_not_available_for_planning(client, perishable):
    h, p = perishable["h"], perishable["p"]
    _receive(client, h, p, "FRESH", 50, expiry=_days(30))
    _receive(client, h, p, "GONE", 70, expiry=_days(-1))

    row = next(r for r in client.get("/inventory-risk", headers=h).json() if r["product_id"] == p)
    assert (row["on_hand"], row["expired"], row["available"]) == (120, 70, 50)

    at_main = next(r for r in client.get("/inventory-risk", headers=h, params={"location_id": perishable["main"]}).json()
                   if r["product_id"] == p)
    assert (at_main["on_hand"], at_main["available"]) == (120, 50)

    sim = client.post("/simulate-scenario", headers=h, json={"product_id": p, "horizon_days": 10, "monte_carlo_runs": 0})
    assert sim.status_code == 200, sim.text
    assert sim.json()["initial_inventory"] == 50

    # A product without lots: nothing expired, available as before.
    plain = next(r for r in client.get("/inventory-risk", headers=h).json() if r["product_id"] == perishable["safe"]["id"])
    assert plain["expired"] == 0 and plain["available"] == plain["on_hand"]


def test_simulation_counts_waste_for_lots(client, perishable):
    h, p = perishable["h"], perishable["p"]
    _receive(client, h, p, "SHORT", 80, expiry=_days(2))  # usable 3 days at 10 a day: 30 used, 50 wasted

    # No demand history: the simulation uses the daily demand (10).
    result = client.post("/simulate-scenario", headers=h, json={
        "product_id": p, "horizon_days": 7, "monte_carlo_runs": 20, "replenish": False,
    }).json()
    assert result["waste"] == 50
    assert result["impact"]["waste_cost"] == 100  # 50 x unit cost 2


def test_expiry_risk_report(client, perishable):
    h, p = perishable["h"], perishable["p"]
    _receive(client, h, p, "SOON", 100, expiry=_days(4))   # usable 5 days x 10 = 50 used, 50 at risk
    _receive(client, h, p, "LATER", 100, expiry=_days(60))  # beyond the 30-day window
    _receive(client, h, p, "OLD", 7, expiry=_days(-3))      # expired

    report = client.get("/expiry-risk", headers=h, params={"days": 30}).json()
    lots = {r["lot_code"]: r for r in report["lots"]}

    assert set(lots) == {"SOON", "OLD"}
    assert (lots["SOON"]["at_risk_quantity"], lots["SOON"]["expected_use"], lots["SOON"]["status"]) == (50, 50, "AT_RISK")
    assert lots["SOON"]["at_risk_value"] == 100
    assert (lots["OLD"]["at_risk_quantity"], lots["OLD"]["status"]) == (7, "EXPIRED")
    assert report["summary"]["lots_at_risk"] == 2 and report["summary"]["expired_quantity"] == 7
    assert report["summary"]["value_at_risk"] == 114

    # Within 90 days LATER is in the window, but after SOON is used up it has 56
    # days of demand for its 100 units: all used in time, so not at risk.
    wide = client.get("/expiry-risk", headers=h, params={"days": 90}).json()
    assert "LATER" not in {r["lot_code"] for r in wide["lots"]}

    ask = client.post("/multi-agent", headers=h, json={"query": "What will expire this month?"}).json()["result"]
    assert ask["intent"] == "expiry"
    assert "lot(s)" in ask["response"] and "already expired" in ask["response"]


def test_lot_endpoints(client, perishable):
    h, p = perishable["h"], perishable["p"]

    created = client.post("/lots", headers=h, json={"product_id": p, "lot_code": "PRE-1", "expiry_date": _days(15)})
    assert created.status_code == 201 and created.json()["on_hand"] == 0
    assert client.post("/lots", headers=h, json={"product_id": p, "lot_code": "PRE-1"}).status_code == 409
    assert client.post("/lots", headers=h, json={
        "product_id": perishable["safe"]["id"], "lot_code": "X",
    }).status_code == 409  # product does not track lots

    lot_id = created.json()["id"]
    assert "PRE-1" not in _lots(client, h)                       # no stock yet
    assert "PRE-1" in _lots(client, h, in_stock=False)

    fixed = client.patch(f"/lots/{lot_id}", headers=h, json={"expiry_date": _days(12)})
    assert fixed.json()["expiry_date"] == _days(12)
    assert _receive(client, h, p, "PRE-1", 10).status_code == 201
    assert client.get(f"/lots/{lot_id}", headers=h).json()["on_hand"] == 10

    soon = client.get("/lots", headers=h, params={"expiring_within_days": 12}).json()
    assert [lot["lot_code"] for lot in soon] == ["PRE-1"]
    moves = client.get("/inventory-transactions", headers=h, params={"lot_id": lot_id}).json()
    assert [m["lot_code"] for m in moves] == ["PRE-1"]


def test_viewer_can_read_lots_but_not_change_them(client, perishable):
    h, p = perishable["h"], perishable["p"]
    lot = client.post("/lots", headers=h, json={"product_id": p, "lot_code": "V1"}).json()
    client.post("/users", headers=h, json={"email": "viewer@acme.example.com", "password": PASSWORD, "role": "VIEWER"})
    viewer = auth_header(client.post("/auth/login", json={"email": "viewer@acme.example.com", "password": PASSWORD}).json())

    assert client.get("/lots", headers=viewer, params={"in_stock": False}).status_code == 200
    assert client.get("/expiry-risk", headers=viewer).status_code == 200
    assert client.post("/lots", headers=viewer, json={"product_id": p, "lot_code": "V2"}).status_code == 403
    assert client.patch(f"/lots/{lot['id']}", headers=viewer, json={"expiry_date": _days(1)}).status_code == 403


def test_products_without_lot_tracking_are_unaffected(client, perishable):
    h, plain = perishable["h"], perishable["safe"]["id"]

    # Free-text lot codes still work as tags; no lots are created.
    tagged = client.post("/inventory-adjustments", headers=h, json={
        "product_id": plain, "quantity": -5, "reason_code": "DAMAGE", "lot_code": "TAG-1",
    })
    assert tagged.status_code == 201 and (tagged.json()["lot_code"], tagged.json()["lot_id"]) == ("TAG-1", None)
    assert client.get("/lots", headers=h, params={"product_id": plain, "in_stock": False}).json() == []

    shipped = client.post("/inventory-adjustments", headers=h, json={"product_id": plain, "type": "SHIPMENT", "quantity": 5})
    assert shipped.status_code == 201 and shipped.headers["X-Transaction-Ids"].count(",") == 0
    assert client.get("/expiry-risk", headers=h).json()["lots"] == []
