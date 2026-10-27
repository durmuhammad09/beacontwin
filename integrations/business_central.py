"""
The "business_central" connector: Microsoft Dynamics 365 Business Central
(online) through the standard API v2.0, authenticated with OAuth 2.0
client credentials from Microsoft Entra ID. The field mapping, setup steps
and limitations are in docs/integrations/business_central.md.

Safety
    * Hosts: only api.businesscentral.dynamics.com (data) and
      login.microsoftonline.com (token). The tenant, environment and
      company are path segments validated against strict patterns, so a
      tenant-supplied value cannot change the host or the path structure.
    * An @odata.nextLink is followed only when it stays on the API host
      and inside this company's path; the stored page token is checked
      again when a run resumes.
    * The access token lives in this object's memory only: it is never
      stored, logged, or put in an error message.
    * Reads only, except push_purchase_order (explicit, admin initiated).
"""

import re
import time
from collections import OrderedDict
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit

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
    ExternalPurchaseOrder,
    ExternalSupplier,
    FieldSpec,
    OutboundPurchaseOrder,
    Page,
    TestResult,
)
from integrations.erp_common import Bad
from integrations.registry import register


API_HOST = "api.businesscentral.dynamics.com"
LOGIN_HOST = "login.microsoftonline.com"
SCOPE = f"https://{API_HOST}/.default"
API_VERSION = "v2.0"  # Business Central standard API v2.0
GUID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
TENANT = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,98}[A-Za-z0-9])?$")  # a GUID or a domain name
ENVIRONMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,29}$")
LOCATION_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,19}$")
ZERO_GUID = "00000000-0000-0000-0000-000000000000"
TOKEN_MARGIN = 120  # seconds before expiry at which a new token is requested
EXPAND_PAGE = 25  # parents per page when child lines are expanded (a page holds at most 5000 records)
DEMAND_PAGE = 100
POSTED = ("Open", "Paid")  # sales invoice statuses that count as demand
MAX_NEXT_LINK = 4000

DEFAULTS = {
    "locations": {"external_id": "id", "code": "code", "name": "displayName", "country": "country", "city": "city"},
    "suppliers": {"external_id": "id", "name": "displayName", "location": "city"},
    "products": {
        "external_id": "id", "product_code": "number", "name": "displayName", "price": "unitPrice",
        "unit_cost": "unitCost",
    },
    "inventory": {"product_external_id": "id", "on_hand": "inventory"},
    "demand": {
        "product_external_id": "itemId", "location_external_id": "locationId", "date": "postingDate",
        "quantity": "quantity",
    },
    "purchase_orders": {
        "external_id": "id", "product_external_id": "itemId", "supplier_external_id": "vendorId",
        "location_external_id": "locationId", "quantity": "quantity", "unit_cost": "directUnitCost",
        "currency": "currencyCode", "order_date": "orderDate", "expected_date": "expectedReceiptDate",
    },
}


def _spec(*items) -> Tuple[FieldSpec, ...]:
    return tuple(FieldSpec(name, required=required, description=description) for name, required, description in items)


def check_options(options: Dict[str, Any]) -> None:
    """ValueError for an option that is present but not valid (a missing one is reported when it is needed)."""

    tenant = options.get("tenant_id")

    if tenant is not None and not TENANT.fullmatch(tenant):
        raise ValueError("tenant_id must be the Microsoft Entra tenant id (a GUID) or its domain name.")

    environment = options.get("environment")

    if environment is not None and not ENVIRONMENT.fullmatch(environment):
        raise ValueError("environment must be the Business Central environment name, e.g. production.")

    company = options.get("company_id")

    if company is not None and not GUID.fullmatch(company):
        raise ValueError("company_id must be the id (GUID) of the Business Central company.")

    location = options.get("inventory_location")

    if location is not None and not LOCATION_CODE.fullmatch(location):
        raise ValueError("inventory_location must be a Business Central location code.")

    common.history_days(options)


def _stamp_text(stamp: datetime) -> str:
    """A UTC datetime as an OData literal with milliseconds."""

    return stamp.strftime("%Y-%m-%dT%H:%M:%S.") + f"{stamp.microsecond // 1000:03d}Z"


def _guid(value: Any) -> Optional[str]:
    value = common.text(value)
    return None if value is None or value == ZERO_GUID else value


