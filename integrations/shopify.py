"""
The "shopify" connector: a Shopify store through the GraphQL Admin API,
installed as a public app (OAuth authorization code grant, offline access
token). Setup, field mapping and limitations are in docs/integrations/shopify.md.

What it reads
    locations   locations(...)                            paged
    products    productVariants (one product per variant; SKU = product_code,
                the inventory item id is the external id)   paged when incremental,
                a BULK OPERATION for the first / a full read
    inventory   inventoryItems > inventoryLevels, "available" per location  (bulk, always complete)
    demand      orders, netted per day / item: cancelled and test orders
                count 0, refunded and removed quantities are subtracted;
                a day is always added up completely (the engine REPLACES the day)

Safety
    * Hosts: the shop's own *.myshopify.com host (validated against a strict
      pattern; API, token exchange, token refresh) and the bulk-result download
      host(s) (storage.googleapis.com plus SHOPIFY_BULK_DOWNLOAD_HOSTS), through
      integrations/http.py: https only, public addresses only, size cap, no
      credentials ever sent to the download host.
    * Cost-based throttling: the throttleStatus Shopify returns with every
      answer is tracked; a request that would not fit the bucket waits for
      the computed time (cost / restore rate), and a THROTTLED answer is waited
      out the same way and retried. Waiting goes through `sleep` (tests replace it).
    * The access token (and the refresh token of an expiring offline token) live
      in this object's memory and in the encrypted credentials only: never in
      logs or errors. A refreshed token is handed to on_credentials_changed.
"""

import json
import math
import os
import re
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from integrations import erp_common as common
from integrations import http
from integrations.base import (
    BadRecord,
    Connector,
    ConnectorAuthError,
    ConnectorError,
    ExternalDemand,
    ExternalInventory,
    ExternalLocation,
    ExternalProduct,
    FieldSpec,
    Page,
    TestResult,
)
from integrations.erp_common import Bad
from integrations.registry import register


# Checked 2026-10-18 on shopify.dev/docs/api/usage/versioning: 2026-10 is the latest stable version
# (released 2026-10-01, supported until 2027-10-16). SHOPIFY_API_VERSION overrides it.
DEFAULT_API_VERSION = "2026-10"
VERSION_RE = re.compile(r"^\d{4}-(01|04|07|10)$")
SHOP_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\.myshopify\.com$")
GID_RE = re.compile(r"^gid://shopify/(Location|InventoryItem|Order|ProductVariant)/\d+$")
HOST_RE = re.compile(r"^(\*\.)?[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")
DEFAULT_SCOPES = ("read_products", "read_inventory", "read_orders", "read_locations")
BULK_HOSTS = ("storage.googleapis.com",)
BULK_MAX_BYTES = 64 * 1024 * 1024
BULK_MAX_WAIT = 1800  # seconds spent polling one bulk operation
BULK_POLL_START, BULK_POLL_MAX = 2.0, 15.0
TOKEN_MARGIN = 120  # seconds before expiry at which an expiring token is renewed
MAX_THROTTLE_RETRIES = 6
MAX_THROTTLE_WAIT = 60.0
MIN_THROTTLE_WAIT = 0.5
MAX_CURSOR = 300

LOCATION_PAGE, ORDER_PAGE, LINE_PAGE, DISCOVER_PAGE = 50, 5, 50, 50
MAX_VARIANT_PAGE = 100
PER_DAY_LIMIT = 14  # more changed days than this: one bulk operation over the whole range instead

DEFAULTS = {
    "locations": {"external_id": "id", "code": "code", "name": "name", "country": "country", "city": "city", "is_active": "isActive"},
    "products": {
        "external_id": "inventoryItemId", "product_code": "sku", "name": "name", "price": "price",
        "price_currency": "currency", "unit_cost": "unitCost", "cost_currency": "unitCostCurrency",
    },
    "inventory": {"product_external_id": "inventoryItemId", "location_external_id": "locationId", "on_hand": "available"},
    "demand": {
        "product_external_id": "inventoryItemId", "location_external_id": "locationId", "date": "date", "quantity": "quantity",
    },
}

# -- the GraphQL documents ------------------------------------------------------

Q_SHOP = "{ shop { name myshopifyDomain currencyCode } currentAppInstallation { accessScopes { handle } } }"
Q_CURRENCY = "{ shop { currencyCode } }"

Q_LOCATIONS = """query($after: String) {
  locations(first: %d, after: $after, includeInactive: true) {
    pageInfo { hasNextPage endCursor }
    nodes { id name isActive address { countryCode city } }
  }
}""" % LOCATION_PAGE

VARIANT_FIELDS = "id sku title price updatedAt inventoryItem { id tracked unitCost { amount currencyCode } } product { title }"

Q_VARIANTS = """query($first: Int!, $after: String, $query: String) {
  productVariants(first: $first, after: $after, query: $query) {
    pageInfo { hasNextPage endCursor }
    nodes { %s }
  }
}""" % VARIANT_FIELDS

BULK_VARIANTS = "{ productVariants { edges { node { %s } } } }" % VARIANT_FIELDS

BULK_INVENTORY = """{ inventoryItems { edges { node { id sku tracked
  inventoryLevels { edges { node { id location { id } quantities(names: ["available"]) { name quantity } } } } } } } }"""

LINE_FIELDS = "id sku quantity currentQuantity refundableQuantity variant { id inventoryItem { id } }"
ORDER_FIELDS = "id createdAt processedAt updatedAt cancelledAt test"

