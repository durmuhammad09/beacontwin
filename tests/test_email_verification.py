"""Email verification on self sign-up (3.12, core/email_verification.py, migration 0027)."""

import re
from datetime import timedelta

import pytest

from core import email_verification, notify
from database.models import AuditLog, Company, CompanySettings, Location, User
from database.session import SessionLocal, utcnow
from security.jwt import create_access_token
from tests.conftest import PASSWORD, auth_header, register


ALPHA = {"company_name": "Alpha Traders", "email": "Owner@Alpha.example.com", "password": PASSWORD, "accept_terms": True}
BETA = {"company_name": "Beta Imports", "email": "owner@beta.example.com", "password": PASSWORD, "accept_terms": True}


@pytest.fixture
def outbox(monkeypatch):
    """Verification on, SMTP "configured", emails captured instead of sent."""

    monkeypatch.setenv("REQUIRE_EMAIL_VERIFICATION", "true")
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setenv("SMTP_FROM", "noreply@beacontwin.test")
    monkeypatch.setenv("WEB_APP_URL", "https://app.beacontwin.test/")
    sent = []
    monkeypatch.setattr(notify, "send_email", lambda recipients, message, attachments=(): sent.append((list(recipients), message)))
    return sent


def token_of(message: notify.Message) -> str:
    match = re.search(r"https://app\.beacontwin\.test/verify-email\?token=([A-Za-z0-9_-]+)", message.text())
    assert match, message.text()
    return match.group(1)


def user_row(email: str) -> User:
    with SessionLocal() as db:
        return db.query(User).filter(User.email == email).one()


def login(client, email: str, password: str = PASSWORD):
    return client.post("/auth/login", json={"email": email, "password": password})


def sign_up(client, outbox, payload=ALPHA) -> str:
    response = client.post("/auth/register", json=payload)
    assert response.status_code == 202, response.text
    return token_of(outbox[-1][1])


# ------------------------------------------------------------
# Sign-up
# ------------------------------------------------------------

def test_sign_up_emails_a_link_and_returns_no_tokens(client, outbox):
    response = client.post("/auth/register", json=ALPHA)

    assert response.status_code == 202
    assert response.json() == {"verification_required": True, "email": "owner@alpha.example.com"}
    assert "access_token" not in response.text

    assert len(outbox) == 1
    recipients, message = outbox[0]
    assert recipients == ["owner@alpha.example.com"]
    assert "BeaconTwin" in message.subject and "Alpha Traders" in message.text()
    token = token_of(message)
    assert len(token) >= 40

    user = user_row("owner@alpha.example.com")
    assert user.email_verified_at is None and user.role == "OWNER"
    assert user.email_verification_sent_at is not None
    # Only the hash is stored.
    assert user.email_verification_token_hash == email_verification._hash(token) != token

    with SessionLocal() as db:
        actions = [a for (a,) in db.query(AuditLog.action).filter(AuditLog.company_id == user.company_id)]
        assert "EMAIL_VERIFICATION_SENT" in actions
        assert token not in str(db.query(AuditLog.details).all())


def test_sign_up_without_smtp_is_refused_and_creates_nothing(client, outbox, monkeypatch):
    monkeypatch.delenv("SMTP_HOST")

    response = client.post("/auth/register", json=ALPHA)

    assert response.status_code == 503
    assert "temporarily unavailable" in response.json()["detail"]
    assert outbox == []

    with SessionLocal() as db:
        assert db.query(Company).count() == 0 and db.query(User).count() == 0


def test_verification_off_signs_straight_in(client, monkeypatch):
    monkeypatch.setenv("REQUIRE_EMAIL_VERIFICATION", "false")

    tokens = register(client, "Alpha Traders", "owner@alpha.example.com")

    assert client.get("/auth/me", headers=auth_header(tokens)).status_code == 200
    assert user_row("owner@alpha.example.com").email_verified_at is not None


def test_a_failed_delivery_still_answers_202_and_the_owner_can_resend(client, outbox, monkeypatch):
    def broken(recipients, message, attachments=()):
        raise notify.DeliveryError("SMTPServerDisconnected")

    monkeypatch.setattr(notify, "send_email", broken)

    assert client.post("/auth/register", json=ALPHA).status_code == 202
    assert user_row("owner@alpha.example.com").email_verified_at is None


# ------------------------------------------------------------
# Sign-in before / after
# ------------------------------------------------------------

def test_sign_in_is_refused_until_verified_but_only_after_the_right_password(client, outbox):
    sign_up(client, outbox)

    wrong = login(client, "owner@alpha.example.com", "Wr0ngPassword!")
    assert wrong.status_code == 401
    assert wrong.json() == {"detail": "Invalid email or password."}
    assert user_row("owner@alpha.example.com").failed_login_count == 1

    right = login(client, "owner@alpha.example.com")
    assert right.status_code == 403
    assert right.json()["code"] == "email_unverified"
    assert "access_token" not in right.text

    user = user_row("owner@alpha.example.com")
    assert user.failed_login_count == 0 and user.last_login_at is None


