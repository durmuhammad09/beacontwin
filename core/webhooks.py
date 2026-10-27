"""
Outbound webhooks: a company's systems are told when something happens.

Events
    alert.created             the nightly job (or a manual run) raised an alert
    purchase_order.received   a purchase order was received into stock
    risk.changed              a product's overall risk level changed between
                              two nightly snapshots
    import.completed          a bulk import (products, suppliers, offers,
                              locations, stock levels, demand, BOMs, FX rates)
                              was committed

Payloads are "thin": ids, codes, statuses and counts of the company's own
data, never names of people, emails or free text. The receiver reads the
details through the API (/v1) with its key.

    {"id": "evt_...", "type": "alert.created", "created_at": "...Z",
     "company_id": 7, "data": {...}}

Delivery
    Emitting an event only INSERTs one webhook_deliveries row per subscribed
    endpoint, inside the caller's transaction (an outbox): an event exists
    exactly when the change that caused it was committed. Rows are sent by
    deliver_due: right after the API request that emitted them (best effort,
    in the background), and by the worker every WORKER_POLL_SECONDS.
    Each row is claimed with a compare-and-swap lease, so two senders never
    send the same row at once. Delivery is at least once: receivers should
    de-duplicate on the event id or X-SCDT-Delivery.

Signing
    X-SCDT-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<body>")>
    plus X-SCDT-Event and X-SCDT-Delivery. verify_signature() is the
    reference implementation for receivers (with a 5-minute tolerance).

Retries
    A non-2xx status, a timeout or a connection error is retried with
    exponential backoff and +/-10% jitter: 1, 3, 9, 27 and 81 minutes, about
    4 and 12 hours (WEBHOOK_MAX_ATTEMPTS = 8 attempts over about 18 hours).
    After WEBHOOK_DISABLE_AFTER consecutive deliveries that used up all their
    attempts (default 5), the endpoint is switched off; re-enabling it (PATCH
    is_active=true) resets the count. Deliveries for a disabled or deleted
    endpoint are cancelled. Rows older than WEBHOOK_DELIVERY_RETENTION_DAYS
    are purged by the worker.

SSRF protection
    URLs must be https (http://localhost / 127.0.0.1 only with
    WEBHOOK_ALLOW_HTTP_LOCALHOST=true, for development), without user info.
    At send time the host is resolved and EVERY address must be public
    (no private, loopback, link-local, CGNAT, multicast or reserved ranges);
    the connection is then made to that checked address (TLS still verifies
    the host name), so DNS cannot be switched between check and connect.
    Redirects are never followed (a 3xx is a failure), connect/read time
    out after 5/10 seconds, and response bodies are never read or stored.
    Errors are stored as an exception class or "HTTP <status>" only.
"""

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import random
import secrets
import socket
import uuid
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Dict, Iterable, List, Optional, Sequence
from urllib.parse import urlsplit

import certifi
import urllib3
from sqlalchemy import func
from sqlalchemy.orm import Session

from core import billing
from core.errors import ConflictError, NotFoundError
from database.models import (
    WEBHOOK_EVENTS,
    Location,
    Product,
    RiskSnapshot,
    WebhookDelivery,
    WebhookEndpoint,
)
from database.session import utcnow
from observability import metrics


logger = logging.getLogger("supply_chain_worker")

EVENTS = WEBHOOK_EVENTS

SIGNATURE_HEADER = "X-SCDT-Signature"
EVENT_HEADER = "X-SCDT-Event"
DELIVERY_HEADER = "X-SCDT-Delivery"
USER_AGENT = "SCDT-Webhooks/1"

CONNECT_TIMEOUT, READ_TIMEOUT = 5, 10
MAX_URL_LENGTH = 1000
MAX_ENDPOINTS = 10
SIGNATURE_TOLERANCE_SECONDS = 300
LEASE = timedelta(minutes=10)  # a claimed row is not re-sent before this unless it finished

BACKOFF_BASE_SECONDS = 60
BACKOFF_FACTOR = 3
BACKOFF_CAP_SECONDS = 12 * 3600
JITTER = 0.10