Q_ORDERS = """query($after: String, $query: String) {
  orders(first: %d, after: $after, query: $query) {
    pageInfo { hasNextPage endCursor }
    nodes { %s lineItems(first: %d) { pageInfo { hasNextPage endCursor } nodes { %s } } }
  }
}""" % (ORDER_PAGE, ORDER_FIELDS, LINE_PAGE, LINE_FIELDS)

Q_MORE_LINES = """query($id: ID!, $after: String) {
  node(id: $id) { ... on Order { lineItems(first: %d, after: $after) { pageInfo { hasNextPage endCursor } nodes { %s } } } }
}""" % (LINE_PAGE, LINE_FIELDS)

Q_DISCOVER = """query($after: String, $query: String) {
  orders(first: %d, after: $after, query: $query) {
    pageInfo { hasNextPage endCursor }
    nodes { id createdAt processedAt updatedAt }
  }
}""" % DISCOVER_PAGE

Q_ORDER_DAY = "query($id: ID!) { order(id: $id) { id createdAt processedAt } }"

BULK_ORDERS = "{ orders(query: %s) { edges { node { " + ORDER_FIELDS + " lineItems { edges { node { " + LINE_FIELDS + " } } } } } } }"

M_BULK_RUN = """mutation($q: String!) {
  bulkOperationRunQuery(query: $q) { bulkOperation { id status } userErrors { field message } }
}"""
Q_BULK_STATUS = """query($id: ID!) {
  node(id: $id) { ... on BulkOperation { id status errorCode objectCount url partialDataUrl } }
}"""
M_BULK_CANCEL = "mutation($id: ID!) { bulkOperationCancel(id: $id) { userErrors { message } } }"

M_WEBHOOK = """mutation($topic: WebhookSubscriptionTopic!, $sub: WebhookSubscriptionInput!) {
  webhookSubscriptionCreate(topic: $topic, webhookSubscription: $sub) { webhookSubscription { id } userErrors { field message } }
}"""

# REST-style webhook topic (what Shopify sends in X-Shopify-Topic) -> GraphQL enum.
WEBHOOK_TOPICS = OrderedDict([
    ("inventory_levels/update", "INVENTORY_LEVELS_UPDATE"),
    ("orders/create", "ORDERS_CREATE"),
    ("orders/updated", "ORDERS_UPDATED"),
    ("orders/cancelled", "ORDERS_CANCELLED"),
    ("refunds/create", "REFUNDS_CREATE"),
    ("app/uninstalled", "APP_UNINSTALLED"),
])


# ============================================================
# CONFIGURATION (environment, helpers shared with core/shopify.py)
# ============================================================

def client_id() -> str:
    return os.getenv("SHOPIFY_CLIENT_ID", "").strip()


def client_secret() -> str:
    return os.getenv("SHOPIFY_CLIENT_SECRET", "").strip()


def app_configured() -> bool:
    return bool(client_id() and client_secret())


def api_version() -> str:
    version = os.getenv("SHOPIFY_API_VERSION", "").strip() or DEFAULT_API_VERSION

    if not VERSION_RE.fullmatch(version):
        raise ConnectorError("SHOPIFY_API_VERSION must look like 2026-10 (a quarterly version).")

    return version


def validate_env() -> None:
    """RuntimeError on a malformed Shopify setting (the API refuses to start)."""

    try:
        api_version()
        bulk_hosts()
    except ConnectorError as exc:
        raise RuntimeError(str(exc)) from None


def required_scopes() -> Tuple[str, ...]:
    raw = os.getenv("SHOPIFY_SCOPES", "").strip()
    scopes = tuple(s.strip() for s in raw.split(",") if s.strip()) if raw else DEFAULT_SCOPES

    if any(not re.fullmatch(r"[a-z_]{3,60}", s) for s in scopes):
        raise ConnectorError("SHOPIFY_SCOPES must be a comma separated list of access scopes.")

    return scopes


def bulk_hosts() -> List[str]:
    extra = [h.strip().lower() for h in os.getenv("SHOPIFY_BULK_DOWNLOAD_HOSTS", "").split(",") if h.strip()]

    if any(not HOST_RE.fullmatch(h) or "." not in h for h in extra):
        raise ConnectorError("SHOPIFY_BULK_DOWNLOAD_HOSTS must be host names (no scheme, no path), comma separated.")

    return list(BULK_HOSTS) + [h for h in extra if h not in BULK_HOSTS]


def missing_scopes(granted: Iterable[str], required: Sequence[str]) -> List[str]:
    """Required scopes not granted (a write_x scope covers read_x)."""

    have = {s.strip() for s in granted if s and s.strip()}
    return [r for r in required if r not in have and not (r.startswith("read_") and f"write_{r[5:]}" in have)]


def valid_shop(shop: Any) -> bool:
    return isinstance(shop, str) and len(shop) <= 255 and bool(SHOP_RE.fullmatch(shop))


def gid(kind: str, number: Any) -> str:
    return f"gid://shopify/{kind}/{int(number)}"


def _numeric(external_id: str) -> str:
    return external_id.rsplit("/", 1)[-1]


def location_gid(value: str) -> str:
    """A Shopify location id as typed (123 or gid://shopify/Location/123) as its gid; ValueError otherwise."""

    value = value.strip()

    if value.isdigit():
        return gid("Location", value)

    if GID_RE.fullmatch(value) and "/Location/" in value:
        return value

    raise ValueError("demand_location must be the id of a Shopify location (a number or gid://shopify/Location/123).")


