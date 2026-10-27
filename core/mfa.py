"""
TOTP multi-factor authentication (RFC 6238, via pyotp) for password users.

Enrolment
    POST /auth/mfa/enroll (current password) creates a 160-bit secret,
    stored encrypted (SSO_ENCRYPTION_KEY, bound to the user) and returned once
    as an otpauth:// URI for the authenticator app. POST /auth/mfa/activate
    with a current code switches MFA on and returns 10 recovery codes, once.

Sign-in
    With MFA on, POST /auth/login answers {mfa_required, mfa_token} instead
    of tokens; POST /auth/mfa/verify with the mfa_token (a 5-minute JWT of
    type "mfa", useless anywhere else) and a code or a recovery code issues
    the normal tokens.

Codes
    6 digits, 30-second steps, one step of clock drift either way. The newest
    accepted step is stored and only a LATER step is accepted afterwards (a
    conditional UPDATE, so two concurrent requests cannot both use one code):
    a code cannot be replayed within its window. Recovery codes hold 80
    random bits (XXXX-XXXX-XXXX-XXXX, base32), are stored as SHA-256 digests
    (random 80-bit values need no slow hash; see core/api_keys.py) and are
    removed when used (compare-and-swap, so each works once).
    MFA_MAX_FAILURES wrong codes per user per 15 minutes lock the second
    step (HTTP 429) on top of the per-IP rate limits.
"""

import base64
import hashlib
import hmac
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

import jwt as pyjwt
import pyotp
from limits import parse as parse_limit
from limits.storage import storage_from_string
from limits.strategies import FixedWindowRateLimiter
from sqlalchemy.orm import Session

from core import sso
from core.errors import ConflictError
from database.models import User
from database.session import utcnow
from security.jwt import JWT_ALGORITHM, JWT_SECRET_KEY, TokenError, decode_token


RECOVERY_CODE_COUNT = 10
MFA_TOKEN_MINUTES = 5
DIGITS = 6
INTERVAL = 30
VALID_WINDOW = 1  # steps of clock drift accepted either way

_failures_limit = parse_limit(f"{max(1, int(os.getenv('MFA_MAX_FAILURES', '10') or 10))}/15minutes")
# The limiter keeps only a weak reference to its storage: hold it here.
_failure_storage = storage_from_string(os.getenv("RATE_LIMIT_STORAGE_URI", "memory://"))
_failures = FixedWindowRateLimiter(_failure_storage)


class MfaLocked(Exception):
    """Too many wrong codes for this user recently (HTTP 429)."""


def issuer_name() -> str:
    return (os.getenv("MFA_ISSUER_NAME") or "Supply Chain Digital Twin").strip()[:60]


def _binding(user: User) -> dict:
    return {"company_id": user.company_id, "user_id": user.id}


def _totp(user: User) -> pyotp.TOTP:
    secret = sso.decrypt_value("totp", _binding(user), user.mfa_secret_encrypted)
    return pyotp.TOTP(secret, digits=DIGITS, interval=INTERVAL)


# ============================================================
# ENROLMENT
# ============================================================

def enroll(db: Session, user: User) -> Tuple[str, str]:
    """A new pending secret: (secret, otpauth URI). ConflictError when MFA is already on."""

    if user.mfa_enabled_at is not None:
        raise ConflictError("MFA is already enabled. Disable it first to enrol a new device.")

    secret = pyotp.random_base32(32)
    user.mfa_secret_encrypted = sso.encrypt_value("totp", _binding(user), secret)  # SsoNotConfigured without a key
    user.mfa_last_used_step = None
    user.mfa_recovery_code_hashes = None
    db.commit()
    uri = pyotp.TOTP(secret, digits=DIGITS, interval=INTERVAL).provisioning_uri(name=user.email, issuer_name=issuer_name())
    return secret, uri


def activate(db: Session, user: User, code: str) -> List[str]:
    """Switch MFA on with a first valid code; returns the recovery codes (shown once)."""

    if user.mfa_enabled_at is not None:
        raise ConflictError("MFA is already enabled.")

    if not user.mfa_secret_encrypted:
        raise ValueError("Start with POST /auth/mfa/enroll.")

    if not check_totp(db, user, code):
        raise ValueError("The code is not valid. Check the time on your device and try again.")

    codes, hashes = new_recovery_codes()
    user.mfa_enabled_at = utcnow()
    user.mfa_recovery_code_hashes = hashes
    db.commit()
    return codes


