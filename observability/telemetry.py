"""
Optional OpenTelemetry tracing and Sentry error reporting (3.3).

Both are off unless configured and both import their packages lazily, so the
app starts without them installed:

    OTEL_ENABLED=true            + the standard OTEL_EXPORTER_OTLP_ENDPOINT / OTEL_EXPORTER_OTLP_HEADERS,
                                   OTEL_SERVICE_NAME (default scdt-api), OTEL_TRACES_SAMPLER_ARG ...
    SENTRY_DSN=...               + SENTRY_ENVIRONMENT, SENTRY_TRACES_SAMPLE_RATE (default 0)

Traces carry route templates and SQL statement text without parameter values
(SQLAlchemy runs with hide_parameters; the instrumentation records the statement
only). Sentry never receives default PII (send_default_pii=False); before_send also
drops request bodies, cookies, headers, query strings and the user, and masks
secrets and e-mail addresses in messages and exception values.
"""

import logging
import os

from observability import logs

logger = logging.getLogger("supply_chain_api")

_initialised = {"otel": False, "sentry": False}


# ============================================================
# SENTRY
# ============================================================

def scrub_event(event: dict, hint=None):
    """Sentry before_send: remove everything that could identify a person or carry a secret."""

    request = event.get("request")

    if isinstance(request, dict):
        for key in ("data", "cookies", "headers", "query_string", "env"):
            request.pop(key, None)

        if "url" in request:
            request["url"] = logs.redact(str(request["url"]).split("?", 1)[0])

    event.pop("user", None)
    event.pop("server_name", None)

    if event.get("message"):
        event["message"] = logs.redact(str(event["message"]))

    logentry = event.get("logentry")

    if isinstance(logentry, dict):
        for key in ("message", "formatted"):
            if logentry.get(key):
                logentry[key] = logs.redact(str(logentry[key]))

        logentry.pop("params", None)

    for exc in (event.get("exception") or {}).get("values", []) or []:
        if exc.get("value"):
            exc["value"] = logs.redact(str(exc["value"]))

        for frame in (exc.get("stacktrace") or {}).get("frames", []) or []:
            frame.pop("vars", None)  # local variable values may hold data

    for crumb in (event.get("breadcrumbs") or {}).get("values", []) or []:
        if crumb.get("message"):
            crumb["message"] = logs.redact(str(crumb["message"]))

        crumb.pop("data", None)

    event.pop("extra", None)
    return event


def init_sentry(version: str) -> bool:
    dsn = os.getenv("SENTRY_DSN", "").strip()

    if not dsn or _initialised["sentry"]:
        return False

    try:
        import sentry_sdk
    except ImportError:
        logger.warning("SENTRY_DSN is set but sentry-sdk is not installed; error reporting is off.")
        return False

    try:
        rate = float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0") or 0)
    except ValueError:
        raise RuntimeError("SENTRY_TRACES_SAMPLE_RATE must be a number between 0 and 1.") from None

    if not 0 <= rate <= 1:
        raise RuntimeError("SENTRY_TRACES_SAMPLE_RATE must be a number between 0 and 1.")

    sentry_sdk.init(
        dsn=dsn,
        release=f"scdt@{version}",
        environment=os.getenv("SENTRY_ENVIRONMENT") or os.getenv("APP_ENV") or "production",
        send_default_pii=False,
        include_local_variables=False,
        max_request_body_size="never",
        traces_sample_rate=rate,
        before_send=scrub_event,
    )
    _initialised["sentry"] = True
    return True


# ============================================================
# OPENTELEMETRY
# ============================================================

def otel_enabled() -> bool:
    return os.getenv("OTEL_ENABLED", "false").strip().lower() == "true"


def init_tracing(app=None, version: str = "") -> bool:
    """Set up the tracer provider and instrument FastAPI / SQLAlchemy / requests (those whose packages are installed)."""

    if not otel_enabled() or _initialised["otel"]:
        return False

    try:
        from opentelemetry import trace
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        logger.warning("OTEL_ENABLED=true but the opentelemetry packages are not installed; tracing is off.")
        return False

    resource = Resource.create({
        "service.name": os.getenv("OTEL_SERVICE_NAME", "scdt-api"),
        "service.version": version,
        "deployment.environment": os.getenv("APP_ENV", ""),
    })
    provider = TracerProvider(resource=resource)

    # No endpoint configured: spans are created (and available to log correlation) but not exported.
    if os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT") or os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        except ImportError:
            logger.warning("opentelemetry-exporter-otlp-proto-http is not installed; spans are not exported.")

    trace.set_tracer_provider(provider)

    if app is not None:
        try:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

            # Exclude probes and the metrics endpoint; no request / response bodies or headers are recorded.
            FastAPIInstrumentor.instrument_app(app, excluded_urls="health,metrics")
        except ImportError:
            logger.warning("opentelemetry-instrumentation-fastapi is not installed.")

    try:
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

        from database.session import engine

        SQLAlchemyInstrumentor().instrument(engine=engine)
    except ImportError:
        logger.warning("opentelemetry-instrumentation-sqlalchemy is not installed.")

    try:
        from opentelemetry.instrumentation.requests import RequestsInstrumentor

        RequestsInstrumentor().instrument()
    except ImportError:
        logger.warning("opentelemetry-instrumentation-requests is not installed.")

    _initialised["otel"] = True
    return True
