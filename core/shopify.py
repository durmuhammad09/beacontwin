"""
Shopify: the install (OAuth) flow and the inbound webhooks. The connector
that reads the store is integrations/shopify.py; the sync engine is
core/integration_sync.py. Setup: docs/integrations/shopify.md.

Install (authorization code grant)
    start_install   an ADMIN asks for the authorize URL of an existing shopify
                    integration. The `state` is a random value stored server
                    side (hashed) with company, integration, user and shop; it
                    expires after 10 minutes and works once.
    complete_install  the PUBLIC callback (no JWT; Shopify's browser redirect):
                    verifies the query HMAC (client secret, constant time),
                    the shop domain pattern, the state (single use, unexpired,
                    same shop as the integration), exchanges the code for the
                    offline token over https, stores it in the encrypted
                    credentials, subscribes the webhooks, and tells the caller
                    where to redirect. The token is never in a URL or a log.

Webhooks (POST /shopify/webhooks, public, no JWT)
    1. size cap, then X-Shopify-Hmac-Sha256 = base64(HMAC-SHA256(client secret,
       RAW body)) in constant time, BEFORE anything is parsed;
    2. compliance topics (customers/data_request, customers/redact,
       shop/redact) are acknowledged: no customer personal data is stored
       (orders are reduced to quantities per day and SKU), so there is nothing
       to export or erase; shop/redact also makes sure the token is gone;
    3. the shop domain is mapped to its ONE integration (unknown or ambiguous:
       404, nothing processed); the company always comes from that row;
    4. X-Shopify-Webhook-Id is stored (shopify_events) so a repeated delivery
       is acknowledged and ignored;
    5. inventory_levels/update posts through the inventory ledger inline (one
       row); orders/* and refunds/create re-add the affected UTC DAY from
       Shopify (queued as a background task, the answer is immediate) and
       REPLACE that day's totals, so a replay can never double count;
       app/uninstalled wipes the token and pauses the integration.
    Anything the queue loses (a crash) is repaired by the nightly full reconcile.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlencode, urlsplit

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import billing, integration_sync, integrations
from core.errors import ConflictError, PaymentRequiredError
from database.models import Integration, ShopifyEvent
from database.session import SessionLocal, utcnow
from integrations import erp_common
from integrations import shopify as connector
from integrations.base import BadRecord, ConnectorError, ExternalInventory


logger = logging.getLogger("supply_chain_worker")

STATE_TTL = timedelta(minutes=10)
STATE_RETENTION = timedelta(days=1)
WEBHOOK_RETENTION = timedelta(days=7)
MAX_WEBHOOK_BYTES = 1_000_000
COMPLIANCE_TOPICS = ("customers/data_request", "customers/redact", "shop/redact")
ORDER_TOPICS = ("orders/create", "orders/updated", "orders/cancelled", "refunds/create")
RESULTS = ("connected", "invalid_request", "expired", "failed", "scopes", "not_configured", "denied")


class ShopifyNotConfigured(Exception):
    """SHOPIFY_CLIENT_ID / SHOPIFY_CLIENT_SECRET / SHOPIFY_APP_URL are not set (HTTP 503)."""


# ============================================================
# CONFIGURATION
# ============================================================

def _base_url(name: str) -> str:
    value = os.getenv(name, "").strip().rstrip("/")

    if not value:
        return ""

    parts = urlsplit(value)
    local = (parts.hostname or "") in ("localhost", "127.0.0.1")

    if (parts.scheme != "https" and not (parts.scheme == "http" and local)) or not parts.hostname or parts.query or parts.fragment or parts.username:
        raise RuntimeError(f"{name} must be an https:// URL (http only for localhost) without query or credentials.")

    return value


def validate_env() -> None:
    """RuntimeError on a malformed Shopify setting (the API refuses to start)."""

    connector.validate_env()
    _base_url("SHOPIFY_APP_URL")
    _base_url("SHOPIFY_RETURN_URL")
    connector.required_scopes()


def app_url() -> str:
    url = _base_url("SHOPIFY_APP_URL")

    if not url or not connector.app_configured():
        raise ShopifyNotConfigured("The Shopify app is not configured on this server.")

    return url


def redirect_uri() -> str:
    return f"{app_url()}/shopify/oauth/callback"


def webhook_url() -> str:
    return f"{app_url()}/shopify/webhooks"


def return_url() -> str:
    """Where the browser goes after the install: the dashboard (a fixed setting, never a request value)."""

    return _base_url("SHOPIFY_RETURN_URL") or "http://localhost:8501"


# ============================================================
# SHOP -> INTEGRATION
# ============================================================

def integrations_of_shop(db: Session, shop: str) -> List[Integration]:
    """The shopify integrations (all companies) connected to this shop domain: normally exactly one."""

    return (
        db.query(Integration)
        .filter(Integration.type == "shopify", Integration.settings["options"]["shop"].as_string() == shop)
        .order_by(Integration.id)
        .all()
    )


def _shop_of(integration: Integration) -> Optional[str]:
    shop = (integration.settings or {}).get("options", {}).get("shop")
    return shop if connector.valid_shop(shop) else None


# ============================================================
# INSTALL
# ============================================================

def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def start_install(db: Session, company_id: int, user_id: int, integration_id: int) -> Dict[str, Any]:
    """
    The authorize URL for the integration's shop. NotFoundError (404) for another company's id,
    ValueError (422) when it is not a shopify integration or has no valid shop, ConflictError (409)
    when the shop is connected elsewhere, ShopifyNotConfigured (503).
    """

    integration = integrations.get_integration(db, company_id, integration_id)

    if integration.type != "shopify":
        raise ValueError("This integration is not a Shopify integration.")

    shop = _shop_of(integration)

    if shop is None:
        raise ValueError("Set the option shop (my-store.myshopify.com) first.")

    if any(row.id != integration.id for row in integrations_of_shop(db, shop)):
        raise ConflictError("This shop is already connected to another integration.")

    redirect = redirect_uri()
    scopes = connector.required_scopes()
    nonce = secrets.token_urlsafe(32)
    now = utcnow()
    db.query(ShopifyEvent).filter(
        ShopifyEvent.company_id == company_id, ShopifyEvent.integration_id == integration.id,
        ShopifyEvent.kind == "OAUTH_STATE", ShopifyEvent.created_at < now - STATE_RETENTION,
    ).delete(synchronize_session=False)
    db.add(ShopifyEvent(
        company_id=company_id, integration_id=integration.id, kind="OAUTH_STATE", key=_hash(nonce),
        data={"shop": shop, "user_id": user_id}, created_at=now,
    ))
    db.commit()
    query = urlencode({"client_id": connector.client_id(), "scope": ",".join(scopes), "redirect_uri": redirect, "state": nonce})
    return {"authorize_url": f"https://{shop}/admin/oauth/authorize?{query}", "expires_in": int(STATE_TTL.total_seconds())}


def verify_oauth_hmac(params: Sequence[Tuple[str, str]], secret: str) -> bool:
    """Shopify's query signature: hex HMAC-SHA256 over the other parameters, sorted, as key=value joined by &."""

    names = [k for k, _ in params]
    given = [v for k, v in params if k == "hmac"]

    if len(set(names)) != len(names) or len(given) != 1 or not secret:
        return False

    message = "&".join(f"{k}={v}" for k, v in sorted((k, v) for k, v in params if k != "hmac"))
    expected = hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode("ascii"), given[0].strip().lower().encode("utf-8", "ignore"))


