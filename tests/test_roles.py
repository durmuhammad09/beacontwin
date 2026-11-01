"""
Role matrix, discovered from the routers so new endpoints are checked
automatically:

    VIEWER  read-only: every write endpoint returns 403
    BUYER   (3.9) reads everything; writes only purchase orders (BUYER_WRITES)
    ADMIN   manages data and settings, but not users
    OWNER   the only role that can manage users (and, later, billing/SSO)

The supplier portal (/portal, 3.9) is not a company-user API: its routes are guarded by get_portal_contact
(supplier tokens only, tests/test_supplier_portal.py), so they are checked separately below.
"""

import re

import pytest
from fastapi.routing import APIRoute

from tests.conftest import PASSWORD, auth_header, register

PUBLIC = {("POST", "/auth/register"), ("POST", "/auth/login"), ("POST", "/auth/refresh")}

# 3.12 email verification: the emailed one-time token is the credential; resend always answers the same (no data).
PUBLIC |= {("POST", "/auth/verify-email"), ("POST", "/auth/resend-verification")}

# 3.12 password reset: the emailed one-time token is the credential; forgot-password always answers the same (no data).
PUBLIC |= {("POST", "/auth/forgot-password"), ("POST", "/auth/reset-password")}

# Liveness and the API banner (main.py): no data.
PUBLIC |= {("GET", "/health"), ("GET", "/")}

# 3.3 probes and metrics: no JWT by design. live / ready return component states only (no data, hosts or errors);
# /metrics is 404 unless METRICS_ENABLED and then needs the METRICS_TOKEN bearer (tests/test_observability.py).
PUBLIC |= {("GET", "/health/live"), ("GET", "/health/ready"), ("GET", "/metrics")}

# No JWT by design: authenticated by the provider's webhook signature (tests/test_billing.py).
PUBLIC |= {("POST", "/billing/webhooks/{provider}")}

# No JWT by design (Shopify calls them, not a signed-in user): the callback is authenticated by the query HMAC plus a
# single-use state bound to company/integration/user, the webhook by the HMAC of the raw body (tests/test_integration_shopify.py).
PUBLIC |= {("GET", "/shopify/oauth/callback"), ("POST", "/shopify/webhooks")}

# 3.1 SSO sign-in: no JWT by design (the user is not signed in yet). They live under /auth/sso, NOT under the
# OWNER-only /sso prefix. discover reveals only whether a verified domain has SSO; start / metadata name a config;
# the OIDC callback and SAML ACS need a one-time state + a signed IdP answer; exchange a one-time login code
# (tests/test_sso.py). /auth/mfa/verify needs the mfa_token from a correct password plus a TOTP / recovery code.
PUBLIC |= {
    ("POST", "/auth/sso/discover"), ("GET", "/auth/sso/{config_id}/start"), ("GET", "/auth/sso/oidc/callback"),
    ("POST", "/auth/sso/saml/acs"), ("GET", "/auth/sso/saml/{config_id}/metadata"), ("POST", "/auth/sso/exchange"),
    ("POST", "/auth/mfa/verify"),
}

# 3.1 SCIM: no JWT by design, authenticated by the company's SCIM bearer token (scim_principal), scoped to its
# company, never OWNER-granting and unable to modify OWNER accounts (tests/test_scim.py).
SCIM_ROUTES = {
    (method, f"/scim/v2/{path}")
    for path in ("ServiceProviderConfig", "ResourceTypes", "Schemas", "Users", "Users/{user_id}", "Groups", "Groups/{group_id}")
    for method in ("GET", "POST", "PUT", "PATCH", "DELETE")
}
PUBLIC |= SCIM_ROUTES

# 3.9 supplier portal sign-in: no JWT by design (the contact is not signed in yet). login takes a password (rate
# limited, lockout), accept-invite a single-use hashed invitation token, refresh a rotated refresh token.
PORTAL_PUBLIC = {("POST", "/portal/auth/login"), ("POST", "/portal/auth/accept-invite"), ("POST", "/portal/auth/refresh")}
PUBLIC |= PORTAL_PUBLIC

