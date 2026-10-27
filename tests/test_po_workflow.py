"""
Purchase order workflow (3.9): the transition table (every legal and illegal pair), history and audit rows,
approval thresholds with roles and segregation of duties, API keys never approving, the BUYER role,
replenishment -> drafts idempotency, partial receipts through the ledger with lots and the over-receipt rule,
the purchase_order.received webhook, the PO PDF and email, simulation dates and automatic supplier reliability.

Dates are computed when a test runs (UTC, like the workflow), never at import.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

from core import notify, po_workflow, services, webhooks
from database.models import PO_STATUSES, AuditLog, PurchaseOrder, PurchaseOrderEvent, Supplier
from database.session import SessionLocal, utcnow
from tests.conftest import PASSWORD, auth_header, register, seed_company


PEPPER = "test-pepper-0123456789-0123456789-abcdef"


def today():
    return utcnow().date()


def member(client, owner, email, role):
    response = client.post("/users", headers=owner, json={"email": email, "password": PASSWORD, "role": role})
    assert response.status_code == 201, response.text
    return auth_header(client.post("/auth/login", json={"email": email, "password": PASSWORD}).json())


@pytest.fixture
def team(client):
    owner = auth_header(register(client, "Alpha Traders", "owner@alpha.example.com"))
    return {
        "owner": owner,
        "admin": member(client, owner, "admin@alpha.example.com", "ADMIN"),
        "admin2": member(client, owner, "admin2@alpha.example.com", "ADMIN"),
        "buyer": member(client, owner, "buyer@alpha.example.com", "BUYER"),
        "viewer": member(client, owner, "viewer@alpha.example.com", "VIEWER"),
        "data": seed_company(client, owner, "ALPHA"),
    }


def draft(client, headers, product_id, quantity=10, cost=50, **extra):
    body = {"product_id": product_id, "quantity": quantity, "draft": True, **extra}

    if cost is not None:
        body.update(unit_cost=cost, currency="USD")

    response = client.post("/purchase-orders", headers=headers, json=body)
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "DRAFT"
    return response.json()


def step(client, headers, order_id, name, body=None):
    return client.post(f"/purchase-orders/{order_id}/{name}", headers=headers, json=body or {})


def to_sent(client, headers, order_id):
    assert step(client, headers, order_id, "submit").json()["status"] == "APPROVED"
    response = step(client, headers, order_id, "send")
    assert response.status_code == 200, response.text
    return response.json()


# ------------------------------------------------------------
# Transition table
# ------------------------------------------------------------

LEGAL = {
    ("DRAFT", "PENDING_APPROVAL"), ("DRAFT", "APPROVED"), ("DRAFT", "CANCELLED"),
    ("PENDING_APPROVAL", "APPROVED"), ("PENDING_APPROVAL", "DRAFT"), ("PENDING_APPROVAL", "CANCELLED"),
    ("APPROVED", "SENT"), ("APPROVED", "CANCELLED"),
    ("SENT", "CONFIRMED"), ("SENT", "PARTIALLY_RECEIVED"), ("SENT", "RECEIVED"), ("SENT", "CANCELLED"),
    ("CONFIRMED", "PARTIALLY_RECEIVED"), ("CONFIRMED", "RECEIVED"), ("CONFIRMED", "CANCELLED"),
    ("PARTIALLY_RECEIVED", "PARTIALLY_RECEIVED"), ("PARTIALLY_RECEIVED", "RECEIVED"),
}


@pytest.mark.parametrize("source", PO_STATUSES)
@pytest.mark.parametrize("target", PO_STATUSES)
def test_every_pair_of_statuses(source, target):
    assert po_workflow.can_transition(source, target) == ((source, target) in LEGAL)


def test_actions_only_start_where_the_graph_allows():
    targets = {
        "SUBMIT": {"PENDING_APPROVAL", "APPROVED"}, "APPROVE": {"APPROVED"}, "REJECT": {"DRAFT"}, "SEND": {"SENT"},
        "CONFIRM": {"CONFIRMED"}, "ACCEPT_PROPOSAL": {"CONFIRMED"}, "RECEIVE": {"PARTIALLY_RECEIVED", "RECEIVED"},
        "CLOSE": {"RECEIVED"}, "CANCEL": {"CANCELLED"},
    }

    for action, sources in po_workflow.ACTIONS.items():
        for source in sources:
            for target in targets.get(action, {source}):
                assert target == source or po_workflow.can_transition(source, target), (action, source, target)

    assert not po_workflow.STATUS_GRAPH["RECEIVED"] and not po_workflow.STATUS_GRAPH["CANCELLED"]


# ------------------------------------------------------------
# Lifecycle, history, audit
# ------------------------------------------------------------

def test_full_lifecycle_with_partial_receipts_history_and_audit(client, team, monkeypatch):
    fired = []
    original = webhooks.emit_purchase_order_received
    monkeypatch.setattr(webhooks, "emit_purchase_order_received", lambda db, order: fired.append(order.id) or original(db, order))
    product = team["data"]["risky"]
    before = client.get(f"/products/{product['id']}", headers=team["owner"]).json()["inventory"]

    order = draft(client, team["buyer"], product["id"], quantity=100)
    assert order["created_by"] is not None
    sent = to_sent(client, team["buyer"], order["id"])
    assert sent["order"]["status"] == "SENT" and sent["order"]["sent_at"] and sent["emailed"] == 0 and sent["warnings"]

    confirmed = step(client, team["buyer"], order["id"], "confirm", {"confirmed_date": (today() + timedelta(days=4)).isoformat()})
    assert confirmed.json()["status"] == "CONFIRMED" and confirmed.json()["confirmed_quantity"] == 100

    partial = step(client, team["buyer"], order["id"], "receive", {"quantity": 40})
    assert partial.json()["status"] == "PARTIALLY_RECEIVED" and partial.json()["quantity_received"] == 40
    assert fired == []  # no webhook for a partial receipt
    assert client.get(f"/products/{product['id']}", headers=team["owner"]).json()["inventory"] == before + 40

    over = step(client, team["buyer"], order["id"], "receive", {"quantity": 61})
    assert over.status_code == 422 and "still open" in over.json()["detail"]

    again = step(client, team["buyer"], order["id"], "receive", {"quantity": 20})
    assert again.json()["status"] == "PARTIALLY_RECEIVED"

    rest = step(client, team["buyer"], order["id"], "receive", {})
    assert rest.json()["status"] == "RECEIVED" and rest.json()["quantity_received"] == 100 and rest.json()["received_at"]
    assert fired == [order["id"]]
    assert client.get(f"/products/{product['id']}", headers=team["owner"]).json()["inventory"] == before + 100

    events = client.get(f"/purchase-orders/{order['id']}/events", headers=team["viewer"]).json()
    assert [(e["action"], e["from_status"], e["to_status"]) for e in events] == [
        ("CREATE", None, "DRAFT"), ("SUBMIT", "DRAFT", "APPROVED"), ("SEND", "APPROVED", "SENT"),
        ("CONFIRM", "SENT", "CONFIRMED"), ("RECEIVE", "CONFIRMED", "PARTIALLY_RECEIVED"),
        ("RECEIVE", "PARTIALLY_RECEIVED", "PARTIALLY_RECEIVED"), ("RECEIVE", "PARTIALLY_RECEIVED", "RECEIVED"),
    ]
    assert all(e["actor_type"] == "USER" and e["actor_user_id"] for e in events)

    with SessionLocal() as db:
        actions = {a for (a,) in db.query(AuditLog.action).filter(AuditLog.action.like("PO_%"))}
        assert {"PO_CREATE", "PO_SUBMIT", "PO_SEND", "PO_CONFIRM", "PO_RECEIVE"} <= actions
        ledger = db.execute(text(
            "SELECT count(*) FROM inventory_transactions WHERE reference_type = 'PURCHASE_ORDER' AND reference_id = :o"
        ), {"o": order["id"]}).scalar()
        assert ledger == 3


def test_illegal_transitions_are_409_with_the_status(client, team):
    product = team["data"]["safe"]["id"]
    h = team["admin"]
    order = draft(client, h, product)

    for name, body in (("receive", {}), ("approve", {}), ("send", {}), ("close", {}),
                       ("confirm", {"confirmed_date": today().isoformat()})):
        response = step(client, h, order["id"], name, body)
        assert response.status_code == 409, (name, response.text)
        assert "draft" in response.json()["detail"]

    assert client.patch(f"/purchase-orders/{order['id']}", headers=h, json={"status": "RECEIVED"}).status_code == 409

    cancelled = step(client, h, order["id"], "cancel")
    assert cancelled.json()["status"] == "CANCELLED" and cancelled.json()["cancelled_at"]
    assert step(client, h, order["id"], "submit").status_code == 409

    other = draft(client, h, product, quantity=10)
    to_sent(client, h, other["id"])
    step(client, h, other["id"], "receive", {"quantity": 4})
    refused = step(client, h, other["id"], "cancel")
    assert refused.status_code == 409 and "partially received" in refused.json()["detail"]
    closed = step(client, h, other["id"], "close", {"note": "rest not coming"})
    assert closed.json()["status"] == "RECEIVED" and closed.json()["quantity_received"] == 4
    assert step(client, h, other["id"], "receive", {}).status_code == 409

    # Quantity and cost only change on drafts; the expected date on any open order.
    assert client.patch(f"/purchase-orders/{other['id']}", headers=h, json={"quantity": 5}).status_code == 409
    third = draft(client, h, product)
    edited = client.patch(f"/purchase-orders/{third['id']}", headers=h, json={"quantity": 12, "unit_cost": 3, "currency": "USD"})
    assert edited.json()["quantity"] == 12 and edited.json()["unit_cost"] == 3


def test_legacy_create_and_patch_still_work(client, team):
    """POST without draft = an order already placed (SENT); PATCH RECEIVED / CANCELLED as before 3.9."""

    product = team["data"]["risky"]["id"]
    order = client.post("/purchase-orders", headers=team["admin"], json={"product_id": product, "quantity": 5}).json()
    assert order["status"] == "SENT"
    assert [o["id"] for o in client.get("/purchase-orders", headers=team["admin"], params={"status": "OPEN"}).json()] == [order["id"]]
    assert client.patch(f"/purchase-orders/{order['id']}", headers=team["admin"], json={"status": "RECEIVED"}).json()["status"] == "RECEIVED"

    # With a rule that applies, the same call waits for approval and cannot be received.
    client.post("/purchase-orders/approval-rules", headers=team["owner"], json={"min_amount": 0, "required_role": "ADMIN"})
    pending = client.post("/purchase-orders", headers=team["buyer"], json={"product_id": product, "quantity": 5}).json()
    assert pending["status"] == "PENDING_APPROVAL" and pending["approval_required_role"] == "ADMIN"
    assert client.patch(f"/purchase-orders/{pending['id']}", headers=team["buyer"], json={"status": "RECEIVED"}).status_code == 409


# ------------------------------------------------------------
# Approvals
# ------------------------------------------------------------

def test_approval_thresholds_roles_and_segregation_of_duties(client, team):
    owner, admin, admin2, buyer = team["owner"], team["admin"], team["admin2"], team["buyer"]
    product = team["data"]["safe"]["id"]

    for body in ({"min_amount": 1000, "required_role": "ADMIN"}, {"min_amount": 10000, "required_role": "OWNER"}):
        assert client.post("/purchase-orders/approval-rules", headers=owner, json=body).status_code == 201

    assert client.post("/purchase-orders/approval-rules", headers=admin, json={"min_amount": 1, "required_role": "ADMIN"}).status_code == 403
    assert len(client.get("/purchase-orders/approval-rules", headers=buyer).json()) == 2

    small = draft(client, buyer, product, quantity=10, cost=50)  # 500: below every rule
    assert step(client, buyer, small["id"], "submit").json()["status"] == "APPROVED"

    medium = draft(client, buyer, product, quantity=100, cost=50)  # 5,000: ADMIN
    submitted = step(client, buyer, medium["id"], "submit").json()
    assert submitted["status"] == "PENDING_APPROVAL" and submitted["approval_required_role"] == "ADMIN"
    assert step(client, buyer, medium["id"], "approve").status_code == 403  # BUYER never approves
    assert step(client, buyer, medium["id"], "send").status_code == 409
    approved = step(client, admin, medium["id"], "approve", {"note": "ok"}).json()
    assert approved["status"] == "APPROVED" and approved["approved_by"] is not None

    large = draft(client, buyer, product, quantity=300, cost=50)  # 15,000: OWNER
    assert step(client, buyer, large["id"], "submit").json()["approval_required_role"] == "OWNER"
    denied = step(client, admin, large["id"], "approve")
    assert denied.status_code == 403 and "owner" in denied.json()["detail"]
    assert step(client, owner, large["id"], "approve").json()["status"] == "APPROVED"

    # Segregation of duties: the creator cannot approve their own order, someone else can.
    own = draft(client, admin, product, quantity=100, cost=50)
    step(client, admin, own["id"], "submit")
    refused = step(client, admin, own["id"], "approve")
    assert refused.status_code == 403 and "segregation" in refused.json()["detail"]
    assert step(client, admin2, own["id"], "approve").json()["status"] == "APPROVED"

    # Rejecting sends it back to DRAFT; the OWNER can switch segregation off.
    again = draft(client, admin, product, quantity=100, cost=50)
    step(client, admin, again["id"], "submit")
    assert step(client, admin2, again["id"], "reject", {"note": "too much"}).json()["status"] == "DRAFT"
    assert client.put("/purchase-orders/approval-settings", headers=admin, json={"segregation_of_duties": False}).status_code == 403
    assert client.put("/purchase-orders/approval-settings", headers=owner, json={"segregation_of_duties": False}).status_code == 200
    step(client, admin, again["id"], "submit")
    assert step(client, admin, again["id"], "approve").json()["status"] == "APPROVED"

    # No cost: the strictest active rule applies.
    unknown = draft(client, buyer, product, quantity=1, cost=None)
    assert step(client, buyer, unknown["id"], "submit").json()["approval_required_role"] == "OWNER"

    # Inactive rules do not count.
    for rule in client.get("/purchase-orders/approval-rules", headers=owner).json():
        client.patch(f"/purchase-orders/approval-rules/{rule['id']}", headers=owner, json={"is_active": False})

    free = draft(client, buyer, product, quantity=300, cost=50)
    assert step(client, buyer, free["id"], "submit").json()["status"] == "APPROVED"


def test_api_keys_never_approve(client, team, monkeypatch):
    monkeypatch.setenv("API_KEY_PEPPER", PEPPER)
    client.post("/purchase-orders/approval-rules", headers=team["owner"], json={"min_amount": 0, "required_role": "ADMIN"})
    key = client.post("/api-keys", headers=team["owner"], json={"name": "erp", "scopes": ["admin"]}).json()["key"]
    order = draft(client, team["buyer"], team["data"]["safe"]["id"])
    step(client, team["buyer"], order["id"], "submit")

    for name in ("approve", "reject"):
        response = client.post(f"/purchase-orders/{order['id']}/{name}", headers={"X-API-Key": key}, json={})
        assert response.status_code == 403, response.text

    with SessionLocal() as db:
        assert db.get(PurchaseOrder, order["id"]).status == "PENDING_APPROVAL"


def test_buyer_can_purchase_but_nothing_else(client, team):
    buyer, viewer = team["buyer"], team["viewer"]
    product = team["data"]["safe"]["id"]
    order = draft(client, buyer, product)
    to_sent(client, buyer, order["id"])
    assert step(client, buyer, order["id"], "receive", {}).json()["status"] == "RECEIVED"

    assert client.post("/suppliers", headers=buyer, json={"name": "X", "lead_time": 1, "reliability": 0.9}).status_code == 403
    assert client.put("/settings", headers=buyer, json={"service_level": 0.9}).status_code == 403
    assert client.post("/users", headers=buyer, json={"email": "x@alpha.example.com", "password": PASSWORD}).status_code == 403
    assert client.post("/supplier-contacts", headers=buyer, json={"supplier_id": 1, "email": "s@sup.example.com"}).status_code == 403
    assert client.get("/products", headers=buyer).status_code == 200

    assert client.post("/purchase-orders", headers=viewer, json={"product_id": product, "quantity": 1}).status_code == 403
    assert step(client, viewer, order["id"], "cancel").status_code == 403
    assert client.post("/purchase-orders/from-recommendations", headers=viewer, json={}).status_code == 403


# ------------------------------------------------------------
# Replenishment -> drafts
# ------------------------------------------------------------

def test_from_recommendations_creates_drafts_once(client, team):
    h, risky, safe = team["buyer"], team["data"]["risky"], team["data"]["safe"]

    first = client.post("/purchase-orders/from-recommendations", headers=h, json={"product_ids": [risky["id"], safe["id"]]})
    assert first.status_code == 201, first.text
    created = first.json()["created"]
    assert [o["product_id"] for o in created] == [risky["id"]]
    assert created[0]["status"] == "DRAFT" and created[0]["supplier_id"] == team["data"]["slow"]["id"] and created[0]["quantity"] > 0
    assert {s["product_id"]: s["reason"] for s in first.json()["skipped"]}[safe["id"]] == "NOTHING_TO_ORDER"

    second = client.post("/purchase-orders/from-recommendations", headers=h, json={"product_ids": [risky["id"]]}).json()
    assert second["created"] == []
    assert second["skipped"][0]["reason"] == "OPEN_DRAFT_EXISTS" and second["skipped"][0]["purchase_order_id"] == created[0]["id"]

    everything = client.post("/purchase-orders/from-recommendations", headers=h, json={}).json()
    assert everything["created"] == []

    events = client.get(f"/purchase-orders/{created[0]['id']}/events", headers=h).json()
    assert events[0]["data"]["source"] == "replenishment"
    assert client.post("/purchase-orders/from-recommendations", headers=h, json={"product_ids": [999999]}).status_code == 404


# ------------------------------------------------------------
# Lots, PDF, email
# ------------------------------------------------------------

def test_partial_receipt_into_lots(client, team):
    h = team["admin"]
    perishable = client.post("/products", headers=h, json={
        "product_code": "ALPHA-P", "name": "Perishable", "daily_demand": 1, "price": 2, "track_lots": True,
        "shelf_life_days": 30, "supplier_id": team["data"]["fast"]["id"],
    }).json()
    order = draft(client, h, perishable["id"], quantity=50)
    to_sent(client, h, order["id"])

    assert step(client, h, order["id"], "receive", {"quantity": 20}).status_code == 422  # lot required
    assert step(client, h, order["id"], "receive", {"quantity": 20, "lot_code": "L1"}).json()["status"] == "PARTIALLY_RECEIVED"
    assert step(client, h, order["id"], "receive", {"lot_code": "L2"}).json()["status"] == "RECEIVED"
    lots = {lot["lot_code"]: lot for lot in client.get("/lots", headers=h, params={"product_id": perishable["id"]}).json()}
    assert set(lots) >= {"L1", "L2"}


class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def starttls(self, context=None):
        pass

    def login(self, user, password):
        pass

    def send_message(self, message):
        FakeSMTP.sent.append(message)


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.sent = []
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)

    for name, value in {"SMTP_HOST": "smtp.example.com", "SMTP_PORT": "2525", "SMTP_FROM": "po@example.com"}.items():
        monkeypatch.setenv(name, value)


def test_pdf_and_send_by_email(client, team, smtp):
    h = team["admin"]
    supplier = team["data"]["fast"]
    invite = client.post("/supplier-contacts", headers=h, json={"supplier_id": supplier["id"], "email": "sales@fast.example.com"})
    assert invite.status_code == 201 and invite.json()["email_sent"] is True
    order = draft(client, h, team["data"]["safe"]["id"], quantity=7, cost=12.5)

    pdf = client.get(f"/purchase-orders/{order['id']}/pdf", headers=team["viewer"])
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF-1.4") and pdf.content.rstrip().endswith(b"%%EOF")
    assert b"PURCHASE ORDER #" in pdf.content and b"ALPHA Fast" in pdf.content and b"87.50" in pdf.content

    FakeSMTP.sent = []
    step(client, h, order["id"], "submit")
    sent = step(client, h, order["id"], "send").json()
    assert sent["emailed"] == 1 and sent["warnings"] == [] and sent["order"]["status"] == "SENT"
    (message,) = FakeSMTP.sent
    assert message["Bcc"] == "sales@fast.example.com" and f"#{order['id']}" in message["Subject"]
    (attachment,) = list(message.iter_attachments())
    assert attachment.get_content_type() == "application/pdf" and attachment.get_content().startswith(b"%PDF")

    events = client.get(f"/purchase-orders/{order['id']}/events", headers=h).json()
    assert events[-1]["data"]["emailed"] == 1


def test_send_without_smtp_still_sends_with_a_warning(client, team, monkeypatch):
    monkeypatch.delenv("SMTP_HOST", raising=False)
    h = team["admin"]

    with SessionLocal() as db:  # a contact exists, but there is no SMTP
        from core import supplier_portal

        supplier_portal.invite(db, 1, None, team["data"]["fast"]["id"], "ops@fast.example.com")
        db.commit()

    order = draft(client, h, team["data"]["safe"]["id"])
    step(client, h, order["id"], "submit")
    sent = step(client, h, order["id"], "send").json()
    assert sent["order"]["status"] == "SENT" and sent["emailed"] == 0 and "SMTP" in sent["warnings"][0]


# ------------------------------------------------------------
# Simulation and supplier reliability
# ------------------------------------------------------------

def test_simulation_uses_eta_then_confirmed_then_expected(client, team, monkeypatch):
    h = team["admin"]
    product = team["data"]["risky"]["id"]
    order = draft(client, h, product, quantity=30)
    to_sent(client, h, order["id"])
    captured = []
    original = services.simulate
    monkeypatch.setattr(services, "simulate", lambda inp, *a, **k: captured.append(inp) or original(inp, *a, **k))

    def inbound():
        captured.clear()
        assert client.post("/simulate-scenario", headers=h, json={"product_id": product, "scenario_type": "baseline"}).status_code == 200
        return captured[0].inbound

    with SessionLocal() as db:
        expected = db.get(PurchaseOrder, order["id"]).expected_date

    assert inbound() == [(max((expected - today()).days, 1), 30.0)]
    step(client, h, order["id"], "confirm", {"confirmed_date": (today() + timedelta(days=15)).isoformat()})
    assert inbound() == [(15, 30.0)]
    step(client, h, order["id"], "eta", {"eta": (today() + timedelta(days=20)).isoformat()})
    assert inbound() == [(20, 30.0)]
    step(client, h, order["id"], "receive", {"quantity": 10})
    assert inbound() == [(20, 20.0)]  # only what is still open


def test_reliability_follows_on_time_receipts(client, team):
    h = team["admin"]
    supplier = team["data"]["fast"]
    product = team["data"]["safe"]["id"]

    def placed(order_days_ago, expected_in):
        body = {"product_id": product, "quantity": 5, "order_date": (today() - timedelta(days=order_days_ago)).isoformat(),
                "expected_date": (today() + timedelta(days=expected_in)).isoformat()}
        return client.post("/purchase-orders", headers=h, json=body).json()

    orders = [placed(10, 3), placed(10, 1), placed(20, -5)]  # on time, on time, late

    for i, order in enumerate(orders):
        assert step(client, h, order["id"], "receive", {}).json()["status"] == "RECEIVED"

        with SessionLocal() as db:
            row = db.get(Supplier, supplier["id"])
            assert row.reliability == (pytest.approx(0.6667) if i == 2 else 0.97)  # manual value until 3 receipts

    with SessionLocal() as db:
        assert db.get(Supplier, supplier["id"]).reliability_basis_orders == 3

    # Measured against the confirmed date when the supplier confirmed one.
    late_but_confirmed = placed(20, -5)
    step(client, h, late_but_confirmed["id"], "confirm", {"confirmed_date": (today() + timedelta(days=1)).isoformat()})
    step(client, h, late_but_confirmed["id"], "receive", {})
    assert client.get(f"/suppliers/{supplier['id']}", headers=h).json()["reliability"] == pytest.approx(0.75)


def test_proposal_with_more_quantity_needs_an_approver(client, team):
    h, buyer = team["admin"], team["buyer"]
    client.post("/purchase-orders/approval-rules", headers=team["owner"], json={"min_amount": 1000, "required_role": "ADMIN"})
    order = draft(client, buyer, team["data"]["safe"]["id"], quantity=10, cost=50)
    to_sent(client, buyer, order["id"])

    with SessionLocal() as db:
        actor = po_workflow.Actor(type="SUPPLIER", contact_id=None)
        po_workflow.propose(db, 1, order["id"], actor, proposed_quantity=Decimal(100), note="minimum lot")
        db.commit()

    assert step(client, buyer, order["id"], "proposal/accept").status_code == 403  # 5,000 needs an ADMIN
    accepted = step(client, h, order["id"], "proposal/accept").json()
    assert accepted["status"] == "CONFIRMED" and accepted["quantity"] == 100 and accepted["proposed_at"] is None
    assert step(client, h, order["id"], "proposal/reject").status_code == 409  # nothing left to reject

    with SessionLocal() as db:
        actions = [e.action for e in db.query(PurchaseOrderEvent).filter(PurchaseOrderEvent.purchase_order_id == order["id"])]
        assert actions[-2:] == ["PROPOSE", "ACCEPT_PROPOSAL"]
