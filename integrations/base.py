"""
The connector interface of the ERP / e-commerce integration framework.

A connector knows ONE external system: how to authenticate, how to read
its records page by page, and how to name its fields. It never touches the
database. It yields normalised records (the External* dataclasses below)
and the framework (core/integration_sync.py) does everything else: field
mapping settings, validation, idempotent upserts keyed on external ids,
ledger postings for stock, cursors, counts and error reporting.

Writing a connector
    1. Subclass Connector; set type, label and the field specs
       (credential_fields, option_fields, entity_fields).
    2. Implement test_connection() and the sync_<entity>() methods of the
       entities the system supports (the rest raise NotSupported).
    3. Register it: integrations.registry.register(MyConnector).

Paging and incremental sync
    sync_<entity>(since, page) returns one Page. `since` is the watermark
    the previous complete sync stored (None on the first sync): return only
    records changed after it. `page` is the token of the page to read
    (None: the first). A Page carries its records, next_page (None: this
    was the last page) and watermark: the value to store as `since` once
    the whole entity has been read (e.g. the newest updated-at seen, or
    the time the sync started). Both are opaque strings to the framework.
    Records the connector cannot parse become BadRecord entries in the same
    list: they are reported and counted as failed, the rest continue.

Idempotency
    Every record carries the system's own id (external_id). Re-delivering a
    record must be harmless: the framework matches it to the row it created
    and changes nothing when nothing differs.
    Demand is the exception that proves the rule: an ExternalDemand is the
    TOTAL quantity of one product at one location on one day (not one order
    line), and it REPLACES the stored quantity. A connector that reads order
    lines must add up the whole day (also lines the incremental filter
    skipped), never just the lines that changed.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Callable, ClassVar, Dict, List, Optional, Tuple


ENTITIES = ("locations", "suppliers", "products", "inventory", "demand", "purchase_orders")


class ConnectorError(Exception):
    """
    A failure talking to the external system. str(exc) is shown to the user
    and stored in the sync run, so it must be short and carry no secrets
    (the framework also masks credential values it finds in it).
    """


class ConnectorAuthError(ConnectorError):
    """The external system refused the credentials: the whole run stops."""


class NotSupported(ConnectorError):
    """The connector does not implement this operation."""


@dataclass(frozen=True)
class FieldSpec:
    """One field a connector declares: a credential, an option, or one of our fields of an entity."""

    name: str
    label: str = ""
    description: str = ""
    required: bool = False
    secret: bool = False  # credentials: shown as a password input, never returned


# ------------------------------------------------------------
# Normalised records
# ------------------------------------------------------------

@dataclass
class BadRecord:
    """A source record the connector could not read (reported, never raised)."""

    external_id: Optional[str]
    message: str


@dataclass
class ExternalLocation:
    external_id: str
    code: str
    name: str
    type: Optional[str] = None  # WAREHOUSE, DC, STORE, FACTORY
    country: Optional[str] = None
    city: Optional[str] = None
    timezone: Optional[str] = None
    is_active: Optional[bool] = None


@dataclass
class ExternalSupplier:
    external_id: str
    name: str
    location: Optional[str] = None
    lead_time: Optional[float] = None  # days
    reliability: Optional[float] = None  # 0 to 1


@dataclass
class ExternalProduct:
    external_id: str
    product_code: str
    name: str
    base_uom: Optional[str] = None
    price: Optional[Decimal] = None
    price_currency: Optional[str] = None
    unit_cost: Optional[Decimal] = None
    cost_currency: Optional[str] = None
    supplier_external_id: Optional[str] = None
    product_type: Optional[str] = None  # RAW, COMPONENT, FINISHED, RESALE


@dataclass
class ExternalInventory:
    """The system's on-hand figure for one product at one location (lot_code: lot-tracked products)."""

    product_external_id: str
    location_external_id: str
    on_hand: Decimal
    lot_code: Optional[str] = None


@dataclass
class ExternalDemand:
    """TOTAL demand of one product at one location on one day (replaces the stored quantity)."""

    product_external_id: str
    date: date
    quantity: Decimal
    location_external_id: Optional[str] = None  # None: the company's default location


@dataclass
class ExternalPurchaseOrder:
    """One purchase order line (our purchase orders have one product each): external_id names the line."""

    external_id: str
    product_external_id: str
    quantity: Decimal
    order_date: date
    expected_date: date
    supplier_external_id: Optional[str] = None
    location_external_id: Optional[str] = None
    unit_cost: Optional[Decimal] = None  # per base unit
    currency: Optional[str] = None
    status: str = "OPEN"  # OPEN, RECEIVED, CANCELLED