def disable(db: Session, user: User) -> None:
    if user.sso_break_glass:
        # The last break-glass owner of an SSO-enforced company keeps MFA (or the company could be locked out).
        sso.assert_break_glass_kept(db, user.company_id, user.id)

    user.mfa_secret_encrypted = None
    user.mfa_enabled_at = None
    user.mfa_last_used_step = None
    user.mfa_recovery_code_hashes = None
    user.sso_break_glass = False
    db.commit()


def regenerate_recovery_codes(db: Session, user: User) -> List[str]:
    codes, hashes = new_recovery_codes()
    user.mfa_recovery_code_hashes = hashes
    db.commit()
    return codes


# ============================================================
# CODES
# ============================================================

def _normalise_recovery(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def _recovery_digest(code: str) -> str:
    return hashlib.sha256(_normalise_recovery(code).encode()).hexdigest()


def new_recovery_codes() -> Tuple[List[str], str]:
    codes = []

    for _ in range(RECOVERY_CODE_COUNT):
        raw = base64.b32encode(secrets.token_bytes(10)).decode()  # 80 bits, 16 characters
        codes.append("-".join(raw[i:i + 4] for i in range(0, 16, 4)))

    return codes, ",".join(_recovery_digest(c) for c in codes)


def remaining_recovery_codes(user: User) -> int:
    return len([h for h in (user.mfa_recovery_code_hashes or "").split(",") if h])


def check_totp(db: Session, user: User, code: str, now: Optional[datetime] = None) -> bool:
    """True for a valid code of a step later than the last one accepted (which it then becomes)."""

    code = (code or "").strip().replace(" ", "")

    if len(code) != DIGITS or not code.isdigit() or not user.mfa_secret_encrypted:
        return False

    totp = _totp(user)
    moment = now or datetime.now(timezone.utc)

    for offset in (0, -1, 1):
        at = moment + timedelta(seconds=offset * INTERVAL)

        if not hmac.compare_digest(totp.at(at), code):
            continue

        step = totp.timecode(at)
        updated = (
            db.query(User)
            .filter(
                User.id == user.id,
                (User.mfa_last_used_step.is_(None)) | (User.mfa_last_used_step < step),
            )
            .update({User.mfa_last_used_step: step}, synchronize_session=False)
        )
        db.commit()
        db.refresh(user)
        return updated == 1

    return False


def use_recovery_code(db: Session, user: User, code: str) -> bool:
    current = user.mfa_recovery_code_hashes or ""
    digests = [h for h in current.split(",") if h]
    wanted = _recovery_digest(code)

    if len(_normalise_recovery(code)) != 16 or not any(hmac.compare_digest(h, wanted) for h in digests):
        return False

    remaining = ",".join(h for h in digests if not hmac.compare_digest(h, wanted))
    updated = (
        db.query(User)
        .filter(User.id == user.id, User.mfa_recovery_code_hashes == current)
        .update({User.mfa_recovery_code_hashes: remaining}, synchronize_session=False)
    )
    db.commit()
    db.refresh(user)
    return updated == 1


def verify_second_factor(db: Session, user: User, code: Optional[str], recovery_code: Optional[str]) -> bool:
    """Check a TOTP code or a recovery code; MfaLocked after too many failures."""

    key = f"mfa-user:{user.id}"

    if not _failures.test(_failures_limit, key):
        raise MfaLocked("Too many wrong codes. Wait 15 minutes and try again.")

    ok = False

    if user.mfa_enabled_at is not None:
        if code:
            ok = check_totp(db, user, code)
        elif recovery_code:
            ok = use_recovery_code(db, user, recovery_code)

    if ok:
        _failures.clear(_failures_limit, key)
    else:
        _failures.hit(_failures_limit, key)

    return ok


# ============================================================
# THE SECOND SIGN-IN STEP
# ============================================================

def create_mfa_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id), "company_id": user.company_id, "type": "mfa", "jti": uuid.uuid4().hex,
        "iat": now, "exp": now + timedelta(minutes=MFA_TOKEN_MINUTES),
    }
    return pyjwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)


def user_for_mfa_token(db: Session, token: str) -> Optional[User]:
    try:
        payload = decode_token(token, "mfa")
        user = db.get(User, int(payload["sub"]))
    except (TokenError, KeyError, TypeError, ValueError):
        return None

    if user is None or not user.is_active or user.company_id != int(payload["company_id"]):
        return None

    return user if user.mfa_enabled_at is not None else None
