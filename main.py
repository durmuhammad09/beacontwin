"""
Supply Chain Digital Twin API.

Run:
    uvicorn main:app --reload
"""

import logging
import os
from contextlib import asynccontextmanager
from decimal import Decimal

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi import encoders as fastapi_encoders
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

load_dotenv()

from api.routers import (  # noqa: E402  (load .env before modules read it)
    admin,
    alerts,
    analytics,
    assistant,
    auth,
    billing,
    boms,
    demand,
    emissions,
    forecast_accuracy,
    fx_rates,
    inventory_ledger,
    integrations,
    inventory_levels,
    locations,
    lots,
    network,
    products,
    purchase_orders,
    roi,
    shopify,
    signals,
    supplier_products,
    suppliers,
    tariffs,
    users,
)
from api.routers import api_keys as api_keys_router  # noqa: E402
from api.routers import webhooks as webhooks_router  # noqa: E402
from api.routers import mfa as mfa_router  # noqa: E402
from api.routers import scim as scim_router  # noqa: E402
from api.routers import sso as sso_router  # noqa: E402
from api.routers import sso_login as sso_login_router  # noqa: E402
from api.routers import privacy as privacy_router  # noqa: E402
from api.routers import portal as portal_router  # noqa: E402
from api.routers import supplier_contacts as supplier_contacts_router  # noqa: E402
from api.routers import scenarios as scenarios_router  # noqa: E402
from core import supplier_portal as supplier_portal_core  # noqa: E402
from core import email_verification as email_verification_core  # noqa: E402
from core import password_reset as password_reset_core  # noqa: E402
from api import public as public_api  # noqa: E402
from ai import config as ai_config  # noqa: E402
from core import api_keys as api_key_core  # noqa: E402
from core import integration_sync as integration_sync_core  # noqa: E402
from core import integrations as integration_core  # noqa: E402
from core import shopify as shopify_core  # noqa: E402
from core import webhooks as webhook_core  # noqa: E402
from core import sso as sso_core  # noqa: E402
from core.scim import ScimError  # noqa: E402
from core import privacy as privacy_core  # noqa: E402
from core import geocoding as geocoding_core  # noqa: E402
import signals as signals_pkg  # noqa: E402
from billing import config as billing_config  # noqa: E402
from core.errors import AccessRefusedError, ConflictError, NotFoundError, PaymentRequiredError  # noqa: E402
from database.session import SessionLocal  # noqa: E402
import observability  # noqa: E402
from observability import logs as obs_logs, telemetry as obs_telemetry  # noqa: E402
from observability import metrics as obs_metrics, web as obs_web  # noqa: E402
from security import cors as cors_config  # noqa: E402
from security.middleware import (  # noqa: E402
    CLIENT_IP_SECRET,
    ENABLE_HSTS,
    MAX_REQUEST_BODY_BYTES,
    BodySizeLimitMiddleware,
    audit_log_middleware,
    limiter,
    rate_limit_storage_warning,
    security_headers_middleware,
)


VERSION = "3.12.0"

# Money and quantities are Decimal. Response models already send them as
# exact strings ("1234.5000"); reports return plain dicts, which FastAPI's
# jsonable_encoder would turn into floats. Send those as strings too, so
# every money and quantity value in the API is exact and looks the same.
fastapi_encoders.ENCODERS_BY_TYPE[Decimal] = str


# ============================================================
# LOGGING
# ============================================================

# 3.3: LOG_FORMAT=json|text (json by default when APP_ENV=production); request id / company / user on every line;
# secrets and e-mail addresses masked (observability/logs.py).
obs_logs.configure_logging()

logger = logging.getLogger("supply_chain_api")


