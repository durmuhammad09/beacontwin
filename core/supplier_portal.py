"""
Supplier portal (3.9): supplier contacts, invitations, sign-in and portal tokens.

Security model
    * A supplier contact is its own principal (table supplier_contacts), never a users row: no role, no
      company-user code path can see it. It belongs to ONE supplier of ONE company.
    * Invitation: an ADMIN invites an email for a supplier. A 256-bit random token is emailed (link to
      SUPPLIER_PORTAL_URL); only its SHA-256 is stored. It expires after SUPPLIER_INVITE_DAYS, works once,
      and a resend replaces it. Accepting sets the password (Argon2, the users' password rules).
    * Sign-in: POST /portal/auth/login. After 5 consecutive failures sign-in is refused for 1, 2, 4, 8 and
      then at most 15 minutes (security/throttle.py; tries while refused are not counted, the answer stays
      the generic 401, so it reveals nothing). The same email may be a
      contact of several companies (one account each, own password); when one password opens more than one,
      the caller picks the account (account_id).
    * Tokens: an access token (SUPPLIER_ACCESS_TOKEN_MINUTES, default 30) with type "supplier", audience
      "supplier-portal", sub "supplier:<id>" and the claims company_id, supplier_id, contact_id and ver (the
      contact's session_version); a refresh token (type "supplier_refresh", SUPPLIER_REFRESH_TOKEN_DAYS)
      whose jti is stored in supplier_portal_sessions and rotated on every use (reuse revokes them all).
      get_current_user only accepts type "access" without an audience, so a supplier token never opens a
      company endpoint; the portal dependency only accepts supplier tokens (no user token, no API key).
    * Deactivation (or a new password) bumps session_version and revokes the sessions: every token of the
      contact stops working on its next request.
"""

import hashlib
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

import jwt
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import notify, privacy
from core.errors import ConflictError, NotFoundError
from database.models import Company, PurchaseOrderEvent, Supplier, SupplierContact, SupplierPortalSession
from database.session import utcnow
from security.jwt import JWT_ALGORITHM, JWT_SECRET_KEY, TokenError, validate_int_setting
from security.password import burn_verification_time, hash_password, password_problems, verify_password
from security.throttle import lock_minutes


AUDIENCE = "supplier-portal"
ACCESS_TYPE = "supplier"
REFRESH_TYPE = "supplier_refresh"
MAX_CONTACTS_PER_SUPPLIER = 25
MAX_ACCOUNTS_PER_EMAIL = 10


def invite_days() -> int:
    return validate_int_setting("SUPPLIER_INVITE_DAYS", os.getenv("SUPPLIER_INVITE_DAYS"), 7, 1, 30)


def access_minutes() -> int:
    return validate_int_setting(
        "SUPPLIER_ACCESS_TOKEN_MINUTES", os.getenv("SUPPLIER_ACCESS_TOKEN_MINUTES"), 30, 5, 120
    )


def refresh_days() -> int:
    return validate_int_setting("SUPPLIER_REFRESH_TOKEN_DAYS", os.getenv("SUPPLIER_REFRESH_TOKEN_DAYS"), 7, 1, 30)


def portal_url() -> str:
    return (os.getenv("SUPPLIER_PORTAL_URL") or "http://localhost:8502").strip().rstrip("/")


def validate_env() -> None:
    """Called at start-up: bad values stop the app instead of failing at the first invitation."""

    invite_days(), access_minutes(), refresh_days()
    url = portal_url()

    if not url.startswith(("https://", "http://")):
        raise RuntimeError("SUPPLIER_PORTAL_URL must start with https:// (or http:// for local development).")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _clean_email(email: str) -> str:
    return (email or "").strip().lower()


# ============================================================
# CONTACT MANAGEMENT (company ADMIN)
# ============================================================

def get_contact(db: Session, company_id: int, contact_id: int) -> SupplierContact:
    contact = (
        db.query(SupplierContact)
        .filter(SupplierContact.id == contact_id, SupplierContact.company_id == company_id)
        .first()
    )

    if contact is None:
        raise NotFoundError("Supplier contact not found.")

    return contact


