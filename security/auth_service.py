"""
Authentication service.

Handles:
- Company + owner registration
- Login and token issue
- Refresh-token rotation and revocation
- Company user management
"""

from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import billing, privacy
from core.stock import ensure_default_location
from database.models import Company, CompanySettings, RefreshToken, User
from database.session import utcnow
from security.jwt import (
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES,
    TokenError,
    create_access_token,
    create_refresh_token,
    decode_token,
)
from security.password import (
    burn_verification_time,
    hash_password,
    verify_password,
)


class RegistrationError(ValueError):
    """Registration could not be completed."""


# Deliberately identical for "company exists" and "email exists" so
# the endpoint cannot be used to discover registered accounts.
REGISTRATION_CONFLICT = (
    "Registration could not be completed. If your company already uses "
    "this service, ask an administrator to add you."
)


# ============================================================
# REGISTER COMPANY + OWNER
# ============================================================

def register_user(db: Session, company_name: str, email: str, password: str) -> User:
    email = email.strip().lower()
    company_name = " ".join(company_name.split())

    if not company_name:
        raise RegistrationError("Company name is required.")

    company_exists = (
        db.query(Company.id).filter(Company.name.ilike(company_name)).first()
    )
    email_exists = db.query(User.id).filter(User.email == email).first()

    if company_exists or email_exists:
        raise RegistrationError(REGISTRATION_CONFLICT)

    try:
        company = Company(name=company_name, is_active=True)
        db.add(company)
        db.flush()

        db.add(CompanySettings(company_id=company.id))
        db.flush()

        # Every company starts with one default stock location.
        ensure_default_location(db, company.id)

        # 14-day trial when billing is on (core.billing).
        billing.start_subscription(db, company.id)

        user = User(
            company_id=company.id,
            email=email,
            password_hash=hash_password(password),
            role="OWNER",
            is_active=True,
        )
        db.add(user)
        db.commit()

    except IntegrityError as exc:
        # Lost a race with a concurrent registration.
        db.rollback()
        raise RegistrationError(REGISTRATION_CONFLICT) from exc

    db.refresh(user)
    return user


# ============================================================
# LOGIN
# ============================================================

def authenticate_user(db: Session, email: str, password: str) -> Optional[User]:
    email = email.strip().lower()

    user = db.query(User).filter(User.email == email).first()

    # No user, or an SSO-only account (SCIM / JIT, password_hash "!..."): same time spent, same answer.
    if user is None or user.password_hash.startswith("!"):
        burn_verification_time(password)
        return None

    if not verify_password(password, user.password_hash):
        return None

    if not user.is_active:
        return None

    company = db.get(Company, user.company_id)

    if company is None or not company.is_active:
        return None

    user.last_login_at = utcnow()
    db.commit()
    db.refresh(user)

    return user


def issue_tokens(db: Session, user: User) -> dict:
    # 3.2: every sign-in path (password, MFA, SSO, refresh) ends here. Another
    # region's company, or a company pending deletion (owners excepted): 403.
    privacy.check_sign_in(db, user)

    access_token = create_access_token(user.id, user.company_id, user.role)
    refresh_token, jti, expires_at = create_refresh_token(user.id, user.company_id)

    db.add(
        RefreshToken(
            user_id=user.id,
            jti=jti,
            expires_at=expires_at.replace(tzinfo=None),
        )
    )
    db.commit()

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        "user": user,
    }


# ============================================================
# REFRESH / LOGOUT
# ============================================================

def _load_refresh(db: Session, token: str):
    payload = decode_token(token, "refresh")

    record = (
        db.query(RefreshToken)
        .filter(RefreshToken.jti == payload.get("jti"))
        .first()
    )

    if record is None:
        raise TokenError("Unknown refresh token")

    return payload, record


def rotate_refresh_token(db: Session, token: str) -> dict:
    """
    Exchange a refresh token for a new access + refresh pair.

    The old refresh token is revoked. If a revoked token is presented
    again (possible theft), every session of that user is revoked.
    """

    payload, record = _load_refresh(db, token)

    if record.revoked_at is not None:
        (
            db.query(RefreshToken)
            .filter(
                RefreshToken.user_id == record.user_id,
                RefreshToken.revoked_at.is_(None),
            )
            .update({RefreshToken.revoked_at: utcnow()})
        )
        db.commit()
        raise TokenError("Refresh token reuse detected; all sessions revoked")

    user = db.get(User, record.user_id)

    if (
        user is None
        or not user.is_active
        or int(payload["company_id"]) != user.company_id
    ):
        raise TokenError("User is no longer allowed to sign in")

    company = db.get(Company, user.company_id)

    if company is None or not company.is_active:
        raise TokenError("Company is inactive")

    record.revoked_at = utcnow()
    db.commit()

    return issue_tokens(db, user)


def revoke_refresh_token(db: Session, token: str, user_id: int) -> None:
    try:
        _, record = _load_refresh(db, token)
    except TokenError:
        return

    if record.user_id == user_id and record.revoked_at is None:
        record.revoked_at = utcnow()
        db.commit()


def revoke_all_sessions(db: Session, user_id: int) -> None:
    (
        db.query(RefreshToken)
        .filter(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .update({RefreshToken.revoked_at: utcnow()})
    )
    db.commit()


# ============================================================
# USER MANAGEMENT (within a company)
# ============================================================

def create_company_user(db: Session, company_id: int, email: str, password: str, role: str) -> User:
    email = email.strip().lower()

    if db.query(User.id).filter(User.email == email).first():
        raise RegistrationError("A user with this email already exists.")

    # Plan limit on active users (402; no-op when billing is off).
    billing.check_limit(db, company_id, "max_users")

    user = User(
        company_id=company_id,
        email=email,
        password_hash=hash_password(password),
        role=role,
        is_active=True,
    )

    try:
        db.add(user)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise RegistrationError("A user with this email already exists.") from exc

    db.refresh(user)
    return user