# 3.9: the only writes a BUYER may make (purchase orders, never approvals, rules or settings).
BUYER_WRITES = {
    ("POST", "/purchase-orders"), ("PATCH", "/purchase-orders/{order_id}"),
    ("POST", "/purchase-orders/from-recommendations"),
    *{("POST", f"/purchase-orders/{{order_id}}/{name}") for name in (
        "submit", "send", "confirm", "eta", "receive", "close", "cancel", "proposal/accept", "proposal/reject",
    )},
}

# 3.10: planning - a BUYER also creates, runs, shares and deletes saved what-if scenarios (their own; ADMIN / OWNER any).
BUYER_WRITES |= {
    ("POST", "/scenarios"), ("PATCH", "/scenarios/{scenario_id}"), ("DELETE", "/scenarios/{scenario_id}"),
    ("POST", "/scenarios/{scenario_id}/run"), ("POST", "/scenarios/{scenario_id}/cancel"),
}

# Authenticated, but only act on the caller's own session/password.
SELF_SERVICE = {("POST", "/auth/logout"), ("POST", "/auth/change-password")}

# 3.1: the caller's own MFA (any role may protect their own account).
SELF_SERVICE |= {
    ("POST", "/auth/mfa/enroll"), ("POST", "/auth/mfa/activate"), ("POST", "/auth/mfa/disable"),
    ("POST", "/auth/mfa/recovery-codes"),
}

# POSTs that only compute; they never write business data.
READ_ONLY_POSTS = {
    ("POST", "/forecast"),
    ("POST", "/simulate-scenario"),
    ("POST", "/find-alternative-suppliers"),
    ("POST", "/network/disruption"),  # 3.4: runs the simulation per affected product, writes nothing
    ("POST", "/tariff-scenarios/simulate"),  # 3.6: recomputes landed cost with a changed duty rate, writes nothing
    ("POST", "/multi-agent"),
    ("POST", "/multi-agent/stream"),
}

# Anything here must be OWNER-only, whatever the HTTP method.
OWNER_ONLY_PREFIXES = ("/users", "/billing", "/sso", "/subscription", "/api-keys", "/privacy")

# Readable by ADMIN too: the user list, and (3.2) the retention settings (only the OWNER changes them).
OWNER_ONLY_EXCEPTIONS = {("GET", "/users"), ("GET", "/privacy/settings")}


def _guard(dependant):
    for dependency in dependant.dependencies:
        name = getattr(dependency.call, "__name__", "")

        if name == "role_checker":
            for cell in dependency.call.__closure__ or []:
                if isinstance(cell.cell_contents, tuple):
                    return set(cell.cell_contents)

        if name == "get_current_user":
            return "any-user"

        if name == "get_portal_contact":
            return "supplier-contact"

        found = _guard(dependency)

        if found:
            return found

    return None


def _api_routes(routes):
    """APIRoutes, also inside routers included in the app (FastAPI keeps those nested)."""

    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif hasattr(route, "original_router"):
            yield from _api_routes(route.original_router.routes)


def _routes():
    # Every route the live app serves, so a new router can never be left out.
    from main import app

    for route in _api_routes(app.routes):
        for method in route.methods:
            yield method, route.path, _guard(route.dependant)


ROUTES = sorted(_routes(), key=lambda r: (r[1], r[0]))
PORTAL_ROUTES = [r for r in ROUTES if r[1].startswith("/portal/") and (r[0], r[1]) not in PUBLIC]
WRITE_ROUTES = [
    r for r in ROUTES
    if r[0] != "GET" and (r[0], r[1]) not in PUBLIC | SELF_SERVICE | READ_ONLY_POSTS and r[2] != "supplier-contact"
]
NOT_FOR_BUYERS = [r for r in WRITE_ROUTES if (r[0], r[1]) not in BUYER_WRITES]
OWNER_ROUTES = [
    r for r in ROUTES
    if r[1].startswith(OWNER_ONLY_PREFIXES) and (r[0], r[1]) not in OWNER_ONLY_EXCEPTIONS and (r[0], r[1]) not in PUBLIC
]


