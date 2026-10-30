"""
Email verification on self sign-up (3.12, migration 0027).

Rules
    * REQUIRE_EMAIL_VERIFICATION=true (default): POST /auth/register creates the company and its OWNER unverified,
      emails a link (WEB_APP_URL/verify-email?token=...) and returns no tokens. Sign-in is refused (403,
      code email_unverified) until the link is used; POST /auth/verify-email then signs the owner in.
    * The token is 256 random bits; only its SHA-256 is stored. It works once, expires after
      EMAIL_VERIFICATION_HOURS (default 24) and a resend replaces it (at most one per RESEND_COOLDOWN_SECONDS).
    * Without SMTP the server cannot send the link, so sign-up is refused (503) instead of creating an account
      nobody can open; the API logs a warning at start-up.
    * Users created any other way (SSO / SCIM, invited by an owner, scripts) are verified at creation (the column's
      default), and so is everyone who existed before migration 0027.
    * A self-registered company whose only user is still unverified after UNVERIFIED_SIGNUP_HOURS is deleted by the
      worker (core.privacy.hard_delete_company); a company with any verified user is never touched.
"""

import hashlib
import logging
import os
import re
import secrets
from datetime import datetime, timedelta
from typing import Callable, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from core import notify, privacy
from database.models import Company, User
from database.region import deployment_region
from database.session import utcnow
from security.jwt import validate_int_setting


logger = logging.getLogger("supply_chain_worker")

RESEND_COOLDOWN_SECONDS = 60
UNVERIFIED_SIGNUP_HOURS = 72
BRAND = "BeaconTwin"


class VerificationError(Exception):
    """The link is invalid, used or expired (HTTP 400). str() is generic and safe to show."""


INVALID_LINK = "This confirmation link is invalid or has expired. Sign in to get a new one."


def required() -> bool:
    value = os.getenv("REQUIRE_EMAIL_VERIFICATION", "true").strip().lower()

    if value not in ("true", "false"):
        raise RuntimeError("REQUIRE_EMAIL_VERIFICATION must be true or false.")

    return value == "true"


def token_hours() -> int:
    return validate_int_setting("EMAIL_VERIFICATION_HOURS", os.getenv("EMAIL_VERIFICATION_HOURS"), 24, 1, 168)


def web_app_url() -> str:
    """The web app's public address; the link in the email opens <url>/verify-email."""

    value = (os.getenv("WEB_APP_URL") or "http://localhost:3000").strip().rstrip("/")

    if not re.match(r"^https?://[^\s/?#]+(/[^\s?#]*)?$", value):
        raise RuntimeError("WEB_APP_URL must be an absolute http(s) URL without query or fragment.")

    return value


def email_configured() -> bool:
    try:
        return notify.smtp_config() is not None
    except notify.NotConfigured:
        return False


def validate_env() -> None:
    """Called at start-up: bad values stop the app instead of failing at the first sign-up."""

    required(), token_hours(), web_app_url()


def startup_warning() -> Optional[str]:
    """Sign-up is on and needs email, but no email can be sent: every sign-up would get 503."""

    if os.getenv("ALLOW_REGISTRATION", "true").lower() == "true" and required() and not email_configured():
        return (
            "ALLOW_REGISTRATION=true and REQUIRE_EMAIL_VERIFICATION=true, but SMTP is not configured "
            "(SMTP_HOST / SMTP_FROM): self sign-up is refused until it is."
        )

    return None


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ============================================================
# TOKENS
# ============================================================

def issue_token(user: User, now: Optional[datetime] = None) -> str:
    """A new link for the user (the previous one stops working). The caller commits; the token is only emailed."""

    token = secrets.token_urlsafe(32)
    user.email_verification_token_hash = _hash(token)
    user.email_verification_sent_at = now or utcnow()
    return token


def verify(db: Session, token: str, now: Optional[datetime] = None) -> User:
    """Marks the user verified (single use). VerificationError for an unknown, used or expired token."""

    now = now or utcnow()

    if not token:
        raise VerificationError(INVALID_LINK)

    user = (
        db.query(User)
        .filter(User.email_verification_token_hash == _hash(token))
        .with_for_update()
        .first()
    )

    if (
        user is None
        or not user.is_active
        or user.email_verification_sent_at is None
        or user.email_verification_sent_at + timedelta(hours=token_hours()) <= now
    ):
        raise VerificationError(INVALID_LINK)

    user.email_verified_at = user.email_verified_at or now
    user.email_verification_token_hash = user.email_verification_sent_at = None
    db.commit()
    db.refresh(user)
    return user


