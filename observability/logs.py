"""
Structured logging (3.3): JSON or text lines carrying the request id, company id
and user id, with secrets and e-mail addresses masked before anything is written.

    LOG_FORMAT=json|text   default: json when APP_ENV=production, else text
    LOG_LEVEL=INFO

The request context is ONE mutable dict kept in a contextvar. The middleware
creates it per request; the auth dependency fills in company_id / user_id. A
dict (not separate contextvars) because sync dependencies and endpoints run in
worker threads on a COPY of the context: setting a variable there would not be
seen by the others, but they all share the same dict object.

Request bodies are never logged. The redaction runs in the handler, so it
covers every logger (also the libraries').
"""

import contextvars
import json
import logging
import os
import re
import sys
import uuid
from datetime import datetime, timezone

_EMPTY: dict = {}
_context: contextvars.ContextVar = contextvars.ContextVar("scdt_log_context", default=_EMPTY)

# A caller-supplied X-Request-ID is only kept if it is short and plain; anything else is replaced.
SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._\-]{8,64}$")


def new_request_id() -> str:
    return uuid.uuid4().hex


def accept_request_id(inbound) -> str:
    """The caller's id when it is safe (it goes into logs and a response header), else a new one."""

    if isinstance(inbound, str) and SAFE_REQUEST_ID.match(inbound):
        return inbound

    return new_request_id()


def start_context(request_id: str) -> dict:
    """Begin a fresh context for the current request / job; returns the shared dict."""

    ctx = {"request_id": request_id, "company_id": None, "user_id": None}
    _context.set(ctx)
    return ctx


def bind(company_id=None, user_id=None) -> None:
    """Called by the auth dependency once the caller is known (ids only, never emails or names)."""

    ctx = _context.get()

    if ctx is _EMPTY:
        return

    if company_id is not None:
        ctx["company_id"] = company_id

    if user_id is not None:
        ctx["user_id"] = user_id


def current() -> dict:
    return _context.get()


# ============================================================
# REDACTION
# ============================================================

MASK = "[REDACTED]"

# Substrings of a key name (plural words such as "secrets: ENABLED" in status lines are left alone).
_SENSITIVE_KEY = (
    r"(?:password|passwd|pwd|secret|token)(?!s)|api[_-]?key(?!s)|apikey|authorization|pepper|dsn|signature|jti|"
    r"private[_-]?key|encryption[_-]?key|cookie"
)
# Keys that are only sensitive as the whole name (OAuth / SSO query parameters).
_SENSITIVE_EXACT = r"code|state|sso_code|session|auth|sid"

REDACTIONS = [
    # Authorization: Bearer xxx / Basic xxx (also inside JSON or reprs).
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{6,}"), r"\1 " + MASK),
    # key=value, key: value, "key": "value", 'key': 'value' for secret-looking keys.
    (
        re.compile(
            r"(?i)([\"']?\b(?:[a-z0-9_.\-]*?(?:" + _SENSITIVE_KEY + r")[a-z0-9_.\-]*|(?:" + _SENSITIVE_EXACT
            + r"))[\"']?\s*[=:]\s*)"
            r"(?:\"[^\"]*\"|'[^']*'|[^\s,&;\"'}\)\]]+)"
        ),
        r"\1" + MASK,
    ),
    # JWTs (three base64url parts starting eyJ).
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]*"), MASK),
    # The app's own API keys, Stripe-style keys, AWS access key ids, Fernet keys / tokens.
    (re.compile(r"\bscdt_(?:live|test)_[A-Za-z0-9_\-]{6,}"), MASK),
    (re.compile(r"\b(?:sk|rk|pk|whsec)_(?:live|test)?_?[A-Za-z0-9]{12,}"), MASK),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), MASK),
    (re.compile(r"\bgAAAA[A-Za-z0-9_\-]{20,}={0,2}"), MASK),
    # user:password@host in connection strings.
    (re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^/\s:@]+:[^/\s@]+@"), r"\1" + MASK + "@"),
    # E-mail addresses.
    (re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+"), "[email]"),
]


def redact(text: str) -> str:
    if not text:
        return text

    for pattern, replacement in REDACTIONS:
        text = pattern.sub(replacement, text)

    return text


class ContextFilter(logging.Filter):
    """Adds request_id / company_id / user_id (from the request context) to every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = _context.get()
        record.request_id = ctx.get("request_id")
        record.company_id = ctx.get("company_id")
        record.user_id = ctx.get("user_id")
        return True


class RedactionFilter(logging.Filter):
    """Masks secrets and e-mail addresses in the message and the exception text."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # a bad format string must not lose the line
            message = str(record.msg)

        record.msg, record.args = redact(message), None

        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)

        if record.exc_text:
            record.exc_text = redact(record.exc_text)

        if record.stack_info:
            record.stack_info = redact(record.stack_info)

        return True


# Extra fields a caller may attach with extra={...}; anything else is ignored (no accidental PII).
EXTRA_FIELDS = ("event", "method", "route", "status", "duration_ms", "job", "outcome")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", None),
            "company_id": getattr(record, "company_id", None),
            "user_id": getattr(record, "user_id", None),
        }

        for name in EXTRA_FIELDS:
            if hasattr(record, name):
                line[name] = getattr(record, name)

        if record.exc_info or record.exc_text:
            if not record.exc_text:
                record.exc_text = redact(self.formatException(record.exc_info))

            line["exception"] = record.exc_text

        return json.dumps(line, default=str, ensure_ascii=False)


TEXT_FORMAT = "%(asctime)s | %(levelname)s | %(name)s | %(message)s"


class TextFormatter(logging.Formatter):
    """The pre-3.3 line, plus the request id when there is one."""

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        request_id = getattr(record, "request_id", None)
        return f"{text} | request_id={request_id}" if request_id else text


def log_format() -> str:
    raw = os.getenv("LOG_FORMAT", "").strip().lower()

    if raw not in ("", "json", "text"):
        raise RuntimeError("LOG_FORMAT must be json or text.")

    if raw:
        return raw

    return "json" if os.getenv("APP_ENV", "").strip().lower() in ("production", "prod") else "text"


def configure_logging() -> None:
    """Replace the root handlers with one redacting, context-aware handler. Safe to call twice."""

    fmt = log_format()
    handler = logging.StreamHandler(sys.stderr)
    handler.set_name("scdt")
    handler.addFilter(ContextFilter())
    handler.addFilter(RedactionFilter())
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter(TEXT_FORMAT))

    root = logging.getLogger()

    for existing in list(root.handlers):
        if existing.get_name() == "scdt" or isinstance(existing, logging.StreamHandler):
            root.removeHandler(existing)

    root.addHandler(handler)
    root.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())

    # uvicorn installs its own un-redacted handlers: route its errors through ours, and drop its access log
    # (the request middleware writes an equivalent line with the route template instead of the raw path).
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True

    access = logging.getLogger("uvicorn.access")
    access.handlers = []
    access.propagate = False
    access.disabled = True