# ============================================================
# APP
# ============================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Supply Chain Digital Twin API %s started.", VERSION)
    logger.info("Rate limiting: %s", "ENABLED" if limiter.enabled else "DISABLED")
    logger.info("HSTS: %s", "ENABLED" if ENABLE_HSTS else "DISABLED")
    # Refuses to start with an unusable AI configuration (e.g. a hosted provider without its key).
    ai_settings = ai_config.load()
    logger.info("AI provider: %s (available to companies: %s)", ai_settings.provider, ", ".join(ai_settings.configured))
    # Refuses to start with an unusable billing configuration (RuntimeError).
    logger.info("Billing provider: %s", billing_config.load().provider)
    # Refuses to start with a weak API_KEY_PEPPER or bad webhook settings (RuntimeError).
    pepper = api_key_core.validate_pepper(os.getenv("API_KEY_PEPPER"))
    webhook_core.validate_settings()
    # Refuses to start with a malformed INTEGRATIONS_ENCRYPTION_KEY or bad sync limits (RuntimeError).
    integration_core.validate_settings()
    integration_sync_core.validate_env()
    shopify_core.validate_env()
    # Refuses to start with a malformed SSO_ENCRYPTION_KEY or SSO URL / clock-skew setting (RuntimeError).
    sso_core.validate_env()
    logger.info("SSO / MFA secrets: %s", "ENABLED" if sso_core.encryption_enabled() else "DISABLED (SSO_ENCRYPTION_KEY not set)")
    logger.info("Integration credentials: %s", "ENABLED" if integration_core.encryption_enabled() else "DISABLED (INTEGRATIONS_ENCRYPTION_KEY not set)")
    logger.info("Public API keys: %s", "ENABLED" if pepper else "DISABLED (API_KEY_PEPPER not set)")
    # 3.2: refuses to start with a malformed DEPLOYMENT_REGION or retention / grace setting (RuntimeError).
    privacy_core.validate_env()
    logger.info("Data region: %s (companies of other regions are refused)", privacy_core.deployment_region())
    # 3.3: refuses to start with a bad LOG_FORMAT, METRICS_ENABLED without a strong METRICS_TOKEN, or a bad heartbeat age.
    observability.validate_env()
    # 3.4: refuses to start with an unknown GEOCODER or GEOCODER=nominatim without GEOCODER_USER_AGENT (RuntimeError).
    geocoding_core.validate_env()
    # 3.5: refuses to start with SIGNALS_ENABLED and an unknown provider, nws without NWS_USER_AGENT or a bad interval.
    signals_pkg.validate_env()
    logger.info("External signals: %s", ", ".join(sorted(signals_pkg.enabled_providers())) or "DISABLED")
    # 3.9: refuses to start with a bad SUPPLIER_PORTAL_URL or supplier token / invitation lifetime (RuntimeError).
    supplier_portal_core.validate_env()
    # 3.12: refuses to start with a bad REQUIRE_EMAIL_VERIFICATION, EMAIL_VERIFICATION_HOURS or WEB_APP_URL.
    email_verification_core.validate_env()
    password_reset_core.validate_env()
    logger.info("Email verification on sign-up: %s", "REQUIRED" if email_verification_core.required() else "OFF")
    logger.info("CORS: %s", ", ".join(CORS_ORIGINS) or "DISABLED (CORS_ALLOWED_ORIGINS not set)")
    logger.info("Geocoder: %s", geocoding_core.provider_name())
    logger.info("Metrics endpoint: %s", "ENABLED (bearer token)" if obs_metrics.enabled() else "DISABLED")
    # Optional: error reporting and tracing (their packages are imported only when configured).
    logger.info("Sentry: %s", "ENABLED" if SENTRY_ON else "DISABLED")
    logger.info("Tracing: %s", "ENABLED" if TRACING_ON else "DISABLED")
    logger.info("API docs (/docs, /openapi.json): %s", "ENABLED" if DOCS_ON else "DISABLED")
    logger.info("Client address from the web app: %s", "ENABLED (shared secret)" if CLIENT_IP_SECRET else "DISABLED")

    if rate_limit_storage_warning():
        logger.warning(rate_limit_storage_warning())

    if email_verification_core.startup_warning():
        logger.warning(email_verification_core.startup_warning())

    yield


def api_docs_enabled() -> bool:
    """
    API_DOCS_ENABLED=true|false: the internal API's /docs, /redoc and /openapi.json.
    Default: off when APP_ENV=production (they list every internal and admin route), on otherwise.
    The public API's own /v1/docs and /v1/openapi.json are for customers and stay on.
    """

    value = os.getenv("API_DOCS_ENABLED", "").strip().lower()

    if value in ("true", "false"):
        return value == "true"

    return os.getenv("APP_ENV", "").strip().lower() not in ("production", "prod")