def resend(db: Session, email: str, now: Optional[datetime] = None) -> Optional[Tuple[User, str]]:
    """
    (user, new token) when the email belongs to an unverified, active password account outside the cooldown;
    None otherwise. The caller answers the same in every case, so nothing about the account is revealed.
    """

    now = now or utcnow()
    user = db.query(User).filter(User.email == (email or "").strip().lower()).first()

    if user is None or user.email_verified_at is not None or not user.is_active or user.password_hash.startswith("!"):
        return None

    sent_at = user.email_verification_sent_at

    if sent_at is not None and now - sent_at < timedelta(seconds=RESEND_COOLDOWN_SECONDS):
        return None

    token = issue_token(user, now)
    db.commit()
    return user, token


# ============================================================
# EMAIL
# ============================================================

def link(token: str) -> str:
    return f"{web_app_url()}/verify-email?token={token}"


def message(company_name: str, token: str) -> notify.Message:
    return notify.Message(
        subject=f"Confirm your email address for {BRAND}",
        lines=[
            f"Welcome to {BRAND}. Confirm your email address to open the {company_name} workspace.",
            f"Confirm here (the link works once, for {token_hours()} hours): {link(token)}",
        ],
        footer=(
            f"If you did not sign up for {BRAND}, ignore this email: an unconfirmed account is removed "
            f"after {UNVERIFIED_SIGNUP_HOURS // 24} days."
        ),
    )


def send(email: str, company_name: str, token: str) -> bool:
    """Emails the link (run after the response, as a background task). Never raises, never logs the token or address."""

    try:
        notify.send_email([email], message(company_name, token))
    except notify.NotConfigured:
        logger.error("Verification email not sent: SMTP is not configured")
        return False
    except notify.DeliveryError as exc:
        logger.error("Verification email not sent: %s", exc)
        return False

    return True


# ============================================================
# CLEANUP OF ABANDONED SIGN-UPS (worker)
# ============================================================

def abandoned_companies(db: Session, now: Optional[datetime] = None, company_id: Optional[int] = None) -> list:
    """
    Companies of this region whose only user is an unverified OWNER created more than UNVERIFIED_SIGNUP_HOURS ago.
    A company with a second user (verified or not) or any verified user is never listed.
    """

    cutoff = (now or utcnow()) - timedelta(hours=UNVERIFIED_SIGNUP_HOURS)
    users_per_company = (
        db.query(User.company_id, func.count(User.id).label("n"))
        .group_by(User.company_id)
        .subquery()
    )

    query = (
        db.query(User.company_id)
        .join(Company, Company.id == User.company_id)
        .join(users_per_company, users_per_company.c.company_id == User.company_id)
        .filter(
            User.email_verified_at.is_(None),
            User.role == "OWNER",
            User.created_at < cutoff,
            users_per_company.c.n == 1,
            Company.region == deployment_region(),
        )
    )

    if company_id is not None:
        query = query.filter(User.company_id == company_id)

    return [cid for (cid,) in query.order_by(User.company_id)]


def cleanup_unverified(session_factory: Callable[[], Session], now: Optional[datetime] = None) -> dict:
    """Deletes the abandoned sign-ups, one transaction each; one failing never stops the others."""

    now = now or utcnow()
    result = {"deleted_companies": 0, "failed": 0}

    with session_factory() as db:
        company_ids = abandoned_companies(db, now)

    for company_id in company_ids:
        with session_factory() as db:
            try:
                # Checked again inside this transaction: the owner may have confirmed in the meantime.
                if not abandoned_companies(db, now, company_id):
                    continue

                privacy.hard_delete_company(db, company_id, now)
                result["deleted_companies"] += 1
            except Exception as exc:
                db.rollback()
                logger.error("Removing unverified sign-up %s failed: %s", company_id, type(exc).__name__)
                result["failed"] += 1

    return result
