"""
Public API keys: let a company's own systems call the API (/v1) without a
user session.

Format
    scdt_live_<prefix>_<secret>
    prefix   12 hex characters: public, unique, shown in key lists and used
             to find the key (and as its rate-limit bucket)
    secret   secrets.token_urlsafe(32): 256 random bits

Storage
    Only the prefix and HMAC-SHA256(API_KEY_PEPPER, whole key) are stored.
    The key is shown once, when it is created, and cannot be shown again.
    Verification finds the row by prefix (unique index) and compares the
    HMAC in constant time.

Why HMAC and not Argon2 (used for passwords)
    Argon2 is deliberately slow to protect low-entropy, human-chosen
    passwords. A key holds 256 random bits: no amount of hashing speed makes
    guessing it feasible, while a slow hash on EVERY API call would cost tens
    of milliseconds of CPU per request and turn key checks into a denial-of-
    service lever. The pepper lives only in the environment, so a copy of
    the database alone does not even allow checking a guessed key.
    Changing API_KEY_PEPPER invalidates every key.

Authorisation
    A key acts for the company with a role derived from its scope, never
    above its creator's current role and never OWNER:
        read   -> VIEWER  (all reads)
        write  -> ADMIN   (data writes; not settings, webhooks or the audit log)
        admin  -> ADMIN   (also settings, alert rules, jobs, webhooks, audit log)
    A creator who is now a BUYER (3.9) caps write / admin keys at BUYER (purchasing only). A key never
    approves purchase orders, whatever its scope (core/po_workflow.py).
    Users, billing, SSO, sessions and key management never accept a key
    (security.dependencies). A key stops working when it is revoked, when it
    expires, or when the user who created it is deactivated.
"""

import hashlib
import hmac
import os
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from core.errors import ConflictError, NotFoundError
from database.models import API_KEY_SCOPES, ApiKey, User
from database.session import utcnow


KEY_PREFIX = "scdt_live_"
PREFIX_LENGTH = 12
SECRET_LENGTH = 43  # len(secrets.token_urlsafe(32))
_KEY_PATTERN = re.compile(
    rf"^{KEY_PREFIX}(?P<prefix>[0-9a-f]{{{PREFIX_LENGTH}}})_[A-Za-z0-9_-]{{{SECRET_LENGTH}}}$"
)

MIN_PEPPER_BYTES = 32
DEFAULT_EXPIRY_DAYS = 365
MAX_EXPIRY_DAYS = 730
MAX_ACTIVE_KEYS = 50

# last_used_at is written at most this often per key (not on every request).
LAST_USED_RESOLUTION = timedelta(seconds=60)

SCOPE_RANK = {"read": 1, "write": 2, "admin": 3}
SCOPE_ROLE = {"read": "VIEWER", "write": "ADMIN", "admin": "ADMIN"}
ROLE_RANK = {"VIEWER": 1, "BUYER": 2, "ADMIN": 3, "OWNER": 4}  # BUYER: 3.9


class ApiKeysNotConfigured(RuntimeError):
    """API_KEY_PEPPER is not set: keys can be neither created nor used."""


# ============================================================
# CONFIGURATION
# ============================================================

def validate_pepper(value) -> Optional[str]:
    """None when unset (keys disabled); the pepper when usable; RuntimeError when weak."""

    if value is None or not str(value).strip():
        return None

    value = str(value).strip()

    if value.upper().startswith("CHANGE_ME"):
        raise RuntimeError("API_KEY_PEPPER is still the example placeholder; generate a random value.")

    if len(value.encode("utf-8")) < MIN_PEPPER_BYTES:
        raise RuntimeError(f"API_KEY_PEPPER must be at least {MIN_PEPPER_BYTES} bytes.")

    return value


def _pepper() -> bytes:
    value = validate_pepper(os.getenv("API_KEY_PEPPER"))

    if value is None:
        raise ApiKeysNotConfigured("API keys are not enabled on this server.")

    return value.encode("utf-8")


def enabled() -> bool:
    try:
        return validate_pepper(os.getenv("API_KEY_PEPPER")) is not None
    except RuntimeError:
        return False


# ============================================================
# KEYS
# ============================================================

