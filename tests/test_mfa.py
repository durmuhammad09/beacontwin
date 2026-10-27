"""
TOTP MFA (3.1): enrolment, activation, the two-step sign-in, recovery codes
(single use), TOTP replay protection, the per-user failure lock, disabling,
and the encryption of the TOTP secret.
"""

import time

import pyotp
import pytest
from cryptography.fernet import Fernet

from core import mfa, sso
from database.models import User
from database.session import SessionLocal
from tests.conftest import PASSWORD, auth_header, register

EMAIL = "owner@alpha.example.com"


@pytest.fixture(autouse=True)
def mfa_env(monkeypatch):
    monkeypatch.setenv("SSO_ENCRYPTION_KEY", Fernet.generate_key().decode())
    mfa._failure_storage.reset()
    yield
    mfa._failure_storage.reset()


@pytest.fixture
def owner(client):
    return auth_header(register(client, "Alpha Traders", EMAIL))


def enroll(client, headers) -> pyotp.TOTP:
    response = client.post("/auth/mfa/enroll", headers=headers, json={"password": PASSWORD})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["otpauth_uri"].startswith("otpauth://totp/") and "issuer=" in body["otpauth_uri"]
    return pyotp.TOTP(body["secret"])


def activate(client, headers) -> tuple:
    totp = enroll(client, headers)
    response = client.post("/auth/mfa/activate", headers=headers, json={"code": totp.now()})
    assert response.status_code == 200, response.text
    return totp, response.json()["recovery_codes"]


def password_step(client, email=EMAIL) -> dict:
    response = client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.json()


def next_code(totp) -> str:
    """The code of the next 30-second step (accepted: one step of drift; later than the one just used)."""

    return totp.at(time.time() + 30)


def test_enroll_activate_and_two_step_login(client, owner):
    assert client.get("/auth/mfa", headers=owner).json() == {
        "enabled": False, "pending": False, "recovery_codes_remaining": 0, "sso_break_glass": False,
    }
    assert client.post("/auth/mfa/enroll", headers=owner, json={"password": "Wrong-pass-1"}).status_code == 400

    totp = enroll(client, owner)
    assert client.get("/auth/mfa", headers=owner).json()["pending"] is True
    assert client.post("/auth/mfa/activate", headers=owner, json={"code": "000000"}).status_code == 422

    # Not on until activated: sign-in still single-step.
    assert "access_token" in password_step(client)

    codes = client.post("/auth/mfa/activate", headers=owner, json={"code": totp.now()}).json()["recovery_codes"]
    assert len(codes) == 10 and len(set(codes)) == 10 and all(len(c) == 19 for c in codes)
    status = client.get("/auth/mfa", headers=owner).json()
    assert status == {"enabled": True, "pending": False, "recovery_codes_remaining": 10, "sso_break_glass": False}
    assert client.post("/auth/mfa/activate", headers=owner, json={"code": totp.now()}).status_code == 409
    assert client.post("/auth/mfa/enroll", headers=owner, json={"password": PASSWORD}).status_code == 409

    challenge = password_step(client)
    assert challenge["mfa_required"] is True and challenge["expires_in"] == 300
    assert "access_token" not in challenge and "refresh_token" not in challenge

    assert client.post("/auth/mfa/verify", json={"mfa_token": challenge["mfa_token"], "code": "123456"}).status_code == 401
    tokens = client.post("/auth/mfa/verify", json={"mfa_token": challenge["mfa_token"], "code": next_code(totp)})
    assert tokens.status_code == 200, tokens.text
    me = client.get("/auth/me", headers=auth_header(tokens.json())).json()
    assert me["email"] == EMAIL and me["mfa_enabled"] is True


def test_wrong_password_never_reaches_the_mfa_step(client, owner):
    activate(client, owner)
    response = client.post("/auth/login", json={"email": EMAIL, "password": "Wrong-pass-1"})
    assert response.status_code == 401 and "mfa_token" not in response.text


def test_totp_code_cannot_be_replayed(client, owner):
    totp, _ = activate(client, owner)
    used_for_activation = totp.now()

    challenge = password_step(client)["mfa_token"]
    assert client.post("/auth/mfa/verify", json={"mfa_token": challenge, "code": used_for_activation}).status_code == 401

    code = next_code(totp)
    assert client.post("/auth/mfa/verify", json={"mfa_token": challenge, "code": code}).status_code == 200
    # The same code again, even with a fresh password step: refused.
    again = password_step(client)["mfa_token"]
    assert client.post("/auth/mfa/verify", json={"mfa_token": again, "code": code}).status_code == 401


