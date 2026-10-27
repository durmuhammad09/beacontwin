"""
Request and response models for the API.
"""

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated, Any, Dict, List, Literal, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    AliasChoices,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
    model_validator,
)

from core import countries as iso_countries
from core import currencies as iso_currencies
from core import units as uom_codes
from core.money import q4, q_factor, q_rate


# Every API model rejects NaN / Infinity (Python's JSON parser accepts them)
# and numbers beyond +/- MAX_NUMBER, which would overflow cost and value
# calculations and break JSON responses for the whole company.
MAX_NUMBER = 1e12


class _Model(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    @model_validator(mode="after")
    def numbers_in_range(self):
        for name, value in self.__dict__.items():
            if isinstance(value, (float, Decimal)) and abs(value) > MAX_NUMBER:
                raise ValueError(f"{name} is too large (maximum {MAX_NUMBER:,.0f}).")

        return self


# ------------------------------------------------------------
# Exact numbers. Money and quantities are Decimal: sent as a JSON number or
# a string ("12.5"), stored with 4 decimals (commercial rounding), and
# returned as strings ("12.5000") so no client loses precision.
# ------------------------------------------------------------

# The range check (le) runs before rounding, so absurd inputs such as 1e308
# are rejected with a validation error instead of failing to round.
_MAX = Decimal(int(MAX_NUMBER))

def _still_positive(value: Decimal) -> Decimal:
    """Positive values must stay positive after rounding (0.00001 would be stored as 0)."""

    if value <= 0:
        raise ValueError("Value is too small: it rounds to zero at the stored precision.")

    return value


Money = Annotated[Decimal, Field(ge=0, le=_MAX, allow_inf_nan=False), AfterValidator(q4)]
Quantity = Annotated[Decimal, Field(ge=0, le=_MAX, allow_inf_nan=False), AfterValidator(q4)]
PositiveQuantity = Annotated[
    Decimal, Field(gt=0, le=_MAX, allow_inf_nan=False), AfterValidator(q4), AfterValidator(_still_positive)
]
UomFactor = Annotated[
    Decimal, Field(gt=0, le=Decimal(1_000_000), allow_inf_nan=False), AfterValidator(q_factor),
    AfterValidator(_still_positive),
]
UomWeight = Annotated[
    Decimal, Field(gt=0, le=Decimal(1_000_000), allow_inf_nan=False), AfterValidator(q_factor),
    AfterValidator(_still_positive),
]
EMISSION_CATEGORY = "Spend category that selects the emission factor (ESG, 3.7), e.g. 'Steel'; matched case-insensitively."
WEIGHT_KG = "Weight of ONE base unit in kg (ESG, 3.7). Empty: derived from a mass base unit (KG, G, T, LB, ...), else unknown."
FxRateValue = Annotated[
    Decimal, Field(gt=0, le=Decimal(1_000_000_000), allow_inf_nan=False), AfterValidator(q_rate),
    AfterValidator(_still_positive),
]


AdjustmentReason = Literal[
    "DAMAGE", "LOSS", "THEFT", "FOUND", "CORRECTION", "RETURN", "SAMPLE", "EXPIRY", "OPENING", "OTHER",
]

# Movements are stored in UTC without a zone. Older than this is a typo
# (and would break date handling in reports).
EARLIEST_MOVEMENT = datetime(2000, 1, 1)


def _utc_naive(value: Optional[datetime]) -> Optional[datetime]:
    """
    A movement time as naive UTC: '...+02:00' is converted (not just cut
    off); a time without an offset is taken as UTC.
    """

    if value is None:
        return None

    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)

    if value < EARLIEST_MOVEMENT:
        raise ValueError("occurred_at must be in the year 2000 or later.")

    return value


MovementTime = Annotated[datetime, AfterValidator(_utc_naive)]

# Set by the system only, so a manual movement cannot pass for a received
# purchase order, a transfer, an import or the migration's opening balance.
SYSTEM_REFERENCE_TYPES = ("PURCHASE_ORDER", "TRANSFER_ORDER", "IMPORT", "MIGRATION", "INTEGRATION")


def _client_reference_type(value: Optional[str]) -> Optional[str]:
    value = _clean(value)

    if value is None:
        return None

    value = value.upper()

    if not all(ch.isascii() and (ch.isalnum() or ch == "_") for ch in value):
        raise ValueError("reference_type may only contain letters, digits and _ (e.g. SALES_ORDER).")

    if value in SYSTEM_REFERENCE_TYPES:
        raise ValueError(f"reference_type {value} is set by the system and cannot be sent.")

    return value


def _iso_currency(value: Optional[str]) -> Optional[str]:
    """ISO 4217 code (normalised), or a validation error naming the bad value."""

    return iso_currencies.normalise(value)


def _uom(value: Optional[str]) -> Optional[str]:
    return uom_codes.normalise(value)


TRACK_LOTS = (
    "Hold stock in lots with expiry dates: stock coming in names its lot, stock going out is taken "
    "earliest-expiring first, and expired lots are left out of planning."
)
SHELF_LIFE = "Days from receipt to expiry, for new lots received without an expiry date."

ProductType = Literal["RAW", "COMPONENT", "FINISHED", "RESALE"]
PRODUCT_TYPE = (
    "RAW, COMPONENT, FINISHED or RESALE (default: bought and sold as is). Only FINISHED and COMPONENT "
    "products can have a bill of materials."
)

DEPRECATED_INVENTORY = (
    "DEPRECATED: network on-hand total. Writes go to the company's default location and are "
    "refused once the product is stocked elsewhere; use /inventory-levels instead."
)


def _clean(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None

    value = " ".join(str(value).split())
    return value or None


def _code(value: Optional[str]) -> Optional[str]:
    """Location codes are stored upper-case without spaces, e.g. 'TOR-DC'."""

    value = _clean(value)
    return value.upper().replace(" ", "-") if value else value


# ============================================================
# LOCATIONS
# ============================================================

LocationType = Literal["WAREHOUSE", "DC", "STORE", "FACTORY"]


class _LocationFields(_Model):
    @field_validator("code", check_fields=False)
    @classmethod
    def normalise_code(cls, value):
        return _code(value)

    @field_validator("name", "city", "address", "postal_code", check_fields=False)
    @classmethod
    def clean_text(cls, value):
        return _clean(value)

    @field_validator("country", check_fields=False)
    @classmethod
    def country_code(cls, value):
        value = _clean(value)

        if value is None:
            return None

        if len(value) != 2 or not value.isalpha():
            raise ValueError("country must be a 2-letter ISO 3166 code, e.g. CA, US, DE.")

        return value.upper()

    @field_validator("timezone", check_fields=False)
    @classmethod
    def valid_timezone(cls, value):
        value = _clean(value)

        if value is None:
            return None

        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("timezone must be an IANA name, e.g. America/Toronto.") from None

        return value


class LocationCreate(_LocationFields):
    code: str = Field(..., min_length=1, max_length=50)
    name: str = Field(..., min_length=1, max_length=200)
    type: LocationType = "WAREHOUSE"
    country: Optional[str] = Field(default=None, max_length=2)
    city: Optional[str] = Field(default=None, max_length=120)
    address: Optional[str] = Field(default=None, max_length=255)
    postal_code: Optional[str] = Field(default=None, max_length=20)
    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)
    timezone: Optional[str] = Field(default=None, max_length=64)
    is_active: bool = True

    @model_validator(mode="after")
    def coordinates_together(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude and longitude must be given together.")
        return self


class LocationUpdate(_LocationFields):
    code: Optional[str] = Field(default=None, min_length=1, max_length=50)
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    type: Optional[LocationType] = None
    country: Optional[str] = Field(default=None, max_length=2)
    city: Optional[str] = Field(default=None, max_length=120)
    address: Optional[str] = Field(default=None, max_length=255)
    postal_code: Optional[str] = Field(default=None, max_length=20)
    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)
    timezone: Optional[str] = Field(default=None, max_length=64)
    is_active: Optional[bool] = None


class LocationOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    type: str
    country: Optional[str]
    city: Optional[str]
    address: Optional[str] = None
    postal_code: Optional[str] = None
    latitude: Optional[float]
    longitude: Optional[float]
    geocode_source: Optional[str] = None
    geocoded_at: Optional[datetime] = None
    timezone: Optional[str]
    is_active: bool
    is_default: bool = False


class LocationBulk(_Model):
    items: List[LocationCreate] = Field(..., min_length=1, max_length=2000)
    update_existing: bool = True


# ============================================================
# INVENTORY LEVELS
# ============================================================

class InventoryLevelSet(_Model):
    """
    Set stock for one product at one location. Omitted fields keep their
    current value; safety_stock_override=null clears the override.
    """

    product_id: int = Field(..., ge=1)
    location_id: Optional[int] = Field(default=None, ge=1, description="Defaults to the company's default location.")
    on_hand: Optional[Quantity] = Field(
        default=None,
        description="In the product's base unit. A stock adjustment: needs reason_code and is recorded in the ledger.",
    )
    reason_code: Optional[AdjustmentReason] = Field(default=None, description="Required with on_hand.")
    note: Optional[str] = Field(default=None, max_length=500, description="Required when reason_code is OTHER.")
    reserved: Optional[Quantity] = None
    safety_stock_override: Optional[Quantity] = None


class InventoryLevelOut(_Model):
    product_id: int
    product_code: str
    product_name: str
    base_uom: str
    location_id: int
    location_code: str
    on_hand: Decimal
    reserved: Decimal
    available: Decimal
    safety_stock_override: Optional[Decimal]
    updated_at: Optional[datetime]


class InventoryBulkItem(_Model):
    product_code: str = Field(..., min_length=1, max_length=100)
    location_code: str = Field(..., min_length=1, max_length=50)
    on_hand: Quantity = Field(..., description="With lot_code: that lot's quantity at the location.")
    reserved: Optional[Quantity] = Field(default=None, description="Omitted: keep current (0 for new rows).")
    safety_stock_override: Optional[Quantity] = Field(default=None, description="Omitted: keep current.")
    lot_code: Optional[str] = Field(default=None, max_length=100, description="Required for lot-tracked products.")
    expiry_date: Optional[date] = Field(default=None, description="For a new lot; default from the shelf life.")

    @field_validator("product_code", "lot_code")
    @classmethod
    def clean_product(cls, value):
        return _clean(value)

    @field_validator("location_code")
    @classmethod
    def clean_location(cls, value):
        return _code(value)


class InventoryBulk(_Model):
    """A stock count upload: every change is recorded as a COUNT in the ledger."""

    items: List[InventoryBulkItem] = Field(..., min_length=1, max_length=100000)
    reason_code: AdjustmentReason = Field(default="CORRECTION", description="Recorded on every COUNT row.")
    note: Optional[str] = Field(default=None, max_length=500)