@dataclass
class InstallResult:
    result: str  # one of RESULTS
    integration_id: Optional[int] = None
    webhooks_ok: Optional[bool] = None

    def location(self) -> str:
        query = {"shopify": self.result}

        if self.integration_id is not None and self.result == "connected":
            query["integration_id"] = str(self.integration_id)

        if self.webhooks_ok is not None:
            query["webhooks"] = "ok" if self.webhooks_ok else "partial"

        base = return_url()
        return f"{base}{'&' if '?' in base else '?'}{urlencode(query)}"


def complete_install(db: Session, params: Sequence[Tuple[str, str]], sleep=time.sleep) -> InstallResult:
    """The OAuth callback. Never raises; the result says what to tell the browser. Nothing secret in it."""

    secret = connector.client_secret()

    if not secret or not connector.app_configured():
        return InstallResult("not_configured")

    if not verify_oauth_hmac(params, secret):
        return InstallResult("invalid_request")

    values = dict(params)
    shop, code, state = values.get("shop", ""), values.get("code", ""), values.get("state", "")

    if not connector.valid_shop(shop) or not state or len(state) > 200:
        return InstallResult("invalid_request")

    if not code:
        return InstallResult("denied")  # the merchant declined (no code)

    # The state is consumed first: a replay (or a second tab) finds nothing.
    row = db.query(ShopifyEvent).filter(ShopifyEvent.kind == "OAUTH_STATE", ShopifyEvent.key == _hash(state)).first()

    if row is None:
        return InstallResult("invalid_request")

    company_id, integration_id, data, created = row.company_id, row.integration_id, dict(row.data or {}), row.created_at
    consumed = db.query(ShopifyEvent).filter(ShopifyEvent.id == row.id).delete(synchronize_session=False)
    db.commit()

    if not consumed:
        return InstallResult("invalid_request")

    if utcnow() - created > STATE_TTL:
        return InstallResult("expired")

    integration = (
        db.query(Integration)
        .filter(Integration.id == integration_id, Integration.company_id == company_id, Integration.type == "shopify")
        .first()
    )

    if integration is None or data.get("shop") != shop or _shop_of(integration) != shop:
        return InstallResult("invalid_request")

    try:
        token = connector.exchange_code(shop, code, sleep=sleep)
    except ConnectorError:
        return InstallResult("failed")

    if connector.missing_scopes(token["scope"], connector.required_scopes()):
        return InstallResult("scopes")

    credentials = {"access_token": token["access_token"]}

    if token.get("refresh_token"):
        credentials["refresh_token"] = token["refresh_token"]

    try:
        lifetime = float(token["expires_in"]) if token.get("expires_in") is not None else None
    except (TypeError, ValueError):
        lifetime = None

    if lifetime:
        credentials["token_expires_at"] = str(int(time.time() + lifetime))

    try:
        # A new install replaces the old tokens completely (a refresh token left over would be invalid).
        integration.credentials_encrypted = None
        integration.settings = {**integration.settings, integrations.CREDENTIAL_NAMES_KEY: []}
        integrations.set_credentials(db, company_id, integration_id, credentials)
        integration = integrations.get_integration(db, company_id, integration_id)
        integration.status = "ACTIVE"
        db.commit()
    except (integrations.IntegrationsNotConfigured, ValueError, integrations.CredentialsUnreadable):
        db.rollback()
        return InstallResult("not_configured")

    return InstallResult("connected", integration_id, _subscribe(integration))