def list_contacts(db: Session, company_id: int, supplier_id: Optional[int] = None) -> List[SupplierContact]:
    query = db.query(SupplierContact).filter(SupplierContact.company_id == company_id)

    if supplier_id is not None:
        query = query.filter(SupplierContact.supplier_id == supplier_id)

    return query.order_by(SupplierContact.supplier_id, SupplierContact.email).all()


def _new_invite(contact: SupplierContact, user_id: Optional[int], now: datetime) -> str:
    token = secrets.token_urlsafe(32)
    contact.invite_token_hash = _hash(token)
    contact.invite_expires_at = now + timedelta(days=invite_days())
    contact.invited_by, contact.invited_at = user_id, now
    return token


def invite(
    db: Session, company_id: int, user_id: int, supplier_id: int, email: str, name: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Tuple[SupplierContact, str]:
    """A new contact with a pending invitation. Returns (contact, token); the token is only emailed."""

    now = now or utcnow()
    email = _clean_email(email)
    supplier = db.query(Supplier).filter(Supplier.id == supplier_id, Supplier.company_id == company_id).first()

    if supplier is None:
        raise NotFoundError("Supplier not found.")

    if db.query(SupplierContact.id).filter(SupplierContact.company_id == company_id, SupplierContact.email == email).first():
        raise ConflictError("This email is already a supplier contact of your company.")

    count = db.query(SupplierContact.id).filter(
        SupplierContact.company_id == company_id, SupplierContact.supplier_id == supplier_id
    ).count()

    if count >= MAX_CONTACTS_PER_SUPPLIER:
        raise ConflictError(f"A supplier can have at most {MAX_CONTACTS_PER_SUPPLIER} contacts.")

    contact = SupplierContact(
        company_id=company_id, supplier_id=supplier_id, email=email, name=(name or "").strip() or None,
        is_active=True, created_at=now,
    )
    token = _new_invite(contact, user_id, now)
    db.add(contact)

    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise ConflictError("This email is already a supplier contact of your company.") from None

    return contact, token


def resend(db: Session, company_id: int, contact_id: int, user_id: int, now: Optional[datetime] = None) -> Tuple[SupplierContact, str]:
    """A new invitation (the previous link stops working). Also how an ADMIN lets a contact reset a password."""

    contact = get_contact(db, company_id, contact_id)

    if not contact.is_active:
        raise ConflictError("This contact is deactivated; reactivate it first.")

    return contact, _new_invite(contact, user_id, now or utcnow())


def set_active(db: Session, company_id: int, contact_id: int, active: bool, now: Optional[datetime] = None) -> SupplierContact:
    contact = get_contact(db, company_id, contact_id)

    if not active and contact.is_active:
        contact.is_active = False
        contact.deactivated_at = now or utcnow()
        contact.invite_token_hash = contact.invite_expires_at = None
        revoke_all(db, contact)
    elif active and not contact.is_active:
        contact.is_active, contact.deactivated_at = True, None
        contact.failed_logins, contact.locked_until = 0, None

    return contact


def revoke_all(db: Session, contact: SupplierContact) -> None:
    """Every token of the contact stops working now: access tokens by version, refresh tokens by session."""

    contact.session_version = (contact.session_version or 0) + 1
    db.query(SupplierPortalSession).filter(
        SupplierPortalSession.company_id == contact.company_id, SupplierPortalSession.contact_id == contact.id,
        SupplierPortalSession.revoked_at.is_(None),
    ).update({SupplierPortalSession.revoked_at: utcnow()}, synchronize_session=False)


def delete_contact(db: Session, company_id: int, contact_id: int) -> None:
    """Erase a contact (personal data). History rows keep the event and lose the actor reference."""

    contact = get_contact(db, company_id, contact_id)
    # What the foreign keys do in PostgreSQL, done explicitly so every database behaves the same.
    db.query(PurchaseOrderEvent).filter(
        PurchaseOrderEvent.company_id == company_id, PurchaseOrderEvent.actor_contact_id == contact.id,
    ).update({PurchaseOrderEvent.actor_contact_id: None}, synchronize_session=False)
    db.query(SupplierPortalSession).filter(
        SupplierPortalSession.company_id == company_id, SupplierPortalSession.contact_id == contact.id,
    ).delete(synchronize_session=False)
    db.delete(contact)


def delete_supplier_contacts(db: Session, company_id: int, supplier_id: int) -> None:
    """A supplier is being deleted: its contacts (and their sessions) go with it."""

    for (contact_id,) in db.query(SupplierContact.id).filter(
        SupplierContact.company_id == company_id, SupplierContact.supplier_id == supplier_id,
    ).all():
        delete_contact(db, company_id, contact_id)


def invitation_message(company: Company, supplier: Supplier, token: str) -> notify.Message:
    return notify.Message(
        subject=f"{company.name} invites you to its supplier portal",
        lines=[
            f"{company.name} uses a supplier portal to share purchase orders with {supplier.name}.",
            f"Set your password here (the link works once, for {invite_days()} days): "
            f"{portal_url()}/?invite={token}",
        ],
        footer="If you did not expect this email, you can ignore it.",
    )


def email_invitation(db: Session, contact: SupplierContact, token: str) -> Optional[str]:
    """Send the invitation; None when sent, else a warning (never raises, never contains the token)."""

    company = db.get(Company, contact.company_id)
    supplier = db.query(Supplier).filter(Supplier.id == contact.supplier_id, Supplier.company_id == contact.company_id).first()

    try:
        notify.send_email([contact.email], invitation_message(company, supplier, token))
    except notify.NotConfigured:
        return "Email is not configured on this server (SMTP), so the invitation was not sent. Configure SMTP, then resend."
    except notify.DeliveryError as exc:
        return f"The invitation could not be delivered ({exc}). Resend it later."

    return None


# ============================================================
# INVITATION ACCEPTANCE, SIGN-IN, TOKENS
# ============================================================

class PortalAuthError(Exception):
    """Sign-in or token refused (HTTP 401). str() is generic and safe to show."""


class AccountChoice(Exception):
    """One password opens several accounts: the caller must pick one (HTTP 409 with the list)."""

    def __init__(self, contacts: List[SupplierContact]):
        super().__init__("Choose the account to sign in to.")
        self.contacts = contacts


def accept_invitation(db: Session, token: str, password: str, now: Optional[datetime] = None) -> SupplierContact:
    now = now or utcnow()
    problems = password_problems(password or "")

    if problems:
        raise ValueError("Password must contain " + ", ".join(problems) + ".")

    contact = (
        db.query(SupplierContact)
        .filter(SupplierContact.invite_token_hash == _hash(token or ""))
        .with_for_update()
        .first()
    )

    if contact is None or not contact.is_active or contact.invite_expires_at is None or contact.invite_expires_at <= now:
        raise PortalAuthError("This invitation link is invalid or has expired. Ask your customer to send a new one.")

    if not _company_ok(db, contact):
        raise PortalAuthError("This invitation link is invalid or has expired. Ask your customer to send a new one.")

    contact.password_hash = hash_password(password)
    contact.invite_token_hash = contact.invite_expires_at = None  # single use
    contact.accepted_at = contact.accepted_at or now
    contact.failed_logins, contact.locked_until = 0, None
    revoke_all(db, contact)  # a reset password ends every older session
    return contact


def _company_ok(db: Session, contact: SupplierContact) -> bool:
    company = db.get(Company, contact.company_id)

    if company is None or not company.is_active:
        return False

    try:
        privacy.check_company_access(company, None)
    except Exception:
        return False

    return True


def authenticate(
    db: Session, email: str, password: str, account_id: Optional[int] = None, now: Optional[datetime] = None,
) -> SupplierContact:
    now = now or utcnow()
    candidates = (
        db.query(SupplierContact)
        .filter(SupplierContact.email == _clean_email(email), SupplierContact.password_hash.isnot(None))
        .order_by(SupplierContact.id)
        .limit(MAX_ACCOUNTS_PER_EMAIL)
        .all()
    )

    if account_id is not None:
        candidates = [c for c in candidates if c.id == account_id]

    if not candidates:
        burn_verification_time(password)
        raise PortalAuthError("Invalid email or password.")

    matched = [c for c in candidates if verify_password(password, c.password_hash)]
    usable = [
        c for c in matched
        if c.is_active and (c.locked_until is None or c.locked_until <= now) and _company_ok(db, c)
    ]

    if not matched:
        # 3.12: a growing delay instead of a fixed 15-minute lock, and tries while refused are not
        # counted, so knowing a contact's email is not enough to keep them locked out.
        for c in candidates:
            if c.locked_until is not None and c.locked_until > now:
                continue

            c.failed_logins = (c.failed_logins or 0) + 1
            minutes = lock_minutes(c.failed_logins)
            c.locked_until = now + timedelta(minutes=minutes) if minutes else None

        db.commit()
        raise PortalAuthError("Invalid email or password.")

    if not usable:
        raise PortalAuthError("Invalid email or password.")

    if len(usable) > 1:
        raise AccountChoice(usable)

    contact = usable[0]
    contact.failed_logins, contact.locked_until, contact.last_login_at = 0, None, now
    return contact


def _encode(payload: dict) -> str:
    return jwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)


