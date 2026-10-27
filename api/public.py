"""
The versioned public API (/v1) and webhook dispatch after requests.

/v1 is a separate FastAPI app mounted on the main one: the same routers and
route functions (so the same tenant filters and role checks), its own
OpenAPI document (/v1/openapi.json) and docs page (/v1/docs) listing only the
public endpoints, with the X-API-Key security scheme. The main app's
middleware (body size limit, audit log, metering, security headers) wraps it.

The unversioned paths stay for the dashboard; they are internal and may
change without notice. Integrations must use /v1, which only changes in
backward-compatible ways (new endpoints, new optional fields).
"""

import logging
from typing import Iterable

from fastapi import FastAPI, Request
from starlette.background import BackgroundTask

from core import webhooks
from database.session import SessionLocal


logger = logging.getLogger("supply_chain_api")

DESCRIPTION = """
Programmatic access to your company's supply chain data.

**Authentication.** Send your API key in the `X-API-Key` header. Keys are created by the
account owner (Administration → API keys) and shown once. Scopes: `read` (all reads),
`write` (also data changes), `admin` (also settings, alert rules, jobs, webhooks and the
audit log). User management, billing and key management are not available with a key.

**Limits.** Each key has an overall rate limit, and each endpoint its own; over the limit you
get 429. A plan without integrations gets 402; after a subscription ends, writes get 402.

**Webhooks.** Register endpoints under `/v1/webhook-endpoints`. Each POST carries
`X-SCDT-Event`, `X-SCDT-Delivery` and `X-SCDT-Signature: t=<unix>,v1=<hex>`, where v1 is
HMAC-SHA256 of `"<t>.<raw body>"` with the endpoint's secret. Reject old timestamps.
"""


def build_v1(version: str, routers: Iterable, exception_handlers: dict, limiter) -> FastAPI:
    v1 = FastAPI(
        title="Supply Chain Digital Twin public API",
        description=DESCRIPTION,
        version=version,
        docs_url="/docs",
        redoc_url=None,
        openapi_url="/openapi.json",
    )
    v1.state.limiter = limiter

    for exc_class, handler in exception_handlers.items():
        v1.add_exception_handler(exc_class, handler)

    for router in routers:
        v1.include_router(router)

    return v1


def _deliver(company_ids) -> None:
    for company_id in company_ids:
        try:
            webhooks.deliver_due(SessionLocal, company_id=company_id, limit=20)
        except Exception as exc:  # the worker retries anything left over
            logger.warning("Immediate webhook delivery failed: %s", type(exc).__name__)


async def webhook_dispatch_middleware(request: Request, call_next):
    """Events emitted by this request are sent right after the response (best effort)."""

    pending: set = set()
    token = webhooks.dispatch_scope.set(pending)

    try:
        response = await call_next(request)
    finally:
        webhooks.dispatch_scope.reset(token)

    if pending and webhooks.deliver_inline() and response.background is None:
        response.background = BackgroundTask(_deliver, sorted(pending))

    return response