def _subscribe(integration: Integration) -> bool:
    try:
        return not integrations.build_connector(integration).register_webhooks(webhook_url())
    except (ConnectorError, ShopifyNotConfigured):
        return False
    except Exception as exc:  # class name only
        logger.error("Shopify webhook subscription failed: %s", type(exc).__name__)
        return False


# ============================================================
# WEBHOOKS
# ============================================================

def verify_webhook_signature(body: bytes, header: Optional[str]) -> bool:
    secret = connector.client_secret()

    if not secret:
        raise ShopifyNotConfigured("The Shopify app is not configured on this server.")

    if not header:
        return False

    expected = base64.b64encode(hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest())
    return hmac.compare_digest(expected, header.strip().encode("utf-8", "ignore"))


@dataclass
class WebhookResult:
    status: int
    outcome: str
    job: Optional[Callable[[], None]] = None  # run after the response is sent


def _disconnect(db: Session, integration: Integration) -> None:
    """The app was uninstalled: forget the token and stop syncing (the synced data stays)."""

    integration.credentials_encrypted = None
    integration.credentials_updated_at = utcnow()
    integration.settings = {**integration.settings, integrations.CREDENTIAL_NAMES_KEY: []}
    integration.cursors = {}
    integration.status = "PAUSED"
    integration.updated_at = utcnow()
    db.commit()


def _record_event(db: Session, integration: Integration, webhook_id: str) -> bool:
    """Remember the delivery; False when it was seen before."""

    now = utcnow()

    if secrets.randbelow(20) == 0:  # housekeeping, now and then
        db.query(ShopifyEvent).filter(
            ShopifyEvent.company_id == integration.company_id, ShopifyEvent.integration_id == integration.id,
            ShopifyEvent.kind == "WEBHOOK", ShopifyEvent.created_at < now - WEBHOOK_RETENTION,
        ).delete(synchronize_session=False)

    db.add(ShopifyEvent(
        company_id=integration.company_id, integration_id=integration.id, kind="WEBHOOK", key=webhook_id[:128],
        created_at=now,
    ))

    try:
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False