def test_recovery_codes_work_once(client, owner):
    _, codes = activate(client, owner)
    challenge = password_step(client)["mfa_token"]

    first = client.post("/auth/mfa/verify", json={"mfa_token": challenge, "recovery_code": codes[0].lower().replace("-", " ")})
    assert first.status_code == 200
    assert client.post("/auth/mfa/verify", json={"mfa_token": challenge, "recovery_code": codes[0]}).status_code == 401
    assert client.post("/auth/mfa/verify", json={"mfa_token": challenge, "recovery_code": codes[1]}).status_code == 200
    assert client.get("/auth/mfa", headers=owner).json()["recovery_codes_remaining"] == 8

    with SessionLocal() as db:
        stored = db.query(User).filter(User.email == EMAIL).one().mfa_recovery_code_hashes
        assert all(code.replace("-", "") not in stored for code in codes)  # digests only


def test_verify_needs_exactly_one_factor_and_a_valid_mfa_token(client, owner):
    totp, _ = activate(client, owner)
    challenge = password_step(client)["mfa_token"]
    assert client.post("/auth/mfa/verify", json={"mfa_token": challenge}).status_code == 422
    both = {"mfa_token": challenge, "code": next_code(totp), "recovery_code": "AAAA-BBBB-CCCC-DDDD"}
    assert client.post("/auth/mfa/verify", json=both).status_code == 422
    assert client.post("/auth/mfa/verify", json={"mfa_token": "x" * 40, "code": next_code(totp)}).status_code == 401

    # An access token is not an mfa_token, and an mfa_token is not an access token.
    access = owner["Authorization"].split()[1]
    assert client.post("/auth/mfa/verify", json={"mfa_token": access, "code": next_code(totp)}).status_code == 401
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {challenge}"}).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": challenge}).status_code == 401


def test_too_many_wrong_codes_lock_the_second_step(client, owner):
    totp, _ = activate(client, owner)
    challenge = password_step(client)["mfa_token"]

    for _ in range(10):
        assert client.post("/auth/mfa/verify", json={"mfa_token": challenge, "code": "000000"}).status_code == 401

    locked = client.post("/auth/mfa/verify", json={"mfa_token": challenge, "code": next_code(totp)})
    assert locked.status_code == 429 and locked.headers["Retry-After"] == "900"


def test_disable_needs_password_and_a_code(client, owner):
    totp, codes = activate(client, owner)
    code = next_code(totp)
    assert client.post("/auth/mfa/disable", headers=owner, json={"password": "Wrong-pass-1", "code": code}).status_code == 400
    assert client.post("/auth/mfa/disable", headers=owner, json={"password": PASSWORD, "code": "000000"}).status_code == 400
    assert client.post("/auth/mfa/disable", headers=owner, json={"password": PASSWORD, "recovery_code": codes[3]}).status_code == 204

    assert "access_token" in password_step(client)  # single step again

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == EMAIL).one()
        assert user.mfa_secret_encrypted is None and user.mfa_recovery_code_hashes is None and user.mfa_enabled_at is None


def test_regenerate_recovery_codes_invalidates_the_old_ones(client, owner):
    totp, old = activate(client, owner)
    new = client.post("/auth/mfa/recovery-codes", headers=owner, json={"password": PASSWORD, "code": next_code(totp)})
    assert new.status_code == 200 and set(new.json()["recovery_codes"]).isdisjoint(old)
    challenge = password_step(client)["mfa_token"]
    assert client.post("/auth/mfa/verify", json={"mfa_token": challenge, "recovery_code": old[0]}).status_code == 401
    assert client.post("/auth/mfa/verify", json={"mfa_token": challenge, "recovery_code": new.json()["recovery_codes"][0]}).status_code == 200


def test_totp_secret_is_encrypted_and_bound_to_its_user(client, owner):
    totp, _ = activate(client, owner)
    other = auth_header(register(client, "Beta Imports", "owner@beta.example.com"))

    with SessionLocal() as db:
        alpha = db.query(User).filter(User.email == EMAIL).one()
        beta = db.query(User).filter(User.email == "owner@beta.example.com").one()
        assert totp.secret not in alpha.mfa_secret_encrypted

        # Copied to another user (even with MFA "on"), the secret does not decrypt there.
        beta.mfa_secret_encrypted, beta.mfa_enabled_at = alpha.mfa_secret_encrypted, alpha.mfa_enabled_at
        db.commit()

        with pytest.raises(sso.SecretUnreadable):
            mfa.check_totp(db, beta, totp.now())

    challenge = password_step(client, "owner@beta.example.com")["mfa_token"]
    assert client.post("/auth/mfa/verify", json={"mfa_token": challenge, "code": next_code(totp)}).status_code == 503
    assert other  # B's session is untouched


def test_mfa_needs_the_encryption_key(client, owner, monkeypatch):
    monkeypatch.delenv("SSO_ENCRYPTION_KEY")
    assert client.post("/auth/mfa/enroll", headers=owner, json={"password": PASSWORD}).status_code == 503


def test_activation_signs_out_other_sessions(client, owner):
    refresh = password_step(client)["refresh_token"]
    activate(client, owner)
    assert client.post("/auth/refresh", json={"refresh_token": refresh}).status_code == 401