@register
class BusinessCentralConnector(Connector):
    type = "business_central"
    label = "Microsoft Dynamics 365 Business Central"
    description = (
        "Reads locations, vendors, items, stock, sales invoices and purchase orders from Business Central online "
        "(API v2.0, OAuth 2.0 client credentials from Microsoft Entra ID); can create draft purchase orders."
    )
    credential_fields = (
        FieldSpec("client_id", "Application (client) ID", "Of the Microsoft Entra app registration.", required=True),
        FieldSpec("client_secret", "Client secret", "Value of a client secret of the app registration.", required=True, secret=True),
    )
    option_fields = (
        FieldSpec("tenant_id", "Entra tenant ID", "Directory (tenant) ID of the Microsoft Entra tenant (GUID or domain).", required=True),
        FieldSpec("environment", "Environment", "Business Central environment name, e.g. production or sandbox.", required=True),
        FieldSpec("company_id", "Company ID", "Id (GUID) of the company: GET .../api/v2.0/companies lists them.", required=True),
        FieldSpec("inventory_location", "Stock location code", "Code of the Business Central location the item stock is credited to (needed to sync inventory)."),
        FieldSpec("demand_history_days", "Demand history (days)", "How far back the first sync reads sales invoices (default 365, at most 1095)."),
    )
    entity_fields = OrderedDict(
        locations=_spec(
            ("external_id", True, "Location id (GUID)"), ("code", True, "Location code"), ("name", True, ""),
            ("type", False, ""), ("country", False, "ISO 3166 alpha-2 (other values are ignored)"), ("city", False, ""),
            ("timezone", False, ""), ("is_active", False, ""),
        ),
        suppliers=_spec(
            ("external_id", True, "Vendor id (GUID)"), ("name", True, ""), ("location", False, "City"),
            ("lead_time", False, ""), ("reliability", False, ""),
        ),
        products=_spec(
            ("external_id", True, "Item id (GUID)"), ("product_code", True, "Item number"), ("name", True, ""),
            ("base_uom", False, "Not imported unless mapped (e.g. baseUnitOfMeasureCode)"), ("price", False, ""),
            ("price_currency", False, ""), ("unit_cost", False, "0 is read as unknown"), ("cost_currency", False, ""),
            ("supplier_external_id", False, ""), ("product_type", False, ""),
        ),
        inventory=_spec(
            ("product_external_id", True, "Item id (GUID)"), ("location_external_id", False, "Fixed: the stock location option"),
            ("on_hand", True, "Item inventory (all locations)"), ("lot_code", False, ""),
        ),
        demand=_spec(
            ("product_external_id", True, "Item id (GUID) of the invoice line"), ("location_external_id", False, "Line location id"),
            ("date", True, "Posting date of the invoice"), ("quantity", True, "Line quantities are added up per day"),
        ),
        purchase_orders=_spec(
            ("external_id", True, "Purchase order line id (GUID)"), ("product_external_id", True, "Item id"),
            ("supplier_external_id", False, "Vendor id"), ("location_external_id", False, "Line location id"),
            ("quantity", True, ""), ("unit_cost", False, "directUnitCost"), ("currency", False, "Empty: local currency"),
            ("order_date", True, ""), ("expected_date", True, "Line expected receipt date"), ("status", False, ""),
        ),
    )
    supports_push = True

    # Replaced in tests: no real waiting, a controllable clock.
    sleep = staticmethod(time.sleep)
    clock = staticmethod(time.time)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._token: Optional[str] = None
        self._token_expires = 0.0
        self._latest: Dict[str, datetime] = {}
        self._buffer: Dict[str, Tuple[Optional[str], list]] = {}
        self._location_ids: Dict[str, str] = {}

    @classmethod
    def validate_options(cls, options: Dict[str, Any]) -> None:
        check_options(options)

    # -- configuration ---------------------------------------------

    def _need(self, name: str) -> str:
        value = self.options.get(name)

        if not value:
            raise ConnectorError(f"The option {name} is not set.")

        return value

    def _settings(self) -> Tuple[str, str, str]:
        try:
            check_options(self.options)
        except ValueError as exc:
            raise ConnectorError(str(exc)) from None

        return self._need("tenant_id"), self._need("environment"), self._need("company_id")

    def _company_path(self) -> str:
        _, environment, company = self._settings()
        return f"/v2.0/{environment}/api/{API_VERSION}/companies({company})"

    def _url(self, resource: str, query: Optional[Dict[str, str]] = None) -> str:
        url = f"https://{API_HOST}{self._company_path()}/{resource}"

        if query:
            url += "?" + "&".join(f"{key}={quote(value, safe='')}" for key, value in query.items())

        return url

    # -- authentication ----------------------------------------------

    def _credential(self, name: str) -> str:
        value = self.credentials.get(name)

        if not value:
            raise ConnectorAuthError("The client id and client secret are not set.")

        return value

    def _access_token(self) -> str:
        if self._token and self.clock() < self._token_expires - TOKEN_MARGIN:
            return self._token

        tenant = self._settings()[0]
        response = http.request(
            "POST", f"https://{LOGIN_HOST}/{tenant}/oauth2/v2.0/token", allowed_hosts=[LOGIN_HOST], sleep=self.sleep,
            form={
                "grant_type": "client_credentials", "client_id": self._credential("client_id"),
                "client_secret": self._credential("client_secret"), "scope": SCOPE,
            },
        )

        if not response.ok:
            code = ""

            try:
                code = str(response.json().get("error", ""))
            except (http.HttpError, AttributeError):
                pass

            code = code if re.fullmatch(r"[a-z_]{1,40}", code) else ""

            if response.status in (400, 401):
                raise ConnectorAuthError(
                    "Microsoft Entra ID refused the credentials" + (f" ({code})" if code else f" (HTTP {response.status})") + "."
                )

            raise ConnectorError(f"Microsoft Entra ID answered HTTP {response.status} to the token request.")

        body = response.json()
        token = body.get("access_token") if isinstance(body, dict) else None

        if not isinstance(token, str) or not token:
            raise ConnectorError("Microsoft Entra ID did not return an access token.")

        try:
            lifetime = float(body.get("expires_in", 3600))
        except (TypeError, ValueError):
            lifetime = 3600.0

        self._token, self._token_expires = token, self.clock() + max(lifetime, 0)
        return token

    # -- requests ----------------------------------------------------

    def _call(self, method: str, url: str, *, json: Any = None, headers: Optional[Dict[str, str]] = None, retry_auth: bool = True):
        response = http.request(
            method, url, allowed_hosts=[API_HOST], sleep=self.sleep, json=json,
            headers={"Authorization": f"Bearer {self._access_token()}", **(headers or {})},
        )

        if response.status == 401 and retry_auth:
            self._token = None  # expired or revoked early: one fresh token, one retry
            return self._call(method, url, json=json, headers=headers, retry_auth=False)

        if response.ok:
            return response

        if response.status in (401, 403):
            raise ConnectorAuthError(
                f"Business Central refused access (HTTP {response.status}). Check that the Microsoft Entra application "
                "is enabled in Business Central with permission to read the data."
            )

        if response.status == 404:
            raise ConnectorError("Business Central answered 404: check the tenant, environment and company id.")

        if response.status == 429:
            raise ConnectorError("Business Central is rate limiting this application (HTTP 429); try again later.")

        code = ""

        try:
            error = response.json().get("error", {})
            code = str(error.get("code", "")) if isinstance(error, dict) else ""
        except (http.HttpError, AttributeError):
            pass

        raise ConnectorError(f"Business Central answered HTTP {response.status}" + (f" ({code[:60]})" if re.fullmatch(r"[A-Za-z0-9_.]*", code) and code else "") + ".")

    def _next_link(self, link: Any) -> str:
        """An @odata.nextLink / stored page token, accepted only on the API host inside this company."""

        if not isinstance(link, str) or not link or len(link) > MAX_NEXT_LINK:
            raise ConnectorError("Business Central returned an invalid page link.")

        try:
            parts = urlsplit(link)
            parts.port  # noqa: B018
        except ValueError:
            raise ConnectorError("Business Central returned an invalid page link.") from None

        prefix = (self._company_path() + "/").lower()

        if (
            parts.scheme != "https" or (parts.hostname or "").lower() != API_HOST or parts.username is not None
            or not parts.path.lower().startswith(prefix)
        ):
            raise ConnectorError("Business Central returned a page link to another location; it was not followed.")

        return link

    def _get_page(self, resource: str, query: Dict[str, str], page: Optional[str], size: int) -> Tuple[List[dict], Optional[str]]:
        url = self._next_link(page) if page else self._url(resource, query)
        response = self._call("GET", url, headers={"Prefer": f"odata.maxpagesize={size}"})
        body = response.json()
        rows = body.get("value") if isinstance(body, dict) else None

        if not isinstance(rows, list):
            raise ConnectorError("Business Central returned an unexpected response.")

        link = body.get("@odata.nextLink")
        return rows, (self._next_link(link) if link else None)

    def _size(self, cap: Optional[int] = None) -> int:
        return max(1, min(self.page_size, cap or 1000))

    # -- values ----------------------------------------------------------

    def _values(self, entity: str, raw: Dict[str, Any]) -> Dict[str, Any]:
        mapping = common.mapped(DEFAULTS, self.mappings, entity)
        return {spec.name: raw.get(mapping[spec.name]) if spec.name in mapping else None for spec in self.entity_fields[entity]}

    def _track(self, entity: str, raw: Dict[str, Any]) -> None:
        stamp = common.parse_stamp(raw.get("lastModifiedDateTime"))

        if stamp is not None and (entity not in self._latest or stamp > self._latest[entity]):
            self._latest[entity] = stamp

    def _since(self, since: Optional[str]) -> Optional[str]:
        stamp = common.parse_stamp(since)
        return None if stamp is None else f"lastModifiedDateTime ge {_stamp_text(stamp)}"

    def _watermark(self, entity: str) -> Optional[str]:
        return _stamp_text(self._latest[entity]) if entity in self._latest else None

    @staticmethod
    def _required(value: Any, name: str) -> str:
        value = common.text(value)

        if value is None:
            raise Bad(f"{name} is required")

        return value

    def _read(self, entity: str, resource: str, since: Optional[str], page: Optional[str], build, *, extra: Optional[str] = None,
              select: Optional[str] = None, expand: Optional[str] = None, size: Optional[int] = None) -> Page:
        filters = [f for f in (self._since(since), extra) if f]
        query = {}

        if filters:
            query["$filter"] = " and ".join(filters)

        if select:
            query["$select"] = select

        if expand:
            query["$expand"] = expand

        rows, link = self._get_page(resource, query, page, self._size(size))
        records = []

        for raw in rows:
            if not isinstance(raw, dict):
                records.append(BadRecord(None, "an unexpected record was returned"))
                continue

            self._track(entity, raw)

            try:
                records.extend(build(raw))
            except Bad as exc:
                records.append(BadRecord(common.text(raw.get("id")) if not isinstance(raw.get("id"), (dict, list)) else None, str(exc)))

        return Page(records, link, self._watermark(entity))

    # -- connection test -----------------------------------------------

    def test_connection(self) -> TestResult:
        response = self._call("GET", f"https://{API_HOST}{self._company_path()}?%24select=id%2Cname")
        body = response.json()
        name = common.text(body.get("name")) if isinstance(body, dict) else None
        return TestResult(True, f"Connected to company {name}." if name else "Connected.", {"company": name})

    # -- entities --------------------------------------------------------

    def sync_locations(self, since, page):
        def build(raw):
            v = self._values("locations", raw)
            code = self._required(v["code"], "code")
            country = common.text(v["country"])
            return [ExternalLocation(
                external_id=self._required(v["external_id"], "external_id"), code=code,
                name=common.text(v["name"]) or code, type=common.text(v["type"]),
                country=country.upper() if country and len(country) == 2 and country.isalpha() else None,
                city=common.text(v["city"]), timezone=common.text(v["timezone"]),
                is_active=None if v["is_active"] in (None, "") else str(v["is_active"]).strip().lower() not in ("false", "0", "no", "n"),
            )]

        return self._read("locations", "locations", since, page, build)

    def sync_suppliers(self, since, page):
        def build(raw):
            v = self._values("suppliers", raw)
            lead = common.decimal(v["lead_time"], "lead_time")
            reliability = common.decimal(v["reliability"], "reliability")
            return [ExternalSupplier(
                external_id=self._required(v["external_id"], "external_id"), name=self._required(v["name"], "name"),
                location=common.text(v["location"]), lead_time=None if lead is None else float(lead),
                reliability=None if reliability is None else float(reliability),
            )]

        return self._read("suppliers", "vendors", since, page, build)

    def sync_products(self, since, page):
        def build(raw):
            v = self._values("products", raw)
            cost = common.decimal(v["unit_cost"], "unit_cost")
            return [ExternalProduct(
                external_id=self._required(v["external_id"], "external_id"),
                product_code=self._required(v["product_code"], "product_code"), name=self._required(v["name"], "name"),
                base_uom=common.text(v["base_uom"]), price=common.decimal(v["price"], "price"),
                price_currency=common.text(v["price_currency"]), unit_cost=None if not cost else cost,
                cost_currency=common.text(v["cost_currency"]), supplier_external_id=common.text(v["supplier_external_id"]),
                product_type=common.text(v["product_type"]),
            )]

        return self._read("products", "items", since, page, build, extra="type eq 'Inventory'")

    def _stock_location(self) -> str:
        code = self._need("inventory_location")

        if code not in self._location_ids:
            escaped = code.replace("'", "''")
            response = self._call("GET", self._url("locations", {"$filter": f"code eq '{escaped}'", "$select": "id"}))
            rows = response.json().get("value") if isinstance(response.json(), dict) else None
            found = _guid(rows[0].get("id")) if rows and isinstance(rows[0], dict) else None

            if found is None:
                raise ConnectorError(f"The Business Central location {code} was not found.")

            self._location_ids[code] = found

        return self._location_ids[code]

    def sync_inventory(self, since, page):
        # items.inventory is the stock of the item over ALL locations (the standard API has no per-location
        # figure), credited to the one location named in the options. A full read every time (no filter).
        location = self._stock_location()

        def build(raw):
            v = self._values("inventory", raw)
            return [ExternalInventory(
                product_external_id=self._required(v["product_external_id"], "product_external_id"),
                location_external_id=location, on_hand=common.decimal(v["on_hand"], "on_hand", required=True),
                lot_code=common.text(v["lot_code"]),
            )]

        result = self._read("inventory", "items", None, page, build, extra="type eq 'Inventory'", select="id,number,inventory,type")
        result.watermark = None
        return result

    def sync_purchase_orders(self, since, page):
        def build(raw):
            header = {k: v for k, v in raw.items() if k != "purchaseOrderLines"}
            lines = raw.get("purchaseOrderLines") or []

            if not isinstance(lines, list):
                raise Bad("the lines are not a list")

            records = []

            for line in lines:
                if not isinstance(line, dict):
                    records.append(BadRecord(None, "an unexpected order line was returned"))
                    continue

                if line.get("lineType") != "Item":
                    continue  # comments, accounts, charges: not stock

                try:
                    records.append(self._order_line({**header, **line}))
                except Bad as exc:
                    records.append(BadRecord(common.text(line.get("id")), str(exc)))

            return records

        return self._read("purchase_orders", "purchaseOrders", since, page, build, expand="purchaseOrderLines", size=EXPAND_PAGE)

    def _order_line(self, merged: Dict[str, Any]) -> ExternalPurchaseOrder:
        v = self._values("purchase_orders", merged)
        quantity = common.decimal(v["quantity"], "quantity", required=True)
        order_date = common.parse_date(v["order_date"], "order_date", required=True)
        expected = (
            common.parse_date(v["expected_date"], "expected_date")
            or common.parse_date(merged.get("requestedReceiptDate"), "requestedReceiptDate")
            or order_date
        )
        received = common.decimal(merged.get("receivedQuantity"), "receivedQuantity") or Decimal(0)
        status = common.text(v.get("status")) or ("RECEIVED" if merged.get("fullyReceived") is True or received >= quantity > 0 else "OPEN")
        cost = common.decimal(v["unit_cost"], "unit_cost")

        return ExternalPurchaseOrder(
            external_id=self._required(v["external_id"], "external_id"),
            product_external_id=self._required(_guid(v["product_external_id"]), "product_external_id"),
            quantity=quantity, order_date=order_date, expected_date=max(expected, order_date),
            supplier_external_id=_guid(v["supplier_external_id"]), location_external_id=_guid(v["location_external_id"]),
            unit_cost=cost, currency=common.text(v["currency"]), status=status.upper(),
        )

    # -- demand: posted sales invoice lines, added up per item, location and day ----

    def sync_demand(self, since, page):
        if "demand" not in self._buffer or self._buffer["demand"][0] != since:
            self._buffer["demand"] = (since, self._read_demand(since))

        records = self._buffer["demand"][1]
        offset = common.page_offset(page)
        size = self._size()
        chunk = records[offset:offset + size]
        more = offset + size < len(records)
        return Page(chunk, str(offset + size) if more else None, self._watermark("demand"))

    def _read_demand(self, since: Optional[str]) -> list:
        today = self._now().date()
        floor = common.lookback_start(self.options, today)
        start = floor
        stamp = common.parse_stamp(since)

        if stamp is not None:
            # Incremental: re-add every day from the earliest posting date of an invoice changed since the watermark.
            rows, _ = self._get_page("salesInvoices", {
                "$filter": f"lastModifiedDateTime ge {_stamp_text(stamp)} and postingDate ge {floor.isoformat()}",
                "$select": "postingDate", "$orderby": "postingDate asc", "$top": "1",
            }, None, 1)

            if not rows:
                return []

            try:
                start = max(floor, common.parse_date(rows[0].get("postingDate"), "postingDate", required=True))
            except Bad:
                start = floor

        status = " or ".join(f"status eq '{s}'" for s in POSTED)
        query = {
            "$filter": f"postingDate ge {start.isoformat()} and postingDate le {today.isoformat()} and ({status})",
            "$select": "id,postingDate,status,lastModifiedDateTime",
            "$expand": "salesInvoiceLines($select=id,lineType,itemId,quantity,locationId)",
        }
        totals: Dict[Tuple[date, str, Optional[str]], Decimal] = {}
        bad: list = []
        link, lines = None, 0

        while True:
            rows, link = self._get_page("salesInvoices", query, link, DEMAND_PAGE)

            for raw in rows:
                if not isinstance(raw, dict):
                    continue

                self._track("demand", raw)

                try:
                    day = common.parse_date(raw.get("postingDate"), "postingDate", required=True)
                except Bad as exc:
                    bad.append(BadRecord(common.text(raw.get("id")), str(exc)))
                    continue

                for line in raw.get("salesInvoiceLines") or []:
                    if not isinstance(line, dict) or line.get("lineType") != "Item":
                        continue

                    lines += 1

                    if lines > common.MAX_BUFFERED_ROWS:
                        raise ConnectorError("Too many sales invoice lines in one sync; reduce demand_history_days.")

                    try:
                        merged = {**{k: v for k, v in raw.items() if k != "salesInvoiceLines"}, **line}
                        v = self._values("demand", merged)
                        item = self._required(_guid(v["product_external_id"]), "product_external_id")
                        quantity = common.decimal(v["quantity"], "quantity", required=True)
                        day_line = common.parse_date(v["date"], "date", required=True)
                    except Bad as exc:
                        bad.append(BadRecord(common.text(line.get("id")), str(exc)))
                        continue

                    key = (day_line or day, item, _guid(v["location_external_id"]))
                    totals[key] = totals.get(key, Decimal(0)) + quantity

            if link is None:
                break

            query = {}

        records = [
            ExternalDemand(product_external_id=item, date=day, quantity=max(total, Decimal(0)), location_external_id=location)
            for (day, item, location), total in sorted(totals.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2] or ""))
        ]
        return bad + records

    def _now(self) -> datetime:
        return common.utc_now()

    # -- push: a draft purchase order -----------------------------------------

    def push_purchase_order(self, order: OutboundPurchaseOrder) -> str:
        """
        POST purchaseOrders (the API creates it as a draft) and one Item line;
        returns the line id, which is also the external id a later sync reads.
        If the line cannot be created the new header is deleted again.
        """

        if not order.supplier_external_id or not GUID.fullmatch(order.supplier_external_id):
            raise ConnectorError("The supplier is not a Business Central vendor (sync suppliers first).")

        if not order.product_external_id or not GUID.fullmatch(order.product_external_id):
            raise ConnectorError("The product is not a Business Central item (sync products first).")

        header = self._call("POST", self._url("purchaseOrders"), json={
            "vendorId": order.supplier_external_id, "orderDate": order.order_date.isoformat(),
            "requestedReceiptDate": order.expected_date.isoformat(),
        }).json()
        header_id = _guid(header.get("id")) if isinstance(header, dict) else None

        if header_id is None:
            raise ConnectorError("Business Central did not return the new purchase order.")

        line = {
            "lineType": "Item", "itemId": order.product_external_id, "quantity": float(order.quantity),
            "expectedReceiptDate": order.expected_date.isoformat(),
        }

        if order.unit_cost is not None:
            line["directUnitCost"] = float(order.unit_cost)

        if order.location_external_id and GUID.fullmatch(order.location_external_id):
            line["locationId"] = order.location_external_id

        try:
            created = self._call("POST", self._url(f"purchaseOrders({header_id})/purchaseOrderLines"), json=line).json()
            line_id = _guid(created.get("id")) if isinstance(created, dict) else None

            if line_id is None:
                raise ConnectorError("Business Central did not return the new order line.")

            return line_id
        except ConnectorError as exc:
            try:
                self._call("DELETE", self._url(f"purchaseOrders({header_id})"), headers={"If-Match": "*"})
                cleanup = "The empty draft order was removed again."
            except ConnectorError:
                cleanup = f"An empty draft purchase order may remain in Business Central (id {header_id})."

            raise ConnectorError(f"{exc} {cleanup}") from None

