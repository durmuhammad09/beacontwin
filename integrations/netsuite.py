"""
The "netsuite" connector: Oracle NetSuite through SuiteTalk REST Web
Services. Bulk reads use SuiteQL (POST /services/rest/query/v1/suiteql),
the optional purchase order push uses the REST record service. The field
mapping, setup steps and limitations are in docs/integrations/netsuite.md.

Authentication (option auth_method)
    tba     Token-based authentication: OAuth 1.0a with HMAC-SHA256
            (RFC 5849), signed per request with the account's consumer and
            token secrets.
    oauth2  OAuth 2.0 client credentials (machine to machine): a JWT
            assertion signed with the private key of the certificate
            uploaded to NetSuite (PS256 by default, RS256 or ES256) is
            exchanged for a bearer token, kept in memory only.

Safety
    * The host is derived from the account id after strict validation
      (letters, digits, one "-" or "_"): <account>.suitetalk.api.netsuite.com,
      and the HTTP client is limited to exactly that host. A tenant cannot
      aim the server anywhere else.
    * SuiteQL text is built from fixed strings and validated dates / ids
      only, never from free text.
    * Secrets (consumer/token secrets, private key, access token) are never
      logged or put in error messages; each retry is signed again (a new
      nonce), because NetSuite rejects a replayed nonce.
"""

import base64
import hashlib
import hmac
import json as jsonlib
import re
import secrets
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, quote, urlsplit

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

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


ACCOUNT = re.compile(r"^[A-Za-z0-9]{1,20}([_-][A-Za-z0-9]{1,10})?$")
HOST_SUFFIX = "suitetalk.api.netsuite.com"
SUITEQL_PATH = "/services/rest/query/v1/suiteql"
OAUTH_ENDPOINT = "/services/rest/auth/oauth2/v1/token"
RECORD_PATH = "/services/rest/record/v1"
AUTH_METHODS = ("tba", "oauth2")
JWT_ALGORITHMS = ("PS256", "RS256", "ES256")
MAX_PAGE = 1000  # SuiteQL rows per request
MAX_ROWS = 100_000  # SuiteQL returns at most this many rows per query
TOKEN_MARGIN = 120
RETRIES = 3
JWT_LIFETIME = 3000  # seconds (NetSuite allows at most one hour)
STOCK_ITEM_TYPES = "('InvtPart', 'Assembly')"

# transaction.status of a purchase order (the letter, without the "PurchOrd:" prefix).
PO_STATUS = {
    "A": "OPEN",  # pending supervisor approval
    "B": "OPEN",  # pending receipt
    "D": "OPEN",  # partially received
    "E": "OPEN",  # pending billing / partially received
    "F": "RECEIVED",  # pending bill
    "G": "RECEIVED",  # fully billed
    "C": "CANCELLED",  # rejected by supervisor
    "H": "CANCELLED",  # closed
}

DEFAULTS = {
    "locations": {"external_id": "id", "code": "id", "name": "name", "is_active": "isactive"},
    "suppliers": {"external_id": "id", "name": "name"},
    "products": {
        "external_id": "id", "product_code": "itemid", "name": "name", "unit_cost": "cost", "product_type": "producttype",
    },
    "inventory": {"product_external_id": "item", "location_external_id": "location", "on_hand": "onhand", "lot_code": "lot"},
    "demand": {"product_external_id": "item", "location_external_id": "location", "date": "trandate", "quantity": "quantity"},
    "purchase_orders": {
        "external_id": "externalid", "product_external_id": "item", "supplier_external_id": "vendor",
        "location_external_id": "location", "quantity": "quantity", "unit_cost": "rate", "currency": "currency",
        "order_date": "trandate", "expected_date": "expected", "status": "postatus",
    },
}


# ------------------------------------------------------------
# Account and options
# ------------------------------------------------------------

def normalise_account(account: Any) -> str:
    """The account id as used in the host name: lower case, "_" -> "-". ValueError when it is not an account id."""

    if not isinstance(account, str) or not ACCOUNT.fullmatch(account):
        raise ValueError("account_id must be the NetSuite account id, e.g. 1234567 or 1234567_SB1.")

    return account.lower().replace("_", "-")