# ============================================================
# INVENTORY LEDGER, ADJUSTMENTS AND TRANSFERS
# ============================================================

class AdjustmentCreate(_Model):
    """
    A manual stock movement at one location, recorded in the ledger:
        ADJUSTMENT  change on hand by `quantity` (+ or -); reason_code required
        SHIPMENT    remove `quantity` (positive number) as goods out
        COUNT       set on hand to `counted_quantity`; the difference is recorded; reason_code required
    """

    product_id: int = Field(..., ge=1)
    location_id: Optional[int] = Field(default=None, ge=1, description="Defaults to the default location.")
    type: Literal["ADJUSTMENT", "SHIPMENT", "COUNT"] = "ADJUSTMENT"
    quantity: Optional[Annotated[Decimal, Field(ge=-_MAX, le=_MAX, allow_inf_nan=False), AfterValidator(q4)]] = Field(
        default=None, description="ADJUSTMENT: signed change. SHIPMENT: amount shipped (positive)."
    )
    counted_quantity: Optional[Quantity] = Field(default=None, description="COUNT only.")
    reason_code: Optional[AdjustmentReason] = None
    note: Optional[str] = Field(default=None, max_length=500)
    lot_code: Optional[str] = Field(
        default=None, max_length=100, validation_alias=AliasChoices("lot_code", "lot_id"),
        description="The lot. Lot-tracked products: required for stock coming in and for counts; "
                    "a SHIPMENT without one is taken earliest-expiring first.",
    )
    expiry_date: Optional[date] = Field(default=None, description="For a new lot; default from the shelf life.")
    reference_type: Optional[Annotated[str, AfterValidator(_client_reference_type)]] = Field(
        default=None, max_length=30,
        description="e.g. SALES_ORDER (SHIPMENT). Letters, digits, _; PURCHASE_ORDER, TRANSFER_ORDER, IMPORT "
                    "and MIGRATION are reserved for the system.",
    )
    reference_id: Optional[int] = Field(default=None, ge=1)
    occurred_at: Optional[MovementTime] = Field(
        default=None,
        description="Default now; may be in the past (2000 or later), not the future. UTC unless an offset is given.",
    )

    @field_validator("note", "lot_code")
    @classmethod
    def clean_text(cls, value):
        return _clean(value)

    @model_validator(mode="after")
    def fields_match_type(self):
        if self.type == "COUNT":
            if self.counted_quantity is None or self.quantity is not None:
                raise ValueError("A COUNT needs counted_quantity (and no quantity).")
        else:
            if self.quantity is None or self.counted_quantity is not None:
                raise ValueError(f"A {self.type} needs quantity (and no counted_quantity).")

            if self.type == "SHIPMENT" and self.quantity <= 0:
                raise ValueError("A SHIPMENT quantity is the amount shipped: a positive number.")

        if self.type in ("ADJUSTMENT", "COUNT") and self.reason_code is None:
            raise ValueError("reason_code is required for an ADJUSTMENT or COUNT.")

        if self.reason_code == "OTHER" and not self.note:
            raise ValueError("A note is required when reason_code is OTHER.")

        return self


class InventoryTransactionOut(_Model):
    id: int
    product_id: int
    product_code: str
    location_id: int
    location_code: str
    type: str
    quantity: Decimal
    balance_after: Decimal
    reason_code: Optional[str]
    reference_type: Optional[str]
    reference_id: Optional[int]
    lot_code: Optional[str]
    lot_id: Optional[int] = Field(description="The lot (lot-tracked products); see /lots.")
    occurred_at: datetime
    created_at: datetime
    created_by: Optional[int]
    created_by_email: Optional[str]
    note: Optional[str]


class TransferCreate(_Model):
    product_id: int = Field(..., ge=1)
    from_location_id: int = Field(..., ge=1)
    to_location_id: int = Field(..., ge=1)
    quantity: PositiveQuantity = Field(..., description="In the product's base unit.")
    lot_code: Optional[str] = Field(
        default=None, max_length=100, validation_alias=AliasChoices("lot_code", "lot_id"),
        description="Lot-tracked products: the lot to move; without one, unexpired lots move earliest-expiring first.",
    )
    note: Optional[str] = Field(default=None, max_length=500)
    occurred_at: Optional[MovementTime] = Field(
        default=None, description="Default now; 2000 or later, not the future. UTC unless an offset is given."
    )

    @field_validator("note", "lot_code")
    @classmethod
    def clean_text(cls, value):
        return _clean(value)

    @model_validator(mode="after")
    def different_locations(self):
        if self.from_location_id == self.to_location_id:
            raise ValueError("from_location_id and to_location_id must differ.")
        return self


class TransferOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    from_location_id: int
    to_location_id: int
    quantity: Decimal
    status: str
    lot_code: Optional[str]
    note: Optional[str]
    created_by: Optional[int]
    created_at: datetime


# ============================================================
# SUPPLIERS
# ============================================================

class SupplierCreate(_LocationFields):
    name: str = Field(..., min_length=1, max_length=200)
    location: Optional[str] = Field(default=None, max_length=200)
    lead_time: float = Field(..., ge=0, le=365)
    reliability: float = Field(..., ge=0, le=1)
    address: Optional[str] = Field(default=None, max_length=255)
    city: Optional[str] = Field(default=None, max_length=120)
    postal_code: Optional[str] = Field(default=None, max_length=20)
    country: Optional[str] = Field(default=None, max_length=2)
    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)

    @model_validator(mode="after")
    def coordinates_together(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude and longitude must be given together.")
        return self

    @field_validator("name", "location")
    @classmethod
    def clean_supplier_text(cls, value):
        return _clean(value)

    @field_validator("name")
    @classmethod
    def name_required(cls, value):
        if not value:
            raise ValueError("Supplier name is required.")
        return value


class SupplierUpdate(_LocationFields):
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    location: Optional[str] = Field(default=None, max_length=200)
    lead_time: Optional[float] = Field(default=None, ge=0, le=365)
    reliability: Optional[float] = Field(default=None, ge=0, le=1)
    address: Optional[str] = Field(default=None, max_length=255)
    city: Optional[str] = Field(default=None, max_length=120)
    postal_code: Optional[str] = Field(default=None, max_length=20)
    country: Optional[str] = Field(default=None, max_length=2)
    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)

    @field_validator("name", "location")
    @classmethod
    def clean_supplier_text(cls, value):
        return _clean(value)


class SupplierOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    location: Optional[str]
    lead_time: float
    reliability: float
    address: Optional[str] = None
    city: Optional[str] = None
    postal_code: Optional[str] = None
    country: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    geocode_source: Optional[str] = None
    geocoded_at: Optional[datetime] = None


class SupplierBulk(_Model):
    items: List[SupplierCreate] = Field(..., min_length=1, max_length=5000)
    update_existing: bool = True


# ============================================================
# PRODUCTS
# ============================================================

COUNTRY_OF_ORIGIN = "ISO 3166-1 alpha-2 country the goods are made in (e.g. CN). Used for duty (landed cost)."
HS_CODE = "Harmonized System code, 4 to 10 digits; dots and spaces are ignored (e.g. 8501.10). Used for duty."


class _TradeCodes(_Model):
    """Customs fields shared by products and supplier offers (3.6)."""

    @field_validator("country_of_origin", check_fields=False)
    @classmethod
    def origin_code(cls, value):
        return iso_countries.normalise(_clean(value), "country_of_origin")

    @field_validator("hs_code", check_fields=False)
    @classmethod
    def hs_digits(cls, value):
        return iso_countries.normalise_hs(value)


class _ProductCodes(_TradeCodes):
    @field_validator("price_currency", "cost_currency", check_fields=False)
    @classmethod
    def currency_code(cls, value):
        return _iso_currency(value)

    @field_validator("base_uom", check_fields=False)
    @classmethod
    def unit_code(cls, value):
        return _uom(value)

    @field_validator("product_type", mode="before", check_fields=False)
    @classmethod
    def type_code(cls, value):
        return value.strip().upper() if isinstance(value, str) else value


class ProductCreate(_ProductCodes):
    product_code: str = Field(..., min_length=1, max_length=100)
    name: str = Field(..., min_length=1, max_length=200)
    base_uom: Optional[str] = Field(default=None, max_length=10, description="Unit of measure; default EA.")
    inventory: Quantity = Field(default=Decimal(0), description=DEPRECATED_INVENTORY, json_schema_extra={"deprecated": True})
    daily_demand: Quantity
    price: Money = Field(..., description="Selling price per base unit.")
    price_currency: Optional[str] = Field(default=None, max_length=3, description="ISO 4217; default base currency.")
    unit_cost: Optional[Money] = Field(default=None, description="Standard cost per base unit (inventory value).")
    cost_currency: Optional[str] = Field(default=None, max_length=3, description="ISO 4217; default base currency.")
    supplier_id: Optional[int] = Field(default=None, ge=1)
    track_lots: bool = Field(default=False, description=TRACK_LOTS)
    shelf_life_days: Optional[int] = Field(default=None, ge=1, le=36500, description=SHELF_LIFE)
    product_type: ProductType = Field(default="RESALE", description=PRODUCT_TYPE)
    country_of_origin: Optional[str] = Field(default=None, max_length=2, description=COUNTRY_OF_ORIGIN)
    hs_code: Optional[str] = Field(default=None, max_length=20, description=HS_CODE)
    category: Optional[str] = Field(default=None, max_length=100, description=EMISSION_CATEGORY)
    weight_kg: Optional[UomWeight] = Field(default=None, description=WEIGHT_KG)

    @field_validator("product_code", "name")
    @classmethod
    def clean_text(cls, value):
        value = _clean(value)

        if not value:
            raise ValueError("Value is required.")

        return value

    @field_validator("category")
    @classmethod
    def clean_category(cls, value):
        return _clean(value)


class ProductUpdate(_ProductCodes):
    product_code: Optional[str] = Field(default=None, min_length=1, max_length=100)
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    base_uom: Optional[str] = Field(
        default=None, max_length=10, description="Refused (409) once the product has stock or demand history."
    )
    inventory: Optional[Quantity] = Field(
        default=None, description=DEPRECATED_INVENTORY, json_schema_extra={"deprecated": True}
    )
    daily_demand: Optional[Quantity] = None
    price: Optional[Money] = None
    price_currency: Optional[str] = Field(default=None, max_length=3)
    unit_cost: Optional[Money] = Field(default=None, description="null clears the standard cost.")
    cost_currency: Optional[str] = Field(default=None, max_length=3)
    supplier_id: Optional[int] = Field(default=None, ge=1)
    track_lots: Optional[bool] = Field(default=None, description=TRACK_LOTS)
    shelf_life_days: Optional[int] = Field(default=None, ge=1, le=36500, description=SHELF_LIFE + " null clears it.")
    product_type: Optional[ProductType] = Field(default=None, description=PRODUCT_TYPE)
    country_of_origin: Optional[str] = Field(default=None, max_length=2, description=COUNTRY_OF_ORIGIN + " null clears it.")
    hs_code: Optional[str] = Field(default=None, max_length=20, description=HS_CODE + " null clears it.")
    category: Optional[str] = Field(default=None, max_length=100, description=EMISSION_CATEGORY + " null clears it.")
    weight_kg: Optional[UomWeight] = Field(default=None, description=WEIGHT_KG + " null clears it.")

    @field_validator("product_code", "name")
    @classmethod
    def clean_text(cls, value):
        return _clean(value)

    @field_validator("category")
    @classmethod
    def clean_category(cls, value):
        return _clean(value)


class ProductOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_code: str
    name: str
    base_uom: str
    inventory: Decimal = Field(description=DEPRECATED_INVENTORY, json_schema_extra={"deprecated": True})
    daily_demand: Decimal
    price: Decimal
    price_currency: str
    unit_cost: Optional[Decimal]
    cost_currency: str
    supplier_id: Optional[int]
    track_lots: bool
    shelf_life_days: Optional[int]
    product_type: str = "RESALE"
    country_of_origin: Optional[str] = None
    hs_code: Optional[str] = None
    category: Optional[str] = None
    weight_kg: Optional[Decimal] = None


class ProductBulkItem(ProductCreate):
    """
    A product row from an import file. The supplier can be given by
    id or by name (names are matched case-insensitively).
    """

    supplier_name: Optional[str] = Field(default=None, max_length=200)

    @field_validator("supplier_name")
    @classmethod
    def clean_supplier(cls, value):
        return _clean(value)


class ProductBulk(_Model):
    items: List[ProductBulkItem] = Field(..., min_length=1, max_length=20000)
    update_existing: bool = True


class BulkResult(_Model):
    created: int
    updated: int
    errors: List[str] = []


# ============================================================
# SUPPLIER PRODUCTS (offers)
# ============================================================

SelectionRule = Literal["PREFERRED", "CHEAPEST", "FASTEST", "BEST_SCORE"]


def _currency(value: Optional[str]) -> Optional[str]:
    return _iso_currency(_clean(value))


class _OfferFields(_TradeCodes):
    @field_validator("currency", check_fields=False)
    @classmethod
    def currency_code(cls, value):
        return _currency(value)

    @field_validator("purchase_uom", check_fields=False)
    @classmethod
    def unit_code(cls, value):
        return _uom(value)

    @field_validator("supplier_sku", check_fields=False)
    @classmethod
    def clean_sku(cls, value):
        return _clean(value)

    @model_validator(mode="after")
    def validity_in_order(self):
        valid_from, valid_to = getattr(self, "valid_from", None), getattr(self, "valid_to", None)

        if valid_from and valid_to and valid_to < valid_from:
            raise ValueError("valid_to cannot be before valid_from.")

        return self


class SupplierProductTerms(_OfferFields):
    supplier_sku: Optional[str] = Field(default=None, max_length=100)
    purchase_uom: Optional[str] = Field(
        default=None, max_length=10, description="Unit the supplier sells in; defaults to the product's base unit."
    )
    uom_factor: Optional[UomFactor] = Field(
        default=None, description="Base units in one purchase unit (1 CS = 12 EA -> 12). Required if purchase_uom differs."
    )
    unit_cost: Optional[Money] = Field(default=None, description="Per PURCHASE unit, in `currency`. Omit if unknown.")
    currency: Optional[str] = Field(default=None, max_length=3, description="ISO 4217; defaults to the base currency.")
    lead_time_days: Optional[float] = Field(
        default=None, ge=0, le=365, description="Overrides the supplier's default lead time for this product."
    )
    moq: Optional[PositiveQuantity] = Field(default=None, description="Minimum order, in purchase units.")
    order_multiple: Optional[PositiveQuantity] = Field(
        default=None, description="Orders are rounded up to a multiple of this many purchase units."
    )
    valid_from: Optional[date] = Field(default=None, description="Empty: valid since always.")
    valid_to: Optional[date] = Field(default=None, description="Empty: no end date.")
    country_of_origin: Optional[str] = Field(
        default=None, max_length=2, description=COUNTRY_OF_ORIGIN + " Overrides the product's country."
    )
    hs_code: Optional[str] = Field(default=None, max_length=20, description=HS_CODE + " Overrides the product's code.")
    freight_per_unit: Optional[Money] = Field(
        default=None, description="Freight to the destination per PURCHASE unit, in `currency`. Omit if none / unknown."
    )
    insurance_percent: Optional[Annotated[Decimal, Field(ge=0, le=100, allow_inf_nan=False), AfterValidator(q4)]] = Field(
        default=None, description="Cargo insurance as a percentage of unit cost + freight (0-100)."
    )
    other_fees_per_unit: Optional[Money] = Field(
        default=None, description="Handling, brokerage and other fees per PURCHASE unit, in `currency`."
    )


class SupplierProductCreate(SupplierProductTerms):
    supplier_id: int = Field(..., ge=1)
    product_id: int = Field(..., ge=1)
    is_preferred: bool = Field(default=False, description="Makes this supplier the product's preferred supplier.")


class SupplierProductUpdate(SupplierProductTerms):
    """Omitted fields keep their value; null clears optional fields."""

    is_preferred: Optional[bool] = None


class SupplierProductOut(_Model):
    id: int
    supplier_id: int
    supplier_name: str
    product_id: int
    product_code: str
    product_name: str
    supplier_sku: Optional[str]
    base_uom: str
    purchase_uom: str
    uom_factor: Decimal
    unit_cost: Optional[Decimal]
    currency: str
    lead_time_days: Optional[float]
    effective_lead_time: float
    moq: Optional[Decimal]
    order_multiple: Optional[Decimal]
    is_preferred: bool
    valid_from: Optional[date]
    valid_to: Optional[date]
    is_active: bool
    updated_at: Optional[datetime]
    country_of_origin: Optional[str] = None
    hs_code: Optional[str] = None
    freight_per_unit: Optional[Decimal] = None
    insurance_percent: Optional[Decimal] = None
    other_fees_per_unit: Optional[Decimal] = None


class SupplierProductBulkItem(SupplierProductTerms):
    product_code: str = Field(..., min_length=1, max_length=100)
    supplier_name: str = Field(..., min_length=1, max_length=200)
    is_preferred: Optional[bool] = Field(
        default=None, description="true: make preferred. false on the preferred supplier: clear it. Omit: keep."
    )

    @field_validator("product_code", "supplier_name")
    @classmethod
    def clean_keys(cls, value):
        return _clean(value)


class SupplierProductBulk(_Model):
    items: List[SupplierProductBulkItem] = Field(..., min_length=1, max_length=50000)
    update_existing: bool = True


class CurrencyRateItem(_Model):
    """DEPRECATED (use /fx-rates): 1 unit of currency = rate_to_base base units."""

    currency: str = Field(..., min_length=3, max_length=3)
    rate_to_base: FxRateValue

    @field_validator("currency")
    @classmethod
    def currency_code(cls, value):
        return _currency(value)


class CurrencyRates(_Model):
    """DEPRECATED (use /fx-rates): records these rates to the base currency, effective today."""

    rates: List[CurrencyRateItem] = Field(default_factory=list, max_length=200)


class CurrencyRatesOut(_Model):
    base_currency: str
    rates: List[CurrencyRateItem]


# ============================================================
# FX RATES
# ============================================================

class FxRateItem(_Model):
    """1 from_currency = rate to_currency, from effective_date until the next rate."""

    from_currency: str = Field(..., min_length=3, max_length=3)
    to_currency: str = Field(..., min_length=3, max_length=3)
    rate: FxRateValue
    effective_date: date

    @field_validator("from_currency", "to_currency")
    @classmethod
    def currency_code(cls, value):
        return _currency(value)

    @model_validator(mode="after")
    def different_currencies(self):
        if self.from_currency == self.to_currency:
            raise ValueError("from_currency and to_currency must differ.")
        return self


class FxRateBulk(_Model):
    items: List[FxRateItem] = Field(..., min_length=1, max_length=20000)


class FxRateOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    scope: Literal["company", "global"]
    from_currency: str
    to_currency: str
    rate: Decimal
    effective_date: date


# ============================================================
# DEMAND HISTORY
# ============================================================

class DemandPoint(_Model):
    date: date
    quantity: Quantity = Field(..., description="In the product's base unit of measure.")


class DemandUpload(_Model):
    points: List[DemandPoint] = Field(..., min_length=1, max_length=3660)
    location_id: Optional[int] = Field(default=None, ge=1, description="Defaults to the company's default location.")
    update_daily_demand: bool = True


class DemandBulkItem(_Model):
    product_code: str = Field(..., min_length=1, max_length=100)
    location_code: Optional[str] = Field(default=None, max_length=50, description="Defaults to the default location.")
    date: date
    quantity: Quantity

    @field_validator("location_code")
    @classmethod
    def clean_location(cls, value):
        return _code(value)


class DemandBulk(_Model):
    items: List[DemandBulkItem] = Field(..., min_length=1, max_length=200000)
    update_daily_demand: bool = True


class DemandOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    date: date
    location_id: Optional[int]
    quantity: Decimal


# ============================================================
# PURCHASE ORDERS
# ============================================================

class PurchaseOrderCreate(_Model):
    product_id: int = Field(..., ge=1)
    supplier_id: Optional[int] = Field(default=None, ge=1)
    location_id: Optional[int] = Field(default=None, ge=1, description="Receiving location; defaults to the default location.")
    quantity: PositiveQuantity = Field(..., description="In the product's base unit of measure.")
    unit_cost: Optional[Money] = Field(
        default=None, description="Per base unit. Omit to take it from the supplier's active offer."
    )
    currency: Optional[str] = Field(default=None, max_length=3, description="Required with unit_cost.")
    order_date: Optional[date] = None
    expected_date: Optional[date] = None
    # 3.9: true creates a DRAFT (then submit / approve / send). False (default, as before 3.9) records an
    # order already placed: it is submitted at once and becomes SENT, or PENDING_APPROVAL when a rule applies.
    draft: bool = False

    @field_validator("currency")
    @classmethod
    def currency_code(cls, value):
        return _currency(value)

    @model_validator(mode="after")
    def dates_in_order(self):
        if self.order_date and self.expected_date and self.expected_date < self.order_date:
            raise ValueError("expected_date cannot be before order_date.")

        if (self.unit_cost is None) != (self.currency is None):
            raise ValueError("unit_cost and currency must be given together.")

        return self


