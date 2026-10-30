"""3.12 session security: per-account sign-in throttling, token versions, and trusted client addresses."""

from datetime import timedelta

import pytest
from starlette.requests import Request

from database.models import User
from database.session import SessionLocal, utcnow
from security import middleware, throttle
from tests.conftest import PASSWORD, auth_header, register

EMAIL = "owner@acme.example.com"
WRONG = "Wrong-password-123"  # pragma: allowlist secret


def login(client, password):
    return client.post("/auth/login", json={"email": EMAIL, "password": password})


def user_row():
    with SessionLocal() as db:
        return db.query(User).filter(User.email == EMAIL).one()


# ------------------------------------------------------------------ throttling

def test_lock_minutes_grow_and_are_capped():
    assert [throttle.lock_minutes(n) for n in range(0, 11)] == [0, 0, 0, 0, 0, 1, 2, 4, 8, 15, 15]


def test_wrong_passwords_lock_the_account_for_a_while_with_the_same_answer(client):
    register(client, "Acme", EMAIL)

    for _ in range(4):
        assert login(client, WRONG).status_code == 401
    assert user_row().locked_until is None

    fifth = login(client, WRONG)
    assert fifth.status_code == 401
    row = user_row()
    assert row.failed_login_count == 5 and row.locked_until > utcnow()

    # Even the right password is refused while locked, with the same generic answer (no account discovery),
    # and tries during the lock are not counted.
    locked = login(client, PASSWORD)
    assert locked.status_code == 401 and locked.json() == fifth.json()
    assert user_row().failed_login_count == 5


def test_lock_expires_and_a_good_sign_in_resets_the_count(client):
    register(client, "Acme", EMAIL)

    for _ in range(5):
        login(client, WRONG)

    with SessionLocal() as db:
        db.query(User).filter(User.email == EMAIL).update({User.locked_until: utcnow() - timedelta(seconds=1)})
        db.commit()

    assert login(client, PASSWORD).status_code == 200
    row = user_row()
    assert row.failed_login_count == 0 and row.locked_until is None


# ------------------------------------------------------------------ token versions

def test_password_change_ends_existing_access_tokens_at_once(client):
    tokens = register(client, "Acme", EMAIL)
    headers = auth_header(tokens)
    assert client.get("/auth/me", headers=headers).status_code == 200

    changed = client.post("/auth/change-password", headers=headers,
                          json={"current_password": PASSWORD, "new_password": "A-new-password-456"})
    assert changed.status_code == 204

    assert client.get("/auth/me", headers=headers).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401

    fresh = client.post("/auth/login", json={"email": EMAIL, "password": "A-new-password-456"}).json()
    assert client.get("/auth/me", headers=auth_header(fresh)).status_code == 200


def test_sign_out_everywhere_and_deactivation_end_access_tokens(client):
    owner = auth_header(register(client, "Acme", EMAIL))
    created = client.post("/users", headers=owner, json={"email": "jane@acme.example.com", "password": PASSWORD, "role": "ADMIN"})
    assert created.status_code == 201
    jane = auth_header(client.post("/auth/login", json={"email": "jane@acme.example.com", "password": PASSWORD}).json())

    assert client.post("/auth/logout", headers=jane).status_code == 204  # no refresh token given: every session
    assert client.get("/auth/me", headers=jane).status_code == 401

    jane = auth_header(client.post("/auth/login", json={"email": "jane@acme.example.com", "password": PASSWORD}).json())
    client.patch(f"/users/{created.json()['id']}", headers=owner, json={"is_active": False})
    assert client.get("/auth/me", headers=jane).status_code == 401


def test_tokens_from_before_versions_still_work(client):
    """Tokens issued before migration 0026 carry no 'ver': they count as version 0, so nobody is signed out."""

    import jwt

    from security.jwt import JWT_ALGORITHM, JWT_SECRET_KEY

    tokens = register(client, "Acme", EMAIL)
    payload = jwt.decode(tokens["access_token"], JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
    assert payload["ver"] == 0
    payload.pop("ver")
    legacy = jwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {legacy}"}).status_code == 200


# ------------------------------------------------------------------ client address

def _request(headers: dict, peer: str = "10.0.0.5") -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "headers": raw, "client": (peer, 1234), "method": "GET", "path": "/"})


@pytest.fixture
def secret(monkeypatch):
    value = "s" * 40
    monkeypatch.setattr(middleware, "CLIENT_IP_SECRET", value)
    monkeypatch.setattr(middleware, "TRUST_PROXY_HEADERS", False)
    return value


def test_client_ip_header_needs_the_shared_secret(secret):
    named = {middleware.CLIENT_IP_HEADER: "203.0.113.7"}
    assert middleware.client_ip(_request({**named, middleware.CLIENT_IP_SECRET_HEADER: secret})) == "203.0.113.7"
    assert middleware.client_ip(_request(named)) == "10.0.0.5"
    assert middleware.client_ip(_request({**named, middleware.CLIENT_IP_SECRET_HEADER: "s" * 39})) == "10.0.0.5"
    assert middleware.client_ip(_request({middleware.CLIENT_IP_HEADER: "not-an-ip", middleware.CLIENT_IP_SECRET_HEADER: secret})) == "10.0.0.5"


def test_forwarded_for_is_read_from_the_right(monkeypatch):
    monkeypatch.setattr(middleware, "CLIENT_IP_SECRET", "")
    monkeypatch.setattr(middleware, "TRUST_PROXY_HEADERS", True)
    spoofed = {"x-forwarded-for": "1.2.3.4, 198.51.100.9"}  # the client wrote 1.2.3.4; our proxy appended .9

    monkeypatch.setattr(middleware, "TRUSTED_PROXY_HOPS", 1)
    assert middleware.client_ip(_request(spoofed)) == "198.51.100.9"

    monkeypatch.setattr(middleware, "TRUSTED_PROXY_HOPS", 2)
    assert middleware.client_ip(_request(spoofed)) == "1.2.3.4"
    assert middleware.client_ip(_request({"x-forwarded-for": "198.51.100.9"})) == "10.0.0.5"  # fewer hops than configured

    monkeypatch.setattr(middleware, "TRUST_PROXY_HEADERS", False)
    assert middleware.client_ip(_request(spoofed)) == "10.0.0.5"


def test_memory_rate_limit_storage_is_flagged_in_production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URI", "memory://")
    assert "redis" in middleware.rate_limit_storage_warning()
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URI", "redis://cache:6379/0")
    assert middleware.rate_limit_storage_warning() is None
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URI", "memory://")
    assert middleware.rate_limit_storage_warning() is None