MAX_RISK_EVENTS = 1000  # per company and nightly run
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class DeliveryError(Exception):
    """A delivery attempt failed. str(exc) is safe to store: never a URL, address or body."""


class UnsafeDestination(DeliveryError):
    """The URL resolves to an address that must not be called (SSRF guard)."""


def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        raise RuntimeError(f"{name} must be a whole number.") from None

    if not low <= value <= high:
        raise RuntimeError(f"{name} must be between {low} and {high}.")

    return value


def _flag(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() == "true"


def max_attempts() -> int:
    return _int_env("WEBHOOK_MAX_ATTEMPTS", 8, 1, 20)


def disable_after() -> int:
    return _int_env("WEBHOOK_DISABLE_AFTER", 5, 1, 1000)


def retention_days() -> int:
    return _int_env("WEBHOOK_DELIVERY_RETENTION_DAYS", 30, 1, 3650)


def allow_http_localhost() -> bool:
    return _flag("WEBHOOK_ALLOW_HTTP_LOCALHOST", "false")


def deliver_inline() -> bool:
    return _flag("WEBHOOK_DELIVER_INLINE", "true")


def validate_settings() -> None:
    """RuntimeError on a bad setting (the API and worker refuse to start)."""

    max_attempts()
    disable_after()
    retention_days()


# ============================================================
# URLS AND THE SSRF GUARD
# ============================================================

def _ip(value: str):
    try:
        return ipaddress.ip_address(value.split("%")[0])
    except ValueError:
        return None


def address_allowed(address, local_dev: bool = False) -> bool:
    """True for public unicast addresses (and loopback in local development)."""

    ip = address if not isinstance(address, str) else _ip(address)

    if ip is None:
        return False

    mapped = getattr(ip, "ipv4_mapped", None)

    if mapped is not None:
        ip = mapped

    if local_dev and ip.is_loopback:
        return True

    return ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_unspecified


def _local_dev_url(scheme: str, host: str) -> bool:
    return allow_http_localhost() and host in LOCAL_HOSTS and scheme in ("http", "https")


def validate_url(url) -> str:
    """The URL if it may be registered; ValueError (safe message) otherwise."""

    if not isinstance(url, str) or not url.strip() or len(url.strip()) > MAX_URL_LENGTH:
        raise ValueError(f"An https:// URL (up to {MAX_URL_LENGTH} characters) is required.")

    url = url.strip()

    if any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise ValueError("The webhook URL must not contain spaces or control characters.")

    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018  (raises ValueError on a bad port)
    except ValueError:
        raise ValueError("The webhook URL is not a valid URL.") from None

    host = (parts.hostname or "").lower()

    if not host or parts.username is not None or parts.password is not None:
        raise ValueError("The webhook URL must be a plain https:// URL with a host name and no user info.")

    local = _local_dev_url(parts.scheme, host)

    if parts.scheme != "https" and not local:
        raise ValueError("The webhook URL must use https://.")

    literal = _ip(host)

    if literal is not None and not address_allowed(literal, local):
        raise ValueError("The webhook URL must not point to a private, loopback or reserved address.")

    if literal is None and not local and (
        host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".localdomain")) or "." not in host
    ):
        raise ValueError("The webhook URL must use a public host name.")

    return url