def _number(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None

    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None

    return number if 0 < number < 10 ** 18 else None


def _day_of(payload: dict) -> Optional[date]:
    try:
        return erp_common.parse_date(payload.get("processed_at") or payload.get("created_at"), "processed_at")
    except erp_common.Bad:
        return None


# Topics whose (signed) body names the shop: the header is not covered by the HMAC, so these destructive or
# privacy topics must name the same shop in the body (a replayed body cannot be pointed at another shop).
SHOP_IN_BODY = {"shop/redact": "shop_domain", "customers/redact": "shop_domain", "customers/data_request": "shop_domain",
                "app/uninstalled": "myshopify_domain"}


def body_names_other_shop(topic: str, body: bytes, shop: str) -> bool:
    """True when a topic that names its shop in the signed body names another shop (or none)."""

    key = SHOP_IN_BODY.get(topic)

    if key is None:
        return False

    try:
        payload = json.loads(body.decode("utf-8")) if body else {}
    except (ValueError, UnicodeDecodeError):
        return True

    declared = payload.get(key) if isinstance(payload, dict) else None
    return not isinstance(declared, str) or declared.strip().lower() != shop


def handle_webhook(db: Session, headers: Dict[str, str], body: bytes) -> WebhookResult:
    """
    Verify and process one delivery (see the module docstring). 401: bad signature, 400: unreadable,
    404: unknown shop, 200 with an outcome otherwise (Shopify retries anything but 200).
    """

    if not verify_webhook_signature(body, headers.get("x-shopify-hmac-sha256")):
        return WebhookResult(401, "invalid_signature")

    topic = (headers.get("x-shopify-topic") or "").strip().lower()
    shop = (headers.get("x-shopify-shop-domain") or "").strip().lower()
    webhook_id = (headers.get("x-shopify-webhook-id") or "").strip()

    if not connector.valid_shop(shop):
        return WebhookResult(400, "invalid_shop")

    if body_names_other_shop(topic, body, shop):
        return WebhookResult(400, "shop_mismatch")

    rows = integrations_of_shop(db, shop)

    if topic in COMPLIANCE_TOPICS:
        # No customer data is stored, so there is nothing to export or erase. A shop erasure also
        # makes sure the access token is gone (normally app/uninstalled did that 48 hours earlier).
        if topic == "shop/redact":
            for row in rows:
                _disconnect(db, row)

        return WebhookResult(200, "acknowledged")

    if len(rows) != 1:
        return WebhookResult(404, "unknown_shop")

    integration = rows[0]

    if topic != "app/uninstalled" and topic not in connector.WEBHOOK_TOPICS:
        return WebhookResult(200, "ignored")

    try:
        payload = json.loads(body.decode("utf-8")) if body else {}
    except (ValueError, UnicodeDecodeError):
        return WebhookResult(400, "invalid_payload")

    if not isinstance(payload, dict) or not webhook_id:
        return WebhookResult(400, "invalid_payload")

    if topic != "app/uninstalled":
        if integration.status != "ACTIVE":
            return WebhookResult(200, "ignored")

        try:
            billing.require_feature(db, integration.company_id, "integrations_allowed")
        except PaymentRequiredError:
            return WebhookResult(200, "ignored")

    company_id, integration_id = integration.company_id, integration.id

    if not _record_event(db, integration, webhook_id):
        return WebhookResult(200, "duplicate")

    if topic == "app/uninstalled":
        _disconnect(db, integration)
        return WebhookResult(200, "disconnected")

    if topic == "inventory_levels/update":
        return WebhookResult(200, _inventory_update(db, integration, payload))

    order_id = _number(payload.get("order_id") if topic == "refunds/create" else payload.get("id"))

    if order_id is None:
        return WebhookResult(200, "ignored")

    day = None if topic == "refunds/create" else _day_of(payload)
    return WebhookResult(200, "queued", lambda: process_order_event(company_id, integration_id, order_id, day))


def _inventory_update(db: Session, integration: Integration, payload: dict) -> str:
    item, location = _number(payload.get("inventory_item_id")), _number(payload.get("location_id"))
    available = payload.get("available")

    if item is None or location is None or available is None or isinstance(available, bool):
        return "ignored"

    try:
        on_hand = erp_common.decimal(max(int(available), 0), "available", required=True)
    except (erp_common.Bad, TypeError, ValueError):
        return "ignored"

    record = ExternalInventory(
        product_external_id=connector.gid("InventoryItem", item), location_external_id=connector.gid("Location", location),
        on_hand=on_hand,
    )
    kind = integration_sync.apply_records(db, integration, "inventory", [record])[0][0]
    return "applied" if kind in ("updated", "unchanged") else "not_synced"


def process_order_event(
    company_id: int, integration_id: int, order_id: int, day: Optional[date],
    session_factory: Callable[[], Session] = SessionLocal,
) -> None:
    """
    Add up the affected UTC day again from Shopify and REPLACE the stored totals of every item
    that sold that day (a replay gives the same totals). Never raises; failures are repaired by
    the nightly reconcile.
    """

    try:
        with session_factory() as db:
            integration = (
                db.query(Integration)
                .filter(Integration.id == integration_id, Integration.company_id == company_id, Integration.type == "shopify")
                .first()
            )

            if integration is None or integration.status != "ACTIVE" or integrations.missing_credentials(integration):
                return

            shop = integrations.build_connector(integration)
            day = day or shop.order_day(order_id)

            if day is None:
                return

            records = [r for r in shop.demand_for_days([day]) if not isinstance(r, BadRecord)]

            if records:
                integration_sync.apply_records(db, integration, "demand", records)
    except Exception as exc:  # class name only: messages could carry data
        logger.error("Shopify order event of integration %s failed: %s", integration_id, type(exc).__name__)


def count_events(db: Session, company_id: int, integration_id: int, kind: str = "WEBHOOK") -> int:
    return (
        db.query(func.count(ShopifyEvent.id))
        .filter(ShopifyEvent.company_id == company_id, ShopifyEvent.integration_id == integration_id, ShopifyEvent.kind == kind)
        .scalar()
    )