def _url(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", path)


# ------------------------------------------------------------
# Static checks (no requests)
# ------------------------------------------------------------

def test_route_discovery_found_the_api():
    assert len(ROUTES) > 30
    assert ("POST", "/products", {"OWNER", "ADMIN"}) in ROUTES


@pytest.mark.parametrize("method, path, guard", WRITE_ROUTES, ids=[f"{m} {p}" for m, p, _ in WRITE_ROUTES])
def test_every_write_route_requires_a_role(method, path, guard):
    assert isinstance(guard, set), f"{method} {path} has no role check"
    assert "VIEWER" not in guard


def test_every_route_is_authenticated_unless_public():
    unauthenticated = [(m, p) for m, p, g in ROUTES if g is None and (m, p) not in PUBLIC]
    assert unauthenticated == []


@pytest.mark.parametrize("method, path, guard", OWNER_ROUTES, ids=[f"{m} {p}" for m, p, _ in OWNER_ROUTES])
def test_user_management_is_owner_only(method, path, guard):
    assert guard == {"OWNER"}, f"{method} {path} must be OWNER-only"


def test_portal_routes_take_supplier_tokens_and_only_they_do():
    assert len(PORTAL_ROUTES) >= 8
    assert all(guard == "supplier-contact" for _, _, guard in PORTAL_ROUTES)
    assert [(m, p) for m, p, g in ROUTES if g == "supplier-contact" and not p.startswith("/portal/")] == []


def test_buyer_writes_only_purchase_orders():
    granted = {(m, p) for m, p, g in WRITE_ROUTES if isinstance(g, set) and "BUYER" in g}
    assert granted == BUYER_WRITES
    approvals = {(m, p) for m, p, g in ROUTES if p.endswith(("}/approve", "}/reject")) and p.startswith("/purchase-orders")}
    assert approvals and all("BUYER" not in g for m, p, g in ROUTES if (m, p) in approvals)


# ------------------------------------------------------------
# Live checks
# ------------------------------------------------------------

def _member(client, owner, email, role):
    response = client.post("/users", headers=owner, json={"email": email, "password": PASSWORD, "role": role})
    assert response.status_code == 201, response.text
    tokens = client.post("/auth/login", json={"email": email, "password": PASSWORD}).json()
    return auth_header(tokens)


@pytest.fixture
def team(client):
    owner = auth_header(register(client, "Acme", "owner@acme.example.com"))
    return {
        "owner": owner,
        "admin": _member(client, owner, "admin@acme.example.com", "ADMIN"),
        "viewer": _member(client, owner, "viewer@acme.example.com", "VIEWER"),
        "buyer": _member(client, owner, "buyer@acme.example.com", "BUYER"),
    }


@pytest.mark.parametrize("method, path, guard", WRITE_ROUTES, ids=[f"{m} {p}" for m, p, _ in WRITE_ROUTES])
def test_viewer_gets_403_on_every_write(client, team, method, path, guard):
    response = client.request(method, _url(path), headers=team["viewer"], json={})
    assert response.status_code == 403, f"{method} {path} -> {response.status_code}"


@pytest.mark.parametrize("method, path, guard", OWNER_ROUTES, ids=[f"{m} {p}" for m, p, _ in OWNER_ROUTES])
def test_admin_gets_403_on_owner_routes(client, team, method, path, guard):
    response = client.request(method, _url(path), headers=team["admin"], json={})
    assert response.status_code == 403, f"{method} {path} -> {response.status_code}"


@pytest.mark.parametrize("method, path, guard", NOT_FOR_BUYERS, ids=[f"{m} {p}" for m, p, _ in NOT_FOR_BUYERS])
def test_buyer_gets_403_outside_purchasing(client, team, method, path, guard):
    response = client.request(method, _url(path), headers=team["buyer"], json={})
    assert response.status_code == 403, f"{method} {path} -> {response.status_code}"


@pytest.mark.parametrize("method, path, guard", PORTAL_ROUTES, ids=[f"{m} {p}" for m, p, _ in PORTAL_ROUTES])
def test_company_users_get_401_on_the_portal(client, team, method, path, guard):
    response = client.request(method, _url(path), headers=team["owner"], json={})
    assert response.status_code == 401, f"{method} {path} -> {response.status_code}"


def test_admin_can_still_manage_data(client, team):
    response = client.post(
        "/suppliers",
        headers=team["admin"],
        json={"name": "Admin Supplier", "lead_time": 3, "reliability": 0.95},
    )
    assert response.status_code == 201


def test_admin_cannot_create_users(client, team):
    response = client.post(
        "/users",
        headers=team["admin"],
        json={"email": "new@acme.example.com", "password": PASSWORD, "role": "VIEWER"},
    )
    assert response.status_code == 403
