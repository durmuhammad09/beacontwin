"""
Supplier portal (3.9): invitations (single use, expiry), sign-in with lockout, token separation (a user token or
an API key never opens /portal; a supplier token never opens a company endpoint - every route is tried), strict
isolation (own supplier, own company, placed orders only; field-level exposure), immediate revocation on
deactivation, refresh rotation, and the confirm / propose / ETA flows with the company's accept / reject.
"""

import re
from datetime import timedelta

import pytest
from fastapi.routing import APIRoute

from core import notify
from database.models import PurchaseOrderEvent, SupplierContact
from database.session import SessionLocal, utcnow
from tests.conftest import seed_company


PORTAL_PASSWORD = "Supplier-Pass-123"
ORDER_FIELDS = {
    "id", "status", "product_code", "product_name", "supplier_sku", "unit", "quantity", "quantity_received",
    "unit_cost", "currency", "order_date", "expected_date", "sent_at", "confirmed_date", "confirmed_quantity",
    "supplier_eta", "proposed_date", "proposed_quantity", "proposal_note", "received_at", "delivery_location",
    "delivery_city", "delivery_country",
}


def today():
    return utcnow().date()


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


@pytest.fixture(autouse=True)
def smtp(monkeypatch):
    FakeSMTP.sent = []
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)

    for name, value in {"SMTP_HOST": "smtp.example.com", "SMTP_PORT": "2525", "SMTP_FROM": "po@example.com"}.items():
        monkeypatch.setenv(name, value)


def invite(client, headers, supplier_id, email):
    FakeSMTP.sent = []
    response = client.post("/supplier-contacts", headers=headers, json={"supplier_id": supplier_id, "email": email, "name": "Sam"})
    assert response.status_code == 201, response.text
    (message,) = FakeSMTP.sent
    return response.json()["contact"], re.search(r"invite=([A-Za-z0-9_-]+)", message.get_content()).group(1)


def accept(client, token, password=PORTAL_PASSWORD):
    return client.post("/portal/auth/accept-invite", json={"token": token, "password": password})


def bearer(tokens):
    return {"Authorization": f"Bearer {tokens['access_token']}"}


