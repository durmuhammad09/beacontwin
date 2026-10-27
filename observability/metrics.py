"""
Prometheus metrics (3.3).

Labels are low-cardinality and carry no personal data: the route TEMPLATE
("/products/{product_id}", never the raw path), the method, the status class,
and job / integration-type / outcome names. There is no company or user label.

/metrics is OFF unless METRICS_ENABLED=true, and then needs a bearer token
(METRICS_TOKEN, at least 24 characters): it is never public. The worker process
exposes its own job / sync / webhook metrics on WORKER_METRICS_PORT (same token).
With several uvicorn workers set PROMETHEUS_MULTIPROC_DIR (an empty, writable
directory) so a scrape sees all of them.
"""

import contextlib
import hmac
import os
import time

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest
from prometheus_client.exposition import CONTENT_TYPE_LATEST

REGISTRY = CollectorRegistry(auto_describe=True)

LATENCY_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30)
JOB_BUCKETS = (0.5, 1, 5, 15, 30, 60, 120, 300, 600, 1800, 3600)

HTTP_REQUESTS = Counter(
    "scdt_http_requests_total", "HTTP requests by method, route template and status class.",
    ["method", "route", "status_class"], registry=REGISTRY,
)
HTTP_ERRORS = Counter(
    "scdt_http_errors_total", "HTTP responses with status 5xx by method and route template.",
    ["method", "route"], registry=REGISTRY,
)
HTTP_LATENCY = Histogram(
    "scdt_http_request_duration_seconds", "HTTP request latency by method and route template.",
    ["method", "route"], buckets=LATENCY_BUCKETS, registry=REGISTRY,
)
JOB_DURATION = Histogram(
    "scdt_job_duration_seconds", "Background job duration by job and outcome (succeeded / failed).",
    ["job", "outcome"], buckets=JOB_BUCKETS, registry=REGISTRY,
)
SYNC_FAILURES = Counter(
    "scdt_integration_sync_failures_total", "Integration syncs that ended FAILED or PARTIAL, by connector type.",
    ["integration_type", "status"], registry=REGISTRY,
)
WEBHOOK_FAILURES = Counter(
    "scdt_webhook_delivery_failures_total", "Webhook delivery attempts that failed (RETRY = will be retried, FAILED = gave up).",
    ["outcome"], registry=REGISTRY,
)
WEBHOOK_ATTEMPTS = Counter(
    "scdt_webhook_delivery_attempts_total", "Webhook delivery attempts by outcome.", ["outcome"], registry=REGISTRY,
)


def status_class(status: int) -> str:
    return f"{status // 100}xx"


def record_request(method: str, route: str, status: int, seconds: float) -> None:
    HTTP_REQUESTS.labels(method, route, status_class(status)).inc()
    HTTP_LATENCY.labels(method, route).observe(seconds)

    if status >= 500:
        HTTP_ERRORS.labels(method, route).inc()


def record_job(job: str, succeeded: bool, seconds: float) -> None:
    JOB_DURATION.labels(job, "succeeded" if succeeded else "failed").observe(seconds)


def record_sync(integration_type: str, status: str) -> None:
    if status in ("FAILED", "PARTIAL"):
        SYNC_FAILURES.labels((integration_type or "unknown")[:40], status).inc()


def record_webhook(outcome: str) -> None:
    WEBHOOK_ATTEMPTS.labels(outcome).inc()

    if outcome in ("RETRY", "FAILED"):
        WEBHOOK_FAILURES.labels(outcome).inc()


@contextlib.contextmanager
def job_timer(job: str):
    """Times a block as one run of `job`: failed when it raises (the exception still propagates)."""

    started = time.monotonic()

    try:
        yield
    except BaseException:
        record_job(job, False, time.monotonic() - started)
        raise

    record_job(job, True, time.monotonic() - started)


# ============================================================
# EXPOSITION
# ============================================================

MIN_TOKEN_LENGTH = 24


def enabled() -> bool:
    return os.getenv("METRICS_ENABLED", "false").strip().lower() == "true"


def token() -> str:
    return os.getenv("METRICS_TOKEN", "").strip()


def validate_env() -> None:
    """RuntimeError (the app does not start) when metrics are enabled without a strong token."""

    if enabled() and len(token()) < MIN_TOKEN_LENGTH:
        raise RuntimeError(
            f"METRICS_ENABLED=true needs METRICS_TOKEN of at least {MIN_TOKEN_LENGTH} characters "
            "(/metrics is never served without authentication)."
        )


def authorized(header: str) -> bool:
    """True for 'Bearer <METRICS_TOKEN>' (constant-time compare)."""

    expected = token()
    scheme, _, given = (header or "").partition(" ")

    if not enabled() or len(expected) < MIN_TOKEN_LENGTH or scheme.lower() != "bearer":
        return False

    return hmac.compare_digest(given.strip().encode(), expected.encode())


def render() -> bytes:
    directory = os.getenv("PROMETHEUS_MULTIPROC_DIR")

    if directory:
        from prometheus_client import multiprocess

        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry, path=directory)
        return generate_latest(registry)

    return generate_latest(REGISTRY)


CONTENT_TYPE = CONTENT_TYPE_LATEST