@dataclass
class OutboundPurchaseOrder:
    """A purchase order of ours, for push_purchase_order (optional capability)."""

    id: int
    product_code: str
    quantity: Decimal
    order_date: date
    expected_date: date
    supplier_external_id: Optional[str] = None
    location_code: Optional[str] = None
    unit_cost: Optional[Decimal] = None
    currency: Optional[str] = None
    # The ERP ids of the (synced) product and receiving location (2.10), for connectors that address records by id.
    product_external_id: Optional[str] = None
    location_external_id: Optional[str] = None
    company_id: Optional[int] = None  # lets a connector build an idempotency key


@dataclass
class Page:
    records: List[Any] = field(default_factory=list)
    next_page: Optional[str] = None  # None: the last page
    watermark: Optional[str] = None  # stored as `since` once the entity is read completely


@dataclass
class TestResult:
    __test__ = False  # not a pytest class

    ok: bool
    message: str = ""
    details: Dict[str, Any] = field(default_factory=dict)


# ------------------------------------------------------------
# The interface
# ------------------------------------------------------------

class Connector:
    """Base class of every connector (see the module docstring)."""

    type: ClassVar[str] = ""
    label: ClassVar[str] = ""
    description: ClassVar[str] = ""

    # Secrets (encrypted at rest, write-only through the API) and plain options
    # (kept in the integration's settings, e.g. a folder or an account id).
    credential_fields: ClassVar[Tuple[FieldSpec, ...]] = ()
    option_fields: ClassVar[Tuple[FieldSpec, ...]] = ()

    # Entity -> our fields it can fill (the keys of settings.mappings[entity]).
    # The first sync of an entity needs the fields marked required.
    entity_fields: ClassVar[Dict[str, Tuple[FieldSpec, ...]]] = {}

    # Entities only mappable, not readable, are not listed: an entity is
    # supported when it is a key of entity_fields.

    supports_push: ClassVar[bool] = False

    # True: the worker also runs one FULL reconcile a day (cursors ignored, see core/integration_sync.py).
    nightly_reconcile: ClassVar[bool] = False

    __test__ = False  # not a pytest class

    def __init__(
        self, *, company_id: int, credentials: Dict[str, str], options: Dict[str, Any],
        mappings: Dict[str, Dict[str, str]], page_size: int = 500,
    ):
        self.company_id = company_id
        self.credentials = credentials
        self.options = options
        self.mappings = mappings
        self.page_size = page_size
        # Set by the engine for a reconcile run: every entity is read from scratch (since is None).
        self.full_reconcile = False
        # Set by core.integrations.build_connector: called with the whole credentials dict after the
        # connector renewed a token (rotating refresh tokens must be stored, or the next run is locked out).
        self.on_credentials_changed: Optional[Callable[[Dict[str, str]], None]] = None

    # Whether the server is set up to use this connector at all (e.g. an allowlisted directory).
    @classmethod
    def available(cls) -> bool:
        return True

    @classmethod
    def unavailable_reason(cls) -> str:
        return ""

    @classmethod
    def validate_options(cls, options: Dict[str, Any]) -> None:
        """Raise ValueError when the plain options are not usable (checked when settings are saved)."""

    @classmethod
    def entities(cls) -> Tuple[str, ...]:
        return tuple(e for e in ENTITIES if e in cls.entity_fields)

    # -- required ------------------------------------------------

    def test_connection(self) -> TestResult:
        raise NotImplementedError

    # -- entities (override those the system supports) -------------

    def sync_locations(self, since: Optional[str], page: Optional[str]) -> Page:
        raise NotSupported("This connector cannot read locations.")

    def sync_suppliers(self, since: Optional[str], page: Optional[str]) -> Page:
        raise NotSupported("This connector cannot read suppliers.")

    def sync_products(self, since: Optional[str], page: Optional[str]) -> Page:
        raise NotSupported("This connector cannot read products.")

    def sync_inventory(self, since: Optional[str], page: Optional[str]) -> Page:
        raise NotSupported("This connector cannot read inventory.")

    def sync_demand(self, since: Optional[str], page: Optional[str]) -> Page:
        raise NotSupported("This connector cannot read sales orders / invoices.")

    def sync_purchase_orders(self, since: Optional[str], page: Optional[str]) -> Page:
        raise NotSupported("This connector cannot read purchase orders.")

    # -- optional --------------------------------------------------

    def push_purchase_order(self, order: OutboundPurchaseOrder) -> str:
        """Create the purchase order in the external system; returns its external id."""

        raise NotSupported("This connector cannot create purchase orders.")

    # -- helpers for connectors ------------------------------------

    def map_row(self, entity: str, raw: Dict[str, Any]) -> Dict[str, Any]:
        """
        Our field -> value from a raw source record, through the integration's
        mapping (our field -> source field; unmapped fields use their own
        name). Missing and blank values come back as None.
        """

        mapping = self.mappings.get(entity, {})
        out = {}

        for spec in self.entity_fields.get(entity, ()):
            value = raw.get(mapping.get(spec.name, spec.name))

            if isinstance(value, str):
                value = value.strip()

            out[spec.name] = None if value in (None, "") else value

        return out
