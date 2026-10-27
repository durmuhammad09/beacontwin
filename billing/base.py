"""
The provider-agnostic billing interface.

A BillingProvider turns our requests (checkout, plan change, customer
portal) into calls to one payment provider, and turns that provider's
signed webhooks into a ProviderEvent. It never touches the database:
core.billing decides what an event means for a company.
"""

import hashlib
import hmac
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, List, Mapping, Optional, Tuple


# Statuses we store (subscriptions.status). Adapters map theirs onto these.
STATUSES = ("trialing", "active", "past_due", "paused", "canceled", "expired")

# Provider ids end up in URL paths: only this shape is accepted.
PROVIDER_ID = re.compile(r"^[A-Za-z0-9_\-]{1,100}$")

# Signed timestamps older or newer than this are refused (replay window).
SIGNATURE_TOLERANCE_SECONDS = 300

MAX_WEBHOOK_BYTES = 1024 * 1024


class BillingError(Exception):
    """Base class. Messages are safe to show to the customer."""


class BillingDisabledError(BillingError):
    """BILLING_PROVIDER=none: there is no provider to talk to."""


class ProviderRequestError(BillingError):
    """The provider could not be reached or gave an unusable answer (HTTP 502)."""


class WebhookVerificationError(BillingError):
    """Missing, malformed, stale or wrong webhook signature. `reason` is for logs."""

    def __init__(self, reason: str):
        super().__init__("Invalid webhook signature.")
        self.reason = reason


class WebhookPayloadError(BillingError):
    """The signature is valid but the body is not an event we can read."""


@dataclass(frozen=True)
class ProviderSubscription:
    subscription_id: str
    customer_id: Optional[str]
    status: Optional[str]  # one of STATUSES, or None: no status change
    price_id: Optional[str]
    quantity: Optional[int]
    current_period_end: Optional[datetime]  # naive UTC
    company_ref: Optional[str]  # our company id from custom data / metadata (never trusted alone)
    checkout_ref: Optional[str]


@dataclass(frozen=True)
class ProviderEvent:
    event_id: str
    event_type: str
    occurred_at: Optional[datetime]  # naive UTC
    subscription: Optional[ProviderSubscription]  # None: an event we do not act on


class BillingProvider(ABC):
    name: str

    @abstractmethod
    def create_checkout(
        self, *, company_id: int, price_id: str, seats: int, checkout_ref: str, customer_id: Optional[str] = None
    ) -> str:
        """A hosted checkout URL for a new subscription."""

    @abstractmethod
    def change_plan(self, *, subscription_id: str, price_id: str, seats: int) -> None:
        """Move an existing subscription to another price (prorated). The webhook confirms it."""

    @abstractmethod
    def create_portal(self, *, customer_id: str, subscription_id: Optional[str] = None) -> str:
        """A customer-portal URL (payment method, invoices, cancel)."""

    @abstractmethod
    def parse_webhook(self, headers: Mapping[str, str], body: bytes, now: float) -> ProviderEvent:
        """Verify the signature on the RAW body, then parse. Raises WebhookVerificationError first."""

    def cancel_subscription(self, *, subscription_id: str) -> None:
        """Cancel immediately (3.2: account deletion). Adapters without an API for it raise BillingDisabledError."""

        raise BillingDisabledError("This billing provider cannot cancel subscriptions automatically.")


# ============================================================
# HELPERS SHARED BY THE ADAPTERS
# ============================================================

def check_provider_id(value: Optional[str], what: str) -> str:
    if not value or not PROVIDER_ID.match(value):
        raise ProviderRequestError(f"Invalid {what}.")

    return value


def parse_signature_header(header: Optional[str], separator: str, ts_key: str, sig_key: str) -> Tuple[int, List[str]]:
    """'ts=1;h1=abc' / 't=1,v1=abc,v1=def' -> (timestamp, [signatures])."""

    if not header or len(header) > 2000:
        raise WebhookVerificationError("missing signature header")

    timestamp = None
    signatures = []

    for part in header.split(separator):
        key, _, value = part.strip().partition("=")

        if key == ts_key:
            timestamp = value
        elif key == sig_key and value:
            signatures.append(value.lower())

    if timestamp is None or not timestamp.isdigit() or not signatures:
        raise WebhookVerificationError("malformed signature header")

    return int(timestamp), signatures


def verify_hmac(secret: str, signed: bytes, signatures: Iterable[str], timestamp: int, now: float) -> None:
    if abs(now - timestamp) > SIGNATURE_TOLERANCE_SECONDS:
        raise WebhookVerificationError("timestamp outside the tolerance window")

    expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()

    # Several signatures appear while a secret is being rotated; one must match.
    if not any(hmac.compare_digest(expected, candidate) for candidate in signatures):
        raise WebhookVerificationError("signature mismatch")


def header(headers: Mapping[str, str], name: str) -> Optional[str]:
    # Starlette headers are case-insensitive; plain dicts (tests) may not be.
    value = headers.get(name)

    if value is None:
        value = next((v for k, v in headers.items() if k.lower() == name.lower()), None)

    return value


def parse_iso(value) -> Optional[datetime]:
    """RFC 3339 text -> naive UTC datetime (None if absent or unreadable)."""

    if not isinstance(value, str) or not value:
        return None

    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None

    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)

    return parsed


def parse_unix(value) -> Optional[datetime]:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None

    try:
        return datetime.fromtimestamp(value, tz=timezone.utc).replace(tzinfo=None)
    except (OverflowError, OSError, ValueError):
        return None


def short_text(value, limit: int = 100) -> Optional[str]:
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)

    if not isinstance(value, str) or not value or len(value) > limit:
        return None

    return value


def positive_int(value) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= 100_000:
        return None

    return value