def generate() -> Tuple[str, str]:
    """A new (key, prefix)."""

    prefix = secrets.token_hex(PREFIX_LENGTH // 2)
    return f"{KEY_PREFIX}{prefix}_{secrets.token_urlsafe(32)}", prefix


def parse_prefix(key) -> Optional[str]:
    """The prefix of a well-formed key, else None (no database lookup for junk)."""

    if not isinstance(key, str) or len(key) > 120:
        return None

    match = _KEY_PATTERN.match(key.strip())
    return match.group("prefix") if match else None


def hash_key(key: str) -> str:
    return hmac.new(_pepper(), key.strip().encode("utf-8"), hashlib.sha256).hexdigest()


def normalise_scopes(scopes: Sequence[str]) -> List[str]:
    """Sorted, unique, valid scopes; ValueError otherwise."""

    cleaned = sorted({str(s).strip().lower() for s in scopes or []}, key=lambda s: SCOPE_RANK.get(s, 0))

    if not cleaned or any(s not in API_KEY_SCOPES for s in cleaned):
        raise ValueError(f"scopes must be one or more of: {', '.join(API_KEY_SCOPES)}.")

    return cleaned


def top_scope(scopes: Sequence[str]) -> str:
    """The widest scope (write implies read, admin implies write)."""

    valid = [s for s in scopes or [] if s in SCOPE_RANK]
    return max(valid, key=SCOPE_RANK.get) if valid else "read"


def role_for(scope: str, creator_role: str) -> str:
    """The scope's role, capped by the creator's current role; never OWNER."""

    role = SCOPE_ROLE[scope]

    if ROLE_RANK.get(creator_role, 0) < ROLE_RANK[role]:
        role = creator_role if creator_role in ("VIEWER", "BUYER", "ADMIN") else "VIEWER"

    return role


# ============================================================
# MANAGEMENT (owner, through the dashboard)
# ============================================================

def create(
    db: Session, company_id: int, user_id: int, name: str, scopes: Sequence[str],
    expires_in_days: Optional[int] = DEFAULT_EXPIRY_DAYS, now: Optional[datetime] = None,
) -> Tuple[ApiKey, str]:
    """Create and commit a key. Returns (row, key): the key is never retrievable again."""

    now = now or utcnow()
    scopes = normalise_scopes(scopes)
    days = DEFAULT_EXPIRY_DAYS if expires_in_days is None else int(expires_in_days)

    if not 1 <= days <= MAX_EXPIRY_DAYS:
        raise ValueError(f"expires_in_days must be between 1 and {MAX_EXPIRY_DAYS}.")

    _pepper()  # ApiKeysNotConfigured before anything is written

    active = (
        db.query(ApiKey.id)
        .filter(ApiKey.company_id == company_id, ApiKey.revoked_at.is_(None))
        .filter((ApiKey.expires_at.is_(None)) | (ApiKey.expires_at > now))
        .count()
    )

    if active >= MAX_ACTIVE_KEYS:
        raise ConflictError(f"A company can have at most {MAX_ACTIVE_KEYS} active API keys. Revoke unused keys first.")

    key, prefix = generate()
    row = ApiKey(
        company_id=company_id, name=name, prefix=prefix, hashed_key=hash_key(key), scopes=scopes,
        created_by=user_id, created_at=now, expires_at=now + timedelta(days=days),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row, key


def list_keys(db: Session, company_id: int) -> List[ApiKey]:
    return (
        db.query(ApiKey)
        .filter(ApiKey.company_id == company_id)
        .order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
        .all()
    )


def get_key(db: Session, company_id: int, key_id: int) -> ApiKey:
    row = db.query(ApiKey).filter(ApiKey.id == key_id, ApiKey.company_id == company_id).first()

    if row is None:
        raise NotFoundError("API key not found.")

    return row


def revoke(db: Session, company_id: int, key_id: int, user_id: int, now: Optional[datetime] = None) -> ApiKey:
    """Revoke (idempotent: an already revoked key keeps its first revocation)."""

    row = get_key(db, company_id, key_id)

    if row.revoked_at is None:
        row.revoked_at, row.revoked_by = now or utcnow(), user_id
        db.commit()
        db.refresh(row)

    return row


def status_of(row: ApiKey, now: Optional[datetime] = None) -> str:
    now = now or utcnow()

    if row.revoked_at is not None:
        return "REVOKED"

    if row.expires_at is not None and row.expires_at <= now:
        return "EXPIRED"

    return "ACTIVE"


# ============================================================
# AUTHENTICATION (every API call with X-API-Key)
# ============================================================

@dataclass
class ApiKeyPrincipal:
    """
    Stands in for the User on requests made with a key. id is the creator's
    user id (for created_by / user_id columns); the audit log records the
    key id too. Never an ORM object, so nothing on it can be saved by accident.
    """

    id: int
    company_id: int
    role: str
    api_key_id: int
    prefix: str
    scope: str
    email: Optional[str] = None
    is_active: bool = True
    is_api_key: bool = True


def authenticate(db: Session, key: str, now: Optional[datetime] = None) -> Optional[ApiKeyPrincipal]:
    """
    The principal for a valid key, else None (unknown, wrong secret, revoked,
    expired, or its creator deactivated or moved). Raises ApiKeysNotConfigured
    without a pepper.
    """

    now = now or utcnow()
    digest = hash_key(key) if isinstance(key, str) else ""
    prefix = parse_prefix(key)

    if prefix is None:
        return None

    row = db.query(ApiKey).filter(ApiKey.prefix == prefix).first()

    if row is None or not hmac.compare_digest(row.hashed_key, digest):
        return None

    if status_of(row, now) != "ACTIVE" or row.created_by is None:
        return None

    creator = db.get(User, row.created_by)

    if creator is None or not creator.is_active or creator.company_id != row.company_id:
        return None

    scope = top_scope(row.scopes)
    principal = ApiKeyPrincipal(
        id=creator.id, company_id=row.company_id, role=role_for(scope, creator.role),
        api_key_id=row.id, prefix=row.prefix, scope=scope,
    )

    if row.last_used_at is None or row.last_used_at < now - LAST_USED_RESOLUTION:
        # Conditional, so concurrent requests write it once a minute at most.
        db.query(ApiKey).filter(
            ApiKey.id == row.id,
            (ApiKey.last_used_at.is_(None)) | (ApiKey.last_used_at < now - LAST_USED_RESOLUTION),
        ).update({ApiKey.last_used_at: now}, synchronize_session=False)
        db.commit()

    return principal