def check_options(options: Dict[str, Any]) -> None:
    """ValueError for an option that is present but not valid."""

    shop = options.get("shop")

    if shop is not None and not valid_shop(shop):
        raise ValueError("shop must be the store's myshopify.com domain in lower case, e.g. my-store.myshopify.com.")

    if options.get("demand_location") is not None:
        location_gid(options["demand_location"])

    common.history_days(options)
    reconcile_days(options)


def reconcile_days(options: Dict[str, Any]) -> int:
    """How many days of orders the nightly full reconcile re-reads (default 30)."""

    raw = options.get("reconcile_demand_days")

    if raw in (None, ""):
        return min(30, common.history_days(options))

    try:
        days = int(str(raw).strip())
    except ValueError:
        raise ValueError("reconcile_demand_days must be a whole number of days.") from None

    if not 1 <= days <= common.MAX_HISTORY_DAYS:
        raise ValueError(f"reconcile_demand_days must be between 1 and {common.MAX_HISTORY_DAYS}.")

    return days


def throttle_wait(requested: float, available: float, restore_rate: float) -> float:
    """Seconds until the bucket holds `requested` points: the missing points / restore rate (0 when it fits)."""

    deficit = max(0.0, float(requested) - float(available))

    if deficit == 0:
        return 0.0

    return min(MAX_THROTTLE_WAIT, math.ceil(deficit / max(float(restore_rate), 1.0) * 10) / 10)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def exchange_code(shop: str, code: str, sleep=time.sleep) -> Dict[str, Any]:
    """
    OAuth step 3: trade the one-time code for the shop's offline access token
    (requested as an expiring token, which new public apps must use). Returns
    {access_token, scope (list), expires_in, refresh_token}. ConnectorError
    with a safe message when Shopify refuses; the code and tokens are never in it.
    """

    if not valid_shop(shop):
        raise ConnectorError("Not a valid shop domain.")

    if not app_configured():
        raise ConnectorError("The Shopify app is not configured on this server.")

    response = http.request(
        "POST", f"https://{shop}/admin/oauth/access_token", allowed_hosts=[shop], sleep=sleep,
        form={"client_id": client_id(), "client_secret": client_secret(), "code": code, "expiring": "1"},
    )

    if not response.ok:
        raise ConnectorError(f"Shopify refused the authorization code (HTTP {response.status}).")

    body = response.json()
    token = body.get("access_token") if isinstance(body, dict) else None

    if not isinstance(token, str) or not token:
        raise ConnectorError("Shopify did not return an access token.")

    scope = body.get("scope")
    refresh = body.get("refresh_token")
    return {
        "access_token": token, "scope": [s for s in str(scope or "").split(",") if s.strip()],
        "expires_in": body.get("expires_in"), "refresh_token": refresh if isinstance(refresh, str) and refresh else None,
    }


def _spec(*items) -> Tuple[FieldSpec, ...]:
    return tuple(FieldSpec(name, required=required, description=description) for name, required, description in items)


# ============================================================
# THE CONNECTOR
# ============================================================