class PurchaseOrderUpdate(_Model):
    # Kept from before 3.9: RECEIVED receives everything still open, CANCELLED cancels (workflow rules apply).
    status: Optional[Literal["RECEIVED", "CANCELLED"]] = None
    expected_date: Optional[date] = None
    # 3.9: drafts only.
    quantity: Optional[PositiveQuantity] = None
    unit_cost: Optional[Money] = None
    currency: Optional[str] = Field(default=None, max_length=3)
    lot_code: Optional[str] = Field(
        default=None, max_length=100, description="Receiving a lot-tracked product: the lot received (required)."
    )
    expiry_date: Optional[date] = Field(
        default=None, description="The received lot's expiry; default from the product's shelf life."
    )

    @field_validator("lot_code")
    @classmethod
    def clean_lot(cls, value):
        return _clean(value)

    @field_validator("currency")
    @classmethod
    def currency_code(cls, value):
        return _currency(value)


# ============================================================
# LOTS
# ============================================================

class LotCreate(_Model):
    """Register a lot ahead of its receipt (or to set its expiry before stock arrives)."""

    product_id: int = Field(..., ge=1)
    lot_code: str = Field(..., min_length=1, max_length=100)
    expiry_date: Optional[date] = Field(default=None, description="Default from the product's shelf life (from today).")
    supplier_id: Optional[int] = Field(default=None, ge=1)

    @field_validator("lot_code")
    @classmethod
    def clean_lot(cls, value):
        value = _clean(value)

        if not value:
            raise ValueError("lot_code is required.")

        return value


class LotUpdate(_Model):
    expiry_date: Optional[date] = Field(default=None, description="Correct the expiry date; null: does not expire.")
    supplier_id: Optional[int] = Field(default=None, ge=1)


class LotBalanceOut(_Model):
    location_id: int
    location_code: str
    on_hand: Decimal


class LotOut(_Model):
    id: int
    product_id: int
    product_code: str
    lot_code: str
    expiry_date: Optional[date]
    status: Literal["OK", "EXPIRED", "NO_EXPIRY"]
    days_to_expiry: Optional[int]
    received_at: Optional[datetime]
    supplier_id: Optional[int]
    on_hand: Decimal
    balances: List[LotBalanceOut]


class PurchaseOrderOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    supplier_id: Optional[int]
    location_id: Optional[int]
    quantity: Decimal
    unit_cost: Optional[Decimal]
    currency: Optional[str]
    order_date: date
    expected_date: date
    status: str
    received_at: Optional[datetime]
    created_at: datetime
    # 3.9 workflow
    quantity_received: Decimal = Decimal(0)
    confirmed_date: Optional[date] = None
    confirmed_quantity: Optional[Decimal] = None
    supplier_eta: Optional[date] = None
    arrival_date: Optional[date] = None
    proposed_date: Optional[date] = None
    proposed_quantity: Optional[Decimal] = None
    proposal_note: Optional[str] = None
    proposed_at: Optional[datetime] = None
    created_by: Optional[int] = None
    submitted_at: Optional[datetime] = None
    approval_required_role: Optional[str] = None
    approved_by: Optional[int] = None
    approved_at: Optional[datetime] = None
    sent_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None


# ============================================================
# ANALYTICS
# ============================================================

class ForecastRequest(_Model):
    historical_demand: List[float] = Field(
        ...,
        min_length=1,
        max_length=3650,
        validation_alias=AliasChoices("historical_demand", "historical_data"),
    )
    forecast_days: int = Field(
        default=7,
        ge=1,
        le=365,
        validation_alias=AliasChoices("forecast_days", "days"),
    )


ScenarioType = Literal[
    "baseline",
    "supplier_delay",
    "transport_delay",
    "supplier_failure",
    "demand_spike",
]


class ScenarioRequest(_Model):
    product_id: int = Field(..., ge=1)
    scenario_type: ScenarioType = "baseline"
    disruption_days: int = Field(default=0, ge=0, le=365)
    demand_multiplier: float = Field(default=1.0, gt=0, le=10)
    horizon_days: int = Field(default=30, ge=7, le=365)
    monte_carlo_runs: int = Field(default=200, ge=0, le=1000)
    replenish: bool = True
    location_id: Optional[int] = Field(default=None, ge=1, description="Omit for the whole network.")


class AlternativeSupplierRequest(_Model):
    product_id: int = Field(..., ge=1)
    max_lead_time: Optional[float] = Field(
        default=None,
        ge=0,
        le=365,
        validation_alias=AliasChoices("max_lead_time", "required_lead_time"),
    )
    min_reliability: Optional[float] = Field(
        default=None,
        ge=0,
        le=1,
        validation_alias=AliasChoices("min_reliability", "minimum_reliability"),
    )
    location_id: Optional[int] = Field(default=None, ge=1, description="Coverage at this location; omit for network.")


class AssistantRequest(_Model):
    query: str = Field(..., min_length=1, max_length=2000)


# ============================================================
# SETTINGS
# ============================================================

class SettingsOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    supplier_high_reliability: float
    supplier_medium_reliability: float
    supplier_high_lead_time: float
    supplier_medium_lead_time: float
    coverage_high_days: float
    coverage_medium_days: float
    stockout_buffer_days: float
    service_level: float
    review_period_days: float
    default_location_id: Optional[int] = None
    supplier_selection_rule: str = "PREFERRED"
    base_currency: str = "USD"
    concentration_high_share: float = 0.5
    concentration_medium_share: float = 0.3
    # Tariffs and landed cost (3.6)
    default_destination_country: Optional[str] = None
    duty_basis: str = "CIF"
    # AI analyst (2.x hosted LLM providers)
    ai_provider: Optional[str] = Field(default=None, description="NULL: the server's AI_PROVIDER.")
    ai_narration_enabled: bool = True
    ai_tool_calling_enabled: bool = True
    ai_server_provider: str = Field(default="none", description="AI_PROVIDER of this server (read-only).")
    ai_available_providers: List[str] = Field(
        default_factory=lambda: ["none"], description="Values ai_provider may take on this server (read-only).",
    )


class SettingsUpdate(_Model):
    supplier_high_reliability: Optional[float] = Field(default=None, ge=0, le=1)
    supplier_medium_reliability: Optional[float] = Field(default=None, ge=0, le=1)
    supplier_high_lead_time: Optional[float] = Field(default=None, ge=0, le=365)
    supplier_medium_lead_time: Optional[float] = Field(default=None, ge=0, le=365)
    coverage_high_days: Optional[float] = Field(default=None, ge=0, le=365)
    coverage_medium_days: Optional[float] = Field(default=None, ge=0, le=365)
    stockout_buffer_days: Optional[float] = Field(default=None, ge=0, le=60)
    service_level: Optional[float] = Field(default=None, ge=0.5, le=0.999)
    review_period_days: Optional[float] = Field(default=None, ge=1, le=90)
    default_location_id: Optional[int] = Field(default=None, ge=1)
    supplier_selection_rule: Optional[SelectionRule] = None
    base_currency: Optional[str] = Field(
        default=None, max_length=3,
        description="ISO 4217. Reports convert into it with /fx-rates; existing prices keep their own currency.",
    )
    concentration_high_share: Optional[float] = Field(default=None, gt=0, le=1)
    concentration_medium_share: Optional[float] = Field(default=None, gt=0, le=1)
    default_destination_country: Optional[str] = Field(
        default=None, max_length=2,
        description="ISO 3166-1 alpha-2 country goods are received in when the receiving location has none. "
                    "An empty string clears it.",
    )
    duty_basis: Optional[Literal["CIF", "FOB"]] = Field(
        default=None, description="Customs value duty is charged on: CIF (unit cost + freight + insurance) or FOB (unit cost).",
    )
    # "default" clears the override (back to the server's AI_PROVIDER).
    ai_provider: Optional[Literal["none", "ollama", "anthropic", "openai", "default"]] = Field(
        default=None, description="none, ollama, anthropic or openai (configured on this server), or default.",
    )
    ai_narration_enabled: Optional[bool] = None
    ai_tool_calling_enabled: Optional[bool] = None

    @field_validator("base_currency")
    @classmethod
    def currency_code(cls, value):
        return _currency(value)

    @field_validator("default_destination_country")
    @classmethod
    def destination_code(cls, value):
        return iso_countries.normalise(_clean(value), "default_destination_country")


# ============================================================
# AUDIT
# ============================================================

class AuditLogOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: Optional[int]
    action: str
    method: str
    path: str
    status_code: Optional[int]
    ip_address: Optional[str]
    created_at: datetime


# ============================================================
# BILLS OF MATERIALS
# ============================================================

def _scrap_below_one(value: Decimal) -> Decimal:
    if value >= 1:
        raise ValueError("scrap_rate must be below 1 (e.g. 0.02 for 2%).")

    return value


ScrapRate = Annotated[
    Decimal, Field(ge=0, lt=1, allow_inf_nan=False), AfterValidator(q4), AfterValidator(_scrap_below_one)
]

QUANTITY_PER = "Component base units per ONE base unit of the parent (before scrap)."
SCRAP_RATE = "Share lost in production, 0 to below 1: gross = quantity_per / (1 - scrap_rate)."


class _BomWindow(_Model):
    @model_validator(mode="after")
    def validity_in_order(self):
        if self.valid_from and self.valid_to and self.valid_to < self.valid_from:
            raise ValueError("valid_to cannot be before valid_from.")

        return self


class BomLineCreate(_BomWindow):
    parent_product_id: int = Field(..., ge=1, description="A FINISHED or COMPONENT product.")
    component_product_id: int = Field(..., ge=1)
    quantity_per: PositiveQuantity = Field(..., description=QUANTITY_PER)
    scrap_rate: ScrapRate = Field(default=Decimal(0), description=SCRAP_RATE)
    valid_from: Optional[date] = Field(default=None, description="Empty: valid since always.")
    valid_to: Optional[date] = Field(default=None, description="Empty: no end date.")

    @model_validator(mode="after")
    def not_itself(self):
        if self.parent_product_id == self.component_product_id:
            raise ValueError("A product cannot be a component of itself.")

        return self


class BomLineUpdate(_BomWindow):
    """Omitted fields keep their value; valid_from / valid_to null opens that end. Parent and component never change."""

    quantity_per: Optional[PositiveQuantity] = Field(default=None, description=QUANTITY_PER)
    scrap_rate: Optional[ScrapRate] = Field(default=None, description=SCRAP_RATE)
    valid_from: Optional[date] = None
    valid_to: Optional[date] = None


class BomLineOut(_Model):
    id: int
    parent_product_id: int
    parent_code: str
    parent_name: str
    component_product_id: int
    component_code: str
    component_name: str
    component_type: str
    component_uom: str
    quantity_per: Decimal
    scrap_rate: Decimal
    gross_quantity: Decimal
    valid_from: Optional[date]
    valid_to: Optional[date]
    is_active: bool
    updated_at: Optional[datetime]