def issue_tokens(db: Session, contact: SupplierContact) -> dict:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": f"supplier:{contact.id}", "aud": AUDIENCE, "company_id": contact.company_id,
        "supplier_id": contact.supplier_id, "contact_id": contact.id, "ver": contact.session_version or 0, "iat": now,
    }
    access = _encode({**claims, "type": ACCESS_TYPE, "exp": now + timedelta(minutes=access_minutes())})
    jti = uuid.uuid4().hex
    expires = now + timedelta(days=refresh_days())
    refresh = _encode({**claims, "type": REFRESH_TYPE, "jti": jti, "exp": expires})
    db.add(SupplierPortalSession(
        company_id=contact.company_id, contact_id=contact.id, jti=jti, expires_at=expires.replace(tzinfo=None),
    ))
    db.commit()
    return {
        "access_token": access, "refresh_token": refresh, "token_type": "bearer",
        "expires_in": access_minutes() * 60, "contact": contact,
    }


def decode(token: str, expected_type: str) -> dict:
    try:
        payload = jwt.decode(
            token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM], audience=AUDIENCE,
            options={"require": ["exp", "sub", "type", "aud"]},
        )
    except jwt.PyJWTError as exc:
        raise TokenError("Invalid or expired token") from exc

    if payload.get("type") != expected_type:
        raise TokenError("Wrong token type")

    for claim in ("company_id", "supplier_id", "contact_id", "ver"):
        if not isinstance(payload.get(claim), int):
            raise TokenError("Token is missing its scope")

    if payload["sub"] != f"supplier:{payload['contact_id']}":
        raise TokenError("Token subject mismatch")

    return payload


