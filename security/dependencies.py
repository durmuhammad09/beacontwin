from typing import Optional

from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from core import api_keys, billing, privacy, supplier_portal
from core.api_keys import ApiKeyPrincipal
from core.errors import PaymentRequiredError
from database.models import Company, User
from database.session import get_db
from observability.logs import bind as log_bind
from security.jwt import TokenError, decode_access_token, token_version
from security.middleware import api_key_within_limit


# auto_error=False so a missing header returns 401 (not 403).
security = HTTPBearer(auto_error=False)

# The public API's credential (core/api_keys.py); either this or a bearer token.
api_key_header = APIKeyHeader(
    name="X-API-Key", auto_error=False, scheme_name="ApiKey",
    description="A company API key (scdt_live_...), created by the account owner under Administration.",
)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


# ============================================================
# CURRENT USER
# ============================================================

def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    api_key: Optional[str] = Security(api_key_header),
    db: Session = Depends(get_db),
) -> User:
    if api_key:
        if credentials is not None:
            raise _unauthorized("Send either an API key or a bearer token, not both.")

        return _api_key_principal(request, api_key, db)

    if credentials is None or not credentials.credentials:
        raise _unauthorized("Not authenticated")

    try:
        payload = decode_access_token(credentials.credentials)
        user_id = int(payload["sub"])
        token_company_id = int(payload["company_id"])
    except (TokenError, KeyError, TypeError, ValueError):
        raise _unauthorized("Invalid or expired authentication token")

    user = db.get(User, user_id)

    if user is None or not user.is_active:
        raise _unauthorized("Invalid or expired authentication token")

    if user.company_id != token_company_id:
        raise _unauthorized("Invalid or expired authentication token")

    # 3.12: all sessions were revoked after this token was issued (password change, MFA, deactivation...).
    if token_version(payload) != (user.token_version or 0):
        raise _unauthorized("Invalid or expired authentication token")

    # 3.12: no sign-in path gives an unverified user a token; refused here too, so a future path cannot slip one through.
    if user.email_verified_at is None:
        raise _unauthorized("Invalid or expired authentication token")

    company = db.get(Company, user.company_id)

    if company is None or not company.is_active:
        raise HTTPException(status_code=403, detail="Company account is inactive")

    # Read by the audit middleware after the request completes.
    request.state.user_id = user.id
    request.state.company_id = user.company_id
    log_bind(company_id=user.company_id, user_id=user.id)  # 3.3: ids on every log line of this request

    # 3.2: another data region's company is never served; a company pending
    # deletion is locked (owner only: read, export, cancel). 403 otherwise.
    privacy.check_company_access(company, user.role, request.method, public_path(request))

    # Billing read-only mode: once a subscription has ended, every write of
    # that company gets 402, on every route (present and future), because
    # every authenticated route goes through here. Reads keep working.
    if request.method not in READ_METHODS and not _billing_exempt(public_path(request)):
        billing.assert_writable(db, user.company_id)

    return user


# ============================================================
# API KEYS (X-API-Key, see core/api_keys.py)
# ============================================================

# Never with a key, whatever its scope: OWNER powers and the user's own session.
API_KEY_BLOCKED_PREFIXES = ("/auth", "/users", "/billing", "/sso", "/subscription", "/api-keys", "/privacy")

# Need the admin scope for every method (a write key cannot use them)...
ADMIN_SCOPE_PREFIXES = ("/audit-logs", "/webhook-endpoints", "/supplier-contacts")  # 3.9: portal contacts
# ...or for writes (reading settings and rules is fine with any scope).
ADMIN_SCOPE_WRITE_PREFIXES = ("/settings", "/alert-rules", "/jobs", "/integrations")


def public_path(request: Request) -> str:
    """The route path without the /v1 version prefix."""

    path = request.url.path

    if path == "/v1" or path.startswith("/v1/"):
        return path[3:] or "/"

    return path


def _under(path: str, prefixes) -> bool:
    return any(path == p or path.startswith(p + "/") for p in prefixes)


def _forbidden(detail: str) -> HTTPException:
    return HTTPException(status_code=403, detail=detail)


