"""
3.12: recommended alert rules. A self-registered company starts with them (ALERT_RULES_ON_SIGNUP, default true), and an
admin can add the missing ones later (POST /alert-rules/recommended). They are in-app only: nothing is sent anywhere.
"""

import pytest

from core import alerts
from database.models import AlertRule
from database.session import SessionLocal
from tests.conftest import PASSWORD, auth_header, register, seed_company

RECOMMENDED_TYPES = [t for _, t, _ in alerts.RECOMMENDED_RULES]


def rules(client, headers):
    return client.get("/alert-rules", headers=headers).json()


def test_a_new_company_starts_with_the_recommended_rules(client, monkeypatch):
    monkeypatch.setenv("ALERT_RULES_ON_SIGNUP", "true")
    headers = auth_header(register(client, "Fresh Co", "owner@fresh.example.com"))

    got = rules(client, headers)
    assert [r["type"] for r in got] == RECOMMENDED_TYPES
    assert {r["channel"] for r in got} == {"NONE"} and all(r["is_active"] for r in got)
    assert {r["type"]: r["threshold"] for r in got}["STOCKOUT_WITHIN_DAYS"] == 7


def test_the_first_nightly_run_raises_alerts_from_them(client, monkeypatch):
    monkeypatch.setenv("ALERT_RULES_ON_SIGNUP", "true")
    monkeypatch.setenv("JOB_API_COOLDOWN_SECONDS", "0")
    headers = auth_header(register(client, "Fresh Co", "owner@fresh.example.com"))
    seed_company(client, headers, "FRESH")

    assert client.post("/jobs/run", headers=headers, json={}).json()["status"] == "SUCCEEDED"
    assert client.get("/alerts", headers=headers).json()


def test_signup_without_rules_when_switched_off(client, company_a):
    assert rules(client, company_a) == []


def test_bad_setting_is_refused(monkeypatch):
    monkeypatch.setenv("ALERT_RULES_ON_SIGNUP", "maybe")
    with pytest.raises(RuntimeError, match="true or false"):
        alerts.recommended_rules_on_signup()


def test_admin_adds_only_the_missing_types(client, company_a):
    custom = client.post("/alert-rules", headers=company_a, json={
        "name": "Our stock-out rule", "type": "STOCKOUT_WITHIN_DAYS", "threshold": 14,
    }).json()

    added = client.post("/alert-rules/recommended", headers=company_a)
    assert added.status_code == 200
    assert [r["type"] for r in added.json()] == [t for t in RECOMMENDED_TYPES if t != "STOCKOUT_WITHIN_DAYS"]

    # The company's own rule is kept as it was, and a second call adds nothing.
    stock = [r for r in rules(client, company_a) if r["type"] == "STOCKOUT_WITHIN_DAYS"]
    assert [(r["id"], r["threshold"]) for r in stock] == [(custom["id"], 14)]
    assert client.post("/alert-rules/recommended", headers=company_a).json() == []


def test_a_switched_off_rule_is_not_added_again(client, company_a):
    client.post("/alert-rules/recommended", headers=company_a)
    spike = next(r for r in rules(client, company_a) if r["type"] == "FORECAST_SPIKE")
    assert client.patch(f"/alert-rules/{spike['id']}", headers=company_a, json={"is_active": False}).status_code == 200

    assert client.post("/alert-rules/recommended", headers=company_a).json() == []
    with SessionLocal() as db:
        kept = db.query(AlertRule).filter(AlertRule.type == "FORECAST_SPIKE").all()
    assert [(r.id, r.is_active) for r in kept] == [(spike["id"], False)]


def test_viewer_cannot_add_them(client, company_a):
    created = client.post("/users", headers=company_a, json={
        "email": "viewer@alpha.example.com", "password": PASSWORD, "role": "VIEWER",
    })
    assert created.status_code == 201, created.text
    login = client.post("/auth/login", json={"email": "viewer@alpha.example.com", "password": PASSWORD})
    viewer = {"Authorization": f"Bearer {login.json()['access_token']}"}

    assert client.post("/alert-rules/recommended", headers=viewer).status_code == 403
    assert rules(client, company_a) == []
