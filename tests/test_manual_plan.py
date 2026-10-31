"""
Plans paid outside the payment provider (3.12): scripts/set_plan.py and core.billing.set_manual_plan. A company paying
by bank transfer is put on a plan up to a date; after it the workspace is read-only, like an expired trial.
"""

# ruff: noqa: F811  (the fixtures imported from test_billing are test arguments here)

import json
from datetime import date, timedelta

import pytest

from core import billing
from core.errors import ConflictError, NotFoundError
from database.models import AuditLog, Company
from database.session import SessionLocal, utcnow
from scripts import set_plan
from tests.conftest import auth_header, register
from tests.test_billing import (  # noqa: F401  (fixtures, used as test arguments)
    bind_paddle, company_id, expired, owner, paddle, product, subscription_of, update_subscription,
)


def in_days(days: int) -> date:
    return utcnow().date() + timedelta(days=days)


def set_plan_for(cid: int, plan="GROWTH", until=None, **kwargs):
    with SessionLocal() as db:
        return billing.set_manual_plan(db, cid, plan, until or in_days(30), **kwargs)


def test_sets_an_active_plan_until_the_end_of_the_paid_day(owner, client):
    cid = company_id(client, owner)
    until = in_days(30)
    set_plan_for(cid, "STARTER", until, seats=5)

    sub = subscription_of(cid)
    assert (sub.plan_code, sub.status, sub.provider, sub.seats) == ("STARTER", "active", "none", 5)
    assert sub.current_period_end.date() == until + timedelta(days=1) and sub.current_period_end.hour == 0

    overview = client.get("/billing", headers=owner).json()
    assert (overview["plan"]["code"], overview["status"], overview["read_only"]) == ("STARTER", "active", False)
    assert overview["plan"]["limits"]["max_users"] == 5  # paid seats raise the plan's included users
    assert client.post("/products", headers=owner, json=product("P1")).status_code == 201


def test_the_workspace_turns_read_only_after_the_paid_period(owner, client):
    cid = company_id(client, owner)
    set_plan_for(cid)
    update_subscription(cid, current_period_end=utcnow() - timedelta(minutes=1))

    overview = client.get("/billing", headers=owner).json()
    assert (overview["status"], overview["read_only"]) == ("expired", True)
    refused = client.post("/products", headers=owner, json=product("P1"))
    assert refused.status_code == 402 and "read-only" in refused.json()["detail"]


def test_extending_an_expired_trial_or_plan_lifts_read_only(expired, client):
    assert client.post("/products", headers=expired, json=product("P2")).status_code == 402

    set_plan_for(company_id(client, expired))
    assert client.post("/products", headers=expired, json=product("P2")).status_code == 201


def test_rows_without_an_end_date_never_expire(owner, client):
    # The internal UNLIMITED plan (billing switched on later) is active with no period end.
    update_subscription(company_id(client, owner), plan_code="UNLIMITED", status="active", trial_ends_at=None)
    assert client.get("/billing", headers=owner).json()["read_only"] is False


def test_every_change_is_audited(owner, client):
    cid = company_id(client, owner)
    set_plan_for(cid, "GROWTH", in_days(10), note="Invoice 2026-014, paid")

    with SessionLocal() as db:
        entry = db.query(AuditLog).filter(AuditLog.action == billing.MANUAL_PLAN_ACTION).one()

    details = json.loads(entry.details)
    assert (entry.company_id, entry.user_id, entry.method) == (cid, None, "CLI")
    assert details["before"]["status"] == "trialing" and details["after"]["plan"] == "GROWTH"
    assert details["note"] == "Invoice 2026-014, paid"


def test_refused_while_a_provider_subscription_is_running(owner, client, monkeypatch):
    cid = bind_paddle(client, owner, monkeypatch)

    with pytest.raises(ConflictError, match="running paddle subscription"):
        set_plan_for(cid)

    assert subscription_of(cid).provider == "paddle"


def test_replaces_an_ended_provider_subscription(owner, client, monkeypatch):
    cid = bind_paddle(client, owner, monkeypatch)
    update_subscription(cid, status="canceled", current_period_end=utcnow() - timedelta(days=1))

    set_plan_for(cid)
    sub = subscription_of(cid)
    assert (sub.provider, sub.provider_subscription_id, sub.status) == ("none", None, "active")


@pytest.mark.parametrize("plan, until, seats, error, message", [
    ("NOPE", None, None, NotFoundError, "Unknown plan"),
    ("UNLIMITED", None, None, NotFoundError, "Unknown plan"),  # internal, never sold
    ("GROWTH", -1, None, ConflictError, "today or later"),
    ("GROWTH", None, 0, ConflictError, "at least 1"),
])
def test_bad_input_changes_nothing(owner, client, plan, until, seats, error, message):
    cid = company_id(client, owner)

    with pytest.raises(error, match=message):
        set_plan_for(cid, plan, in_days(until) if until is not None else None, seats=seats)

    assert subscription_of(cid).status == "trialing"


def test_today_is_still_a_paid_day(owner, client):
    set_plan_for(company_id(client, owner), until=in_days(0))
    assert client.get("/billing", headers=owner).json()["read_only"] is False


def test_unknown_company(paddle, client):
    with SessionLocal() as db, pytest.raises(NotFoundError):
        billing.set_manual_plan(db, 999999, "GROWTH", in_days(30))


def test_refused_when_billing_is_off(client, company_a):
    cid = company_id(client, company_a)

    with pytest.raises(ConflictError, match="not enabled"):
        set_plan_for(cid)


def test_find_company_by_id_or_exact_name(owner, client):
    cid = company_id(client, owner)

    with SessionLocal() as db:
        assert billing.find_company(db, str(cid)).id == cid
        assert billing.find_company(db, " Paying Co ").id == cid
        with pytest.raises(NotFoundError):
            billing.find_company(db, "paying")


# ------------------------------------------------------------
# The command
# ------------------------------------------------------------

def test_script_sets_and_shows_a_plan(owner, client, capsys):
    cid = company_id(client, owner)
    until = in_days(45)

    assert set_plan.main(["--company", "Paying Co", "--plan", "growth", "--until", until.isoformat(), "--note", "INV-1"]) == 0
    out = capsys.readouterr().out
    assert "Plan set." in out and "Growth (GROWTH)" in out and "Status:   active" in out
    assert f"Paid until:  {until + timedelta(days=1):%Y-%m-%d}" in out
    assert subscription_of(cid).plan_code == "GROWTH"

    assert set_plan.main(["--company", str(cid), "--show"]) == 0
    assert "Billed by:   this installation (manual)" in capsys.readouterr().out


def test_script_reports_errors_without_changing_anything(owner, client, capsys):
    assert set_plan.main(["--company", "No Such Co", "--plan", "GROWTH", "--until", in_days(5).isoformat()]) == 1
    assert "Nothing changed: No company" in capsys.readouterr().out

    with pytest.raises(SystemExit):
        set_plan.main(["--company", "Paying Co", "--plan", "GROWTH"])  # --until missing

    assert subscription_of(company_id(client, owner)).status == "trialing"


def test_other_companies_are_untouched(owner, client):
    other = auth_header(register(client, "Other Co", "owner@other.example.com"))
    set_plan_for(company_id(client, owner), "ENTERPRISE")

    assert subscription_of(company_id(client, other)).plan_code != "ENTERPRISE"
    with SessionLocal() as db:
        assert db.query(Company).count() == 2