def realm_of(account: str) -> str:
    """The OAuth 1.0a realm: the account id in upper case with "_" (1234567_SB1)."""

    return normalise_account(account).upper().replace("-", "_")


def check_options(options: Dict[str, Any]) -> None:
    if options.get("account_id") is not None:
        normalise_account(options["account_id"])

    if options.get("auth_method") is not None and options["auth_method"] not in AUTH_METHODS:
        raise ValueError(f"auth_method must be one of: {', '.join(AUTH_METHODS)}.")

    if options.get("jwt_algorithm") is not None and options["jwt_algorithm"] not in JWT_ALGORITHMS:
        raise ValueError(f"jwt_algorithm must be one of: {', '.join(JWT_ALGORITHMS)}.")

    if options.get("inventory_lots") is not None and options["inventory_lots"] not in ("yes", "no"):
        raise ValueError("inventory_lots must be yes or no.")

    subsidiary = options.get("subsidiary_id")

    if subsidiary is not None and not re.fullmatch(r"[0-9]{1,10}", subsidiary):
        raise ValueError("subsidiary_id must be the internal id (a number) of a NetSuite subsidiary.")

    common.history_days(options)


# ------------------------------------------------------------
# OAuth 1.0a (RFC 5849), HMAC-SHA256
# ------------------------------------------------------------

def percent(value: Any) -> str:
    """RFC 5849 section 3.6: everything but A-Z a-z 0-9 - . _ ~ is %XX (upper-case hex)."""

    return quote(str(value), safe="~")


def signature_base_string(method: str, url: str, params: Sequence[Tuple[str, str]]) -> str:
    """
    RFC 5849 section 3.4.1: METHOD & percent(base URI) & percent(normalised
    parameters). `params` are the oauth_* parameters (without oauth_signature
    and realm) and any form-body parameters; the URL's own query parameters
    are added here.
    """

    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    port = parts.port
    default = {"http": 80, "https": 443}.get(parts.scheme.lower())
    base = f"{parts.scheme.lower()}://{host}" + (f":{port}" if port and port != default else "") + (parts.path or "/")
    pairs = list(params) + parse_qsl(parts.query, keep_blank_values=True)
    encoded = sorted((percent(k), percent(v)) for k, v in pairs)
    normalised = "&".join(f"{k}={v}" for k, v in encoded)
    return "&".join((method.upper(), percent(base), percent(normalised)))


def sign_hmac_sha256(base_string: str, consumer_secret: str, token_secret: str) -> str:
    key = f"{percent(consumer_secret)}&{percent(token_secret)}".encode()
    return base64.b64encode(hmac.new(key, base_string.encode(), hashlib.sha256).digest()).decode()


def tba_header(
    method: str, url: str, *, realm: str, consumer_key: str, consumer_secret: str, token_id: str, token_secret: str,
    timestamp: Optional[str] = None, nonce: Optional[str] = None,
) -> str:
    """The Authorization header of a token-based-authentication request."""

    oauth = [
        ("oauth_consumer_key", consumer_key), ("oauth_token", token_id), ("oauth_signature_method", "HMAC-SHA256"),
        ("oauth_timestamp", timestamp or str(int(time.time()))), ("oauth_nonce", nonce or secrets.token_hex(10)),
        ("oauth_version", "1.0"),
    ]
    signature = sign_hmac_sha256(signature_base_string(method, url, oauth), consumer_secret, token_secret)
    fields = [("realm", realm)] + oauth + [("oauth_signature", signature)]
    return "OAuth " + ", ".join(f'{name}="{percent(value)}"' for name, value in fields)


# ------------------------------------------------------------
# OAuth 2.0 client credentials: the signed JWT assertion
# ------------------------------------------------------------

def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def normalise_pem(text: str) -> str:
    """
    A PEM whose line breaks were lost (pasted into a one-line input: the
    breaks became spaces) is wrapped again; a well-formed PEM is returned as is.
    """

    match = re.fullmatch(r"\s*(-----BEGIN [A-Z ]+-----)\s*(.*?)\s*(-----END [A-Z ]+-----)\s*", text, flags=re.DOTALL)

    if match is None:
        return text.strip()

    body = "".join(match.group(2).split())
    return "\n".join([match.group(1), *(body[i:i + 64] for i in range(0, len(body), 64)), match.group(3)])


