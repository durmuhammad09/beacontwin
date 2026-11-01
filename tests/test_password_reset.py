"""
3.12: password reset by email (core/password_reset.py, migration 0028), an owner resetting a member's password, the
operator command for a locked-out owner, and accepting the terms at sign-up.
"""

import re
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet

from core import legal, notify, password_reset
from database.models import AuditLog, User
from database.session import SessionLocal, utcnow
from scripts import reset_password as cli
from tests.conftest import PASSWORD, auth_header, register

NEW_PASSWORD = "Brand-new-passw0rd"  # pragma: allowlist secret
OWNER = "owner@alpha.example.com"


@pytest.fixture
def outbox(monkeypatch):
    """SMTP "configured", emails captured instead of sent."""

    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setenv("SMTP_FROM", "noreply@beacontwin.test")
    monkeypatch.setenv("WEB_APP_URL", "https://app.beacontwin.test")
    sent = []
    monkeypatch.setattr(notify, "send_email", lambda recipients, message, attachments=(): sent.append((list(recipients), message)))
    return sent


@pytest.fixture
def owner(client):
    return auth_header(register(client, "Alpha Traders", OWNER))


def token_of(message: notify.Message) -> str:
    match = re.search(r"https://app\.beacontwin\.test/reset-password\?token=([A-Za-z0-9_-]+)", message.text())
    assert match, message.text()
    return match.group(1)


def login(client, email=OWNER, password=PASSWORD):
    return client.post("/auth/login", json={"email": email, "password": password})


def row(email: str) -> User:
    with SessionLocal() as db:
        return db.query(User).filter(User.email == email).one()


def forgot(client, email=OWNER):
    return client.post("/auth/forgot-password", json={"email": email})


def add_member(client, owner, email="viewer@alpha.example.com", role="VIEWER"):
    created = client.post("/users", headers=owner, json={"email": email, "password": PASSWORD, "role": role})
    assert created.status_code == 201, created.text
    return created.json()["id"]


# ------------------------------------------------------------
# Forgot password
# ------------------------------------------------------------

def test_the_answer_never_reveals_whether_an_account_exists(client, owner, outbox):
    known, unknown = forgot(client), forgot(client, "nobody@nowhere.example.com")

    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json()
    assert len(outbox) == 1 and outbox[0][0] == [OWNER]
    assert "works once, for 60 minutes" in outbox[0][1].text()


def test_reset_sets_the_password_once_and_signs_out_everywhere(client, owner, outbox):
    forgot(client)
    token = token_of(outbox[0][1])

    assert client.post("/auth/reset-password", json={"token": token, "new_password": NEW_PASSWORD}).status_code == 204
    assert login(client).status_code == 401
    assert login(client, password=NEW_PASSWORD).status_code == 200

    # The old session ended, and the link works once.
    assert client.get("/auth/me", headers=owner).status_code == 401
    again = client.post("/auth/reset-password", json={"token": token, "new_password": "Another-passw0rd-1"})
    assert again.status_code == 400 and "invalid or has expired" in again.json()["detail"]

    with SessionLocal() as db:
        actions = [a for (a,) in db.query(AuditLog.action).filter(AuditLog.action.like("PASSWORD_RESET%"))]
    assert sorted(actions) == ["PASSWORD_RESET", "PASSWORD_RESET_REQUESTED"]


def test_a_newer_link_replaces_the_older_one_and_links_expire(client, owner, outbox, monkeypatch):
    forgot(client)
    first = token_of(outbox[0][1])
    monkeypatch.setattr(password_reset, "RESEND_COOLDOWN_SECONDS", 0)
    forgot(client)
    second = token_of(outbox[1][1])

    assert client.post("/auth/reset-password", json={"token": first, "new_password": NEW_PASSWORD}).status_code == 400

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == OWNER).one()
        user.password_reset_sent_at = utcnow() - timedelta(minutes=61)
        db.commit()
    assert client.post("/auth/reset-password", json={"token": second, "new_password": NEW_PASSWORD}).status_code == 400


def test_one_email_a_minute_per_account(client, owner, outbox):
    forgot(client)
    forgot(client)
    assert len(outbox) == 1


def test_weak_new_password_is_refused(client, owner, outbox):
    forgot(client)
    response = client.post("/auth/reset-password", json={"token": token_of(outbox[0][1]), "new_password": "short"})
    assert response.status_code == 422
    assert login(client).status_code == 200


def test_reset_clears_a_sign_in_lock_and_confirms_the_address(client, owner, outbox):
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == OWNER).one()
        user.failed_login_count, user.locked_until, user.email_verified_at = 7, utcnow() + timedelta(hours=1), None
        db.commit()

    forgot(client)
    client.post("/auth/reset-password", json={"token": token_of(outbox[0][1]), "new_password": NEW_PASSWORD})

    user = row(OWNER)
    assert (user.failed_login_count, user.locked_until) == (0, None) and user.email_verified_at is not None
    assert login(client, password=NEW_PASSWORD).status_code == 200