def _resolve(host: str, port: int) -> List[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    # IPv4 first: the same order every time, and the addresses most receivers listen on.
    addresses = sorted({info[4][0] for info in infos}, key=lambda a: (":" in a, a))
    return addresses


def resolve_destination(url: str):
    """(url parts, checked address). Every resolved address must be allowed (UnsafeDestination)."""

    try:
        url = validate_url(url)  # stored rows are re-checked before every send
    except ValueError:
        raise UnsafeDestination("Invalid URL") from None

    parts = urlsplit(url)
    host = parts.hostname.lower()
    port = parts.port or (443 if parts.scheme == "https" else 80)

    try:
        addresses = _resolve(host, port)
    except (OSError, UnicodeError):
        raise DeliveryError("DNSError") from None

    if not addresses:
        raise DeliveryError("DNSError")

    local = _local_dev_url(parts.scheme, host)

    if not all(address_allowed(a, local) for a in addresses):
        raise UnsafeDestination("Blocked address")

    return parts, addresses[0]


def _post(address: str, parts, body: bytes, headers: Dict[str, str]) -> int:
    """POST to the checked address; the HTTP status. Never follows redirects or reads the body."""

    https = parts.scheme == "https"
    host = parts.hostname
    port = parts.port or (443 if https else 80)
    host_header = f"[{host}]" if ":" in host else host

    if port != (443 if https else 80):
        host_header = f"{host_header}:{port}"

    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    kwargs = {
        "host": address, "port": port, "maxsize": 1, "retries": False,
        "timeout": urllib3.Timeout(connect=CONNECT_TIMEOUT, read=READ_TIMEOUT),
    }

    if https:
        kwargs.update(
            server_hostname=host, assert_hostname=host, cert_reqs="CERT_REQUIRED", ca_certs=certifi.where(),
        )

    pool_class = urllib3.HTTPSConnectionPool if https else urllib3.HTTPConnectionPool

    try:
        with pool_class(**kwargs) as pool:
            response = pool.urlopen(
                "POST", path, body=body, headers={**headers, "Host": host_header},
                redirect=False, retries=False, preload_content=False, assert_same_host=False,
            )
            status = response.status
            response.close()
            return status
    except (urllib3.exceptions.HTTPError, OSError) as exc:
        raise DeliveryError(type(exc).__name__) from None


# ============================================================
# SIGNATURES
# ============================================================

def new_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(32)


def sign(secret: str, timestamp: int, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def verify_signature(
    secret: str, header: Optional[str], body: bytes, tolerance: int = SIGNATURE_TOLERANCE_SECONDS,
    now: Optional[float] = None,
) -> bool:
    """
    Receiver-side check: a v1 signature over "<t>.<body>" matches and t is
    within `tolerance` seconds of now (replay protection).
    """

    if not header or not isinstance(header, str):
        return False

    timestamp, candidates = None, []

    for item in header.split(","):
        key, _, value = item.strip().partition("=")

        if key == "t" and value.isdigit():
            timestamp = int(value)
        elif key == "v1" and value:
            candidates.append(value)

    if timestamp is None or not candidates:
        return False

    now = datetime.now(timezone.utc).timestamp() if now is None else now

    if abs(now - timestamp) > tolerance:
        return False

    expected = sign(secret, timestamp, body).split("v1=", 1)[1]
    return any(hmac.compare_digest(expected, c) for c in candidates)


# ============================================================
# ENDPOINTS (management)
# ============================================================

def normalise_events(events: Sequence[str]) -> List[str]:
    cleaned = sorted({str(e).strip() for e in events or []})

    if not cleaned or any(e not in EVENTS for e in cleaned):
        raise ValueError(f"events must be one or more of: {', '.join(EVENTS)}.")

    return cleaned


def get_endpoint(db: Session, company_id: int, endpoint_id: int) -> WebhookEndpoint:
    endpoint = (
        db.query(WebhookEndpoint)
        .filter(WebhookEndpoint.id == endpoint_id, WebhookEndpoint.company_id == company_id)
        .first()
    )

    if endpoint is None:
        raise NotFoundError("Webhook endpoint not found.")

    return endpoint


def list_endpoints(db: Session, company_id: int) -> List[WebhookEndpoint]:
    return (
        db.query(WebhookEndpoint)
        .filter(WebhookEndpoint.company_id == company_id)
        .order_by(WebhookEndpoint.id)
        .all()
    )


def create_endpoint(
    db: Session, company_id: int, user_id: int, url: str, events: Sequence[str], description: Optional[str] = None,
):
    """Create and commit; returns (endpoint, secret). The secret is only returned here and on rotation."""

    url, events = validate_url(url), normalise_events(events)
    count = db.query(func.count(WebhookEndpoint.id)).filter(WebhookEndpoint.company_id == company_id).scalar()

    if count >= MAX_ENDPOINTS:
        raise ConflictError(f"A company can have at most {MAX_ENDPOINTS} webhook endpoints.")

    secret = new_secret()
    endpoint = WebhookEndpoint(
        company_id=company_id, url=url, events=events, description=description, secret=secret,
        is_active=True, consecutive_failures=0, created_by=user_id,
    )
    db.add(endpoint)
    db.commit()
    db.refresh(endpoint)
    return endpoint, secret


def update_endpoint(db: Session, company_id: int, endpoint_id: int, changes: dict) -> WebhookEndpoint:
    endpoint = get_endpoint(db, company_id, endpoint_id)

    if changes.get("url") is not None:
        endpoint.url = validate_url(changes["url"])

    if changes.get("events") is not None:
        endpoint.events = normalise_events(changes["events"])

    if "description" in changes:
        endpoint.description = changes["description"]

    if changes.get("is_active") is not None:
        if changes["is_active"] and not endpoint.is_active:
            endpoint.consecutive_failures, endpoint.disabled_reason = 0, None

        if not changes["is_active"] and endpoint.is_active:
            endpoint.disabled_reason = "Disabled by a user"

        endpoint.is_active = bool(changes["is_active"])

    db.commit()
    db.refresh(endpoint)
    return endpoint


def rotate_secret(db: Session, company_id: int, endpoint_id: int):
    endpoint = get_endpoint(db, company_id, endpoint_id)
    secret = new_secret()
    endpoint.secret, endpoint.secret_rotated_at = secret, utcnow()
    db.commit()
    db.refresh(endpoint)
    return endpoint, secret


def delete_endpoint(db: Session, company_id: int, endpoint_id: int) -> None:
    endpoint = get_endpoint(db, company_id, endpoint_id)
    db.query(WebhookDelivery).filter(
        WebhookDelivery.company_id == company_id, WebhookDelivery.endpoint_id == endpoint.id
    ).delete(synchronize_session=False)
    db.delete(endpoint)
    db.commit()


def list_deliveries(
    db: Session, company_id: int, endpoint_id: int, status: Optional[str] = None, limit: int = 100,
) -> List[WebhookDelivery]:
    get_endpoint(db, company_id, endpoint_id)
    query = db.query(WebhookDelivery).filter(
        WebhookDelivery.company_id == company_id, WebhookDelivery.endpoint_id == endpoint_id
    )

    if status:
        query = query.filter(WebhookDelivery.status == status)

    return query.order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id.desc()).limit(limit).all()


def mask_url(url: Optional[str]) -> Optional[str]:
    """Scheme, host and the last 4 characters: recognisable, not a credential."""

    if not url:
        return None

    parts = urlsplit(url)
    return f"{parts.scheme}://{(parts.hostname or '?').lower()}/…{url[-4:]}"


# ============================================================
# EMITTING EVENTS (in the caller's transaction)
# ============================================================

# Set by the API's dispatch middleware for the duration of a request: the
# companies that emitted events, to deliver right after the response.
dispatch_scope: ContextVar[Optional[set]] = ContextVar("scdt_webhook_dispatch", default=None)


def _subscribed(db: Session, company_id: int, event: str) -> List[WebhookEndpoint]:
    endpoints = (
        db.query(WebhookEndpoint)
        .filter(WebhookEndpoint.company_id == company_id, WebhookEndpoint.is_active.is_(True))
        .order_by(WebhookEndpoint.id)
        .all()
    )
    return [e for e in endpoints if event in (e.events or [])]


def _entitled(db: Session, company_id: int) -> bool:
    """Webhooks are an integration: with billing on, the plan must include integrations."""

    if not billing.enabled():
        return True

    return bool(billing.entitlements(db, company_id).limits.get("integrations_allowed"))


def _iso(value) -> Optional[str]:
    if value is None:
        return None

    if isinstance(value, datetime):
        return value.replace(microsecond=0).isoformat() + "Z"

    return value.isoformat()


def event_id_for(company_id: int, key: str) -> str:
    """A stable event id for an event that must not be sent twice (re-runs)."""

    return "evt_" + uuid.uuid5(uuid.NAMESPACE_URL, f"scdt:{company_id}:{key}").hex


def emit(
    db: Session, company_id: int, event: str, data: dict, event_id: Optional[str] = None,
    endpoints: Optional[List[WebhookEndpoint]] = None, now: Optional[datetime] = None,
) -> int:
    """
    Queue an event for every active endpoint of the company subscribed to
    it. Flushes, never commits: the rows are committed (or rolled back) with
    the change that caused them. Returns how many deliveries were queued.
    """

    if event not in EVENTS:
        raise ValueError(f"Unknown webhook event {event}.")

    endpoints = _subscribed(db, company_id, event) if endpoints is None else endpoints

    if not endpoints or not _entitled(db, company_id):
        return 0

    now = now or utcnow()
    event_id = event_id or "evt_" + uuid.uuid4().hex
    body = json.dumps(
        {"id": event_id, "type": event, "created_at": _iso(now), "company_id": company_id, "data": data},
        separators=(",", ":"), sort_keys=True, default=str,
    )
    already = {
        endpoint_id for (endpoint_id,) in db.query(WebhookDelivery.endpoint_id).filter(
            WebhookDelivery.company_id == company_id,
            WebhookDelivery.event_id == event_id,
            WebhookDelivery.endpoint_id.in_([e.id for e in endpoints]),
        )
    }
    queued = 0

    for endpoint in endpoints:
        if endpoint.id in already or endpoint.company_id != company_id:
            continue

        db.add(WebhookDelivery(
            company_id=company_id, endpoint_id=endpoint.id, delivery_id=str(uuid.uuid4()), event=event,
            event_id=event_id, payload=body, payload_sha256=hashlib.sha256(body.encode()).hexdigest(),
            payload_size=len(body.encode()), status="PENDING", attempts=0, next_attempt_at=now, created_at=now,
        ))
        queued += 1

    if queued:
        db.flush()
        pending = dispatch_scope.get()

        if pending is not None:
            pending.add(company_id)

    return queued


def _codes(db: Session, model, company_id: int, ids: Iterable[Optional[int]], column) -> Dict[int, str]:
    ids = {i for i in ids if i is not None}

    if not ids:
        return {}

    return dict(db.query(model.id, column).filter(model.company_id == company_id, model.id.in_(ids)))


def emit_alerts_created(db: Session, company_id: int, alerts: Sequence) -> int:
    if not alerts:
        return 0

    endpoints = _subscribed(db, company_id, "alert.created")

    if not endpoints:
        return 0

    products = _codes(db, Product, company_id, (a.product_id for a in alerts), Product.product_code)
    locations = _codes(db, Location, company_id, (a.location_id for a in alerts), Location.code)
    queued = 0

    for a in alerts:
        queued += emit(db, company_id, "alert.created", {
            "alert_id": a.id, "rule_id": a.rule_id, "type": a.type, "severity": a.severity, "status": a.status,
            "product_id": a.product_id, "product_code": products.get(a.product_id),
            "location_id": a.location_id, "location_code": locations.get(a.location_id),
            "supplier_id": a.supplier_id, "created_at": _iso(a.created_at),
        }, event_id=event_id_for(company_id, f"alert.created:{a.id}"), endpoints=endpoints)

    return queued


def emit_purchase_order_received(db: Session, order) -> int:
    company_id = order.company_id
    endpoints = _subscribed(db, company_id, "purchase_order.received")

    if not endpoints:
        return 0

    product = _codes(db, Product, company_id, [order.product_id], Product.product_code)
    location = _codes(db, Location, company_id, [order.location_id], Location.code)

    return emit(db, company_id, "purchase_order.received", {
        "purchase_order_id": order.id, "product_id": order.product_id, "product_code": product.get(order.product_id),
        "supplier_id": order.supplier_id, "location_id": order.location_id,
        "location_code": location.get(order.location_id), "quantity": str(order.quantity),
        # 3.9: less than quantity when the order was closed short after partial receipts.
        "quantity_received": str(order.quantity_received) if order.quantity_received is not None else str(order.quantity),
        "received_at": _iso(order.received_at),
    }, event_id=event_id_for(company_id, f"purchase_order.received:{order.id}"), endpoints=endpoints)


def emit_import_completed(db: Session, company_id: int, kind: str, created: int, updated: int) -> int:
    return emit(db, company_id, "import.completed", {"import": kind, "created": created, "updated": updated})


def emit_risk_changes(db: Session, company_id: int, today: date, risk_rows: Sequence[dict]) -> int:
    """
    Compare today's network risk per product with the last earlier snapshot
    (call before or after writing today's; only earlier days are read).
    Products new since then have no previous level and send nothing.
    """

    endpoints = _subscribed(db, company_id, "risk.changed")

    if not endpoints:
        return 0

    previous_day = (
        db.query(func.max(RiskSnapshot.snapshot_date))
        .filter(RiskSnapshot.company_id == company_id, RiskSnapshot.snapshot_date < today)
        .scalar()
    )

    if previous_day is None:
        return 0

    previous = dict(
        db.query(RiskSnapshot.product_id, RiskSnapshot.overall_risk).filter(
            RiskSnapshot.company_id == company_id,
            RiskSnapshot.snapshot_date == previous_day,
            RiskSnapshot.location_id.is_(None),
        )
    )
    queued = changes = 0

    for row in risk_rows:
        before, after = previous.get(row["product_id"]), row["overall_risk"]

        if before is None or before == after:
            continue

        if changes >= MAX_RISK_EVENTS:
            logger.warning("risk.changed capped at %s events for company %s", MAX_RISK_EVENTS, company_id)
            break

        changes += 1
        queued += emit(db, company_id, "risk.changed", {
            "product_id": row["product_id"], "product_code": row.get("product_code"),
            "previous_risk": before, "risk": after,
            "previous_snapshot_date": previous_day.isoformat(), "snapshot_date": today.isoformat(),
        }, event_id=event_id_for(company_id, f"risk.changed:{row['product_id']}:{today.isoformat()}"),
            endpoints=endpoints)

    return queued


# ============================================================
# DELIVERY
# ============================================================

def nominal_delay(attempts: int) -> timedelta:
    """Wait after the `attempts`-th failed attempt, before jitter."""

    seconds = BACKOFF_BASE_SECONDS * BACKOFF_FACTOR ** max(attempts - 1, 0)
    return timedelta(seconds=min(seconds, BACKOFF_CAP_SECONDS))


def backoff(attempts: int, rng: Optional[random.Random] = None) -> timedelta:
    factor = (rng or random).uniform(1 - JITTER, 1 + JITTER)
    return timedelta(seconds=nominal_delay(attempts).total_seconds() * factor)


def _timestamp(now: datetime) -> int:
    return int(now.replace(tzinfo=timezone.utc).timestamp())


def send(endpoint: WebhookEndpoint, delivery: WebhookDelivery, now: datetime) -> int:
    """One signed POST; the HTTP status (DeliveryError when it could not be sent)."""

    parts, address = resolve_destination(endpoint.url)
    body = delivery.payload.encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        EVENT_HEADER: delivery.event,
        DELIVERY_HEADER: delivery.delivery_id,
        SIGNATURE_HEADER: sign(endpoint.secret, _timestamp(now), body),
    }
    return _post(address, parts, body, headers)


