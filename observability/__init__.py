"""Reliability and observability (3.3): structured logs, metrics, health, optional tracing and Sentry."""


def validate_env() -> None:
    """Refuses to start (RuntimeError) with a malformed observability setting."""

    from observability import health, logs, metrics

    logs.log_format()
    metrics.validate_env()
    health.validate_env()