def sign_jwt(private_key_pem: str, algorithm: str, certificate_id: str, claims: Dict[str, Any]) -> str:
    """A compact JWS (header.claims.signature). ConnectorAuthError when the key cannot be used; the key is never echoed."""

    try:
        key = serialization.load_pem_private_key(normalise_pem(private_key_pem).encode(), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise ConnectorAuthError("The private key could not be read (an unencrypted PEM private key is needed).") from None

    header = {"alg": algorithm, "typ": "JWT", "kid": certificate_id}
    signing_input = (
        _b64url(jsonlib.dumps(header, separators=(",", ":")).encode()) + "."
        + _b64url(jsonlib.dumps(claims, separators=(",", ":")).encode())
    ).encode()

    if algorithm in ("PS256", "RS256"):
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ConnectorAuthError(f"{algorithm} needs an RSA private key.")

        scheme = (
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH)
            if algorithm == "PS256" else padding.PKCS1v15()
        )
        signature = key.sign(signing_input, scheme, hashes.SHA256())
    elif algorithm == "ES256":
        if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
            raise ConnectorAuthError("ES256 needs an elliptic-curve (P-256) private key.")

        r, s = decode_dss_signature(key.sign(signing_input, ec.ECDSA(hashes.SHA256())))
        signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    else:
        raise ConnectorError("Unsupported JWT algorithm.")

    return signing_input.decode() + "." + _b64url(signature)


# ------------------------------------------------------------
# Values
# ------------------------------------------------------------

def _truthy(value: Any) -> bool:
    return str(value).strip().lower() in ("t", "true", "1", "yes", "y")


def _id(value: Any) -> Optional[str]:
    """An internal id as text (None for blank)."""

    return common.text(value)


def _date_literal(day: date) -> str:
    return f"TO_DATE('{day.isoformat()}', 'YYYY-MM-DD')"


def _spec(*items) -> Tuple[FieldSpec, ...]:
    return tuple(FieldSpec(name, required=required, description=description) for name, required, description in items)


