"""
Stripe adapter (second provider, same interface as Paddle).

Stripe is NOT a merchant of record: with Stripe the seller collects and
remits sales tax / VAT itself (Stripe Tax can calculate it).

- Checkout: POST /v1/checkout/sessions (mode=subscription), our company id
  and checkout_ref in subscription_data.metadata.
- Plan change: POST /v1/subscriptions/{id} with the first item's new price.
- Portal: POST /v1/billing_portal/sessions.
- Webhooks: header `Stripe-Signature: t=<unix>,v1=<hex>`, where v1 is
  HMAC-SHA256 of "<t>.<raw body>" with the endpoint's signing secret.

Uses the REST API directly (form-encoded, as Stripe expects), so no SDK.
"""

import json
from typing import Mapping, Optional

from billing import http
from billing.base import (
    BillingProvider,
    ProviderEvent,
    ProviderRequestError,
    ProviderSubscription,
    WebhookPayloadError,
    check_provider_id,
    header,
    parse_signature_header,
    parse_unix,
    positive_int,
    short_text,
    verify_hmac,
)
from billing.config import BillingConfig


BASE_URL = "https://api.stripe.com"

# incomplete / incomplete_expired: the first payment never went through, so
# the subscription never started; they change nothing (None).
STATUS_MAP = {
    "active": "active",
    "trialing": "trialing",
    "past_due": "past_due",
    "paused": "paused",
    "canceled": "canceled",
    "unpaid": "expired",
    "incomplete": None,
    "incomplete_expired": None,
}

SUBSCRIPTION_EVENTS = {
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
    "customer.subscription.paused",
    "customer.subscription.resumed",
}


class StripeProvider(BillingProvider):
    name = "stripe"

    def __init__(self, config: BillingConfig):
        self.api_key = config.api_key
        self.secret = config.webhook_secret
        self.return_url = config.return_url

    def _call(self, method: str, path: str, data: Optional[dict] = None) -> dict:
        return http.call(self.name, method, f"{BASE_URL}{path}", self.api_key, data=data)

    def create_checkout(self, *, company_id, price_id, seats, checkout_ref, customer_id=None) -> str:
        data = {
            "mode": "subscription",
            "line_items[0][price]": check_provider_id(price_id, "price id"),
            "line_items[0][quantity]": str(seats),
            "success_url": f"{self.return_url}?billing=success",
            "cancel_url": f"{self.return_url}?billing=cancel",
            "client_reference_id": str(company_id),
            "subscription_data[metadata][company_id]": str(company_id),
            "subscription_data[metadata][checkout_ref]": checkout_ref,
        }

        if customer_id:
            data["customer"] = check_provider_id(customer_id, "customer id")

        return http.checked_url(self.name, self._call("POST", "/v1/checkout/sessions", data).get("url"))

    def change_plan(self, *, subscription_id, price_id, seats) -> None:
        path = f"/v1/subscriptions/{check_provider_id(subscription_id, 'subscription id')}"
        current = self._call("GET", path)
        items = (current.get("items") or {}).get("data") if isinstance(current.get("items"), dict) else None

        if not items or not isinstance(items[0], dict):
            raise ProviderRequestError(http.UNAVAILABLE)

        self._call("POST", path, {
            "items[0][id]": check_provider_id(items[0].get("id"), "subscription item id"),
            "items[0][price]": check_provider_id(price_id, "price id"),
            "items[0][quantity]": str(seats),
            "proration_behavior": "create_prorations",
        })

    def cancel_subscription(self, *, subscription_id) -> None:
        self._call("DELETE", f"/v1/subscriptions/{check_provider_id(subscription_id, 'subscription id')}")

    def create_portal(self, *, customer_id, subscription_id=None) -> str:
        body = {"customer": check_provider_id(customer_id, "customer id"), "return_url": self.return_url}
        return http.checked_url(self.name, self._call("POST", "/v1/billing_portal/sessions", body).get("url"))

    def parse_webhook(self, headers: Mapping[str, str], body: bytes, now: float) -> ProviderEvent:
        timestamp, signatures = parse_signature_header(header(headers, "Stripe-Signature"), ",", "t", "v1")
        verify_hmac(self.secret, f"{timestamp}.".encode() + body, signatures, timestamp, now)

        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise WebhookPayloadError("Invalid webhook payload.") from None

        if not isinstance(payload, dict):
            raise WebhookPayloadError("Invalid webhook payload.")

        event_id = short_text(payload.get("id"))
        event_type = short_text(payload.get("type"))

        if not event_id or not event_type:
            raise WebhookPayloadError("Invalid webhook payload.")

        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        obj = data.get("object")
        subscription = None

        if event_type in SUBSCRIPTION_EVENTS and isinstance(obj, dict) and obj.get("object") == "subscription":
            subscription = _subscription(obj)

        return ProviderEvent(event_id, event_type, parse_unix(payload.get("created")), subscription)


def _subscription(obj: dict) -> Optional[ProviderSubscription]:
    subscription_id = short_text(obj.get("id"))

    if not subscription_id:
        return None

    items = obj.get("items") if isinstance(obj.get("items"), dict) else {}
    rows = items.get("data") if isinstance(items.get("data"), list) else []
    first = rows[0] if rows and isinstance(rows[0], dict) else {}
    price = first.get("price") if isinstance(first.get("price"), dict) else {}
    metadata = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    customer = obj.get("customer")

    if isinstance(customer, dict):  # expanded customer object
        customer = customer.get("id")

    # Newer API versions moved the billing period onto the items.
    period_end = parse_unix(obj.get("current_period_end")) or parse_unix(first.get("current_period_end"))

    return ProviderSubscription(
        subscription_id=subscription_id,
        customer_id=short_text(customer),
        status=STATUS_MAP.get(obj.get("status")),
        price_id=short_text(price.get("id")),
        quantity=positive_int(first.get("quantity")),
        current_period_end=period_end,
        company_ref=short_text(metadata.get("company_id"), 20),
        checkout_ref=short_text(metadata.get("checkout_ref"), 64),
    )