def test_inactive_and_sso_only_accounts_get_no_link(client, owner, outbox):
    member = add_member(client, owner)
    client.patch(f"/users/{member}", headers=owner, json={"is_active": False})
    with SessionLocal() as db:
        sso_user = User(company_id=row(OWNER).company_id, email="sso@alpha.example.com", password_hash="!sso", role="VIEWER")
        db.add(sso_user)
        db.commit()

    assert forgot(client, "viewer@alpha.example.com").status_code == 202
    assert forgot(client, "sso@alpha.example.com").status_code == 202
    assert outbox == []


def test_without_email_the_server_says_so(client, owner, monkeypatch):
    monkeypatch.delenv("SMTP_HOST", raising=False)
    response = forgot(client)
    assert response.status_code == 503 and "owner" in response.json()["detail"]


def test_mfa_still_applies_after_a_reset(client, owner, outbox, monkeypatch):
    import pyotp

    monkeypatch.setenv("SSO_ENCRYPTION_KEY", Fernet.generate_key().decode())
    secret = client.post("/auth/mfa/enroll", headers=owner, json={"password": PASSWORD}).json()["secret"]
    assert client.post("/auth/mfa/activate", headers=owner, json={"code": pyotp.TOTP(secret).now()}).status_code == 200

    forgot(client)
    client.post("/auth/reset-password", json={"token": token_of(outbox[0][1]), "new_password": NEW_PASSWORD})

    step = login(client, password=NEW_PASSWORD).json()
    assert step.get("mfa_required") is True and "access_token" not in step


# ------------------------------------------------------------
# An owner resets a member's password
# ------------------------------------------------------------

def test_owner_emails_a_member_a_link(client, owner, outbox):
    member = add_member(client, owner)

    response = client.post(f"/users/{member}/send-password-reset", headers=owner)
    assert response.status_code == 202
    assert outbox[0][0] == ["viewer@alpha.example.com"] and "owner sent you a link" in outbox[0][1].text()

    client.post("/auth/reset-password", json={"token": token_of(outbox[0][1]), "new_password": NEW_PASSWORD})
    assert login(client, "viewer@alpha.example.com", NEW_PASSWORD).status_code == 200


def test_owner_sets_a_temporary_password_and_the_member_is_signed_out(client, owner):
    member = add_member(client, owner)
    member_session = auth_header(login(client, "viewer@alpha.example.com").json())

    response = client.post(f"/users/{member}/temporary-password", headers=owner)
    assert response.status_code == 200
    temporary = response.json()["temporary_password"]

    assert client.get("/auth/me", headers=member_session).status_code == 401
    assert login(client, "viewer@alpha.example.com").status_code == 401
    assert login(client, "viewer@alpha.example.com", temporary).status_code == 200

    with SessionLocal() as db:
        entry = db.query(AuditLog).filter(AuditLog.action == "TEMPORARY_PASSWORD_SET").one()
    assert entry.details == f"target_user_id={member}" and temporary not in (entry.details or "")


def test_owner_cannot_use_it_on_themselves_and_only_owners_can_use_it(client, owner, outbox):
    me = row(OWNER).id
    assert client.post(f"/users/{me}/temporary-password", headers=owner).status_code == 400

    admin_id = add_member(client, owner, "admin@alpha.example.com", "ADMIN")
    admin = auth_header(login(client, "admin@alpha.example.com").json())
    viewer_id = add_member(client, owner)
    assert client.post(f"/users/{viewer_id}/temporary-password", headers=admin).status_code == 403
    assert client.post(f"/users/{viewer_id}/send-password-reset", headers=admin).status_code == 403
    assert admin_id != viewer_id


def test_owner_link_needs_email(client, owner, monkeypatch):
    member = add_member(client, owner)
    monkeypatch.delenv("SMTP_HOST", raising=False)
    assert client.post(f"/users/{member}/send-password-reset", headers=owner).status_code == 503


# ------------------------------------------------------------
# Terms at sign-up
# ------------------------------------------------------------

def test_sign_up_needs_the_terms_and_stores_the_version(client):
    refused = client.post("/auth/register", json={"company_name": "No Terms Co", "email": "o@noterms.example.com", "password": PASSWORD})
    assert refused.status_code == 422 and "Terms of Service" in refused.json()["detail"]

    register(client, "Alpha Traders", OWNER)
    user = row(OWNER)
    assert user.terms_version == legal.TERMS_VERSION and user.terms_accepted_at is not None


# ------------------------------------------------------------
# The operator command
# ------------------------------------------------------------

def test_operator_sets_a_temporary_password_for_a_locked_out_owner(client, owner, capsys):
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == OWNER).one()
        user.locked_until = utcnow() + timedelta(hours=1)
        db.commit()

    assert cli.main(["--email", "Owner@Alpha.example.com"]) == 0
    out = capsys.readouterr().out
    temporary = re.search(r"Temporary password: (\S+)", out).group(1)

    assert client.get("/auth/me", headers=owner).status_code == 401
    assert login(client, password=temporary).status_code == 200

    with SessionLocal() as db:
        entry = db.query(AuditLog).filter(AuditLog.action == "TEMPORARY_PASSWORD_SET").one()
    assert entry.method == "CLI" and temporary not in (entry.details or "")


def test_operator_command_unknown_or_sso_only(client, owner, capsys):
    assert cli.main(["--email", "nobody@nowhere.example.com"]) == 1
    assert "No active password account" in capsys.readouterr().out
