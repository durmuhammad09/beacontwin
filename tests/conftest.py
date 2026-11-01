"""
Test fixtures.

Tests run against a temporary SQLite database. Environment variables
are set BEFORE any application module is imported, and load_dotenv()
never overrides variables that are already set.
"""

import os
import re
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_db_file = Path(tempfile.gettempdir()) / f"scdt_test_{os.getpid()}.db"

os.environ["DATABASE_URL"] = f"sqlite:///{_db_file.as_posix()}"
os.environ["JWT_SECRET_KEY"] = "test-secret-key-that-is-long-enough-for-hs256-0123456789"
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["AI_PROVIDER"] = "none"
os.environ["ALLOW_REGISTRATION"] = "true"
# 3.12: register() below signs straight in; tests/test_email_verification.py turns verification on per test.
os.environ["REQUIRE_EMAIL_VERIFICATION"] = "false"
# 3.12: tests set up the alert rules they need; tests/test_recommended_alert_rules.py turns the defaults on.
os.environ["ALERT_RULES_ON_SIGNUP"] = "false"


from fastapi.testclient import TestClient  # noqa: E402
from starlette import testclient as starlette_testclient  # noqa: E402

from database.models import Base  # noqa: E402
from database.session import engine  # noqa: E402
from main import app  # noqa: E402


PASSWORD = "Str0ngPassword!"


@pytest.fixture(autouse=True)
def fresh_database():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield


# The API sends money and quantities as exact decimal strings ("12.5000",
# FX rates with 10 places, UoM factors with 6). For test assertions,
# response.json() turns those back into Decimal, which compares equal to
# plain numbers (Decimal("5.0000") == 5). Tests that check the wire format
# read response.text instead.
_DECIMAL_STRING = re.compile(r"^-?\d+\.\d{4,10}$")


def _with_decimals(value):
    if isinstance(value, str) and _DECIMAL_STRING.match(value):
        return Decimal(value)

    if isinstance(value, list):
        return [_with_decimals(v) for v in value]

    if isinstance(value, dict):
        return {k: _with_decimals(v) for k, v in value.items()}

    return value


@pytest.fixture
def client(monkeypatch):
    # Patch the Response class the test client really returns: Starlette 1.x builds it on httpx2, older versions on httpx.
    response_class = starlette_testclient.httpx.Response
    original_json = response_class.json
    monkeypatch.setattr(response_class, "json", lambda self, **kw: _with_decimals(original_json(self, **kw)))

    with TestClient(app) as test_client:
        yield test_client


def register(client, company: str, email: str) -> dict:
    response = client.post(
        "/auth/register",
        json={"company_name": company, "email": email, "password": PASSWORD, "accept_terms": True},
    )
    assert response.status_code == 201, response.text
    return response.json()


def auth_header(tokens: dict) -> dict:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


@pytest.fixture
def company_a(client):
    return auth_header(register(client, "Alpha Traders", "owner@alpha.example.com"))


@pytest.fixture
def company_b(client):
    return auth_header(register(client, "Beta Imports", "owner@beta.example.com"))


def seed_company(client, headers: dict, prefix: str) -> dict:
    """
    Create two suppliers and two products for a company.
    """

    fast = client.post(
        "/suppliers",
        headers=headers,
        json={"name": f"{prefix} Fast", "location": "Karachi", "lead_time": 3, "reliability": 0.97},
    ).json()

    slow = client.post(
        "/suppliers",
        headers=headers,
        json={"name": f"{prefix} Slow", "location": "Lahore", "lead_time": 10, "reliability": 0.85},
    ).json()

    safe = client.post(
        "/products",
        headers=headers,
        json={
            "product_code": f"{prefix}-001",
            "name": f"{prefix} Widget",
            "inventory": 1000,
            "daily_demand": 20,
            "price": 10,
            "supplier_id": fast["id"],
        },
    ).json()

    risky = client.post(
        "/products",
        headers=headers,
        json={
            "product_code": f"{prefix}-002",
            "name": f"{prefix} Gadget",
            "inventory": 50,
            "daily_demand": 25,
            "price": 40,
            "supplier_id": slow["id"],
        },
    ).json()

    return {"fast": fast, "slow": slow, "safe": safe, "risky": risky}