def contact_for(db: Session, payload: dict) -> SupplierContact:
    """The contact a valid token belongs to, if it may still act (else TokenError)."""

    contact = db.get(SupplierContact, payload["contact_id"])

    if (
        contact is None or not contact.is_active or contact.company_id != payload["company_id"]
        or contact.supplier_id != payload["supplier_id"] or (contact.session_version or 0) != payload["ver"]
    ):
        raise TokenError("Session ended")

    supplier = db.query(Supplier.id).filter(Supplier.id == contact.supplier_id, Supplier.company_id == contact.company_id).first()

    if supplier is None or not _company_ok(db, contact):
        raise TokenError("Session ended")

    return contact


def rotate(db: Session, token: str) -> dict:
    payload = decode(token, REFRESH_TYPE)
    record = (
        db.query(SupplierPortalSession)
        .filter(SupplierPortalSession.jti == payload.get("jti"), SupplierPortalSession.company_id == payload["company_id"])
        .with_for_update()
        .first()
    )

    if record is None or record.contact_id != payload["contact_id"]:
        raise TokenError("Unknown refresh token")

    if record.revoked_at is not None:
        contact = db.get(SupplierContact, record.contact_id)

        if contact is not None:
            revoke_all(db, contact)  # reuse of a rotated token: possible theft

        db.commit()
        raise TokenError("Refresh token reuse detected")

    contact = contact_for(db, payload)
    record.revoked_at = utcnow()
    db.flush()
    return issue_tokens(db, contact)


def logout(db: Session, contact: SupplierContact) -> None:
    revoke_all(db, contact)
    db.commit()
