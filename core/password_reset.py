"""
Password reset (3.12, migration 0028).

Rules
    * POST /auth/forgot-password always answers the same 202, whether or not the address has an account, so it
      reveals nothing. An active password account (not SSO-only) gets an emailed link
      (WEB_APP_URL/reset-password?token=...), at most one per RESEND_COOLDOWN_SECONDS.
    * The token is 256 random bits; only its SHA-256 is stored. It works once and expires after PASSWORD_RESET_MINUTES
      (default 60). A newer link replaces the older one.
    * Using it sets the new password, ends every session of the user (all devices), clears a sign-in lock and marks
      the email address verified (the link proved the inbox). It does not sign in: the user signs in normally, so
      two-step sign-in still applies.
    * An OWNER can send the link to a member of their company (POST /users/{id}/send-password-reset), or set a
      temporary password for them when email is not configured (POST /users/{id}/temporary-password).
    * The operator can do the same from the server for an owner who is locked out (scripts/reset_password.py).
"""

import hashlib
import logging
import os
import secrets
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from core import email_verification, notify
from database.models import User
from database.session import utcnow
from security.auth_service import revoke_all_sessions
from security.jwt import validate_int_setting
from security.password import hash_password


logger = logging.getLogger("supply_chain_api")

RESEND_COOLDOWN_SECONDS = 60
BRAND = email_verification.BRAND
INVALID_LINK = "This reset link is invalid or has expired. Ask for a new one."


class ResetError(Exception):
    """The link is invalid, used or expired (HTTP 400). str() is generic and safe to show."""


def token_minutes() -> int:
    return validate_int_setting("PASSWORD_RESET_MINUTES", os.getenv("PASSWORD_RESET_MINUTES"), 60, 10, 1440)


def validate_env() -> None:
    token_minutes()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def can_reset(user: Optional[User]) -> bool:
    """An active account that signs in with a password (SSO-only accounts store a "!" placeholder)."""

    return user is not None and user.is_active and not (user.password_hash or "!").startswith("!")


def issue_token(user: User, now: Optional[datetime] = None) -> str:
    """A new link for the user (the previous one stops working). The caller commits; the token is only emailed."""

    token = secrets.token_urlsafe(32)
    user.password_reset_token_hash = _hash(token)
    user.password_reset_sent_at = now or utcnow()
    return token


def request_reset(db: Session, email: str, now: Optional[datetime] = None) -> Optional[tuple]:
    """(user, token) to email, or None (unknown, inactive or SSO-only account, or within the cooldown). Commits."""

    now = now or utcnow()
    user = db.query(User).filter(User.email == (email or "").strip().lower()).first()

    if not can_reset(user):
        return None

    sent_at = user.password_reset_sent_at

    if sent_at is not None and now - sent_at < timedelta(seconds=RESEND_COOLDOWN_SECONDS):
        return None

    token = issue_token(user, now)
    db.commit()
    return user, token


def reset(db: Session, token: str, new_password: str, now: Optional[datetime] = None) -> User:
    """Sets the new password (single use) and ends every session. ResetError for an unknown, used or expired token."""

    now = now or utcnow()

    if not token:
        raise ResetError(INVALID_LINK)

    user = db.query(User).filter(User.password_reset_token_hash == _hash(token)).with_for_update().first()

    if (
        not can_reset(user)
        or user.password_reset_sent_at is None
        or user.password_reset_sent_at + timedelta(minutes=token_minutes()) <= now
    ):
        raise ResetError(INVALID_LINK)

    set_password(user, new_password, now)
    db.commit()
    revoke_all_sessions(db, user.id)
    db.refresh(user)
    return user


def set_password(user: User, new_password: str, now: Optional[datetime] = None) -> None:
    """New password; clears any pending reset link and sign-in lock, and confirms the address. The caller commits."""

    user.password_hash = hash_password(new_password)
    user.password_reset_token_hash = user.password_reset_sent_at = None
    user.failed_login_count = 0
    user.locked_until = None
    user.email_verified_at = user.email_verified_at or (now or utcnow())
    user.email_verification_token_hash = user.email_verification_sent_at = None


def temporary_password() -> str:
    """A random password that meets the policy (letters and digits, 16+ characters)."""

    return f"Tmp-{secrets.token_urlsafe(12)}-{secrets.randbelow(90) + 10}"


# ============================================================
# EMAIL
# ============================================================

def link(token: str) -> str:
    return f"{email_verification.web_app_url()}/reset-password?token={token}"


def message(token: str, by_owner: bool = False) -> notify.Message:
    reason = (
        f"Your company's {BRAND} owner sent you a link to set your password."
        if by_owner else f"Someone (hopefully you) asked to reset the password of your {BRAND} account."
    )
    return notify.Message(
        subject=f"Set a new password for {BRAND}",
        lines=[
            reason,
            f"Set a new password here (the link works once, for {token_minutes()} minutes): {link(token)}",
        ],
        footer="If you did not ask for this, ignore this email: your password stays the same.",
    )


def send(email: str, token: str, by_owner: bool = False) -> bool:
    """Emails the link (run after the response, as a background task). Never raises, never logs the token or address."""

    try:
        notify.send_email([email], message(token, by_owner))
    except notify.NotConfigured:
        logger.error("Password reset email not sent: SMTP is not configured")
        return False
    except notify.DeliveryError as exc:
        logger.error("Password reset email not sent: %s", exc)
        return False

    return True
