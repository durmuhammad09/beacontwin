"""
HTTP side of observability (3.3): the request middleware, /health/live,
/health/ready and /metrics.
"""

import logging
import time

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from observability import health, logs, metrics

logger = logging.getLogger("supply_chain_api")

# Paths whose requests are not logged / counted individually (probes would drown the logs).
QUIET_ROUTES = {"/health", "/health/live", "/health/ready"}


def route_template(scope) -> str:
    """
    The matched route's template ("/products/{product_id}"), so metrics and logs never carry ids.
    Mounted apps (/v1) are prefixed with their mount path. Unmatched requests share one label.
    """

    route = scope.get("route")
    path = getattr(route, "path", None)

    if not path:
        return "unmatched"

    prefix = scope.get("root_path") or ""
    return f"{prefix}{path}" if prefix and not path.startswith(prefix) else path


class ObservabilityMiddleware:
    """
    Outermost ASGI middleware: request id (accepted if safe, else generated; echoed in X-Request-ID),
    the log context, latency / error metrics and one access-log line per request without query string,
    headers or body.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers") or [])
        inbound = headers.get(b"x-request-id", b"").decode("latin-1")
        request_id = logs.accept_request_id(inbound)
        logs.start_context(request_id)
        scope.setdefault("state", {})["request_id"] = request_id

        started = time.monotonic()
        status = {"code": 500}

        async def send_with_id(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                response_headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"x-request-id"]
                response_headers.append((b"x-request-id", request_id.encode("latin-1")))
                message = {**message, "headers": response_headers}

            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            seconds = time.monotonic() - started
            route = route_template(scope)
            method = scope.get("method", "GET")

            if route not in QUIET_ROUTES:
                metrics.record_request(method, route, status["code"], seconds)
                logger.info(
                    "%s %s -> %s", method, route, status["code"],
                    extra={
                        "event": "request", "method": method, "route": route, "status": status["code"],
                        "duration_ms": round(seconds * 1000, 1),
                    },
                )


router = APIRouter(tags=["system"])


@router.get("/health/live")
def live():
    """Liveness: the process answers. No dependency is touched (a database outage must not restart the API)."""

    return {"status": "alive"}


@router.get("/health/ready")
async def ready():
    """Readiness: database, Redis (if configured) and the worker heartbeat. 503 with component states, no details."""

    report = await run_in_threadpool(health.readiness)
    return JSONResponse(status_code=200 if report["ready"] else 503, content=report)


@router.get("/metrics", include_in_schema=False)
async def prometheus_metrics(request: Request):
    # Off by default; with METRICS_ENABLED a bearer token is required. 404 (not 401) when off or when the
    # token is wrong, so the endpoint cannot be discovered.
    if not metrics.authorized(request.headers.get("authorization", "")):
        return Response(status_code=404)

    return Response(content=metrics.render(), media_type=metrics.CONTENT_TYPE)