def attempt(db: Session, delivery_id: int, now: Optional[datetime] = None, rng: Optional[random.Random] = None) -> str:
    """
    Claim one due delivery, send it and record the outcome. Returns
    SUCCEEDED, RETRY, FAILED, CANCELLED or SKIPPED (not due / taken elsewhere).
    """

    now = now or utcnow()
    row = db.get(WebhookDelivery, delivery_id)

    if row is None or row.status != "PENDING" or row.next_attempt_at is None or row.next_attempt_at > now:
        return "SKIPPED"

    claimed = (
        db.query(WebhookDelivery)
        .filter(
            WebhookDelivery.id == row.id,
            WebhookDelivery.status == "PENDING",
            WebhookDelivery.attempts == row.attempts,
            WebhookDelivery.next_attempt_at == row.next_attempt_at,
        )
        .update({WebhookDelivery.next_attempt_at: now + LEASE}, synchronize_session=False)
    )
    db.commit()

    if claimed != 1:
        return "SKIPPED"

    db.expire_all()
    row = db.get(WebhookDelivery, delivery_id)
    endpoint = (
        db.query(WebhookEndpoint)
        .filter(WebhookEndpoint.id == row.endpoint_id, WebhookEndpoint.company_id == row.company_id)
        .first()
    )

    if endpoint is None or not endpoint.is_active:
        row.status, row.next_attempt_at, row.last_error = "CANCELLED", None, "Endpoint disabled"
        db.commit()
        return "CANCELLED"

    status_code, error = None, None

    try:
        status_code = send(endpoint, row, now)

        if not 200 <= status_code < 300:
            error = f"HTTP {status_code}"
    except DeliveryError as exc:
        error = str(exc) or type(exc).__name__
    except Exception as exc:  # never let one endpoint break the queue
        error = type(exc).__name__

    row.attempts += 1
    row.last_attempt_at, row.last_status_code = now, status_code

    if error is None:
        row.status, row.delivered_at, row.next_attempt_at, row.last_error = "SUCCEEDED", now, None, None
        endpoint.consecutive_failures = 0
        outcome = "SUCCEEDED"
    else:
        row.last_error = error[:300]

        if row.attempts >= max_attempts():
            row.status, row.next_attempt_at = "FAILED", None
            endpoint.consecutive_failures = (endpoint.consecutive_failures or 0) + 1
            outcome = "FAILED"

            if endpoint.consecutive_failures >= disable_after():
                endpoint.is_active = False
                endpoint.disabled_reason = f"Disabled after {endpoint.consecutive_failures} failed deliveries"
                logger.warning("Webhook endpoint %s of company %s disabled", endpoint.id, endpoint.company_id)
        else:
            row.next_attempt_at = now + backoff(row.attempts, rng)
            outcome = "RETRY"

    db.commit()
    metrics.record_webhook(outcome)  # 3.3
    return outcome