@register
class NetSuiteConnector(Connector):
    type = "netsuite"
    label = "Oracle NetSuite"
    description = (
        "Reads locations, vendors, items, inventory balances, sales invoices and purchase orders from NetSuite "
        "(SuiteQL over REST; token-based authentication or OAuth 2.0); can create purchase orders."
    )
    credential_fields = (
        FieldSpec("consumer_key", "Consumer key (TBA)", "Of the integration record.", secret=True),
        FieldSpec("consumer_secret", "Consumer secret (TBA)", "Of the integration record.", secret=True),
        FieldSpec("token_id", "Token ID (TBA)", "Of the access token.", secret=True),
        FieldSpec("token_secret", "Token secret (TBA)", "Of the access token.", secret=True),
        FieldSpec("client_id", "Client ID (OAuth 2.0)", "Of the integration record."),
        FieldSpec("certificate_id", "Certificate ID (OAuth 2.0)", "Id of the certificate mapping in NetSuite (the JWT key id)."),
        FieldSpec("private_key", "Private key (OAuth 2.0)", "PEM private key matching the certificate uploaded to NetSuite.", secret=True),
    )
    option_fields = (
        FieldSpec("account_id", "Account ID", "NetSuite account id, e.g. 1234567 or 1234567_SB1 (sandbox).", required=True),
        FieldSpec("auth_method", "Authentication", "tba (token-based) or oauth2 (client credentials, machine to machine).", required=True),
        FieldSpec("jwt_algorithm", "JWT algorithm", "oauth2 only: PS256 (default), RS256 or ES256."),
        FieldSpec("inventory_lots", "Stock by lot", "yes to read lot numbers (lot-tracked products); default no."),
        FieldSpec("demand_history_days", "History (days)", "How far back the first sync reads invoices and purchase orders (default 365, at most 1095)."),
        FieldSpec("subsidiary_id", "Subsidiary ID", "Internal id of the subsidiary for purchase orders created from here (OneWorld accounts)."),
    )
    entity_fields = OrderedDict(
        locations=_spec(
            ("external_id", True, "Location internal id"), ("code", True, "Default: the internal id (a short unique code)"),
            ("name", True, ""), ("type", False, ""), ("country", False, ""), ("city", False, ""), ("timezone", False, ""),
            ("is_active", False, ""),
        ),
        suppliers=_spec(
            ("external_id", True, "Vendor internal id"), ("name", True, "Company name, else the vendor id text"),
            ("location", False, ""), ("lead_time", False, ""), ("reliability", False, ""),
        ),
        products=_spec(
            ("external_id", True, "Item internal id"), ("product_code", True, "Item name / number"), ("name", True, "Display name"),
            ("base_uom", False, ""), ("price", False, ""), ("price_currency", False, ""), ("unit_cost", False, "0 is read as unknown"),
            ("cost_currency", False, ""), ("supplier_external_id", False, ""), ("product_type", False, "Assemblies are FINISHED"),
        ),
        inventory=_spec(
            ("product_external_id", True, "Item internal id"), ("location_external_id", True, "Location internal id"),
            ("on_hand", True, "Quantity on hand"), ("lot_code", False, "Lot number (option inventory_lots)"),
        ),
        demand=_spec(
            ("product_external_id", True, "Item internal id"), ("location_external_id", False, "Line location"),
            ("date", True, "Invoice date"), ("quantity", True, "Invoice line quantities are added up per day"),
        ),
        purchase_orders=_spec(
            ("external_id", True, "<transaction id>:<line id>"), ("product_external_id", True, "Item internal id"),
            ("supplier_external_id", False, "Vendor internal id"), ("location_external_id", False, "Line location"),
            ("quantity", True, ""), ("unit_cost", False, "Line rate"), ("currency", False, "Currency symbol (ISO code)"),
            ("order_date", True, ""), ("expected_date", True, "Line expected receipt date, else the due date"),
            ("status", False, "OPEN, RECEIVED or CANCELLED (default: from the NetSuite status)"),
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

    @classmethod
    def validate_options(cls, options: Dict[str, Any]) -> None:
        check_options(options)

    # -- configuration ---------------------------------------------

    def _account(self) -> str:
        try:
            check_options(self.options)
            return normalise_account(self.options.get("account_id"))
        except ValueError as exc:
            raise ConnectorError(str(exc)) from None

    def _host(self) -> str:
        return f"{self._account()}.{HOST_SUFFIX}"

    def _method(self) -> str:
        method = self.options.get("auth_method")

        if method not in AUTH_METHODS:
            raise ConnectorError("The option auth_method must be tba or oauth2.")

        return method

    def _credential(self, name: str) -> str:
        value = self.credentials.get(name)

        if not value:
            raise ConnectorAuthError("The credentials for the chosen authentication method are not complete.")

        return value

    def _now(self) -> datetime:
        return common.utc_now()

    # -- authentication ----------------------------------------------

    def _bearer(self) -> str:
        if self._token and self.clock() < self._token_expires - TOKEN_MARGIN:
            return self._token

        url = f"https://{self._host()}{OAUTH_ENDPOINT}"
        issued = int(self.clock())
        assertion = sign_jwt(
            self._credential("private_key"), self.options.get("jwt_algorithm") or "PS256", self._credential("certificate_id"),
            {"iss": self._credential("client_id"), "scope": ["rest_webservices"], "aud": url, "iat": issued, "exp": issued + JWT_LIFETIME},
        )
        response = http.request(
            "POST", url, allowed_hosts=[self._host()], sleep=self.sleep, form={
                "grant_type": "client_credentials",
                "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                "client_assertion": assertion,
            },
        )

        if not response.ok:
            if response.status in (400, 401, 403):
                raise ConnectorAuthError(f"NetSuite refused the OAuth 2.0 credentials (HTTP {response.status}).")

            raise ConnectorError(f"NetSuite answered HTTP {response.status} to the token request.")

        body = response.json()
        token = body.get("access_token") if isinstance(body, dict) else None

        if not isinstance(token, str) or not token:
            raise ConnectorError("NetSuite did not return an access token.")

        try:
            lifetime = float(body.get("expires_in", 3600))
        except (TypeError, ValueError):
            lifetime = 3600.0

        self._token, self._token_expires = token, self.clock() + max(lifetime, 0)
        return token

    def _authorization(self, method: str, url: str) -> str:
        if self._method() == "oauth2":
            return f"Bearer {self._bearer()}"

        return tba_header(
            method, url, realm=realm_of(self._account()), consumer_key=self._credential("consumer_key"),
            consumer_secret=self._credential("consumer_secret"), token_id=self._credential("token_id"),
            token_secret=self._credential("token_secret"), timestamp=str(int(self.clock())),
        )

    # -- requests ----------------------------------------------------

    def _call(self, method: str, path: str, *, query: Optional[Dict[str, str]] = None, json: Any = None,
              headers: Optional[Dict[str, str]] = None) -> http.Response:
        host = self._host()
        url = f"https://{host}{path}" + ("?" + "&".join(f"{k}={quote(v, safe='')}" for k, v in query.items()) if query else "")
        attempt, refreshed = 0, False

        while True:
            try:
                response = http.request(
                    method, url, allowed_hosts=[host], sleep=self.sleep, json=json, retries=0,
                    headers={"Authorization": self._authorization(method, url), **(headers or {})},
                )
            except http.ResponseTooLarge:
                raise
            except http.HttpError:
                attempt += 1

                if attempt > RETRIES:
                    raise

                self.sleep(http.retry_wait(attempt, None))
                continue

            if response.status in http.RETRY_STATUSES and attempt < RETRIES:
                attempt += 1
                self.sleep(http.retry_wait(attempt, response.headers.get("retry-after")))
                continue  # signed again: a new nonce

            if response.status == 401 and self._method() == "oauth2" and not refreshed:
                self._token, refreshed = None, True
                continue

            if response.ok:
                return response

            raise self._error(response)

    @staticmethod
    def _error(response: http.Response) -> ConnectorError:
        code = ""

        try:
            body = response.json()
            details = body.get("o:errorDetails") if isinstance(body, dict) else None
            code = str(details[0].get("o:errorCode", "")) if isinstance(details, list) and details and isinstance(details[0], dict) else ""
        except (http.HttpError, AttributeError, IndexError):
            pass

        code = code if re.fullmatch(r"[A-Z0-9_]{1,60}", code) else ""
        suffix = f" ({code})" if code else ""

        if response.status in (401, 403):
            return ConnectorAuthError(
                f"NetSuite refused access (HTTP {response.status}){suffix}. Check the credentials and the role's permissions."
            )

        if response.status == 429:
            return ConnectorError("NetSuite is rate limiting this integration (HTTP 429, concurrency limit); try again later.")

        return ConnectorError(f"NetSuite answered HTTP {response.status}{suffix}.")

    def _suiteql(self, query: str, offset: int) -> Tuple[List[dict], bool]:
        limit = max(1, min(self.page_size, MAX_PAGE))

        if offset + limit > MAX_ROWS:
            limit = MAX_ROWS - offset

        if limit <= 0:
            raise ConnectorError(f"The query has more than {MAX_ROWS:,} rows, the SuiteQL limit; narrow the history.")

        response = self._call(
            "POST", SUITEQL_PATH, query={"limit": str(limit), "offset": str(offset)}, json={"q": query},
            headers={"Prefer": "transient"},
        )
        body = response.json()
        items = body.get("items") if isinstance(body, dict) else None

        if not isinstance(items, list):
            raise ConnectorError("NetSuite returned an unexpected response.")

        return [{k: v for k, v in row.items() if k != "links"} for row in items if isinstance(row, dict)], body.get("hasMore") is True

    def _run(self, query: str, page: Optional[str], build) -> Page:
        offset = common.page_offset(page)
        rows, more = self._suiteql(query, offset)
        return Page(self._records(rows, build), str(offset + len(rows)) if more and rows else None, self._watermark())

    @staticmethod
    def _records(rows: List[dict], build) -> list:
        records = []

        for raw in rows:
            try:
                records.extend(build(raw))
            except Bad as exc:
                records.append(BadRecord(_id(raw.get("id")) or _id(raw.get("poid")), str(exc)))

        return records

    def _watermark(self) -> str:
        # The next read starts at this day: a day earlier than today covers time zone differences and in-flight changes.
        return (self._now().date() - timedelta(days=1)).isoformat()

    def _changed(self, since: Optional[str], column: str) -> Optional[str]:
        try:
            day = date.fromisoformat(since[:10]) if since else None
        except ValueError:
            day = None

        return None if day is None else f"{column} >= {_date_literal(day)}"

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
    def _where(*conditions: Optional[str]) -> str:
        used = [c for c in conditions if c]
        return " WHERE " + " AND ".join(used) if used else ""

    # -- connection test -----------------------------------------------

    def test_connection(self) -> TestResult:
        self._probe()
        return TestResult(True, "Connected to NetSuite.", {"account": self._account(), "auth_method": self._method()})

    def _probe(self) -> None:
        previous, self.page_size = self.page_size, 1

        try:
            self._suiteql("SELECT id FROM currency ORDER BY id", 0)
        finally:
            self.page_size = previous

    # -- entities --------------------------------------------------------

    def sync_locations(self, since, page):
        def build(raw):
            row = {**raw, "isactive": "F" if _truthy(raw.get("isinactive")) else "T"}
            v = self._values("locations", row)
            return [ExternalLocation(
                external_id=self._required(v["external_id"], "external_id"), code=self._required(v["code"], "code"),
                name=self._required(v["name"], "name"), type=common.text(v["type"]), country=common.text(v["country"]),
                city=common.text(v["city"]), timezone=common.text(v["timezone"]),
                is_active=None if v["is_active"] in (None, "") else _truthy(v["is_active"]),
            )]

        query = "SELECT id, name, isinactive, lastmodifieddate FROM location" + self._where(  # noqa: S608 (fixed text, validated dates)
            self._changed(since, "lastmodifieddate")
        ) + " ORDER BY id"
        return self._run(query, page, build)

    def sync_suppliers(self, since, page):
        def build(raw):
            row = {**raw, "name": common.text(raw.get("companyname")) or common.text(raw.get("entityid"))}
            v = self._values("suppliers", row)
            lead = common.decimal(v["lead_time"], "lead_time")
            reliability = common.decimal(v["reliability"], "reliability")
            return [ExternalSupplier(
                external_id=self._required(v["external_id"], "external_id"), name=self._required(v["name"], "name"),
                location=common.text(v["location"]), lead_time=None if lead is None else float(lead),
                reliability=None if reliability is None else float(reliability),
            )]

        query = "SELECT id, entityid, companyname, isinactive, lastmodifieddate FROM vendor" + self._where(  # noqa: S608
            self._changed(since, "lastmodifieddate")
        ) + " ORDER BY id"
        return self._run(query, page, build)

    def sync_products(self, since, page):
        def build(raw):
            row = {
                **raw, "name": common.text(raw.get("displayname")) or common.text(raw.get("itemid")),
                "producttype": "FINISHED" if raw.get("itemtype") == "Assembly" else None,
            }
            v = self._values("products", row)
            cost = common.decimal(v["unit_cost"], "unit_cost")
            return [ExternalProduct(
                external_id=self._required(v["external_id"], "external_id"),
                product_code=self._required(v["product_code"], "product_code"), name=self._required(v["name"], "name"),
                base_uom=common.text(v["base_uom"]), price=common.decimal(v["price"], "price"),
                price_currency=common.text(v["price_currency"]), unit_cost=None if not cost else cost,
                cost_currency=common.text(v["cost_currency"]), supplier_external_id=common.text(v["supplier_external_id"]),
                product_type=common.text(v["product_type"]),
            )]

        query = "SELECT id, itemid, displayname, itemtype, cost, isinactive, lastmodifieddate FROM item" + self._where(  # noqa: S608
            f"itemtype IN {STOCK_ITEM_TYPES}", self._changed(since, "lastmodifieddate")
        ) + " ORDER BY id"
        return self._run(query, page, build)

    def sync_inventory(self, since, page):
        def build(raw):
            v = self._values("inventory", raw)
            return [ExternalInventory(
                product_external_id=self._required(v["product_external_id"], "product_external_id"),
                location_external_id=self._required(v["location_external_id"], "location_external_id"),
                on_hand=common.decimal(v["on_hand"], "on_hand", required=True), lot_code=common.text(v["lot_code"]),
            )]

        if self.options.get("inventory_lots") == "yes":
            query = (
                "SELECT b.item AS item, b.location AS location, n.inventorynumber AS lot, SUM(b.quantityonhand) AS onhand "
                "FROM inventorybalance b LEFT JOIN inventorynumber n ON n.id = b.inventorynumber "
                "GROUP BY b.item, b.location, n.inventorynumber ORDER BY b.item, b.location, n.inventorynumber"
            )
        else:
            query = (
                "SELECT b.item AS item, b.location AS location, SUM(b.quantityonhand) AS onhand "
                "FROM inventorybalance b GROUP BY b.item, b.location ORDER BY b.item, b.location"
            )

        # A balance is a full snapshot: it is read completely every time and has no watermark.
        result = self._run(query, page, build)
        result.watermark = None
        return result

    def sync_demand(self, since, page):
        """Invoice lines (type CustInvc) of stock items, added up per item, location and day by SuiteQL itself."""

        today = self._now().date()
        floor = common.lookback_start(self.options, today)
        start, offset = None, 0

        if page:
            # The page token carries the first day, so a resumed run continues the same query.
            try:
                day, number = page.split("|", 1)
                start, offset = date.fromisoformat(day), int(number)
            except ValueError:
                raise ConnectorError("Invalid page token.") from None

        if start is None:
            start = floor
            changed = self._changed(since, "t.lastmodifieddate")

            if changed:
                rows, _ = self._suiteql(
                    "SELECT MIN(t.trandate) AS firstday FROM transaction t WHERE t.type = 'CustInvc' AND t.voided = 'F' AND "  # noqa: S608
                    f"{changed} AND t.trandate >= {_date_literal(floor)}", 0,
                )
                first = rows[0].get("firstday") if rows else None

                if not first:
                    return Page([], None, self._watermark())

                try:
                    start = max(floor, common.parse_date(first, "firstday", required=True))
                except Bad:
                    start = floor

        query = (
            "SELECT t.trandate AS trandate, tl.item AS item, tl.location AS location, SUM(ABS(tl.quantity)) AS quantity "  # noqa: S608 (fixed text and validated dates only)
            "FROM transaction t INNER JOIN transactionline tl ON tl.transaction = t.id INNER JOIN item i ON i.id = tl.item "
            "WHERE t.type = 'CustInvc' AND t.voided = 'F' AND tl.mainline = 'F' AND tl.taxline = 'F' "
            f"AND i.itemtype IN {STOCK_ITEM_TYPES} AND t.trandate >= {_date_literal(start)} AND t.trandate <= {_date_literal(today)} "
            "GROUP BY t.trandate, tl.item, tl.location ORDER BY t.trandate, tl.item, tl.location"
        )
        rows, more = self._suiteql(query, offset)

        def build(raw):
            v = self._values("demand", raw)
            return [ExternalDemand(
                product_external_id=self._required(v["product_external_id"], "product_external_id"),
                date=common.parse_date(v["date"], "date", required=True),
                quantity=common.decimal(v["quantity"], "quantity", required=True), location_external_id=common.text(v["location_external_id"]),
            )]

        records = self._records(rows, build)
        return Page(records, f"{start.isoformat()}|{offset + len(rows)}" if more and rows else None, self._watermark())

    def sync_purchase_orders(self, since, page):
        def build(raw):
            raw = dict(raw)
            raw["externalid"] = f"{self._required(raw.get('poid'), 'id')}:{self._required(raw.get('line'), 'line')}"
            letter = (common.text(raw.get("status")) or "").split(":")[-1].upper()

            if letter not in PO_STATUS:
                raise Bad("the purchase order has an unknown status")

            raw["postatus"] = PO_STATUS[letter]
            v = self._values("purchase_orders", raw)
            order_date = common.parse_date(v["order_date"], "order_date", required=True)
            expected = common.parse_date(v["expected_date"], "expected_date") or common.parse_date(raw.get("duedate"), "duedate") or order_date
            return [ExternalPurchaseOrder(
                external_id=self._required(v["external_id"], "external_id"),
                product_external_id=self._required(v["product_external_id"], "product_external_id"),
                quantity=common.decimal(v["quantity"], "quantity", required=True), order_date=order_date,
                expected_date=max(expected, order_date), supplier_external_id=common.text(v["supplier_external_id"]),
                location_external_id=common.text(v["location_external_id"]), unit_cost=common.decimal(v["unit_cost"], "unit_cost"),
                currency=common.text(v["currency"]), status=(common.text(v["status"]) or "OPEN").upper(),
            )]

        window = None if self._changed(since, "t.lastmodifieddate") else f"t.trandate >= {_date_literal(common.lookback_start(self.options, self._now().date()))}"
        query = (
            "SELECT t.id AS poid, t.tranid AS tranid, t.trandate AS trandate, t.duedate AS duedate, t.status AS status, "
            "t.entity AS vendor, c.symbol AS currency, tl.id AS line, tl.item AS item, tl.location AS location, "
            "ABS(tl.quantity) AS quantity, tl.rate AS rate, tl.expectedreceiptdate AS expected "
            "FROM transaction t INNER JOIN transactionline tl ON tl.transaction = t.id "
            "INNER JOIN item i ON i.id = tl.item LEFT JOIN currency c ON c.id = t.currency"
            + self._where(
                "t.type = 'PurchOrd'", "tl.mainline = 'F'", "tl.taxline = 'F'", f"i.itemtype IN {STOCK_ITEM_TYPES}",
                self._changed(since, "t.lastmodifieddate"), window,
            )
            + " ORDER BY t.id, tl.id"
        )
        return self._run(query, page, build)

    # -- push: a purchase order through the REST record service -----------------

    def push_purchase_order(self, order: OutboundPurchaseOrder) -> str:
        """
        PUT /record/v1/purchaseOrder/eid:<key>: the key is derived from our
        order, so repeating the call updates the same NetSuite record instead of
        creating a second one. Returns "<transaction id>:1", the external id a
        later sync reads for the (only) line.
        """

        if not order.supplier_external_id or not re.fullmatch(r"[0-9]{1,12}", order.supplier_external_id):
            raise ConnectorError("The supplier is not a NetSuite vendor (sync suppliers first).")

        if not order.product_external_id or not re.fullmatch(r"[0-9]{1,12}", order.product_external_id):
            raise ConnectorError("The product is not a NetSuite item (sync products first).")

        key = f"SCDT-{int(order.company_id or 0)}-{int(order.id)}"
        line: Dict[str, Any] = {
            "item": {"id": order.product_external_id}, "quantity": float(order.quantity),
            "expectedReceiptDate": order.expected_date.isoformat(),
        }

        if order.unit_cost is not None:
            line["rate"] = float(order.unit_cost)

        body: Dict[str, Any] = {
            "entity": {"id": order.supplier_external_id}, "tranDate": order.order_date.isoformat(),
            "memo": "Created by Supply Chain Digital Twin", "item": {"items": [line]},
        }

        if order.location_external_id and re.fullmatch(r"[0-9]{1,12}", order.location_external_id):
            body["location"] = {"id": order.location_external_id}

        subsidiary = self.options.get("subsidiary_id")

        if subsidiary:
            body["subsidiary"] = {"id": subsidiary}

        response = self._call("PUT", f"{RECORD_PATH}/purchaseOrder/eid:{key}", json=body)
        match = re.search(r"/purchaseOrder/([0-9]{1,15})/?$", response.headers.get("location", ""))

        if match is None:  # no Location header: read the id back through the external id
            record = self._call("GET", f"{RECORD_PATH}/purchaseOrder/eid:{key}", query={"fields": "id"}).json()
            found = _id(record.get("id")) if isinstance(record, dict) else None
            match = re.fullmatch(r"([0-9]{1,15})", found or "")

            if match is None:
                raise ConnectorError("NetSuite did not return the id of the new purchase order.")

        return f"{match.group(1)}:1"