def place(client, headers, product_id, draft=False, quantity=10):
    body = {"product_id": product_id, "quantity": quantity, "unit_cost": 4, "currency": "USD", "draft": draft}
    response = client.post("/purchase-orders", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def world(client, company_a, company_b):
    a = seed_company(client, company_a, "ALPHA")
    b = seed_company(client, company_b, "BETA")
    contact, token = invite(client, company_a, a["fast"]["id"], "rep@fast.example.com")
    tokens = accept(client, token).json()
    orders = {
        "sent": place(client, company_a, a["safe"]["id"]),  # fast's product: SENT
        "draft": place(client, company_a, a["safe"]["id"], draft=True),
        "slow": place(client, company_a, a["risky"]["id"]),  # another supplier's order
        "beta": place(client, company_b, b["safe"]["id"]),  # another company's order
    }
    pending = place(client, company_a, a["safe"]["id"], draft=True)
    client.post("/purchase-orders/approval-rules", headers=company_a, json={"min_amount": 0, "required_role": "ADMIN"})
    client.post(f"/purchase-orders/{pending['id']}/submit", headers=company_a, json={})
    orders["pending"] = pending
    return {"a": a, "b": b, "contact": contact, "tokens": tokens, "h": bearer(tokens), "orders": orders}


# ------------------------------------------------------------
# Invitations and sign-in
# ------------------------------------------------------------

def test_invitation_is_single_use_and_expires(client, company_a):
    a = seed_company(client, company_a, "ALPHA")
    contact, token = invite(client, company_a, a["fast"]["id"], "Rep@Fast.example.com")
    assert contact["email"] == "rep@fast.example.com" and contact["accepted_at"] is None

    with SessionLocal() as db:  # only the hash is stored
        row = db.get(SupplierContact, contact["id"])
        assert row.invite_token_hash and token not in row.invite_token_hash and row.password_hash is None

    assert accept(client, token, "short").status_code == 422
    first = accept(client, token)
    assert first.status_code == 200 and first.json()["contact"]["supplier_name"] == "ALPHA Fast"
    assert accept(client, token).status_code == 401  # single use

    duplicate = client.post("/supplier-contacts", headers=company_a, json={"supplier_id": a["fast"]["id"], "email": "rep@fast.example.com"})
    assert duplicate.status_code == 409

    FakeSMTP.sent = []
    resent = client.post(f"/supplier-contacts/{contact['id']}/resend", headers=company_a)
    assert resent.status_code == 200 and resent.json()["email_sent"]
    new_token = re.search(r"invite=([A-Za-z0-9_-]+)", FakeSMTP.sent[0].get_content()).group(1)

    with SessionLocal() as db:
        db.get(SupplierContact, contact["id"]).invite_expires_at = utcnow() - timedelta(minutes=1)
        db.commit()

    assert accept(client, new_token).status_code == 401  # expired


def test_invite_without_smtp_warns_and_unknown_supplier_is_404(client, company_a, company_b, monkeypatch):
    a = seed_company(client, company_a, "ALPHA")
    b = seed_company(client, company_b, "BETA")
    monkeypatch.delenv("SMTP_HOST")
    response = client.post("/supplier-contacts", headers=company_a, json={"supplier_id": a["fast"]["id"], "email": "x@fast.example.com"})
    assert response.status_code == 201 and response.json()["email_sent"] is False and "SMTP" in response.json()["warning"]
    assert "invite=" not in response.text and "token" not in response.text  # the link is never returned
    assert client.post("/supplier-contacts", headers=company_a, json={"supplier_id": b["fast"]["id"], "email": "y@x.example.com"}).status_code == 404


def test_login_lockout_and_refresh_rotation(client, world):
    email = "rep@fast.example.com"

    for _ in range(5):
        assert client.post("/portal/auth/login", json={"email": email, "password": "Wrong-pass-1"}).status_code == 401

    locked = client.post("/portal/auth/login", json={"email": email, "password": PORTAL_PASSWORD})
    assert locked.status_code == 401 and locked.json()["detail"] == "Invalid email or password."

    with SessionLocal() as db:
        db.query(SupplierContact).update({SupplierContact.locked_until: utcnow() - timedelta(seconds=1)})
        db.commit()

    tokens = client.post("/portal/auth/login", json={"email": email, "password": PORTAL_PASSWORD}).json()
    rotated = client.post("/portal/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert rotated.status_code == 200
    # Reusing the rotated token ends every session.
    assert client.post("/portal/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401
    assert client.get("/portal/me", headers=bearer(rotated.json())).status_code == 401


def test_portal_lock_is_a_growing_delay_that_tries_cannot_extend(client, world):
    """Knowing a contact's email must not be enough to keep them locked out indefinitely."""

    email = "rep@fast.example.com"

    for _ in range(5):
        client.post("/portal/auth/login", json={"email": email, "password": "Wrong-pass-1"})

    with SessionLocal() as db:
        contact = db.query(SupplierContact).filter(SupplierContact.email == email).one()
        first_lock, failures = contact.locked_until, contact.failed_logins

    assert failures == 5 and first_lock is not None and first_lock <= utcnow() + timedelta(minutes=1, seconds=5)

    for _ in range(10):  # an attacker keeps trying during the lock
        client.post("/portal/auth/login", json={"email": email, "password": "Wrong-pass-1"})

    with SessionLocal() as db:
        contact = db.query(SupplierContact).filter(SupplierContact.email == email).one()
        assert contact.locked_until == first_lock and contact.failed_logins == 5


def test_same_email_at_two_customers_chooses_the_account(client, world, company_b):
    _, token = invite(client, company_b, world["b"]["fast"]["id"], "rep@fast.example.com")
    accept(client, token)
    choice = client.post("/portal/auth/login", json={"email": "rep@fast.example.com", "password": PORTAL_PASSWORD})
    assert choice.status_code == 409 and {a["customer"] for a in choice.json()["accounts"]} == {"Alpha Traders", "Beta Imports"}
    beta = next(a for a in choice.json()["accounts"] if a["customer"] == "Beta Imports")
    tokens = client.post("/portal/auth/login", json={"email": "rep@fast.example.com", "password": PORTAL_PASSWORD, "account_id": beta["account_id"]})
    assert tokens.status_code == 200
    ids = {o["id"] for o in client.get("/portal/purchase-orders", headers=bearer(tokens.json())).json()}
    assert ids == {world["orders"]["beta"]["id"]}  # BETA-001 is supplied by BETA Fast: that account's only order


# ------------------------------------------------------------
# Token separation
# ------------------------------------------------------------

def test_user_tokens_and_api_keys_are_refused_on_the_portal(client, world, company_a, monkeypatch):
    monkeypatch.setenv("API_KEY_PEPPER", "test-pepper-0123456789-0123456789-abcdef")
    key = client.post("/api-keys", headers=company_a, json={"name": "k", "scopes": ["admin"]}).json()["key"]

    for headers in (company_a, {"X-API-Key": key}, {**world["h"], "X-API-Key": key}, {}):
        assert client.get("/portal/purchase-orders", headers=headers).status_code == 401
        assert client.get("/portal/me", headers=headers).status_code == 401

    # The refresh token is not an access token.
    assert client.get("/portal/me", headers={"Authorization": f"Bearer {world['tokens']['refresh_token']}"}).status_code == 401


def _company_routes():
    from main import app
    from tests.test_roles import PUBLIC, _api_routes

    for route in _api_routes(app.routes):
        if not isinstance(route, APIRoute) or route.path.startswith("/portal"):
            continue

        for method in sorted(route.methods):
            if (method, route.path) not in PUBLIC:
                yield method, route.path


def test_a_supplier_token_opens_no_company_endpoint(client, world):
    checked = 0

    for method, path in _company_routes():
        response = client.request(method, re.sub(r"\{[^}]+\}", "1", path), headers=world["h"], json={})
        assert response.status_code == 401, f"{method} {path} -> {response.status_code}"
        checked += 1

    assert checked > 100
    assert client.get("/v1/products", headers=world["h"]).status_code == 401


# ------------------------------------------------------------
# Isolation and exposure
# ------------------------------------------------------------

def test_contact_sees_only_own_suppliers_placed_orders(client, world):
    h, orders = world["h"], world["orders"]
    listed = client.get("/portal/purchase-orders", headers=h).json()
    assert [o["id"] for o in listed] == [orders["sent"]["id"]]
    assert set(listed[0]) == ORDER_FIELDS
    assert "ALPHA-002" not in str(listed) and "BETA" not in str(listed)

    for key in ("draft", "pending", "slow", "beta"):
        oid = orders[key]["id"]
        assert client.get(f"/portal/purchase-orders/{oid}", headers=h).status_code == 404, key
        assert client.get(f"/portal/purchase-orders/{oid}/pdf", headers=h).status_code == 404, key
        confirm = client.post(f"/portal/purchase-orders/{oid}/confirm", headers=h, json={"confirmed_date": today().isoformat()})
        assert confirm.status_code == 404, key
        assert client.post(f"/portal/purchase-orders/{oid}/eta", headers=h, json={"eta": today().isoformat()}).status_code == 404

    assert client.get("/portal/purchase-orders", headers=h, params={"status": "DRAFT"}).status_code == 422
    pdf = client.get(f"/portal/purchase-orders/{orders['sent']['id']}/pdf", headers=h)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    me = client.get("/portal/me", headers=h).json()
    assert set(me) == {"id", "email", "name", "supplier_id", "supplier_name", "company_name"}


def test_deactivation_revokes_immediately(client, world, company_a):
    h = world["h"]
    assert client.get("/portal/me", headers=h).status_code == 200
    response = client.patch(f"/supplier-contacts/{world['contact']['id']}", headers=company_a, json={"is_active": False})
    assert response.status_code == 200 and response.json()["deactivated_at"]
    assert client.get("/portal/me", headers=h).status_code == 401
    assert client.post("/portal/auth/refresh", json={"refresh_token": world["tokens"]["refresh_token"]}).status_code == 401
    assert client.post("/portal/auth/login", json={"email": "rep@fast.example.com", "password": PORTAL_PASSWORD}).status_code == 401

    # Reactivated: signs in again; erased: gone, history kept.
    client.patch(f"/supplier-contacts/{world['contact']['id']}", headers=company_a, json={"is_active": True})
    assert client.post("/portal/auth/login", json={"email": "rep@fast.example.com", "password": PORTAL_PASSWORD}).status_code == 200
    assert client.delete(f"/supplier-contacts/{world['contact']['id']}", headers=company_a).status_code == 204
    assert client.get("/supplier-contacts", headers=company_a).json() == []


# ------------------------------------------------------------
# Supplier updates
# ------------------------------------------------------------

def test_confirm_propose_eta_and_company_decisions(client, world, company_a):
    h, oid = world["h"], world["orders"]["sent"]["id"]
    day = (today() + timedelta(days=6)).isoformat()

    assert client.post(f"/portal/purchase-orders/{oid}/confirm", headers=h, json={"confirmed_date": day, "confirmed_quantity": 8}).status_code == 422
    confirmed = client.post(f"/portal/purchase-orders/{oid}/confirm", headers=h, json={"confirmed_date": day, "note": "ok"}).json()
    assert confirmed["status"] == "CONFIRMED" and confirmed["confirmed_date"] == day and confirmed["confirmed_quantity"] == 10

    later = (today() + timedelta(days=9)).isoformat()
    proposed = client.post(f"/portal/purchase-orders/{oid}/propose", headers=h, json={"proposed_date": later, "proposed_quantity": 8, "note": "short"}).json()
    assert proposed["proposed_quantity"] == 8 and proposed["status"] == "CONFIRMED"
    assert client.post(f"/portal/purchase-orders/{oid}/propose", headers=h, json={}).status_code == 422

    accepted = client.post(f"/purchase-orders/{oid}/proposal/accept", headers=company_a, json={}).json()
    assert accepted["quantity"] == 8 and accepted["confirmed_date"] == later and accepted["proposed_at"] is None

    client.post(f"/portal/purchase-orders/{oid}/propose", headers=h, json={"proposed_date": later})
    rejected = client.post(f"/purchase-orders/{oid}/proposal/reject", headers=company_a, json={"note": "no"}).json()
    assert rejected["proposed_date"] is None and rejected["quantity"] == 8

    eta = (today() + timedelta(days=11)).isoformat()
    shipped = client.post(f"/portal/purchase-orders/{oid}/eta", headers=h, json={"eta": eta, "note": "on the boat"}).json()
    assert shipped["supplier_eta"] == eta
    assert client.get(f"/purchase-orders/{oid}", headers=company_a).json()["arrival_date"] == eta

    events = client.get(f"/purchase-orders/{oid}/events", headers=company_a).json()
    supplier_events = [e for e in events if e["actor_type"] == "SUPPLIER"]
    assert [e["action"] for e in supplier_events] == ["CONFIRM", "PROPOSE", "PROPOSE", "ETA"]
    assert {e["actor_contact_id"] for e in supplier_events} == {world["contact"]["id"]}

    with SessionLocal() as db:
        assert db.query(PurchaseOrderEvent).filter(PurchaseOrderEvent.actor_type == "SUPPLIER", PurchaseOrderEvent.actor_user_id.isnot(None)).count() == 0

    # Received orders stay visible but cannot be changed.
    client.post(f"/purchase-orders/{oid}/receive", headers=company_a, json={})
    assert client.post(f"/portal/purchase-orders/{oid}/eta", headers=h, json={"eta": eta}).status_code == 409
    assert client.get(f"/portal/purchase-orders/{oid}", headers=h).json()["status"] == "RECEIVED"