def deliver_due(
    session_factory: Callable[[], Session], company_id: Optional[int] = None, now: Optional[datetime] = None,
    limit: int = 200,
) -> Dict[str, int]:
    """Send due deliveries (one company's, or all), each in its own session. Returns counts by outcome."""

    now = now or utcnow()
    counts: Dict[str, int] = {}

    with session_factory() as db:
        query = db.query(WebhookDelivery.id).filter(
            WebhookDelivery.status == "PENDING", WebhookDelivery.next_attempt_at <= now
        )

        if company_id is not None:
            query = query.filter(WebhookDelivery.company_id == company_id)

        ids = [i for (i,) in query.order_by(WebhookDelivery.next_attempt_at, WebhookDelivery.id).limit(limit)]

    for delivery_id in ids:
        with session_factory() as db:
            try:
                outcome = attempt(db, delivery_id, now)
            except Exception as exc:  # e.g. a database hiccup: the lease expires and it is retried
                db.rollback()
                logger.error("Webhook delivery %s failed to process: %s", delivery_id, type(exc).__name__)
                outcome = "ERROR"

        counts[outcome] = counts.get(outcome, 0) + 1

    return counts


def purge_old(db: Session, now: Optional[datetime] = None) -> int:
    """Delete finished deliveries older than the retention period. Commits."""

    cutoff = (now or utcnow()) - timedelta(days=retention_days())
    deleted = (
        db.query(WebhookDelivery)
        .filter(WebhookDelivery.created_at < cutoff, WebhookDelivery.status != "PENDING")
        .delete(synchronize_session=False)
    )
    db.commit()
    return deleted