DOCS_ON = api_docs_enabled()

app = FastAPI(
    title="Supply Chain Digital Twin API",
    description="Multi-tenant supply chain risk, forecasting and simulation API",
    version=VERSION,
    lifespan=lifespan,
    docs_url="/docs" if DOCS_ON else None,
    redoc_url="/redoc" if DOCS_ON else None,
    openapi_url="/openapi.json" if DOCS_ON else None,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Added first so it is innermost: 413s are still audited and get security headers.
app.add_middleware(BodySizeLimitMiddleware, max_bytes=MAX_REQUEST_BODY_BYTES)
app.middleware("http")(public_api.webhook_dispatch_middleware)
app.middleware("http")(audit_log_middleware)
app.middleware("http")(security_headers_middleware)
# 3.3: added last, so it is outermost: request id, log context, latency / error metrics, access-log line.
app.add_middleware(obs_web.ObservabilityMiddleware)

# 3.11: CORS for direct browser clients, only when CORS_ALLOWED_ORIGINS is set (the web frontend uses its BFF instead).
# Added last = outermost, so preflights are answered before authentication. A bad value refuses to start.
CORS_ORIGINS = cors_config.install(app)

# 3.3: optional error reporting and tracing (off unless SENTRY_DSN / OTEL_ENABLED; the instrumentation
# must be installed before the app starts, so it is done here and not in the lifespan).
SENTRY_ON = obs_telemetry.init_sentry(VERSION)
TRACING_ON = obs_telemetry.init_tracing(app, VERSION)


# ============================================================
# ERROR HANDLERS
# ============================================================

@app.exception_handler(NotFoundError)
async def not_found_handler(request: Request, exc: NotFoundError):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(ConflictError)
async def conflict_handler(request: Request, exc: ConflictError):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(PaymentRequiredError)
async def payment_required_handler(request: Request, exc: PaymentRequiredError):
    # Plan limit reached or subscription ended (read-only). The message says how to upgrade.
    return JSONResponse(status_code=402, content={"detail": str(exc)})


@app.exception_handler(AccessRefusedError)
async def access_refused_handler(request: Request, exc: AccessRefusedError):
    # 3.2: another data region's company, or a company locked pending deletion.
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(ScimError)
async def scim_error_handler(request: Request, exc: ScimError):
    # SCIM clients (Entra ID, Okta) expect the SCIM error format (RFC 7644 section 3.12).
    return JSONResponse(status_code=exc.status, content=exc.body(), media_type="application/scim+json")


@app.exception_handler(IntegrityError)
async def integrity_error_handler(request: Request, exc: IntegrityError):
    # Usually two requests creating the same row at once (e.g. the same
    # location code or stock level); the pre-checks cannot see each other's
    # uncommitted inserts. Constraint names and values are not echoed.
    logger.warning("Integrity conflict on %s %s: %s", request.method, request.url.path, type(exc.orig).__name__)
    return JSONResponse(
        status_code=409,
        content={"detail": "This change conflicts with another change made at the same time. Please retry."},
    )


# PostgreSQL: deadlock detected, serialization failure, lock not available.
# The database rolled the transaction back; repeating the request is safe.
RETRYABLE_SQLSTATES = {"40P01", "40001", "55P03"}


@app.exception_handler(OperationalError)
async def operational_error_handler(request: Request, exc: OperationalError):
    code = getattr(exc.orig, "pgcode", None)

    if code in RETRYABLE_SQLSTATES:
        logger.warning("Concurrent update on %s %s (SQLSTATE %s)", request.method, request.url.path, code)
        return JSONResponse(
            status_code=409,
            content={"detail": "This change conflicts with another change made at the same time. Please retry."},
        )

    # As the generic handler (parameters are never in the message: hide_parameters).
    logger.exception("Unhandled API error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error."})


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    # Field locations and messages only; submitted values are not echoed.
    # Bulk imports ("items", <index>, field) are reported by 1-based row,
    # matching the row numbers in the import's own error messages.
    def field(loc) -> str:
        parts = [part for part in loc if part != "body"]

        if len(parts) >= 2 and parts[0] in ("items", "points") and isinstance(parts[1], int):
            rest = ".".join(str(p) for p in parts[2:])
            return f"Row {parts[1] + 1}" + (f": {rest}" if rest else "")

        return ".".join(str(part) for part in parts)

    errors = [
        {"field": field(error.get("loc", [])), "message": error.get("msg", "Invalid value")}
        for error in exc.errors()
    ]

    return JSONResponse(
        status_code=422,
        content={"detail": "Invalid request data.", "errors": errors[:50]},
    )


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled API error on %s %s", request.method, request.url.path)

    # Runs outside the observability middleware's response hook, so the request id is added here.
    request_id = getattr(request.state, "request_id", None)
    headers = {"X-Request-ID": request_id} if request_id else None
    return JSONResponse(status_code=500, content={"detail": "Internal server error."}, headers=headers)