class BomBulkItem(_BomWindow):
    parent_code: str = Field(..., min_length=1, max_length=100)
    component_code: str = Field(..., min_length=1, max_length=100)
    quantity_per: PositiveQuantity = Field(..., description=QUANTITY_PER)
    scrap_rate: Optional[ScrapRate] = Field(default=None, description=SCRAP_RATE + " Empty: 0.")
    valid_from: Optional[date] = None
    valid_to: Optional[date] = None

    @field_validator("parent_code", "component_code")
    @classmethod
    def clean_codes(cls, value):
        return _clean(value)


class BomBulk(_Model):
    items: List[BomBulkItem] = Field(..., min_length=1, max_length=50000)
    update_existing: bool = True


# ============================================================
# BILLING
# ============================================================

class PlanLimitsOut(_Model):
    """null = unlimited."""

    max_products: Optional[int] = None
    max_locations: Optional[int] = None
    max_users: Optional[int] = None
    ai_queries_per_month: Optional[int] = None
    integrations_allowed: Optional[bool] = None


class PlanOut(_Model):
    code: str
    name: str
    limits: PlanLimitsOut
    purchasable: Optional[bool] = None  # a price id is configured for the active provider


class BillingUsageOut(_Model):
    period: str  # YYYY-MM (UTC)
    products: int
    locations: int
    users: int
    ai_queries: int
    api_calls: int


class BillingOverviewOut(_Model):
    enabled: bool
    provider: str
    plan: PlanOut
    status: Literal["trialing", "active", "past_due", "paused", "canceled", "expired"]
    read_only: bool
    trial_ends_at: Optional[datetime] = None
    current_period_end: Optional[datetime] = None
    seats: Optional[int] = None
    has_billing_account: bool
    usage: BillingUsageOut
    plans: List[PlanOut]


class CheckoutRequest(_Model):
    plan_code: str = Field(..., min_length=1, max_length=30, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    seats: int = Field(default=1, ge=1, le=1000)

    @field_validator("plan_code")
    @classmethod
    def upper_code(cls, value: str) -> str:
        return value.upper()


class CheckoutOut(_Model):
    action: Literal["checkout", "plan_changed"]
    url: Optional[str] = None  # open in the browser (checkout); null when the plan was changed in place


class PortalOut(_Model):
    url: str


# ============================================================
# JOBS, RISK SNAPSHOTS AND ALERTS
# ============================================================

AlertType = Literal[
    "STOCKOUT_WITHIN_DAYS", "BELOW_REORDER_POINT", "PO_OVERDUE",
    "SUPPLIER_RELIABILITY_DROP", "FORECAST_SPIKE", "EXPIRY_RISK", "EXTERNAL_EVENT",
]
AlertChannel = Literal["NONE", "EMAIL", "SLACK", "TEAMS"]


class AlertRuleCreate(_Model):
    name: str = Field(..., min_length=1, max_length=100)
    type: AlertType
    threshold: Optional[float] = Field(
        default=None, ge=0, le=730,
        description="Per type: days of cover, days late, reliability floor (0-1), relative rise or look-ahead days.",
    )
    channel: AlertChannel = "NONE"
    recipients: Optional[List[str]] = Field(default=None, max_length=20, description="EMAIL only.")
    webhook_url: Optional[str] = Field(default=None, max_length=1000, description="SLACK / TEAMS incoming webhook.")
    digest: bool = Field(default=False, description="One daily message per destination instead of one per run.")
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = _clean(value)

        if not value:
            raise ValueError("name is required.")

        return value

    @field_validator("recipients")
    @classmethod
    def short_addresses(cls, value):
        if value is not None and any(len(str(v)) > 320 for v in value):
            raise ValueError("Email addresses are at most 320 characters.")

        return value


class AlertRuleUpdate(_Model):
    """The type cannot change (create a new rule). Omitted fields keep their value; webhook_url too."""

    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    threshold: Optional[float] = Field(default=None, ge=0, le=730)
    channel: Optional[AlertChannel] = None
    recipients: Optional[List[str]] = Field(default=None, max_length=20)
    webhook_url: Optional[str] = Field(default=None, max_length=1000)
    digest: Optional[bool] = None
    is_active: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: Optional[str]) -> Optional[str]:
        return _clean(value)

    @field_validator("recipients")
    @classmethod
    def short_addresses(cls, value):
        if value is not None and any(len(str(v)) > 320 for v in value):
            raise ValueError("Email addresses are at most 320 characters.")

        return value


class AlertRuleOut(_Model):
    id: int
    name: str
    type: str
    threshold: Optional[float] = None
    channel: str
    recipients: Optional[List[str]] = None
    webhook_url_masked: Optional[str] = None  # the full URL is a credential and is never returned
    digest: bool
    is_active: bool
    created_at: datetime
    updated_at: datetime
    open_alerts: int = 0


class AlertOut(_Model):
    id: int
    rule_id: int
    rule_name: Optional[str] = None
    type: str
    severity: Literal["INFO", "WARNING", "CRITICAL"]
    status: Literal["OPEN", "ACKNOWLEDGED", "RESOLVED"]
    message: str
    details: Optional[dict] = None
    product_id: Optional[int] = None
    product_code: Optional[str] = None
    location_id: Optional[int] = None
    location_code: Optional[str] = None
    supplier_id: Optional[int] = None
    supplier_name: Optional[str] = None
    created_at: datetime
    last_seen_at: datetime
    acknowledged_at: Optional[datetime] = None
    acknowledged_by: Optional[int] = None
    resolved_at: Optional[datetime] = None
    resolved_by: Optional[int] = None
    resolution: Optional[str] = None
    notified_at: Optional[datetime] = None


class RuleTestOut(_Model):
    status: Literal["SENT", "FAILED", "SKIPPED"]
    error: Optional[str] = None


class JobRunRequest(_Model):
    job: Literal["nightly"] = "nightly"


class JobRunOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    job: str
    run_key: str
    status: str
    trigger: str
    attempts: int
    started_at: datetime
    finished_at: Optional[datetime] = None
    counts: Optional[dict] = None
    error: Optional[str] = None


class BacktestRequest(_Model):
    product_id: int = Field(..., ge=1)
    location_id: Optional[int] = Field(default=None, ge=1)
    horizon: int = Field(default=7, ge=1, le=14, description="Days forecast per fold.")
    folds: int = Field(default=3, ge=1, le=6, description="Rolling origins (fewer if the history is short).")
    apply: bool = Field(default=False, description="Store the best model for the product (network series only).")


# ============================================================
# PUBLIC API KEYS AND WEBHOOKS (2.8)
# ============================================================

ApiKeyScope = Literal["read", "write", "admin"]
WebhookEvent = Literal["alert.created", "purchase_order.received", "risk.changed", "import.completed"]


class ApiKeyCreate(_Model):
    name: str = Field(min_length=1, max_length=100)
    scopes: List[ApiKeyScope] = Field(min_length=1, max_length=3)
    expires_in_days: int = Field(default=365, ge=1, le=730)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        cleaned = _clean(value)

        if not cleaned:
            raise ValueError("name is required.")

        return cleaned


class ApiKeyOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    prefix: str  # the public part: scdt_live_<prefix>_...
    scopes: List[str]
    status: Literal["ACTIVE", "REVOKED", "EXPIRED"]
    created_by: Optional[int] = None
    created_at: datetime
    last_used_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None


class ApiKeyCreated(ApiKeyOut):
    key: str  # shown once; only a hash is stored


class WebhookEndpointCreate(_Model):
    url: str = Field(min_length=1, max_length=1000)
    events: List[WebhookEvent] = Field(min_length=1, max_length=4)
    description: Optional[str] = Field(default=None, max_length=200)

    @field_validator("description")
    @classmethod
    def clean_description(cls, value: Optional[str]) -> Optional[str]:
        return _clean(value)


class WebhookEndpointUpdate(_Model):
    url: Optional[str] = Field(default=None, min_length=1, max_length=1000)
    events: Optional[List[WebhookEvent]] = Field(default=None, min_length=1, max_length=4)
    description: Optional[str] = Field(default=None, max_length=200)
    is_active: Optional[bool] = None

    @field_validator("description")
    @classmethod
    def clean_description(cls, value: Optional[str]) -> Optional[str]:
        return _clean(value)


class WebhookEndpointOut(_Model):
    id: int
    url: str
    description: Optional[str] = None
    events: List[str]
    is_active: bool
    consecutive_failures: int
    disabled_reason: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    secret_rotated_at: Optional[datetime] = None


class WebhookEndpointCreated(WebhookEndpointOut):
    secret: str  # shown once (and on rotation): verify X-SCDT-Signature with it


class WebhookDeliveryOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    delivery_id: str
    event: str
    event_id: str
    status: Literal["PENDING", "SUCCEEDED", "FAILED", "CANCELLED"]
    attempts: int
    payload_sha256: str
    payload_size: int
    next_attempt_at: Optional[datetime] = None
    last_attempt_at: Optional[datetime] = None
    last_status_code: Optional[int] = None
    last_error: Optional[str] = None
    created_at: datetime
    delivered_at: Optional[datetime] = None


# ============================================================
# INTEGRATIONS (2.9)
# ============================================================

class IntegrationCreate(_Model):
    type: str = Field(..., min_length=1, max_length=30, description="A connector type from GET /integration-types.")
    name: str = Field(..., min_length=1, max_length=100)
    settings: Optional[Dict[str, Any]] = Field(
        default=None,
        description="entities, mappings {entity: {our field: source field}}, locations (external ids to include), "
                    "sync_interval_minutes (0 = manual only), options (the connector's plain options).",
    )
    credentials: Optional[Dict[str, Optional[str]]] = Field(
        default=None, description="Write-only: encrypted at rest, never returned."
    )


class IntegrationUpdate(_Model):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    status: Optional[Literal["ACTIVE", "PAUSED"]] = None
    settings: Optional[Dict[str, Any]] = Field(default=None, description="Replaces the settings (changed mappings or options re-read everything).")


class IntegrationCredentialsUpdate(_Model):
    credentials: Dict[str, Optional[str]] = Field(
        ..., min_length=1, max_length=20,
        description="Fields to set; null or an empty text removes one; fields not named are kept. Never returned.",
    )


class SyncRunOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    integration_id: int
    status: Literal["RUNNING", "SUCCEEDED", "PARTIAL", "FAILED"]
    trigger: Literal["SCHEDULED", "MANUAL"]
    started_at: datetime
    finished_at: Optional[datetime] = None
    duration_ms: Optional[int] = None
    counts: Optional[Dict[str, Dict[str, int]]] = Field(
        default=None, description="Per entity: created, updated, unchanged, skipped, failed."
    )
    errors: Optional[List[Dict[str, Any]]] = Field(
        default=None, description="The first failures: {entity, external_id, message}."
    )
    errors_total: int = 0