def test_the_link_signs_in_once(client, outbox):
    token = sign_up(client, outbox)

    response = client.post("/auth/verify-email", json={"token": token})

    assert response.status_code == 200, response.text
    tokens = response.json()
    assert tokens["user"]["email"] == "owner@alpha.example.com" and tokens["user"]["role"] == "OWNER"
    assert client.get("/auth/me", headers=auth_header(tokens)).status_code == 200

    user = user_row("owner@alpha.example.com")
    assert user.email_verified_at is not None and user.last_login_at is not None
    assert user.email_verification_token_hash is None and user.email_verification_sent_at is None

    # Single use.
    again = client.post("/auth/verify-email", json={"token": token})
    assert again.status_code == 400
    assert "invalid or has expired" in again.json()["detail"]

    assert login(client, "owner@alpha.example.com").status_code == 200

    with SessionLocal() as db:
        assert db.query(AuditLog).filter(AuditLog.action == "EMAIL_VERIFIED", AuditLog.user_id == user.id).count() == 1


def test_expired_and_unknown_links_are_refused_with_one_message(client, outbox):
    token = sign_up(client, outbox)

    with SessionLocal() as db:
        user = db.query(User).one()
        user.email_verification_sent_at = utcnow() - timedelta(hours=email_verification.token_hours(), seconds=1)
        db.commit()

    expired = client.post("/auth/verify-email", json={"token": token})
    unknown = client.post("/auth/verify-email", json={"token": "x" * 43})

    assert expired.status_code == unknown.status_code == 400
    assert expired.json() == unknown.json()
    assert user_row("owner@alpha.example.com").email_verified_at is None
    assert client.post("/auth/verify-email", json={"token": "short"}).status_code == 422


def test_a_deactivated_user_cannot_verify(client, outbox):
    token = sign_up(client, outbox)

    with SessionLocal() as db:
        db.query(User).update({User.is_active: False})
        db.commit()

    assert client.post("/auth/verify-email", json={"token": token}).status_code == 400


# ------------------------------------------------------------
# Resend
# ------------------------------------------------------------

def test_resend_answers_the_same_for_every_address(client, outbox, monkeypatch):
    sign_up(client, outbox)
    monkeypatch.setenv("REQUIRE_EMAIL_VERIFICATION", "false")
    register(client, "Gamma Goods", "owner@gamma.example.com")  # verified
    outbox.clear()

    answers = [
        client.post("/auth/resend-verification", json={"email": email})
        for email in ("owner@alpha.example.com", "owner@gamma.example.com", "nobody@nowhere.example.com")
    ]

    assert {a.status_code for a in answers} == {202}
    assert [set(a.json()) for a in answers] == [{"verification_required", "email"}] * 3
    assert all(a.json()["verification_required"] is True for a in answers)
    # The cooldown (sign-up was seconds ago) keeps even the pending account from getting a second email.
    assert outbox == []


def test_resend_after_the_cooldown_replaces_the_link(client, outbox):
    first = sign_up(client, outbox)

    # Within the cooldown: nothing sent, the first link still works later.
    client.post("/auth/resend-verification", json={"email": "OWNER@alpha.example.com"})
    assert len(outbox) == 1

    with SessionLocal() as db:
        user = db.query(User).one()
        user.email_verification_sent_at = utcnow() - timedelta(seconds=email_verification.RESEND_COOLDOWN_SECONDS + 1)
        db.commit()

    assert client.post("/auth/resend-verification", json={"email": "owner@alpha.example.com"}).status_code == 202
    assert len(outbox) == 2
    second = token_of(outbox[-1][1])
    assert second != first

    assert client.post("/auth/verify-email", json={"token": first}).status_code == 400
    assert client.post("/auth/verify-email", json={"token": second}).status_code == 200


def test_resend_ignores_sso_only_accounts(client, outbox):
    sign_up(client, outbox)

    with SessionLocal() as db:
        db.query(User).update({User.password_hash: "!sso-only", User.email_verification_sent_at: None})
        db.commit()

    client.post("/auth/resend-verification", json={"email": "owner@alpha.example.com"})
    assert len(outbox) == 1


# ------------------------------------------------------------
# Other users are verified at creation; tokens never reach unverified users
# ------------------------------------------------------------

def test_users_created_any_other_way_are_verified(client, outbox):
    token = sign_up(client, outbox)
    owner = auth_header(client.post("/auth/verify-email", json={"token": token}).json())

    created = client.post("/users", headers=owner, json={"email": "admin@alpha.example.com", "password": PASSWORD, "role": "ADMIN"})
    assert created.status_code == 201, created.text
    assert user_row("admin@alpha.example.com").email_verified_at is not None
    assert login(client, "admin@alpha.example.com").status_code == 200

    # The column default: SSO / SCIM / scripts create users without naming it.
    with SessionLocal() as db:
        user = User(company_id=user_row("admin@alpha.example.com").company_id, email="jit@alpha.example.com",
                    password_hash="!sso", role="VIEWER")
        db.add(user)
        db.commit()
        assert user.email_verified_at is not None