# ============================================================
# ROUTERS
# ============================================================

for module in (
    auth,
    users,
    suppliers,
    products,
    supplier_products,
    locations,
    inventory_levels,
    inventory_ledger,
    lots,
    boms,
    demand,
    purchase_orders,
    fx_rates,
    analytics,
    assistant,
    admin,
    billing,
    alerts,
    forecast_accuracy,
    api_keys_router,
    webhooks_router,
    integrations,
    shopify,  # install flow + the public Shopify callback / webhook (not part of /v1)
    mfa_router,  # /auth/mfa (3.1)
    sso_login_router,  # /auth/sso: public SSO sign-in (3.1)
    sso_router,  # /sso: OWNER administration (3.1)
    scim_router,  # /scim/v2: SCIM token, not part of /v1 (3.1)
    privacy_router,  # /privacy: retention, export, account deletion (3.2; OWNER, never an API key)
    network,  # /network: supply network map, geocoding, disruption mode (3.4)
    signals,  # /external-events, /signals: outside-world risk events (3.5)
    tariffs,  # /duty-rates, /landed-cost, /tariff-scenarios: duty, landed cost, tariff what-if (3.6)
    emissions,  # /emission-factors, /supplier-lanes, /emissions: Scope 3 emissions estimate (3.7)
    roi,  # /roi: ROI dashboard, baseline, monthly PDF (3.8)
    supplier_contacts_router,  # /supplier-contacts: supplier portal contacts, ADMIN (3.9)
    portal_router,  # /portal: the supplier portal, supplier tokens only, not part of /v1 (3.9)
    scenarios_router,  # /scenarios: saved what-if scenarios, compare, share, export (3.10)
):
    app.include_router(module.router)

# 3.3: /health/live, /health/ready (unauthenticated, no data) and /metrics (disabled unless METRICS_ENABLED,
# then bearer token only).
app.include_router(obs_web.router)


# The versioned public API for integrations (API keys): the same routers,
# minus sign-in, users, billing, key management and the AI assistant, with
# its own OpenAPI document at /v1/openapi.json and docs at /v1/docs.
PUBLIC_API_MODULES = (
    suppliers,
    products,
    supplier_products,
    locations,
    inventory_levels,
    inventory_ledger,
    lots,
    boms,
    demand,
    purchase_orders,
    fx_rates,
    tariffs,
    emissions,
    analytics,
    admin,
    alerts,
    webhooks_router,
    integrations,
)

app.mount(
    "/v1",
    public_api.build_v1(VERSION, [m.router for m in PUBLIC_API_MODULES], app.exception_handlers, limiter),
)


# ============================================================
# HEALTH / ROOT
# ============================================================

@app.get("/health", tags=["system"])
@limiter.limit("60/minute")
def health(request: Request):
    database = "ok"

    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
    except Exception:
        logger.exception("Health check database failure")
        database = "unavailable"

    healthy = database == "ok"

    return JSONResponse(
        status_code=200 if healthy else 503,
        content={
            "status": "healthy" if healthy else "degraded",
            "service": "Supply Chain Digital Twin API",
            "version": VERSION,
            "database": database,
        },
    )


@app.get("/", tags=["system"])
@limiter.limit("60/minute")
def root(request: Request):
    return {
        "message": "Supply Chain Digital Twin API",
        "version": VERSION,
        "docs": "/docs" if DOCS_ON else None,
    }