class IntegrationOut(_Model):
    id: int
    type: str
    name: str
    status: Literal["ACTIVE", "PAUSED"]
    settings: Dict[str, Any]
    credential_fields_set: List[str] = Field(description="Which credential fields are set. Their values are never returned.")
    credentials_updated_at: Optional[datetime] = None
    last_sync_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    last_run: Optional[SyncRunOut] = None


class IntegrationFieldOut(_Model):
    name: str
    label: str
    description: str
    required: bool
    secret: bool


class IntegrationTypeOut(_Model):
    type: str
    label: str
    description: str
    available: bool
    unavailable_reason: str
    credential_fields: List[IntegrationFieldOut]
    option_fields: List[IntegrationFieldOut]
    entities: Dict[str, List[IntegrationFieldOut]] = Field(description="Entity -> the fields a mapping can point.")
    supports_push: bool


class IntegrationTestOut(_Model):
    ok: bool
    message: str
    details: Dict[str, Any] = {}


class IntegrationPushOut(_Model):
    """A purchase order sent to an ERP as a draft (feature 2.10)."""

    integration_id: int
    purchase_order_id: int
    external_id: str = Field(description="The ERP's id of the order line; the order is linked to it.")


# ============================================================
# SHOPIFY CONNECTOR (2.11)
# ============================================================

class ShopifyInstallOut(_Model):
    authorize_url: str  # send the browser here; Shopify returns it to /shopify/oauth/callback
    expires_in: int  # seconds the install link stays valid


# ============================================================
# SSO, MFA AND SCIM (3.1)
# ============================================================

IdpRole = Literal["VIEWER", "BUYER", "ADMIN"]  # BUYER: 3.9; never OWNER


class SsoConfigBase(_Model):
    name: Optional[str] = Field(None, max_length=100)
    issuer: Optional[str] = Field(None, max_length=500, description="OIDC issuer URL, or the SAML IdP entity id.")
    client_id: Optional[str] = Field(None, max_length=255)
    client_secret: Optional[str] = Field(None, max_length=2000, description="OIDC only; stored encrypted, never returned.")
    discovery_url: Optional[str] = Field(None, max_length=1000, description="Default: <issuer>/.well-known/openid-configuration.")
    idp_sso_url: Optional[str] = Field(None, max_length=1000, description="SAML: the IdP's HTTP-Redirect sign-in URL.")
    idp_certificates: Optional[List[Annotated[str, Field(max_length=20000)]]] = Field(None, max_length=5)
    metadata_xml: Optional[str] = Field(None, max_length=1_000_000, description="SAML IdP metadata (fills issuer, URL, certificates).")
    attribute_mapping: Optional[Dict[str, Optional[str]]] = Field(
        None, description='{"email": claim / attribute name}; SAML null = the NameID.'
    )
    default_role: Optional[IdpRole] = None
    jit_provisioning: Optional[bool] = None
    is_active: Optional[bool] = None


class SsoConfigCreate(SsoConfigBase):
    protocol: Literal["OIDC", "SAML"]
    name: str = Field(..., min_length=1, max_length=100)


class SsoConfigUpdate(SsoConfigBase):
    pass


class SsoConfigOut(_Model):
    id: int
    name: str
    protocol: str
    is_active: bool
    enforce_sso: bool
    issuer: str
    client_id: Optional[str] = None
    client_secret_set: bool
    discovery_url: Optional[str] = None
    idp_sso_url: Optional[str] = None
    idp_certificate_fingerprints: List[str] = Field(description="SHA-256 fingerprints of the configured IdP certificates.")
    attribute_mapping: Dict[str, Optional[str]]
    default_role: str
    jit_provisioning: bool
    created_at: datetime
    updated_at: datetime
    # What to enter at the identity provider.
    redirect_uri: Optional[str] = None
    sp_entity_id: Optional[str] = None
    acs_url: Optional[str] = None
    sp_metadata_url: Optional[str] = None
    start_url: str


class CompanyDomainCreate(_Model):
    domain: str = Field(..., min_length=3, max_length=253)


class CompanyDomainOut(_Model):
    id: int
    domain: str
    verified: bool
    verified_at: Optional[datetime] = None
    last_checked_at: Optional[datetime] = None
    created_at: datetime
    txt_record_name: str
    txt_record_value: str


class SsoEnforcementUpdate(_Model):
    enforce: bool


class SsoEnforcementOut(_Model):
    enforced: bool
    active_configs: int
    break_glass_owner_ids: List[int] = Field(description="Owners who may still sign in with password + MFA.")


class BreakGlassUpdate(_Model):
    enabled: bool


class BreakGlassOut(_Model):
    user_id: int
    sso_break_glass: bool
    mfa_enabled: bool


class ScimTokenCreate(_Model):
    name: str = Field(..., min_length=1, max_length=100)
    expires_in_days: Optional[int] = Field(365, ge=1, le=730)


class ScimTokenOut(_Model):
    id: int
    name: str
    prefix: str
    status: str
    created_by: Optional[int] = None
    created_at: datetime
    last_used_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None


class ScimTokenCreated(ScimTokenOut):
    token: str = Field(description="Shown once: paste it into the identity provider's SCIM settings.")
    scim_base_url: str


class ScimGroupOut(_Model):
    id: int
    display_name: str
    external_id: Optional[str] = None
    role: Optional[str] = None
    members: int


class ScimGroupRoleUpdate(_Model):
    role: Optional[IdpRole] = Field(None, description="VIEWER, ADMIN or null (no role from this group). Never OWNER.")


class SsoDiscoverRequest(_Model):
    email: str = Field(..., min_length=3, max_length=320)


class SsoDiscoverOut(_Model):
    sso: bool
    start_url: Optional[str] = None


class SsoExchangeRequest(_Model):
    code: str = Field(..., min_length=20, max_length=200)
    code_verifier: Optional[str] = Field(None, min_length=43, max_length=128)


class MfaPasswordRequest(_Model):
    password: str = Field(..., min_length=1, max_length=128)


class MfaEnrollOut(_Model):
    secret: str = Field(description="Base32 secret, shown once (for manual entry).")
    otpauth_uri: str = Field(description="Show as a QR code to the authenticator app.")


class MfaCodeRequest(_Model):
    code: str = Field(..., min_length=6, max_length=10)


class MfaRecoveryCodesOut(_Model):
    recovery_codes: List[str] = Field(description="Shown once; each works one time.")


class MfaSecondFactor(_Model):
    code: Optional[str] = Field(None, min_length=6, max_length=10)
    recovery_code: Optional[str] = Field(None, min_length=16, max_length=40)

    @model_validator(mode="after")
    def one_factor(self):
        if bool(self.code) == bool(self.recovery_code):
            raise ValueError("Send either code or recovery_code.")
        return self


class MfaDisableRequest(MfaSecondFactor):
    password: str = Field(..., min_length=1, max_length=128)


class MfaRegenerateRequest(_Model):
    password: str = Field(..., min_length=1, max_length=128)
    code: str = Field(..., min_length=6, max_length=10)


class MfaVerifyRequest(MfaSecondFactor):
    mfa_token: str = Field(..., min_length=10, max_length=2000)


class MfaStatusOut(_Model):
    enabled: bool
    pending: bool = Field(description="Enrolled but not yet activated with a first code.")
    recovery_codes_remaining: int
    sso_break_glass: bool


class MfaChallengeOut(_Model):
    mfa_required: bool = True
    mfa_token: str
    expires_in: int


# ============================================================
# PRIVACY (3.2): retention settings, account deletion
# ============================================================

class PrivacySettingsOut(_Model):
    model_config = ConfigDict(from_attributes=True, allow_inf_nan=False)

    audit_log_retention_days: Optional[int] = Field(None, description="NULL: keep forever.")
    demand_history_retention_days: Optional[int] = Field(None, description="NULL: keep forever.")
    alert_retention_days: Optional[int] = Field(None, description="Resolved alerts and the notification log. NULL: keep forever.")
    ip_mask_after_days: int = Field(description="Audit-log IPs masked (IPv4 /24, IPv6 /48) and user agents removed after this many days.")
    updated_at: Optional[datetime] = None
    region: Optional[str] = Field(None, description="The data region this company is hosted in.")
    minimums: Dict[str, int] = Field(default_factory=dict, description="Smallest retention allowed per field.")


class PrivacySettingsUpdate(_Model):
    """Only the fields sent change; send null to keep forever."""

    audit_log_retention_days: Optional[int] = Field(None, ge=1, le=3650)
    demand_history_retention_days: Optional[int] = Field(None, ge=1, le=3650)
    alert_retention_days: Optional[int] = Field(None, ge=1, le=3650)
    ip_mask_after_days: Optional[int] = Field(None, ge=1, le=365)


class AccountDeletionRequest(_Model):
    password: str = Field(..., min_length=1, max_length=128)
    code: Optional[str] = Field(None, min_length=6, max_length=10, description="TOTP code, when MFA is on.")
    recovery_code: Optional[str] = Field(None, min_length=16, max_length=40)
    confirmation: str = Field(..., min_length=1, max_length=250, description='Exactly "DELETE <company name>".')


class AccountDeletionOut(_Model):
    pending: bool
    requested_at: Optional[datetime] = None
    scheduled_for: Optional[datetime] = None
    grace_days: int
    backup_retention_days: int
    backups_expire_at: Optional[datetime] = None
    backup_note: str
    confirmation_phrase: Optional[str] = Field(None, description="What to type to confirm a deletion request.")

# ============================================================
# NETWORK MAP (3.4)
# ============================================================

class GeocodeRequest(_Model):
    kinds: List[Literal["supplier", "location"]] = Field(default_factory=lambda: ["supplier", "location"], min_length=1, max_length=2)
    supplier_ids: Optional[List[int]] = Field(default=None, max_length=100)
    location_ids: Optional[List[int]] = Field(default=None, max_length=100)
    limit: int = Field(default=10, ge=1, le=25, description="Provider lookups in this call (cache hits are free).")


class DisruptionRequest(_Model):
    node_type: Literal["supplier", "location"]
    node_id: int = Field(..., ge=1)
    days: int = Field(..., ge=1, le=365, description="The node is closed for this many days, starting today.")
    max_products: int = Field(default=200, ge=1, le=500, description="Products simulated (most exposed first).")
    monte_carlo_runs: int = Field(default=50, ge=0, le=200)


# ============================================================
# EXTERNAL RISK SIGNALS (3.5)
# ============================================================

class SignalSettingsUpdate(_Model):
    enabled: Optional[bool] = None
    external_risk_weight: Optional[float] = Field(default=None, ge=0, le=1, description="0 switches the external component off.")
    weather_radius_km: Optional[float] = Field(default=None, ge=0, le=2000)
    disaster_radius_km: Optional[float] = Field(default=None, ge=0, le=2000)
    alert_min_severity: Optional[Literal["INFO", "WARNING", "CRITICAL"]] = None
    news_feeds: Optional[List[str]] = Field(default=None, max_length=10, description="https RSS / Atom feed URLs (replaces the list).")

    @field_validator("news_feeds")
    @classmethod
    def valid_feeds(cls, value):
        from core import external_signals

        try:
            return external_signals.clean_feeds(value) if value is not None else None
        except ValueError as exc:
            raise ValueError(str(exc)) from None


