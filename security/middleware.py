"""
HTTP middleware: request size limit, rate limiting, audit logging and
security headers.
"""

import json
import logging
import os

from fastapi import HTTPException, Request
from limits import parse as parse_limit
from limits.storage import storage_from_string
from limits.strategies import FixedWindowRateLimiter
from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from core import billing
from database.models import AuditLog
from database.session import SessionLocal


logger = logging.getLogger("supply_chain_api")


def _env_flag(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() == "true"


# ============================================================
# REQUEST SIZE LIMIT
# ============================================================

def _max_body_bytes() -> int:
    raw = os.getenv("MAX_REQUEST_BODY_MB", "32").strip()

    try:
        megabytes = float(raw)
    except ValueError:
        raise RuntimeError("MAX_REQUEST_BODY_MB must be a number of megabytes.") from None

    if megabytes <= 0:
        raise RuntimeError("MAX_REQUEST_BODY_MB must be greater than 0.")

    return int(megabytes * 1024 * 1024)


MAX_REQUEST_BODY_BYTES = _max_body_bytes()

TOO_LARGE_DETAIL = "Request body too large. Split the import into smaller files."


class BodySizeLimitMiddleware:
    """
    Reject request bodies over max_bytes with 413.

    FastAPI reads and parses the whole body before authentication runs, so
    without this an anonymous client could make the server buffer an
    unbounded upload. Content-Length is checked up front; chunked bodies
    are counted as they stream in.
    """

    def __init__(self, app, max_bytes: int = MAX_REQUEST_BODY_BYTES):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        declared = dict(scope.get("headers") or []).get(b"content-length")

        if declared is not None:
            try:
                too_large = int(declared) > self.max_bytes
            except ValueError:
                response = JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header."})
                await response(scope, receive, send)
                return

            if too_large:
                response = JSONResponse(status_code=413, content={"detail": TOO_LARGE_DETAIL})
                await response(scope, receive, send)
                return

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()

            if message["type"] == "http.request":
                received += len(message.get("body", b""))

                if received > self.max_bytes:
                    # FastAPI re-raises HTTPException from body reading, so
                    # this becomes a normal 413 response.
                    raise HTTPException(status_code=413, detail=TOO_LARGE_DETAIL)

            return message

        await self.app(scope, limited_receive, send)


# ============================================================
# RATE LIMITER
# ============================================================

TRUST_PROXY_HEADERS = _env_flag("TRUST_PROXY_HEADERS", "false")


def client_ip(request: Request) -> str:
    """
    Client address for rate limiting and audit.

    X-Forwarded-For is only honoured when the API is deployed
    behind a trusted proxy; otherwise clients could spoof it.
    """

    if TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("x-forwarded-for")

        if forwarded:
            return forwarded.split(",")[0].strip()

    return get_remote_address(request)


def rate_limit_key(request: Request) -> str:
    """
    Requests made with an API key are limited per key (its public prefix,
    set by the auth dependency once the key is verified, which runs before
    the route's @limiter.limit); everything else per client IP.
    """

    prefix = getattr(request.state, "api_key_prefix", None)
    return f"api-key:{prefix}" if prefix else client_ip(request)


limiter = Limiter(
    key_func=rate_limit_key,
    default_limits=["120/minute"],
    storage_uri=os.getenv("RATE_LIMIT_STORAGE_URI", "memory://"),
    enabled=_env_flag("RATE_LIMIT_ENABLED", "true"),
)


# Overall budget of one API key across all endpoints (on top of each route's
# own limit), in the same storage as the other limits.
def _api_key_rate_limit():
    raw = os.getenv("API_KEY_RATE_LIMIT", "600/minute").strip()

    try:
        return parse_limit(raw)
    except ValueError:
        raise RuntimeError("API_KEY_RATE_LIMIT must look like 600/minute.") from None


API_KEY_RATE_LIMIT = _api_key_rate_limit()
API_KEY_RATE_LIMIT_ENABLED = limiter.enabled  # follows RATE_LIMIT_ENABLED
# The limiter only keeps a weak reference to its storage, so the storage must
# be held here or it is garbage-collected and every hit fails.
_api_key_storage = storage_from_string(os.getenv("RATE_LIMIT_STORAGE_URI", "memory://"))
_api_key_window = FixedWindowRateLimiter(_api_key_storage)


def api_key_within_limit(prefix: str) -> bool:
    if not API_KEY_RATE_LIMIT_ENABLED:
        return True

    return _api_key_window.hit(API_KEY_RATE_LIMIT, "api-key", prefix)


# ============================================================
# AUDIT LOG MIDDLEWARE
# ============================================================

SKIPPED_PATHS = {
    "/health",
    "/health/live",  # 3.3 probes and metrics: no user, no data, called every few seconds
    "/health/ready",
    "/metrics",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/favicon.ico",
    "/v1/docs",
    "/v1/openapi.json",
}


def _write_audit(entry: dict) -> None:
    db = SessionLocal()

    try:
        db.add(AuditLog(**entry))
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("Failed to write audit log: %s", exc)

    # Usage metering: one API call per authenticated request (only when
    # billing is on). Separate from the audit row, and never breaks a request.
    if entry.get("company_id") is not None:
        try:
            billing.record_api_call(db, entry["company_id"])
        except Exception as exc:
            db.rollback()
            logger.warning("Failed to meter API call: %s", type(exc).__name__)

    db.close()


async def audit_log_middleware(request: Request, call_next):
    """
    Record every API request. Audit failures never break the request.

    user_id / company_id are set on request.state by
    security.dependencies.get_current_user.
    """

    response = await call_next(request)

    if request.url.path in SKIPPED_PATHS or request.method == "OPTIONS":
        return response

    details = {"query": str(request.url.query)} if request.url.query else {}

    # Requests made with an API key: the key's id (never the key) is the acting principal.
    if getattr(request.state, "api_key_id", None) is not None:
        details["api_key_id"] = request.state.api_key_id

    # 3.9 supplier portal: the contact acted (contacts are not users, so user_id stays empty).
    if getattr(request.state, "supplier_contact_id", None) is not None:
        details["supplier_contact_id"] = request.state.supplier_contact_id

    entry = {
        "company_id": getattr(request.state, "company_id", None),
        "user_id": getattr(request.state, "user_id", None),
        "action": f"{request.method} {request.url.path}"[:100],
        "method": request.method,
        "path": request.url.path[:500],
        "status_code": response.status_code,
        "ip_address": client_ip(request),
        "user_agent": (request.headers.get("user-agent") or "")[:1000] or None,
        "details": json.dumps(details) if details else None,
    }

    await run_in_threadpool(_write_audit, entry)

    return response


# ============================================================
# SECURITY HEADERS
# ============================================================

ENABLE_HSTS = _env_flag("ENABLE_HSTS", "false")

# /docs needs scripts and styles from a CDN, so it gets a looser policy.
API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
DOCS_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "img-src 'self' data: https://fastapi.tiangolo.com; "
    "frame-ancestors 'none'; base-uri 'none'"
)


async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)

    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    response.headers["Content-Security-Policy"] = (
        DOCS_CSP if request.url.path in ("/docs", "/redoc", "/v1/docs") else API_CSP
    )

    if ENABLE_HSTS:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

    return response