@register
class ShopifyConnector(Connector):
    type = "shopify"
    label = "Shopify"
    description = (
        "Reads locations, products (variants, SKU = product code), inventory per location and daily demand from "
        "orders of a Shopify store (GraphQL Admin API, bulk operations for history); installed through Shopify "
        "OAuth, kept current by webhooks and a nightly full reconcile."
    )
    credential_fields = (
        FieldSpec("access_token", "Access token", "Set by the Shopify install; do not enter it by hand unless you use a custom app.", required=True, secret=True),
        FieldSpec("refresh_token", "Refresh token", "Set by the Shopify install (expiring offline tokens).", secret=True),
        FieldSpec("token_expires_at", "Token expiry", "Unix time at which the access token expires; set by the install.", secret=True),
    )
    option_fields = (
        FieldSpec("shop", "Shop domain", "The store's myshopify.com domain, e.g. my-store.myshopify.com.", required=True),
        FieldSpec("demand_location", "Demand location", "Shopify location id the demand is booked to (default: the company's default location)."),
        FieldSpec("demand_history_days", "Demand history (days)", "How far back the first sync reads orders (default 365, at most 1095; orders older than 60 days need Shopify's read_all_orders scope)."),
        FieldSpec("reconcile_demand_days", "Reconcile window (days)", "How many days of orders the nightly full reconcile re-reads (default 30)."),
    )
    entity_fields = OrderedDict(
        locations=_spec(
            ("external_id", True, "Location id (gid)"), ("code", True, "SHOPIFY-<location number>"), ("name", True, ""),
            ("country", False, "ISO 3166 alpha-2"), ("city", False, ""), ("is_active", False, ""),
        ),
        products=_spec(
            ("external_id", True, "Inventory item id (gid) of the variant"), ("product_code", True, "Variant SKU (no SKU: the variant is reported)"),
            ("name", True, "Product title, plus the variant title"), ("price", False, "Variant price in the shop currency"),
            ("price_currency", False, "Shop currency"), ("unit_cost", False, "Inventory item cost; 0 is read as unknown"),
            ("cost_currency", False, ""),
        ),
        inventory=_spec(
            ("product_external_id", True, "Inventory item id (gid)"), ("location_external_id", True, "Location id (gid)"),
            ("on_hand", True, "Available quantity at the location (negative: 0)"),
        ),
        demand=_spec(
            ("product_external_id", True, "Inventory item id (gid) of the order line"),
            ("location_external_id", False, "Fixed: the demand_location option"),
            ("date", True, "Order processing date (UTC)"), ("quantity", True, "Net of cancelled / refunded quantities, added up per day"),
        ),
    )
    nightly_reconcile = True

    # Replaced in tests: no real waiting, a controllable clock.
    sleep = staticmethod(time.sleep)
    clock = staticmethod(time.time)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._available: Optional[float] = None  # points currently in the cost bucket (last throttleStatus)
        self._rate = 50.0
        self._buffer: Dict[str, Tuple[Any, list, Optional[str]]] = {}
        self._currency: Optional[str] = None

    @classmethod
    def available(cls) -> bool:
        return app_configured()

    @classmethod
    def unavailable_reason(cls) -> str:
        return "" if app_configured() else "SHOPIFY_CLIENT_ID and SHOPIFY_CLIENT_SECRET are not set on the server."

    @classmethod
    def validate_options(cls, options: Dict[str, Any]) -> None:
        check_options(options)

    # -- configuration ---------------------------------------------

    @property
    def shop(self) -> str:
        shop = self.options.get("shop")

        if not valid_shop(shop):
            raise ConnectorError("The option shop must be the store's myshopify.com domain.")

        return shop

    def _demand_location(self) -> Optional[str]:
        value = self.options.get("demand_location")

        try:
            return location_gid(value) if value else None
        except ValueError as exc:
            raise ConnectorError(str(exc)) from None

    def _now(self):
        return common.utc_now()

    # -- authentication ----------------------------------------------

    def _token(self) -> str:
        token = self.credentials.get("access_token")

        if not token:
            raise ConnectorAuthError("The Shopify access token is not set. Connect the shop (Shopify install).")

        expires = self.credentials.get("token_expires_at")

        if expires and self.credentials.get("refresh_token"):
            try:
                due = self.clock() >= float(expires) - TOKEN_MARGIN
            except ValueError:
                due = False

            if due:
                self._refresh()
                token = self.credentials["access_token"]

        return token

    def _refresh(self) -> None:
        """Renew an expiring offline token (the refresh token rotates: both new values are stored)."""

        refresh = self.credentials.get("refresh_token")

        if not refresh:
            raise ConnectorAuthError("Shopify refused the access token. Connect the shop again (Shopify install).")

        if not app_configured():
            raise ConnectorError("The Shopify app is not configured on this server.")

        response = http.request(
            "POST", f"https://{self.shop}/admin/oauth/access_token", allowed_hosts=[self.shop], sleep=self.sleep,
            form={
                "grant_type": "refresh_token", "refresh_token": refresh, "client_id": client_id(),
                "client_secret": client_secret(),
            },
        )

        if response.status in (400, 401, 403):
            raise ConnectorAuthError("Shopify refused to renew the access token. Connect the shop again (Shopify install).")

        if not response.ok:
            raise ConnectorError(f"Shopify answered HTTP {response.status} to the token renewal.")

        body = response.json()
        token = body.get("access_token") if isinstance(body, dict) else None

        if not isinstance(token, str) or not token:
            raise ConnectorError("Shopify did not return an access token.")

        try:
            lifetime = float(body.get("expires_in", 3600))
        except (TypeError, ValueError):
            lifetime = 3600.0

        self.credentials["access_token"] = token
        self.credentials["token_expires_at"] = str(int(self.clock() + max(lifetime, 0)))

        if isinstance(body.get("refresh_token"), str) and body["refresh_token"]:
            self.credentials["refresh_token"] = body["refresh_token"]

        if self.on_credentials_changed is not None:
            self.on_credentials_changed(dict(self.credentials))

    # -- GraphQL with cost-based throttling --------------------------------

    def _note_throttle(self, status: Any) -> None:
        if not isinstance(status, dict):
            return

        try:
            self._available = float(status["currentlyAvailable"])
            self._rate = max(float(status.get("restoreRate") or self._rate), 1.0)
        except (KeyError, TypeError, ValueError):
            pass

    def _post(self, query: str, variables: Optional[dict], retry_auth: bool = True):
        response = http.request(
            "POST", f"https://{self.shop}/admin/api/{api_version()}/graphql.json", allowed_hosts=[self.shop], sleep=self.sleep,
            json={"query": query, "variables": variables or {}}, headers={"X-Shopify-Access-Token": self._token()},
        )

        if response.status == 401:
            if retry_auth and self.credentials.get("refresh_token"):
                self._refresh()
                return self._post(query, variables, retry_auth=False)

            raise ConnectorAuthError("Shopify refused the access token. Connect the shop again (Shopify install).")

        if response.status in (402, 403, 423):
            raise ConnectorAuthError(f"Shopify refused access (HTTP {response.status}): the shop may be frozen or the app uninstalled.")

        if response.status == 404:
            raise ConnectorError("Shopify answered 404: check the shop domain.")

        if response.status == 429:
            raise ConnectorError("Shopify is rate limiting this app (HTTP 429); try again later.")

        if not response.ok:
            raise ConnectorError(f"Shopify answered HTTP {response.status}.")

        body = response.json()

        if not isinstance(body, dict):
            raise ConnectorError("Shopify returned an unexpected response.")

        return body

    def graphql(self, query: str, variables: Optional[dict] = None, cost: int = 100) -> dict:
        """
        Run one query / mutation and return its `data`. `cost` is the estimated
        requested cost: if the bucket (as last reported) cannot hold it the call
        waits first; a THROTTLED answer is waited out (missing points / restore
        rate) and retried.
        """

        attempts = 0

        while True:
            if self._available is not None and self._available < cost:
                wait = throttle_wait(cost, self._available, self._rate)
                self.sleep(wait)
                self._available += wait * self._rate

            body = self._post(query, variables)
            extensions = body.get("extensions")
            info = extensions.get("cost") if isinstance(extensions, dict) else None
            info = info if isinstance(info, dict) else {}
            self._note_throttle(info.get("throttleStatus"))
            errors = body.get("errors")

            if not errors:
                data = body.get("data")

                if not isinstance(data, dict):
                    raise ConnectorError("Shopify returned an unexpected response.")

                return data

            errors = errors if isinstance(errors, list) else [errors]
            codes = [str(((e.get("extensions") or {}) if isinstance(e, dict) else {}).get("code", "")) for e in errors]

            if "THROTTLED" in codes:
                attempts += 1

                if attempts > MAX_THROTTLE_RETRIES:
                    raise ConnectorError("Shopify keeps throttling this app; try again later.")

                try:
                    requested = float(info.get("requestedQueryCost") or cost)
                except (TypeError, ValueError):
                    requested = float(cost)

                wait = max(throttle_wait(requested, self._available or 0.0, self._rate), MIN_THROTTLE_WAIT)
                self.sleep(wait)
                self._available = (self._available or 0.0) + wait * self._rate
                continue

            if any(c in ("ACCESS_DENIED", "UNAUTHORIZED") for c in codes):
                raise ConnectorAuthError("Shopify denied the request: the app is missing an access scope. Connect the shop again.")

            shown = sorted({c for c in codes if re.fullmatch(r"[A-Z_]{3,40}", c)})
            raise ConnectorError("Shopify rejected the query" + (f" ({', '.join(shown[:3])})" if shown else "") + ".")

    # -- bulk operations -------------------------------------------------------

    def bulk_rows(self, query: str) -> List[dict]:
        """Run a bulk query, wait for it, download and parse its JSONL result (the hosts are allowlisted)."""

        data = self.graphql(M_BULK_RUN, {"q": query}, cost=20)
        result = data.get("bulkOperationRunQuery") or {}
        errors = result.get("userErrors") or []

        if errors:
            raise ConnectorError(
                "Shopify did not start the bulk operation"
                + (" (another bulk operation is running for this shop; try again later)." if any("progress" in str(e.get("message", "")).lower() for e in errors if isinstance(e, dict)) else ".")
            )

        operation = result.get("bulkOperation") or {}
        operation_id = operation.get("id")

        if not isinstance(operation_id, str) or not operation_id.startswith("gid://shopify/BulkOperation/"):
            raise ConnectorError("Shopify did not return the bulk operation.")

        waited, interval = 0.0, BULK_POLL_START

        while True:
            status = (self.graphql(Q_BULK_STATUS, {"id": operation_id}, cost=2).get("node") or {})
            state = status.get("status")

            if state == "COMPLETED":
                break

            if state in ("FAILED", "CANCELED", "CANCELING", "EXPIRED"):
                code = str(status.get("errorCode") or "")
                raise ConnectorError(f"The Shopify bulk operation {state.lower()}" + (f" ({code})" if re.fullmatch(r"[A-Z_]{3,40}", code) else "") + ".")

            if waited >= BULK_MAX_WAIT:
                try:
                    self.graphql(M_BULK_CANCEL, {"id": operation_id}, cost=20)
                except ConnectorError:
                    pass

                raise ConnectorError("The Shopify bulk operation took too long and was cancelled.")

            self.sleep(interval)
            waited += interval
            interval = min(BULK_POLL_MAX, interval * 1.5)

        url = status.get("url")

        if not url:
            return []  # the query matched nothing

        if not isinstance(url, str):
            raise ConnectorError("Shopify returned an invalid result link.")

        response = http.request(
            "GET", url, allowed_hosts=bulk_hosts(), headers={"Accept": "*/*"}, max_bytes=BULK_MAX_BYTES, sleep=self.sleep,
        )

        if not response.ok:
            raise ConnectorError(f"The bulk result could not be downloaded (HTTP {response.status}).")

        return parse_jsonl(response.body)

    # -- values ----------------------------------------------------------

    def _values(self, entity: str, raw: Dict[str, Any]) -> Dict[str, Any]:
        mapping = common.mapped(DEFAULTS, self.mappings, entity)
        return {spec.name: raw.get(mapping[spec.name]) if spec.name in mapping else None for spec in self.entity_fields[entity]}

    @staticmethod
    def _required(value: Any, name: str) -> str:
        value = common.text(value)

        if value is None:
            raise Bad(f"{name} is required")

        return value

    @staticmethod
    def _gid(value: Any, name: str) -> str:
        value = common.text(value)

        if value is None or not GID_RE.fullmatch(value):
            raise Bad(f"{name} is not a Shopify id")

        return value

    def _buffered(self, entity: str, key: Any, page: Optional[str], produce) -> Page:
        """Serve a read that is done in one go (bulk) in pages of page_size; produce() -> (records, watermark)."""

        if entity not in self._buffer or self._buffer[entity][0] != key:
            records, watermark = produce()
            self._buffer[entity] = (key, records, watermark)

        _, records, watermark = self._buffer[entity]
        offset = common.page_offset(page)
        size = max(1, self.page_size)
        more = offset + size < len(records)
        return Page(records[offset:offset + size], str(offset + size) if more else None, watermark if offset == 0 else None)

    def _cursor(self, page: Optional[str]) -> Optional[str]:
        if page is None:
            return None

        if not isinstance(page, str) or not page or len(page) > MAX_CURSOR or not re.fullmatch(r"[A-Za-z0-9+/=_.:-]+", page):
            raise ConnectorError("Invalid page token.")

        return page

    @staticmethod
    def _connection(data: dict, name: str) -> Tuple[list, Optional[str]]:
        connection = data.get(name)

        if not isinstance(connection, dict) or not isinstance(connection.get("nodes"), list):
            raise ConnectorError("Shopify returned an unexpected response.")

        info = connection.get("pageInfo") or {}
        cursor = info.get("endCursor") if info.get("hasNextPage") else None
        return connection["nodes"], cursor if isinstance(cursor, str) and cursor else None

    # -- connection test -----------------------------------------------

    def test_connection(self) -> TestResult:
        data = self.graphql(Q_SHOP, cost=10)
        shop = data.get("shop") or {}
        domain = common.text(shop.get("myshopifyDomain"))

        if domain and domain.lower() != self.shop:
            return TestResult(False, "The access token belongs to another shop than the configured one.")

        installation = data.get("currentAppInstallation") or {}
        granted = [str(s.get("handle")) for s in installation.get("accessScopes") or [] if isinstance(s, dict)]
        missing = missing_scopes(granted, required_scopes())

        if missing:
            return TestResult(False, f"The app is missing access scopes: {', '.join(missing)}. Connect the shop again.")

        name = common.text(shop.get("name"))
        return TestResult(True, f"Connected to {name}." if name else "Connected.", {"shop": name, "api_version": api_version()})

    def register_webhooks(self, callback_url: str) -> List[str]:
        """Subscribe the webhook topics to callback_url; the topics that could not be subscribed (best effort)."""

        failed = []

        for topic in WEBHOOK_TOPICS.values():
            try:
                data = self.graphql(M_WEBHOOK, {"topic": topic, "sub": {"uri": callback_url, "format": "JSON"}}, cost=20)
                errors = (data.get("webhookSubscriptionCreate") or {}).get("userErrors") or []

                if any("already" not in str(e.get("message", "")).lower() for e in errors if isinstance(e, dict)):
                    failed.append(topic)
            except ConnectorAuthError:
                raise
            except ConnectorError:
                failed.append(topic)

        return failed

    # -- locations ---------------------------------------------------------

    def sync_locations(self, since, page):
        data = self.graphql(Q_LOCATIONS, {"after": self._cursor(page)}, cost=LOCATION_PAGE * 2 + 2)
        nodes, cursor = self._connection(data, "locations")
        records: list = []

        for node in nodes:
            if not isinstance(node, dict):
                records.append(BadRecord(None, "an unexpected record was returned"))
                continue

            try:
                external = self._gid(node.get("id"), "id")
                address = node.get("address") if isinstance(node.get("address"), dict) else {}
                country = common.text(address.get("countryCode"))
                raw = {
                    "id": external, "code": f"SHOPIFY-{_numeric(external)}", "name": node.get("name"),
                    "country": country, "city": address.get("city"), "isActive": node.get("isActive"),
                }
                v = self._values("locations", raw)
                code = self._required(v["code"], "code")
                active = v["is_active"]
                records.append(ExternalLocation(
                    external_id=self._required(v["external_id"], "external_id"), code=code, name=common.text(v["name"]) or code,
                    country=country.upper() if country and len(country) == 2 and country.isalpha() else None,
                    city=common.text(v["city"]),
                    is_active=None if active in (None, "") else (active if isinstance(active, bool) else str(active).strip().lower() not in ("false", "0", "no")),
                ))
            except Bad as exc:
                records.append(BadRecord(common.text(node.get("id")) if not isinstance(node.get("id"), (dict, list)) else None, str(exc)))

        return Page(records, cursor, None)

    # -- products: one product per variant -------------------------------------

    def _shop_currency(self) -> Optional[str]:
        if self._currency is None:
            shop = self.graphql(Q_CURRENCY, cost=2).get("shop") or {}
            self._currency = common.text(shop.get("currencyCode")) or ""

        return self._currency or None

    def _variant(self, node: Any, currency: Optional[str]) -> Any:
        if not isinstance(node, dict):
            return BadRecord(None, "an unexpected record was returned")

        node_id = common.text(node.get("id")) if not isinstance(node.get("id"), (dict, list)) else None

        try:
            item = node.get("inventoryItem") if isinstance(node.get("inventoryItem"), dict) else {}
            sku = common.text(node.get("sku"))

            if sku is None:
                raise Bad("the variant has no SKU")

            title = common.text((node.get("product") or {}).get("title")) if isinstance(node.get("product"), dict) else None
            variant = common.text(node.get("title"))
            name = title or sku

            if variant and variant != "Default Title":
                name = f"{name} - {variant}"

            cost = item.get("unitCost") if isinstance(item.get("unitCost"), dict) else {}
            raw = {
                "inventoryItemId": self._gid(item.get("id"), "inventory item id"), "sku": sku, "name": name[:200],
                "price": node.get("price"), "currency": currency, "unitCost": cost.get("amount"),
                "unitCostCurrency": cost.get("currencyCode"),
            }
            v = self._values("products", raw)
            unit_cost = common.decimal(v["unit_cost"], "unit_cost")
            return ExternalProduct(
                external_id=self._required(v["external_id"], "external_id"),
                product_code=self._required(v["product_code"], "product_code"), name=self._required(v["name"], "name"),
                price=common.decimal(v["price"], "price"), price_currency=common.text(v["price_currency"]),
                unit_cost=None if not unit_cost else unit_cost, cost_currency=common.text(v["cost_currency"]) if unit_cost else None,
            )
        except Bad as exc:
            return BadRecord(node_id, str(exc))

    def sync_products(self, since, page):
        stamp = common.parse_stamp(since)

        if stamp is None:
            return self._buffered("products", None, page, self._read_all_variants)

        # Incremental: only variants changed since the watermark, paged straight from the API.
        size = max(1, min(self.page_size, MAX_VARIANT_PAGE))
        data = self.graphql(
            Q_VARIANTS, {"first": size, "after": self._cursor(page), "query": f"updated_at:>='{_stamp(stamp)}'"},
            cost=size * 4 + 2,
        )
        nodes, cursor = self._connection(data, "productVariants")
        currency = self._shop_currency()
        watermark = _stamp(self._now() - timedelta(seconds=60)) if page is None else None
        return Page([self._variant(n, currency) for n in nodes], cursor, watermark)

    def _read_all_variants(self) -> Tuple[list, Optional[str]]:
        started = self._now()
        currency = self._shop_currency()
        rows = self.bulk_rows(BULK_VARIANTS)
        records = [r if isinstance(r, BadRecord) else self._variant(r, currency) for r in rows]
        return records, _stamp(started - timedelta(seconds=60))

    # -- inventory: "available" per item and location (bulk, always complete) ------

    def sync_inventory(self, since, page):
        return self._buffered("inventory", None, page, self._read_inventory)

    def _read_inventory(self) -> Tuple[list, Optional[str]]:
        items: Dict[str, dict] = {}
        records: list = []

        for row in self.bulk_rows(BULK_INVENTORY):
            if isinstance(row, BadRecord):
                records.append(row)
                continue

            parent = row.get("__parentId")

            if parent is None:
                if isinstance(row.get("id"), str):
                    items[row["id"]] = row

                continue

            item = items.get(parent)

            try:
                if item is None:
                    raise Bad("an inventory level without its inventory item")

                if not common.text(item.get("sku")) or item.get("tracked") is False:
                    continue  # no SKU: reported with the variant; not tracked: Shopify keeps no stock figure

                location = row.get("location") if isinstance(row.get("location"), dict) else {}
                quantities = {q.get("name"): q.get("quantity") for q in row.get("quantities") or [] if isinstance(q, dict)}
                available = common.decimal(quantities.get("available"), "available", required=True)
                raw = {
                    "inventoryItemId": self._gid(item.get("id"), "inventory item id"),
                    "locationId": self._gid(location.get("id"), "location id"), "available": max(available, Decimal(0)),
                }
                v = self._values("inventory", raw)
                records.append(ExternalInventory(
                    product_external_id=self._required(v["product_external_id"], "product_external_id"),
                    location_external_id=self._required(v["location_external_id"], "location_external_id"),
                    on_hand=common.decimal(v["on_hand"], "on_hand", required=True),
                ))
            except Bad as exc:
                records.append(BadRecord(common.text(row.get("id")) if not isinstance(row.get("id"), (dict, list)) else None, str(exc)))

        return records, None

    # -- demand: orders, netted per item and day --------------------------------

    def sync_demand(self, since, page):
        return self._buffered("demand", since, page, lambda: self._read_demand(since))

    def _read_demand(self, since: Optional[str]) -> Tuple[list, Optional[str]]:
        started = self._now()
        today = started.date()
        floor = common.lookback_start(self.options, today)
        stamp = common.parse_stamp(since)
        watermark = _stamp(started - timedelta(seconds=60))

        if stamp is None:
            start = floor

            if self.full_reconcile:
                start = max(floor, today - timedelta(days=reconcile_days(self.options) - 1))

            return self._bulk_demand(start, today), watermark

        # Incremental: every day with an order changed since the watermark is added up again completely.
        days = self._changed_days(stamp, floor)

        if not days:
            return [], watermark

        if len(days) > PER_DAY_LIMIT:
            return self._bulk_demand(min(days), max(days)), watermark

        return self.demand_for_days(sorted(days)), watermark

    def _day_filter(self, first: date, last: date) -> str:
        return f"processed_at:>='{first.isoformat()}T00:00:00Z' AND processed_at:<'{(last + timedelta(days=1)).isoformat()}T00:00:00Z'"

    def _changed_days(self, stamp: datetime, floor: date) -> set:
        days: set = set()
        after = None
        query = f"updated_at:>='{_stamp(stamp)}' AND processed_at:>='{floor.isoformat()}T00:00:00Z'"

        while True:
            data = self.graphql(Q_DISCOVER, {"after": after, "query": query}, cost=DISCOVER_PAGE + 2)
            nodes, after = self._connection(data, "orders")

            for node in nodes:
                try:
                    day = common.parse_date((node or {}).get("processedAt") or (node or {}).get("createdAt"), "processedAt", required=True)
                except (Bad, AttributeError):
                    continue

                if day >= floor:
                    days.add(day)

            if after is None:
                return days

    def demand_for_days(self, days: Sequence[date]) -> list:
        """The complete demand of each of the given UTC days (also items whose orders were all cancelled: 0)."""

        totals: Dict[Tuple[date, str], Decimal] = {}
        bad: list = []

        for day in sorted(set(days)):
            after = None

            while True:
                data = self.graphql(
                    Q_ORDERS, {"after": after, "query": self._day_filter(day, day)}, cost=ORDER_PAGE * (LINE_PAGE * 3 + 1) + 2,
                )
                nodes, after = self._connection(data, "orders")

                for node in nodes:
                    self._add_order(node, totals, bad)

                if after is None:
                    break

        return bad + self._demand_records(totals)

    def _bulk_demand(self, first: date, last: date) -> list:
        totals: Dict[Tuple[date, str], Decimal] = {}
        bad: list = []
        orders: Dict[str, Tuple[Optional[date], bool]] = {}

        for row in self.bulk_rows(BULK_ORDERS % json.dumps(self._day_filter(first, last))):
            if isinstance(row, BadRecord):
                bad.append(row)
                continue

            parent = row.get("__parentId")

            if parent is None:
                try:
                    orders[str(row.get("id"))] = self._order_info(row)
                except Bad as exc:
                    orders[str(row.get("id"))] = (None, True)
                    bad.append(BadRecord(common.text(row.get("id")) if not isinstance(row.get("id"), (dict, list)) else None, str(exc)))

                continue

            info = orders.get(str(parent))

            if info is not None and info[0] is not None:
                self._add_line(row, info, totals, bad)

        return bad + self._demand_records(totals)

    @staticmethod
    def _order_info(order: dict) -> Tuple[date, bool]:
        day = common.parse_date(order.get("processedAt") or order.get("createdAt"), "processedAt", required=True)
        return day, bool(order.get("cancelledAt")) or order.get("test") is True

    def _add_order(self, order: Any, totals: dict, bad: list) -> None:
        if not isinstance(order, dict):
            bad.append(BadRecord(None, "an unexpected order was returned"))
            return

        try:
            info = self._order_info(order)
        except Bad as exc:
            bad.append(BadRecord(common.text(order.get("id")) if not isinstance(order.get("id"), (dict, list)) else None, str(exc)))
            return

        connection = order.get("lineItems") if isinstance(order.get("lineItems"), dict) else {}
        lines = list(connection.get("nodes") or [])
        more = (connection.get("pageInfo") or {}).get("endCursor") if (connection.get("pageInfo") or {}).get("hasNextPage") else None

        while more:  # an order with more lines than one page holds
            extra = ((self.graphql(Q_MORE_LINES, {"id": order.get("id"), "after": more}, cost=LINE_PAGE * 3 + 2).get("node") or {}).get("lineItems") or {})
            lines += list(extra.get("nodes") or [])
            info_page = extra.get("pageInfo") or {}
            more = info_page.get("endCursor") if info_page.get("hasNextPage") else None

        for line in lines:
            self._add_line(line, info, totals, bad)

    def _add_line(self, line: Any, info: Tuple[Optional[date], bool], totals: dict, bad: list) -> None:
        """
        Add one order line to the day's total. A cancelled / test order adds 0 (but the key
        exists, so a total that was positive is REPLACED by 0); refundableQuantity is the
        ordered quantity minus removed and refunded units. No SKU / variant: not a stock item.
        """

        if not isinstance(line, dict):
            return

        variant = line.get("variant") if isinstance(line.get("variant"), dict) else {}
        item = (variant.get("inventoryItem") or {}).get("id") if isinstance(variant.get("inventoryItem"), dict) else None

        if not common.text(line.get("sku")) or not isinstance(item, str) or not GID_RE.fullmatch(item):
            return

        day, cancelled = info

        try:
            quantity = Decimal(0)

            if not cancelled:
                for name in ("refundableQuantity", "currentQuantity", "quantity"):
                    if line.get(name) is not None:
                        quantity = max(common.decimal(line[name], name, required=True), Decimal(0))
                        break
        except Bad as exc:
            bad.append(BadRecord(common.text(line.get("id")) if not isinstance(line.get("id"), (dict, list)) else None, str(exc)))
            return

        key = (day, item)
        totals[key] = totals.get(key, Decimal(0)) + quantity

    def _demand_records(self, totals: Dict[Tuple[date, str], Decimal]) -> list:
        location = self._demand_location()
        records = []

        for (day, item), total in sorted(totals.items(), key=lambda kv: (kv[0][0], kv[0][1])):
            v = self._values("demand", {"inventoryItemId": item, "locationId": location, "date": day, "quantity": total})
            records.append(ExternalDemand(
                product_external_id=item, date=day, quantity=total,
                location_external_id=common.text(v["location_external_id"]),
            ))

        return records

    def order_day(self, order_id: int) -> Optional[date]:
        """The UTC day an order counts for (None: the order is unknown to Shopify)."""

        order = self.graphql(Q_ORDER_DAY, {"id": gid("Order", order_id)}, cost=2).get("order")

        if not isinstance(order, dict):
            return None

        try:
            return common.parse_date(order.get("processedAt") or order.get("createdAt"), "processedAt", required=True)
        except Bad:
            return None


def parse_jsonl(body: bytes) -> List[Any]:
    """The bulk result: one JSON object per line. An unreadable line becomes a BadRecord."""

    rows: List[Any] = []

    for number, line in enumerate(body.decode("utf-8", errors="replace").splitlines(), start=1):
        if not line.strip():
            continue

        if len(rows) >= common.MAX_BUFFERED_ROWS:
            raise ConnectorError("The Shopify bulk result has too many rows; reduce demand_history_days.")

        try:
            row = json.loads(line)
        except ValueError:
            rows.append(BadRecord(None, f"line {number} of the bulk result is not valid JSON"))
            continue

        rows.append(row if isinstance(row, dict) else BadRecord(None, f"line {number} of the bulk result is not an object"))

    return rows