# ============================================================
# TARIFFS AND LANDED COST (3.6)
# ============================================================

Percent = Annotated[Decimal, Field(ge=0, le=1000, allow_inf_nan=False), AfterValidator(q4)]


class _DutyRateFields(_Model):
    @field_validator("hs_code_prefix", check_fields=False)
    @classmethod
    def prefix_digits(cls, value):
        return iso_countries.normalise_hs_prefix(value)

    @field_validator("origin_country", "destination_country", check_fields=False)
    @classmethod
    def country_codes(cls, value, info):
        return iso_countries.normalise(_clean(value), info.field_name)

    @field_validator("note", check_fields=False)
    @classmethod
    def clean_note(cls, value):
        return _clean(value)

    @model_validator(mode="after")
    def consistent(self):
        start, end = getattr(self, "effective_from", None), getattr(self, "effective_to", None)

        if start and end and end < start:
            raise ValueError("effective_to cannot be before effective_from.")

        origin, destination = getattr(self, "origin_country", None), getattr(self, "destination_country", None)

        if origin and destination and origin == destination:
            raise ValueError("origin_country and destination_country must differ.")

        return self


class DutyRateCreate(_DutyRateFields):
    hs_code_prefix: str = Field(..., min_length=2, max_length=20, description="2 to 10 digits; the longest matching prefix wins.")
    origin_country: str = Field(..., min_length=2, max_length=2)
    destination_country: str = Field(..., min_length=2, max_length=2)
    rate_percent: Percent = Field(..., description="Duty in percent of the customs value, e.g. 7.5.")
    effective_from: Optional[date] = Field(default=None, description="Empty: in force since always.")
    effective_to: Optional[date] = Field(default=None, description="Empty: no end date.")
    note: Optional[str] = Field(default=None, max_length=200)

    @field_validator("hs_code_prefix", "origin_country", "destination_country", mode="after")
    @classmethod
    def present(cls, value):
        if not value:
            raise ValueError("Value is required.")

        return value


class DutyRateUpdate(_DutyRateFields):
    """Omitted fields keep their value; null clears effective_from / effective_to / note."""

    hs_code_prefix: Optional[str] = Field(default=None, max_length=20)
    origin_country: Optional[str] = Field(default=None, max_length=2)
    destination_country: Optional[str] = Field(default=None, max_length=2)
    rate_percent: Optional[Percent] = None
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None
    note: Optional[str] = Field(default=None, max_length=200)


class DutyRateOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    hs_code_prefix: str
    origin_country: str
    destination_country: str
    rate_percent: Decimal
    effective_from: Optional[date]
    effective_to: Optional[date]
    note: Optional[str]
    updated_at: Optional[datetime]


class DutyRateBulk(_Model):
    items: List[DutyRateCreate] = Field(..., min_length=1, max_length=50000)
    update_existing: bool = True


class LandedCostOut(_Model):
    """One supplier offer's landed cost per BASE unit, in the base currency."""

    offer_id: int
    product_id: int
    product_code: str
    product_name: str
    supplier_id: int
    supplier_name: str
    offer_currency: str
    purchase_uom: str
    uom_factor: Decimal
    on: date
    currency: str
    unit_cost: Optional[Decimal]
    freight: Optional[Decimal]
    insurance: Optional[Decimal]
    duty: Optional[Decimal]
    other_fees: Optional[Decimal]
    landed_cost: Optional[Decimal]
    customs_value: Optional[Decimal]
    duty_basis: str
    duty_rate_percent: Decimal
    duty_rule_id: Optional[int]
    fx_rate: Optional[Decimal]
    origin_country: Optional[str]
    destination_country: Optional[str]
    hs_code: Optional[str]
    cost_basis: str
    flags: List[str]


class TariffScenarioRequest(_Model):
    origin_country: str = Field(..., min_length=2, max_length=2, description="Country the goods come from, e.g. CN.")
    increase_percent_points: Optional[Annotated[Decimal, Field(ge=-1000, le=1000, allow_inf_nan=False), AfterValidator(q4)]] = Field(
        default=None, description="+25 adds 25 percentage points to the duty rate (10% becomes 35%). Give this or rate_multiplier.",
    )
    rate_multiplier: Optional[Annotated[Decimal, Field(ge=0, le=1000, allow_inf_nan=False), AfterValidator(q4)]] = Field(
        default=None, description="1.25 multiplies the duty rate by 1.25 (10% becomes 12.5%). Give this or increase_percent_points.",
    )
    effective_from: Optional[date] = Field(default=None, description="The change applies from this date; default today.")
    destination_country: Optional[str] = Field(default=None, max_length=2, description="Default: the receiving location's / company's country.")
    hs_code_prefix: Optional[str] = Field(default=None, max_length=20, description="Only goods whose HS code starts with this.")
    location_id: Optional[int] = Field(default=None, ge=1, description="Receiving location (its country is the destination).")
    limit: int = Field(default=200, ge=1, le=1000, description="Most SKU rows returned (largest annual impact first); totals cover all.")

    @field_validator("origin_country", "destination_country")
    @classmethod
    def country_codes(cls, value, info):
        return iso_countries.normalise(_clean(value), info.field_name)

    @field_validator("hs_code_prefix")
    @classmethod
    def prefix_digits(cls, value):
        return iso_countries.normalise_hs_prefix(value)

    @model_validator(mode="after")
    def one_change(self):
        if (self.increase_percent_points is None) == (self.rate_multiplier is None):
            raise ValueError("Give exactly one of increase_percent_points and rate_multiplier.")

        return self


class ScenarioAlternativeOut(_Model):
    offer_id: Optional[int]
    supplier_id: int
    supplier_name: str
    lead_time: float
    reliability: float
    origin_country: Optional[str]
    landed_before: Decimal
    landed_after: Decimal
    cheaper_after: bool
    newly_cheaper: bool
    saving_per_unit: Optional[Decimal]
    annual_saving: Optional[Decimal]


class ScenarioRowOut(_Model):
    product_id: int
    product_code: str
    product_name: str
    supplier_id: int
    supplier_name: str
    offer_id: Optional[int]
    origin_country: Optional[str]
    destination_country: Optional[str]
    hs_code: Optional[str]
    cost_basis: str
    daily_demand: Optional[Decimal]
    annual_demand: Decimal
    price: Optional[Decimal]
    landed_before: Decimal
    landed_after: Decimal
    delta_per_unit: Decimal
    delta_percent: Optional[float]
    duty_rate_before: Decimal
    duty_rate_after: Decimal
    margin_before: Optional[Decimal]
    margin_after: Optional[Decimal]
    margin_percent_before: Optional[float]
    margin_percent_after: Optional[float]
    annual_cost_before: Decimal
    annual_cost_after: Decimal
    annual_cost_delta: Decimal
    annual_margin_delta: Decimal
    flags: List[str]
    switch: Optional[ScenarioAlternativeOut]
    alternatives: List[ScenarioAlternativeOut]


class ScenarioSummaryOut(_Model):
    skus_considered: int
    skus_without_supplier: int
    skus_affected: int
    skus_incomplete: int
    skus_with_cheaper_alternative: int
    annual_cost_before: Decimal
    annual_cost_after: Decimal
    annual_cost_delta: Decimal
    annual_margin_delta: Decimal
    annual_margin_before: Decimal
    annual_margin_after: Decimal
    skus_without_price: int
    annual_saving_if_switched: Decimal


class TariffScenarioOut(_Model):
    origin_country: str
    origin_country_name: Optional[str]
    destination_country: Optional[str]
    effective_from: date
    mode: str
    increase_percent_points: Optional[Decimal]
    rate_multiplier: Optional[Decimal]
    hs_code_prefix: Optional[str]
    base_currency: str
    duty_basis: str
    summary: ScenarioSummaryOut
    rows: List[ScenarioRowOut]
    truncated: bool
    warnings: List[str]


# ============================================================
# ESG (3.7): emission factors, supplier lanes, emissions estimate
# ============================================================

EmissionKind = Literal["SPEND", "TRANSPORT"]
TransportMode = Literal["ROAD", "RAIL", "SEA", "AIR"]
FactorValue = Annotated[Decimal, Field(ge=0, le=Decimal(1_000_000), allow_inf_nan=False), AfterValidator(q_rate)]
DistanceKm = Annotated[Decimal, Field(gt=0, le=Decimal(100_000), allow_inf_nan=False), AfterValidator(q4)]


class _FactorFields(_Model):
    @field_validator("kind", "mode", mode="before", check_fields=False)
    @classmethod
    def upper_codes(cls, value):
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("category", "source", "notes", "unit", check_fields=False)
    @classmethod
    def clean_text(cls, value):
        return _clean(value)

    @field_validator("country", check_fields=False)
    @classmethod
    def country_code(cls, value):
        return iso_countries.normalise(_clean(value), "country")

    @field_validator("currency", check_fields=False)
    @classmethod
    def currency_code(cls, value):
        return _iso_currency(_clean(value))

    @model_validator(mode="after")
    def window(self):
        start, end = getattr(self, "valid_from", None), getattr(self, "valid_to", None)

        if start and end and end < start:
            raise ValueError("valid_to cannot be before valid_from.")

        return self


class EmissionFactorCreate(_FactorFields):
    kind: EmissionKind
    category: Optional[str] = Field(default=None, max_length=100, description="SPEND: the product category it applies to.")
    mode: Optional[TransportMode] = Field(default=None, description="TRANSPORT: road, rail, sea or air.")
    country: Optional[str] = Field(default=None, max_length=2, description="Empty: any supplier country.")
    unit: Optional[str] = Field(
        default=None, max_length=40,
        description="kgCO2e/<currency> (spend) or kgCO2e/tkm (transport); gCO2e is converted. Default: the standard unit.",
    )
    currency: Optional[str] = Field(default=None, max_length=3, description="SPEND: the currency the factor is per unit of.")
    factor_year: Optional[int] = Field(default=None, ge=1900, le=2100, description="SPEND: the price year of the currency.")
    value: FactorValue
    source: Optional[str] = Field(default=None, max_length=200, description="Where the factor comes from, e.g. 'Customer licensed: <name>'.")
    notes: Optional[str] = Field(default=None, max_length=500)
    valid_from: Optional[date] = None
    valid_to: Optional[date] = None


