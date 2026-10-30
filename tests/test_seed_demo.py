"""scripts/seed_demo.py builds a demo company that passes every database constraint, and is safe to re-run."""

import sys

from database.models import Company, PurchaseOrder
from database.session import SessionLocal
from scripts import seed_demo
from tests.conftest import PASSWORD


def run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["seed_demo.py", *args])
    return seed_demo.main()


def test_seed_creates_a_valid_demo_company_and_is_idempotent(monkeypatch, client):
    assert run(monkeypatch, "--password", PASSWORD) == 0

    with SessionLocal() as db:
        company = db.query(Company).filter(Company.name == seed_demo.COMPANY).one()
        statuses = {po.status for po in db.query(PurchaseOrder).filter(PurchaseOrder.company_id == company.id)}

    # Open orders use the 3.9 workflow status (the old "OPEN" violates ck_purchase_orders_status).
    assert statuses == {"SENT"}

    # The demo owner can sign in and sees the open orders.
    login = client.post("/auth/login", json={"email": seed_demo.EMAIL, "password": PASSWORD})
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert len(client.get("/purchase-orders", headers=headers, params={"status": "OPEN"}).json()) == 3

    # Re-running changes nothing.
    assert run(monkeypatch, "--password", PASSWORD) == 0
    with SessionLocal() as db:
        assert db.query(Company).filter(Company.name == seed_demo.COMPANY).count() == 1
