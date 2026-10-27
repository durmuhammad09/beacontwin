"""
Paddle Billing adapter (the current Paddle API, not Paddle Classic).

Paddle is the merchant of record: it sells to the customer, collects and
remits VAT / sales tax, and pays out to us, which works for a seller in
Pakistan without registering for tax in each customer's country.

- Checkout: POST /transactions with the plan's price and custom_data
  {company_id, checkout_ref}; the answer's checkout.url is Paddle's hosted
  checkout for that transaction.
- Plan change: PATCH /subscriptions/{id} (prorated immediately).
- Portal: POST /customers/{id}/portal-sessions.
- Webhooks: header `Paddle-Signature: ts=<unix>;h1=<hex>`, where h1 is
  HMAC-SHA256 of "<ts>:<raw body>" with the notification destination's
  secret key.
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
    parse_iso,
    parse_signature_header,
    positive_int,
    short_text,
    verify_hmac,
)
from billing.config import BillingConfig


BASE_URLS = {"sandbox": "https://sandbox-api.paddle.com", "production": "https://api.paddle.com"}

STATUS_MAP = {
    "active": "active",
    "trialing": "trialing",
    "past_due": "past_due",
    "paused": "paused",
    "canceled": "canceled",
}

SUBSCRIPTION_EVENTS = {
    "subscription.created",
    "subscription.updated",
    "subscription.activated",
    "subscription.trialing",
    "subscription.past_due",
    "subscription.paused",
    "subscription.resumed",
    "subscription.canceled",
}


class PaddleProvider(BillingProvider):
    name = "paddle"

    def __init__(self, config: BillingConfig):
        self.api_key = config.api_key
        self.secret = config.webhook_secret
        self.base_url = BASE_URLS[config.paddle_environment]

    def _call(self, method: str, path: str, body: dict) -> dict:
        response = http.call(self.name, method, f"{self.base_url}{path}", self.api_key, json=body)
        data = response.get("data")

        if not isinstance(data, dict):
            raise ProviderRequestError(http.UNAVAILABLE)

        return data

    def create_checkout(self, *, company_id, price_id, seats, checkout_ref, customer_id=None) -> str:
        body = {
            "items": [{"price_id": check_provider_id(price_id, "price id"), "quantity": seats}],
            "collection_mode": "automatic",
            "custom_data": {"company_id": str(company_id), "checkout_ref": checkout_ref},
        }

        if customer_id:
            body["customer_id"] = check_provider_id(customer_id, "customer id")

        data = self._call("POST", "/transactions", body)
        return http.checked_url(self.name, (data.get("checkout") or {}).get("url"))

    def change_plan(self, *, subscription_id, price_id, seats) -> None:
        self._call(
            "PATCH",
            f"/subscriptions/{check_provider_id(subscription_id, 'subscription id')}",
            {
                "items": [{"price_id": check_provider_id(price_id, "price id"), "quantity": seats}],
                "proration_billing_mode": "prorated_immediately",
            },
        )

    def cancel_subscription(self, *, subscription_id) -> None:
        self._call(
            "POST",
            f"/subscriptions/{check_provider_id(subscription_id, 'subscription id')}/cancel",
            {"effective_from": "immediately"},
        )

    def create_portal(self, *, customer_id, subscription_id=None) -> str:
        body = {"subscription_ids": [check_provider_id(subscription_id, "subscription id")]} if subscription_id else {}
        data = self._call("POST", f"/customers/{check_provider_id(customer_id, 'customer id')}/portal-sessions", body)
        urls = data.get("urls") if isinstance(data.get("urls"), dict) else {}
        general = urls.get("general") if isinstance(urls.get("general"), dict) else {}
        return http.checked_url(self.name, general.get("overview"))

    def parse_webhook(self, headers: Mapping[str, str], body: bytes, now: float) -> ProviderEvent:
        # Signature first, on the raw bytes, before anything is parsed.
        timestamp, signatures = parse_signature_header(header(headers, "Paddle-Signature"), ";", "ts", "h1")
        verify_hmac(self.secret, f"{timestamp}:".encode() + body, signatures, timestamp, now)

        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise WebhookPayloadError("Invalid webhook payload.") from None

        if not isinstance(payload, dict):
            raise WebhookPayloadError("Invalid webhook payload.")

        event_id = short_text(payload.get("event_id"))
        event_type = short_text(payload.get("event_type"))

        if not event_id or not event_type:
            raise WebhookPayloadError("Invalid webhook payload.")

        occurred_at = parse_iso(payload.get("occurred_at"))
        data = payload.get("data")
        subscription = None

        if event_type in SUBSCRIPTION_EVENTS and isinstance(data, dict):
            subscription = _subscription(data)

        return ProviderEvent(event_id, event_type, occurred_at, subscription)


def _subscription(data: dict) -> Optional[ProviderSubscription]:
    subscription_id = short_text(data.get("id"))

    if not subscription_id:
        return None

    items = data.get("items") if isinstance(data.get("items"), list) else []
    first = items[0] if items and isinstance(items[0], dict) else {}
    price = first.get("price") if isinstance(first.get("price"), dict) else {}
    period = data.get("current_billing_period") if isinstance(data.get("current_billing_period"), dict) else {}
    custom = data.get("custom_data") if isinstance(data.get("custom_data"), dict) else {}

    return ProviderSubscription(
        subscription_id=subscription_id,
        customer_id=short_text(data.get("customer_id")),
        status=STATUS_MAP.get(data.get("status")),
        price_id=short_text(price.get("id") or first.get("price_id")),
        quantity=positive_int(first.get("quantity")),
        current_period_end=parse_iso(period.get("ends_at")),
        company_ref=short_text(custom.get("company_id"), 20),
        checkout_ref=short_text(custom.get("checkout_ref"), 64),
    )