class EmissionFactorUpdate(_FactorFields):
    """Omitted fields keep their value; null clears the optional ones."""

    kind: Optional[EmissionKind] = None
    category: Optional[str] = Field(default=None, max_length=100)
    mode: Optional[TransportMode] = None
    country: Optional[str] = Field(default=None, max_length=2)
    unit: Optional[str] = Field(default=None, max_length=40)
    currency: Optional[str] = Field(default=None, max_length=3)
    factor_year: Optional[int] = Field(default=None, ge=1900, le=2100)
    value: Optional[FactorValue] = None
    source: Optional[str] = Field(default=None, max_length=200)
    notes: Optional[str] = Field(default=None, max_length=500)
    valid_from: Optional[date] = None
    valid_to: Optional[date] = None


class EmissionFactorOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: str
    category: Optional[str]
    mode: Optional[str]
    country: Optional[str]
    unit: str
    currency: Optional[str]
    factor_year: Optional[int]
    value: Decimal
    source: Optional[str]
    notes: Optional[str]
    valid_from: Optional[date]
    valid_to: Optional[date]
    updated_at: Optional[datetime]


class EmissionFactorBulk(_Model):
    items: List[EmissionFactorCreate] = Field(..., min_length=1, max_length=50000)
    update_existing: bool = True


class _LaneFields(_Model):
    @field_validator("mode", mode="before", check_fields=False)
    @classmethod
    def upper_mode(cls, value):
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("notes", "supplier_name", "location_code", check_fields=False)
    @classmethod
    def clean_text(cls, value):
        return _clean(value)


class SupplierLaneCreate(_LaneFields):
    supplier_id: int = Field(..., ge=1)
    location_id: int = Field(..., ge=1, description="Receiving location.")
    mode: TransportMode
    distance_km: Optional[DistanceKm] = Field(
        default=None, description="Empty: great-circle distance between the coordinates x the detour factor."
    )
    notes: Optional[str] = Field(default=None, max_length=500)


class SupplierLaneUpdate(_LaneFields):
    mode: Optional[TransportMode] = None
    distance_km: Optional[DistanceKm] = Field(default=None, description="null: back to the computed distance.")
    notes: Optional[str] = Field(default=None, max_length=500)


class SupplierLaneOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    supplier_id: int
    location_id: int
    mode: str
    distance_km: Optional[Decimal]
    notes: Optional[str]
    updated_at: Optional[datetime]


class SupplierLaneBulkItem(_LaneFields):
    supplier_id: Optional[int] = Field(default=None, ge=1)
    supplier_name: Optional[str] = Field(default=None, max_length=200)
    location_id: Optional[int] = Field(default=None, ge=1)
    location_code: Optional[str] = Field(default=None, max_length=50)
    mode: TransportMode
    distance_km: Optional[DistanceKm] = None
    notes: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def referenced(self):
        if self.supplier_id is None and not self.supplier_name:
            raise ValueError("Give supplier_id or supplier_name.")

        if self.location_id is None and not self.location_code:
            raise ValueError("Give location_id or location_code.")

        return self


class SupplierLaneBulk(_Model):
    items: List[SupplierLaneBulkItem] = Field(..., min_length=1, max_length=50000)
    update_existing: bool = True


class EmissionRowOut(_Model):
    key: str
    id: Optional[int]
    code: Optional[str]
    name: str
    quantity: Decimal
    order_lines: int
    spend: Optional[Decimal]
    spend_based_tco2e: Decimal
    transport_tco2e: Decimal
    total_tco2e: Decimal
    share_percent: Optional[Decimal]
    coverage_spend_percent: Optional[Decimal]
    coverage_transport_percent: Optional[Decimal]
    flags: List[str]
    estimate: bool = True


class EmissionTotalsOut(_Model):
    spend: Optional[Decimal]
    spend_based_tco2e: Decimal
    transport_tco2e: Decimal
    total_tco2e: Decimal
    coverage_spend_percent: Optional[Decimal]
    coverage_transport_percent: Optional[Decimal]
    estimate: bool = True


class EmissionGapOut(_Model):
    flag: str
    description: str
    order_groups: int
    spend: Optional[Decimal]


class EmissionEstimateOut(_Model):
    estimate: bool = True
    method: Dict[str, Any]
    from_date: date
    to_date: date
    period: str
    group_by: str
    base_currency: str
    detour_factor: Decimal
    factors_defined: int
    orders_considered: int
    truncated: bool
    totals: EmissionTotalsOut
    data_gaps: List[EmissionGapOut]
    rows_total: int
    rows: List[EmissionRowOut]
    trend: List[EmissionRowOut]


class SwitchOptionOut(_Model):
    offer_id: Optional[int]
    supplier_id: int
    supplier_name: str
    supplier_country: Optional[str]
    is_current: bool
    lead_time_days: float
    landed_cost: Optional[Decimal]
    transport_mode: Optional[str]
    distance_km: Optional[Decimal]
    spend_based_kgco2e_per_unit: Optional[Decimal]
    transport_kgco2e_per_unit: Optional[Decimal]
    total_kgco2e_per_unit: Optional[Decimal]
    delta_landed_cost: Optional[Decimal]
    delta_kgco2e_per_unit: Optional[Decimal]
    cost_per_tco2e_avoided: Optional[Decimal]
    verdict: str
    verdict_text: str
    flags: List[str]
    estimate: bool = True


class SwitchOptionsOut(_Model):
    estimate: bool = True
    method: Dict[str, Any]
    product_id: int
    product_code: str
    product_name: str
    location_id: int
    on: date
    base_currency: str
    detour_factor: Decimal
    per: str
    unit: str
    options: List[SwitchOptionOut]


# ============================================================
# ROI DASHBOARD (3.8)
# ============================================================

class RoiSettings(_Model):
    monthly_email: bool  # email the monthly ROI summary PDF to the OWNER / ADMIN users


# ============================================================
# PURCHASE ORDER WORKFLOW AND SUPPLIER PORTAL (3.9)
# ============================================================

class PoNoteIn(_Model):
    note: Optional[str] = Field(default=None, max_length=1000)


class PoReceiveIn(_Model):
    quantity: Optional[PositiveQuantity] = Field(default=None, description="Default: everything still open.")
    lot_code: Optional[str] = Field(default=None, max_length=100, description="Lot-tracked products: required.")
    expiry_date: Optional[date] = None
    note: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("lot_code")
    @classmethod
    def clean_lot(cls, value):
        return _clean(value)


class PoConfirmIn(_Model):
    confirmed_date: date
    confirmed_quantity: Optional[PositiveQuantity] = Field(
        default=None, description="Must equal the ordered quantity; a different quantity is a proposal."
    )
    note: Optional[str] = Field(default=None, max_length=1000)


class PoProposeIn(_Model):
    proposed_date: Optional[date] = None
    proposed_quantity: Optional[PositiveQuantity] = None
    note: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def something(self):
        if self.proposed_date is None and self.proposed_quantity is None:
            raise ValueError("Propose a date, a quantity or both.")

        return self


class PoEtaIn(_Model):
    eta: date
    note: Optional[str] = Field(default=None, max_length=1000)


class PoEventOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    action: str
    from_status: Optional[str]
    to_status: str
    actor_type: str
    actor_user_id: Optional[int]
    actor_contact_id: Optional[int]
    note: Optional[str]
    data: Optional[Dict[str, Any]]
    created_at: datetime


class PoSendOut(_Model):
    order: PurchaseOrderOut
    emailed: int
    warnings: List[str] = []


class PoApprovalRuleIn(_Model):
    min_amount: Money = Field(..., description="In the company's base currency.")
    required_role: Literal["ADMIN", "OWNER"]
    is_active: bool = True


class PoApprovalRuleUpdate(_Model):
    min_amount: Optional[Money] = None
    required_role: Optional[Literal["ADMIN", "OWNER"]] = None
    is_active: Optional[bool] = None


class PoApprovalRuleOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    min_amount: Decimal
    required_role: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class PoApprovalSettings(_Model):
    segregation_of_duties: bool


class FromRecommendationsIn(_Model):
    product_ids: Optional[List[int]] = Field(default=None, max_length=500)
    location_id: Optional[int] = Field(default=None, ge=1)

    @field_validator("product_ids")
    @classmethod
    def positive_ids(cls, value):
        if value is not None and any(v < 1 for v in value):
            raise ValueError("product_ids must be positive.")

        return value


class FromRecommendationsSkip(_Model):
    product_id: int
    location_id: Optional[int]
    reason: str
    purchase_order_id: Optional[int] = None


class FromRecommendationsOut(_Model):
    created: List[PurchaseOrderOut]
    skipped: List[FromRecommendationsSkip]


class SupplierContactInvite(_Model):
    supplier_id: int = Field(..., ge=1)
    email: EmailStr
    name: Optional[str] = Field(default=None, max_length=200)


class SupplierContactUpdate(_Model):
    name: Optional[str] = Field(default=None, max_length=200)
    is_active: Optional[bool] = None


class SupplierContactOut(_Model):
    model_config = ConfigDict(from_attributes=True)

    id: int
    supplier_id: int
    email: str
    name: Optional[str]
    is_active: bool
    invited_at: Optional[datetime]
    invite_expires_at: Optional[datetime]
    accepted_at: Optional[datetime]
    last_login_at: Optional[datetime]
    locked_until: Optional[datetime]
    deactivated_at: Optional[datetime]
    created_at: datetime


class SupplierContactInviteOut(_Model):
    contact: SupplierContactOut
    email_sent: bool
    warning: Optional[str] = None


class PortalLoginIn(_Model):
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)
    account_id: Optional[int] = Field(default=None, ge=1, description="When one password opens several accounts.")


class PortalAcceptIn(_Model):
    token: str = Field(..., min_length=20, max_length=200)
    password: str = Field(..., max_length=128)


class PortalRefreshIn(_Model):
    refresh_token: str = Field(..., min_length=10, max_length=2000)


class PortalContactOut(_Model):
    """The signed-in supplier contact: their own account, their supplier and customer (names only)."""

    id: int
    email: str
    name: Optional[str]
    supplier_id: int
    supplier_name: str
    company_name: str


class PortalTokenOut(_Model):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"  # noqa: S105 - OAuth2 token type name, not a secret
    expires_in: int
    contact: PortalContactOut


class PortalOrderOut(_Model):
    """A purchase order as its supplier sees it: no internal notes, approvals, people or stock."""

    id: int
    status: str
    product_code: str
    product_name: str
    supplier_sku: Optional[str] = None
    unit: str
    quantity: Decimal
    quantity_received: Decimal
    unit_cost: Optional[Decimal]
    currency: Optional[str]
    order_date: date
    expected_date: date
    sent_at: Optional[datetime]
    confirmed_date: Optional[date]
    confirmed_quantity: Optional[Decimal]
    supplier_eta: Optional[date]
    proposed_date: Optional[date]
    proposed_quantity: Optional[Decimal]
    proposal_note: Optional[str]
    received_at: Optional[datetime]
    delivery_location: Optional[str]
    delivery_city: Optional[str] = None
    delivery_country: Optional[str] = None