def test_an_access_token_of_an_unverified_user_is_refused(client, outbox):
    sign_up(client, outbox)
    user = user_row("owner@alpha.example.com")
    forged = create_access_token(user.id, user.company_id, user.role, 0)

    assert client.get("/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401

    from core.errors import AccessRefusedError
    from security.auth_service import issue_tokens

    with SessionLocal() as db:
        with pytest.raises(AccessRefusedError):
            issue_tokens(db, db.get(User, user.id))


# ------------------------------------------------------------
# Settings
# ------------------------------------------------------------

@pytest.mark.parametrize("name,value", [
    ("REQUIRE_EMAIL_VERIFICATION", "yes"),
    ("EMAIL_VERIFICATION_HOURS", "0"),
    ("EMAIL_VERIFICATION_HOURS", "169"),
    ("WEB_APP_URL", "app.example.com"),
    ("WEB_APP_URL", "https://app.example.com/?x=1"),
])
def test_bad_settings_stop_start_up(monkeypatch, name, value):
    monkeypatch.setenv(name, value)

    with pytest.raises(RuntimeError, match=name):
        email_verification.validate_env()


def test_start_up_warns_when_sign_up_needs_email_that_cannot_be_sent(monkeypatch):
    monkeypatch.setenv("ALLOW_REGISTRATION", "true")
    monkeypatch.setenv("REQUIRE_EMAIL_VERIFICATION", "true")
    monkeypatch.delenv("SMTP_HOST", raising=False)
    assert "SMTP" in email_verification.startup_warning()

    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setenv("SMTP_FROM", "noreply@beacontwin.test")
    assert email_verification.startup_warning() is None

    monkeypatch.delenv("SMTP_HOST")
    monkeypatch.setenv("ALLOW_REGISTRATION", "false")
    assert email_verification.startup_warning() is None


# ------------------------------------------------------------
# Cleanup of abandoned sign-ups (worker)
# ------------------------------------------------------------

def _age(email: str, hours: float) -> None:
    with SessionLocal() as db:
        db.query(User).filter(User.email == email).update({User.created_at: utcnow() - timedelta(hours=hours)})
        db.commit()


def test_cleanup_removes_only_old_unverified_single_owner_companies(client, outbox, monkeypatch):
    sign_up(client, outbox, ALPHA)  # old, never verified: removed
    sign_up(client, outbox, BETA)  # old, but has a second user: kept
    sign_up(client, outbox, {**ALPHA, "company_name": "Delta Parts", "email": "owner@delta.example.com"})  # recent: kept
    monkeypatch.setenv("REQUIRE_EMAIL_VERIFICATION", "false")
    gamma = register(client, "Gamma Goods", "owner@gamma.example.com")  # verified, old: kept
    client.post("/products", headers=auth_header(gamma), json={"product_code": "G-1", "name": "Gear", "inventory": 5, "daily_demand": 1, "price": 2})

    for email in ("owner@alpha.example.com", "owner@beta.example.com", "owner@gamma.example.com"):
        _age(email, email_verification.UNVERIFIED_SIGNUP_HOURS + 1)
    _age("owner@delta.example.com", email_verification.UNVERIFIED_SIGNUP_HOURS - 1)

    beta = user_row("owner@beta.example.com")
    alpha_company = user_row("owner@alpha.example.com").company_id

    with SessionLocal() as db:
        db.add(User(company_id=beta.company_id, email="second@beta.example.com", password_hash="!x", role="VIEWER"))
        db.commit()

    result = email_verification.cleanup_unverified(SessionLocal)

    assert result == {"deleted_companies": 1, "failed": 0}

    with SessionLocal() as db:
        names = sorted(n for (n,) in db.query(Company.name))
        assert names == ["Beta Imports", "Delta Parts", "Gamma Goods"]
        assert db.query(User).filter(User.company_id == alpha_company).count() == 0
        assert db.query(CompanySettings).filter(CompanySettings.company_id == alpha_company).count() == 0
        assert db.query(Location).filter(Location.company_id == alpha_company).count() == 0

    # The other companies are untouched.
    assert client.get("/products", headers=auth_header(gamma)).json()[0]["product_code"] == "G-1"
    assert email_verification.cleanup_unverified(SessionLocal) == {"deleted_companies": 0, "failed": 0}


def test_worker_job_is_registered(monkeypatch):
    import worker
    from core import jobs

    assert jobs.UNVERIFIED_SIGNUPS in jobs.WORKER_JOBS
    calls = []
    monkeypatch.setattr(email_verification, "cleanup_unverified", lambda factory, now=None: calls.append(now) or {"deleted_companies": 0, "failed": 0})
    assert worker.run_once(jobs.UNVERIFIED_SIGNUPS) == 0
    assert len(calls) == 1
