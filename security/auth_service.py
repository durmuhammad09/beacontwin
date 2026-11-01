"""
Authentication service.

Handles:
- Company + owner registration
- Login and token issue
- Refresh-token rotation and revocation
- Company user management
"""

from datetime import timedelta
from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import alerts, billing, privacy
from core.errors import AccessRefusedError
from core.stock import ensure_default_location
from database.models import Company, CompanySettings, RefreshToken, User
from database.session import utcnow
from security.jwt import (
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES,
    TokenError,
    create_access_token,
    create_refresh_token,
    decode_token,
    token_version,
)
from security.throttle import lock_minutes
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

def register_user(
    db: Session, company_name: str, email: str, password: str, verified: bool = True, terms_version: Optional[str] = None,
) -> User:
    """
    verified=False (3.12, REQUIRE_EMAIL_VERIFICATION): the owner cannot sign in until the emailed link is used.
    terms_version: the Terms of Service / Privacy Policy version the owner accepted at sign-up (stored with the time).
    """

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

        # 3.12: and with the recommended in-app alert rules, so its first nightly run raises alerts.
        if alerts.recommended_rules_on_signup():
            alerts.add_recommended_rules(db, company.id)

        # 14-day trial when billing is on (core.billing).
        billing.start_subscription(db, company.id)

        user = User(
            company_id=company.id,
            email=email,
            password_hash=hash_password(password),
            role="OWNER",
            is_active=True,
            terms_accepted_at=utcnow() if terms_version else None,
            terms_version=terms_version,
        )
        db.add(user)

        if not verified:
            # The column defaults to "verified now" (an explicit None at insert would get that default too).
            db.flush()
            user.email_verified_at = None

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

# Per-account throttling (3.12, security/throttle.py): the per-IP limit alone can be spread over many addresses.
def authenticate_user(db: Session, email: str, password: str) -> Optional[User]:
    email = email.strip().lower()

    user = db.query(User).filter(User.email == email).first()

    # No user, or an SSO-only account (SCIM / JIT, password_hash "!..."): same time spent, same answer.
    if user is None or user.password_hash.startswith("!"):
        burn_verification_time(password)
        return None

    now = utcnow()

    if user.locked_until is not None and user.locked_until > now:
        burn_verification_time(password)
        return None

    if not verify_password(password, user.password_hash):
        user.failed_login_count = (user.failed_login_count or 0) + 1
        minutes = lock_minutes(user.failed_login_count)
        user.locked_until = now + timedelta(minutes=minutes) if minutes else None
        db.commit()
        return None

    user.failed_login_count = 0
    user.locked_until = None

    if not user.is_active:
        return None

    company = db.get(Company, user.company_id)

    if company is None or not company.is_active:
        return None

    # 3.12: an unverified owner proved the password but is not signed in (the router answers 403 email_unverified).
    if user.email_verified_at is not None:
        user.last_login_at = utcnow()

    db.commit()
    db.refresh(user)

    return user


def issue_tokens(db: Session, user: User) -> dict:
    # 3.2: every sign-in path (password, MFA, SSO, refresh) ends here. Another
    # region's company, or a company pending deletion (owners excepted): 403.
    privacy.check_sign_in(db, user)

    # 3.12: never a session for an unconfirmed address (the sign-in routes refuse earlier, with a clearer answer).
    if user.email_verified_at is None:
        raise AccessRefusedError("Verify your email address first.")

    version = user.token_version or 0
    access_token = create_access_token(user.id, user.company_id, user.role, version)
    refresh_token, jti, expires_at = create_refresh_token(user.id, user.company_id, version)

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

    def reuse_detected() -> TokenError:
        (
            db.query(RefreshToken)
            .filter(
                RefreshToken.user_id == record.user_id,
                RefreshToken.revoked_at.is_(None),
            )
            .update({RefreshToken.revoked_at: utcnow()}, synchronize_session=False)
        )
        db.commit()
        return TokenError("Refresh token reuse detected; all sessions revoked")

    if record.revoked_at is not None:
        raise reuse_detected()

    user = db.get(User, record.user_id)

    if (
        user is None
        or not user.is_active
        or int(payload["company_id"]) != user.company_id
        or token_version(payload) != (user.token_version or 0)
    ):
        raise TokenError("User is no longer allowed to sign in")

    company = db.get(Company, user.company_id)

    if company is None or not company.is_active:
        raise TokenError("Company is inactive")

    # Claim the token atomically: of two concurrent refreshes with the same token only one
    # can flip revoked_at from NULL; the other is treated as reuse.
    claimed = (
        db.query(RefreshToken)
        .filter(RefreshToken.id == record.id, RefreshToken.revoked_at.is_(None))
        .update({RefreshToken.revoked_at: utcnow()}, synchronize_session=False)
    )

    if claimed != 1:
        db.rollback()
        raise reuse_detected()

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


def revoke_all_sessions(db: Session, user_id: int, end_access_tokens: bool = True) -> None:
    """
    Ends every session of the user: refresh tokens are revoked and (by default) the token version is
    bumped, so access tokens issued before stop working at once instead of when they expire.

    end_access_tokens=False keeps current access tokens until they expire (at most
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES): used when MFA is turned on, so the caller can still read the
    recovery codes they were just given.
    """

    (
        db.query(RefreshToken)
        .filter(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .update({RefreshToken.revoked_at: utcnow()})
    )

    if end_access_tokens:
        db.query(User).filter(User.id == user_id).update(
            {User.token_version: User.token_version + 1}, synchronize_session=False,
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