def _api_key_principal(request: Request, key: str, db: Session) -> ApiKeyPrincipal:
    try:
        principal = api_keys.authenticate(db, key)
    except api_keys.ApiKeysNotConfigured:
        raise _unauthorized("API keys are not enabled on this server.") from None

    if principal is None:
        raise _unauthorized("Invalid, expired or revoked API key")

    company = db.get(Company, principal.company_id)

    if company is None or not company.is_active:
        raise HTTPException(status_code=403, detail="Company account is inactive")

    # Audit (key id, never the key), metering and the per-key rate-limit bucket.
    request.state.user_id = principal.id
    request.state.company_id = principal.company_id
    request.state.api_key_id = principal.api_key_id
    request.state.api_key_prefix = principal.prefix
    log_bind(company_id=principal.company_id, user_id=principal.id)

    path = public_path(request)

    if _under(path, API_KEY_BLOCKED_PREFIXES):
        raise _forbidden("API keys cannot be used here; sign in to the dashboard instead.")

    # 3.2: never for another region's company, nor while the company is pending deletion.
    privacy.check_company_access(company, None, request.method, path)

    if principal.scope != "admin" and (
        _under(path, ADMIN_SCOPE_PREFIXES)
        or (request.method not in READ_METHODS and _under(path, ADMIN_SCOPE_WRITE_PREFIXES))
    ):
        raise _forbidden("This API key's scope does not allow this action (admin scope required).")

    if not api_key_within_limit(principal.prefix):
        raise HTTPException(status_code=429, detail="Rate limit exceeded for this API key.", headers={"Retry-After": "60"})

    # API access is an integration: with billing on, the plan must include it.
    # Read-only mode (ended subscription) still blocks writes below; reads work.
    if billing.enabled() and not billing.entitlements(db, principal.company_id).limits.get("integrations_allowed"):
        raise PaymentRequiredError(
            "Your plan does not include API access. The account owner can upgrade the plan under Billing."
        )

    if request.method not in READ_METHODS and not _billing_exempt(path):
        billing.assert_writable(db, principal.company_id)

    return principal


# ============================================================
# BILLING READ-ONLY MODE
# ============================================================

READ_METHODS = {"GET", "HEAD", "OPTIONS"}

# Still allowed when read-only: signing in and out, passwords, and billing
# itself (so the owner can pay). The webhook has no user and never gets here.
# 3.2: /privacy too: an ended subscription must not stop a data export or an account deletion.
BILLING_EXEMPT_PREFIXES = ("/auth/", "/billing", "/privacy")

# POSTs that only compute from existing data (no writes); the AI assistant
# is not here, it is a plan feature.
BILLING_EXEMPT_POSTS = {
    "/forecast", "/simulate-scenario", "/find-alternative-suppliers", "/network/disruption", "/tariff-scenarios/simulate",
}


def _billing_exempt(path: str) -> bool:
    return path.startswith(BILLING_EXEMPT_PREFIXES) or path in BILLING_EXEMPT_POSTS


# ============================================================
# ROLE CHECK
# ============================================================

def require_roles(*allowed_roles):
    """
    Dependency factory: the role is read from the database user
    (not the token), so a role change takes effect immediately.
    """

    def role_checker(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in allowed_roles:
            raise HTTPException(
                status_code=403,
                detail="You do not have permission to perform this action.",
            )

        return current_user

    return role_checker


require_admin = require_roles("OWNER", "ADMIN")
require_owner = require_roles("OWNER")
# 3.9: purchasing (create, submit, send, receive purchase orders); BUYER has no other write access.
require_purchasing = require_roles("OWNER", "ADMIN", "BUYER")
# 3.10: planning (create, run, share and delete saved what-if scenarios); the same people as purchasing.
require_planning = require_roles("OWNER", "ADMIN", "BUYER")


# ============================================================
# SUPPLIER PORTAL (3.9, see core/supplier_portal.py)
# ============================================================

def get_portal_contact(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    api_key: Optional[str] = Security(api_key_header),
    db: Session = Depends(get_db),
):
    """
    The supplier contact of a portal access token. User tokens, refresh tokens and API keys are refused:
    the portal is the only place a supplier token works, and the only one a user token does not.
    """

    if api_key:
        raise _unauthorized("API keys cannot be used on the supplier portal.")

    if credentials is None or not credentials.credentials:
        raise _unauthorized("Not authenticated")

    try:
        payload = supplier_portal.decode(credentials.credentials, supplier_portal.ACCESS_TYPE)
        contact = supplier_portal.contact_for(db, payload)
    except TokenError:
        raise _unauthorized("Invalid or expired authentication token") from None

    # Audit: the company and the contact (never a users id: a contact is not a user).
    request.state.company_id = contact.company_id
    request.state.supplier_contact_id = contact.id
    log_bind(company_id=contact.company_id)

    if request.method not in READ_METHODS:
        billing.assert_writable(db, contact.company_id)

    return contact
