"""
Database models for Supply Chain Digital Twin.

Every business table carries company_id. All reads and writes
must filter by the authenticated user's company.

Defence in depth: tables that reference locations or products use
COMPOSITE foreign keys (company_id, x_id) -> x(company_id, id), so
the database itself rejects a row that points at another company's
location or product, even if application code has a bug.

The one exception is fx_rates: rows with company_id NULL are global
rates loaded by the operator (scripts/load_fx_rates.py), readable by
every company and writable by none of them.

job_runs is the other: company_id NULL marks the worker's global sweep
over all companies (a system row, never shown to a company).

Money and quantities are NUMERIC (exact) and come back as Decimal.
Days, ratios, scores and coordinates stay Float.
"""

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import declarative_base

from database.region import deployment_region
from database.session import utcnow


Base = declarative_base()


def external_key(table: str):
    """
    Rows synced from an ERP (2.9, migration 0015) carry the system they came
    from (source, e.g. "csv:3") and its id (external_id): unique per company
    and source where set. Rows entered by hand have both NULL.
    """

    return (
        Index(
            f"uq_{table}_company_source_external", "company_id", "source", "external_id", unique=True,
            postgresql_where=text("external_id IS NOT NULL"), sqlite_where=text("external_id IS NOT NULL"),
        ),
        CheckConstraint("(external_id IS NULL) = (source IS NULL)", name=f"ck_{table}_external"),
    )


# BUYER (3.9): creates, submits, sends and receives purchase orders; reads everything; nothing else.
ROLES = ("OWNER", "ADMIN", "BUYER", "VIEWER")

# Purchase order lifecycle (3.9, migration 0024; transitions in core/po_workflow.py). Before 3.9: OPEN /
# RECEIVED / CANCELLED; 0024 turned OPEN into SENT. ERP connectors still speak OPEN / RECEIVED / CANCELLED
# (PO_ERP_STATUSES); the sync maps OPEN to SENT.
PO_STATUSES = (
    "DRAFT", "PENDING_APPROVAL", "APPROVED", "SENT", "CONFIRMED", "PARTIALLY_RECEIVED", "RECEIVED", "CANCELLED",
)
# On order: goods still to arrive (their open quantity counts in inventory position, simulation, network).
PO_INBOUND_STATUSES = ("APPROVED", "SENT", "CONFIRMED", "PARTIALLY_RECEIVED")
# Placed with the supplier (ROI, emissions, lanes): DRAFT / PENDING_APPROVAL / CANCELLED are not.
PO_PLACED_STATUSES = PO_INBOUND_STATUSES + ("RECEIVED",)
PO_ERP_STATUSES = ("OPEN", "RECEIVED", "CANCELLED")

LOCATION_TYPES = ("WAREHOUSE", "DC", "STORE", "FACTORY")

SUPPLIER_SELECTION_RULES = ("PREFERRED", "CHEAPEST", "FASTEST", "BEST_SCORE")

TRANSACTION_TYPES = ("RECEIPT", "SHIPMENT", "ADJUSTMENT", "TRANSFER_OUT", "TRANSFER_IN", "COUNT")

ADJUSTMENT_REASONS = (
    "DAMAGE", "LOSS", "THEFT", "FOUND", "CORRECTION", "RETURN", "SAMPLE", "EXPIRY", "OPENING", "OTHER",
)

# RAW material, COMPONENT (bought part or sub-assembly), FINISHED good, RESALE
# (bought and sold as is: every product before 2.6). Only FINISHED and
# COMPONENT products may have a bill of materials.
PRODUCT_TYPES = ("RAW", "COMPONENT", "FINISHED", "RESALE")

# Exact column types.
Money = Numeric(18, 4)
Quantity = Numeric(18, 4)
UomFactor = Numeric(18, 6)
FxRateValue = Numeric(20, 10)
DutyRatePercent = Numeric(9, 4)  # duty and insurance rates in percent (3.6)
EmissionValue = Numeric(20, 10)  # emission factors: kgCO2e per currency unit or per tonne-km (3.7)

DUTY_BASES = ("CIF", "FOB")


# ============================================================
# COMPANY / TENANT
# ============================================================

class Company(Base):
    __tablename__ = "companies"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False, unique=True, index=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    # Privacy (3.2, migration 0018). region: the data-residency region the company
    # lives in (DEPLOYMENT_REGION of the stack it registered with); a stack never
    # serves another region's company. Account deletion: requested by the OWNER,
    # hard-deleted by the worker once deletion_scheduled_for has passed; until then
    # the company is locked (owner only, read + cancel). See core/privacy.py.
    region = Column(String(16), nullable=False, default=deployment_region)
    deletion_requested_at = Column(DateTime, nullable=True)
    deletion_scheduled_for = Column(DateTime, nullable=True)

    __table_args__ = (
        Index("ix_companies_deletion_scheduled_for", "deletion_scheduled_for"),
    )


# ============================================================
# COMPANY SETTINGS (risk thresholds and inventory policy)
# ============================================================

class CompanySettings(Base):
    __tablename__ = "company_settings"

    company_id = Column(
        Integer,
        ForeignKey("companies.id", ondelete="CASCADE"),
        primary_key=True,
    )

    # Supplier risk: HIGH below/above the first pair,
    # MEDIUM below/above the second pair.
    supplier_high_reliability = Column(Float, nullable=False, default=0.90)
    supplier_medium_reliability = Column(Float, nullable=False, default=0.94)
    supplier_high_lead_time = Column(Float, nullable=False, default=8)
    supplier_medium_lead_time = Column(Float, nullable=False, default=6)

    # Inventory coverage (days of stock)
    coverage_high_days = Column(Float, nullable=False, default=5)
    coverage_medium_days = Column(Float, nullable=False, default=10)

    # Stockout: MEDIUM when coverage < lead time + buffer
    stockout_buffer_days = Column(Float, nullable=False, default=2)

    # Inventory policy
    service_level = Column(Float, nullable=False, default=0.95)
    review_period_days = Column(Float, nullable=False, default=7)

    # Where stock, orders and demand go when no location is given
    # (legacy API writes, single-location companies).
    default_location_id = Column(Integer, nullable=True)

    # Sourcing: how replenishment picks among a product's supplier offers,
    # the currency costs are compared in, and supplier concentration limits
    # (share of spend or SKUs on one supplier).
    supplier_selection_rule = Column(String(20), nullable=False, default="PREFERRED")
    base_currency = Column(String(3), nullable=False, default="USD")
    concentration_high_share = Column(Float, nullable=False, default=0.50)
    concentration_medium_share = Column(Float, nullable=False, default=0.30)

    # AI analyst (migration 0012): provider override (NULL = the server's
    # AI_PROVIDER), LLM narration on/off, and LLM tool calling on/off.
    ai_provider = Column(String(20), nullable=True)
    ai_narration_enabled = Column(Boolean, nullable=False, default=True)
    ai_tool_calling_enabled = Column(Boolean, nullable=False, default=True)

    # Tariffs and landed cost (3.6, migration 0021): the country goods are received in when no
    # receiving location says otherwise, and the customs value duty is charged on (CIF: unit
    # cost + freight + insurance; FOB: unit cost only). See core/landed_cost.py.
    default_destination_country = Column(String(2), nullable=True)
    duty_basis = Column(String(3), nullable=False, default="CIF", server_default=text("'CIF'"))

    # ROI dashboard (3.8, migration 0023): email the monthly ROI summary PDF to the OWNER / ADMIN users (opt-out).
    roi_email_enabled = Column(Boolean, nullable=False, default=True, server_default=text("true"))

    # PO approvals (3.9, migration 0024): an order that needs approval (po_approval_rules) cannot be
    # approved by the user who created it (segregation of duties; the OWNER can switch it off).
    po_approval_segregation = Column(Boolean, nullable=False, default=True, server_default=text("true"))

    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        CheckConstraint("duty_basis IN ('CIF', 'FOB')", name="ck_settings_duty_basis"),
        ForeignKeyConstraint(
            ["company_id", "default_location_id"],
            ["locations.company_id", "locations.id"],
            name="fk_company_settings_default_location",
        ),
        CheckConstraint(
            "supplier_selection_rule IN ('PREFERRED', 'CHEAPEST', 'FASTEST', 'BEST_SCORE')",
            name="ck_settings_selection_rule",
        ),
        CheckConstraint(
            "ai_provider IS NULL OR ai_provider IN ('none', 'ollama', 'anthropic', 'openai')",
            name="ck_settings_ai_provider",
        ),
    )


# ============================================================
# USER
# ============================================================

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)

    company_id = Column(
        Integer,
        ForeignKey("companies.id"),
        nullable=False,
        index=True,
    )

    # Login is by email, so it must be globally unique.
    email = Column(String(320), nullable=False, unique=True, index=True)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(20), nullable=False, default="VIEWER")
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    last_login_at = Column(DateTime, nullable=True)

    # MFA, SSO and SCIM (3.1, migration 0017; see core/mfa.py, core/sso.py, core/scim.py).
    # The TOTP secret is a Fernet token (SSO_ENCRYPTION_KEY), set at enrolment; MFA is on
    # once mfa_enabled_at is set. mfa_last_used_step is the newest accepted TOTP time step
    # (a code is never accepted twice). Recovery codes: comma-separated SHA-256 hex digests
    # of 80-bit random codes, each removed when used. Never returned, never backed up.
    mfa_secret_encrypted = Column(Text, nullable=True)
    mfa_enabled_at = Column(DateTime, nullable=True)
    mfa_last_used_step = Column(BigInteger, nullable=True)
    mfa_recovery_code_hashes = Column(Text, nullable=True)
    # An OWNER allowed to sign in with password + MFA while SSO is enforced.
    sso_break_glass = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    # The identity provider's id for this user (SCIM externalId).
    scim_external_id = Column(String(255), nullable=True)

    # Session security (3.12, migration 0026; see security/auth_service.py). token_version is in every token and
    # bumped when all sessions are revoked, which ends every token issued before. failed_login_count / locked_until:
    # consecutive wrong passwords and the growing delay after 5 of them.
    token_version = Column(Integer, nullable=False, default=0, server_default=text("0"))
    failed_login_count = Column(Integer, nullable=False, default=0, server_default=text("0"))
    locked_until = Column(DateTime, nullable=True)

    # Email verification (3.12, migration 0027; see core/email_verification.py). Verified at creation by default
    # (SSO / SCIM / invited users, scripts): only a self-registered owner starts with NULL, and cannot sign in until
    # the emailed link is used. Only the SHA-256 of the one-time token is stored; sent_at is its age (expiry, cooldown).
    email_verified_at = Column(DateTime, nullable=True, default=utcnow)
    email_verification_token_hash = Column(String(64), nullable=True)
    email_verification_sent_at = Column(DateTime, nullable=True)

    # Password reset by email (3.12, migration 0028; see core/password_reset.py): only the SHA-256 of the one-time
    # token is stored, sent_at is its age. terms_*: the Terms and Privacy Policy accepted at self sign-up.
    password_reset_token_hash = Column(String(64), nullable=True)
    password_reset_sent_at = Column(DateTime, nullable=True)
    terms_accepted_at = Column(DateTime, nullable=True)
    terms_version = Column(String(20), nullable=True)

    __table_args__ = (
        # Target of the SCIM group members' composite tenant key.
        UniqueConstraint("company_id", "id", name="uq_users_company_id"),
        CheckConstraint("token_version >= 0", name="ck_users_token_version"),
        CheckConstraint("failed_login_count >= 0", name="ck_users_failed_login_count"),
        Index("uq_users_email_verification_token", "email_verification_token_hash", unique=True),
        Index("uq_users_password_reset_token", "password_reset_token_hash", unique=True),
    )

    @property
    def email_verified(self) -> bool:
        return self.email_verified_at is not None

    @property
    def mfa_enabled(self) -> bool:
        return self.mfa_enabled_at is not None


# ============================================================
# REFRESH TOKENS (server-side record allows revocation)
# ============================================================

class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id = Column(Integer, primary_key=True)

    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    jti = Column(String(64), nullable=False, unique=True, index=True)
    expires_at = Column(DateTime, nullable=False)
    revoked_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)


# ============================================================
# SUPPLIER
# ============================================================

class Supplier(Base):
    __tablename__ = "suppliers"

    id = Column(Integer, primary_key=True, index=True)

    company_id = Column(
        Integer,
        ForeignKey("companies.id"),
        nullable=False,
        index=True,
    )

    name = Column(String(200), nullable=False)
    location = Column(String(200), nullable=True)
    lead_time = Column(Float, nullable=False)
    reliability = Column(Float, nullable=False)

    # The ERP this supplier is synced from (integrations, 2.9); NULL: entered by hand.
    external_id = Column(String(200), nullable=True)
    source = Column(String(50), nullable=True)

    # Address and map position (3.4, migration 0019); all optional. latitude / longitude are entered by
    # hand ("manual") or set by the geocoder (geocode_source = its name, core/geocoding.py).
    address = Column(String(255), nullable=True)
    city = Column(String(120), nullable=True)
    postal_code = Column(String(20), nullable=True)
    country = Column(String(2), nullable=True)  # ISO 3166-1 alpha-2
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    geocoded_at = Column(DateTime, nullable=True)
    geocode_source = Column(String(30), nullable=True)

    # 3.9 (migration 0024): reliability is recomputed from on-time receipts (core/po_workflow.py) once
    # enough orders were received; when and from how many orders. NULL: still the value entered by hand.
    reliability_updated_at = Column(DateTime, nullable=True)
    reliability_basis_orders = Column(Integer, nullable=True)

    __table_args__ = (
        UniqueConstraint("company_id", "name", name="uq_supplier_company_name"),
        CheckConstraint(
            "latitude IS NULL OR (latitude >= -90 AND latitude <= 90)", name="ck_supplier_latitude",
        ),
        CheckConstraint(
            "longitude IS NULL OR (longitude >= -180 AND longitude <= 180)", name="ck_supplier_longitude",
        ),
        # Target of composite tenant foreign keys.
        UniqueConstraint("company_id", "id", name="uq_supplier_company_id"),
        *external_key("suppliers"),
    )


# ============================================================
# PRODUCT
# ============================================================

class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)

    company_id = Column(
        Integer,
        ForeignKey("companies.id"),
        nullable=False,
        index=True,
    )

    product_code = Column(String(100), nullable=False)
    name = Column(String(200), nullable=False)

    # Unit everything for this product is counted in (stock, demand, orders).
    base_uom = Column(String(10), nullable=False, default="EA")

    # DEPRECATED: network total of inventory_levels.on_hand, kept in sync by
    # core.stock for backward compatibility. Read stock from inventory_levels.
    inventory = Column(Quantity, nullable=False, default=0)
    daily_demand = Column(Quantity, nullable=False, default=0)

    # Selling price and standard cost per base unit, each in its own currency.
    price = Column(Money, nullable=False, default=0)
    price_currency = Column(String(3), nullable=False, default="USD")
    unit_cost = Column(Money, nullable=True)  # NULL: fall back to the supplier offer cost
    cost_currency = Column(String(3), nullable=False, default="USD")

    supplier_id = Column(
        Integer,
        ForeignKey("suppliers.id"),
        nullable=True,
        index=True,
    )

    # Lots and expiry (food, pharma): stock is held in lots; every movement
    # in names its lot. shelf_life_days sets a new lot's expiry when none is given.
    track_lots = Column(Boolean, nullable=False, default=False)
    shelf_life_days = Column(Integer, nullable=True)

    # Manufacturing role (see PRODUCT_TYPES); bills of materials are in `boms`.
    product_type = Column(String(20), nullable=False, default="RESALE")

    # Customs data (3.6, migration 0021): where the product is made (ISO 3166-1 alpha-2) and its
    # HS code (4-10 digits, no separators). A supplier offer can override both.
    country_of_origin = Column(String(2), nullable=True)
    hs_code = Column(String(10), nullable=True)

    # Emissions data (3.7, migration 0022): the spend category that selects a spend-based emission factor
    # (free text, matched case-insensitively) and the weight of ONE base unit in kg (NULL: derived from a
    # mass base unit such as KG, else unknown).
    category = Column(String(100), nullable=True)
    weight_kg = Column(UomFactor, nullable=True)

    # The ERP this product is synced from (integrations, 2.9); NULL: entered by hand.
    external_id = Column(String(200), nullable=True)
    source = Column(String(50), nullable=True)

    __table_args__ = (
        *external_key("products"),
        UniqueConstraint("company_id", "product_code", name="uq_product_company_code"),
        CheckConstraint(
            "product_type IN ('RAW', 'COMPONENT', 'FINISHED', 'RESALE')", name="ck_products_type",
        ),
        CheckConstraint(
            "shelf_life_days IS NULL OR (shelf_life_days > 0 AND shelf_life_days <= 36500)",
            name="ck_products_shelf_life",
        ),
        # Target of composite tenant foreign keys.
        UniqueConstraint("company_id", "id", name="uq_product_company_id"),
        CheckConstraint("price >= 0", name="ck_products_price"),
        CheckConstraint("unit_cost IS NULL OR unit_cost >= 0", name="ck_products_unit_cost"),
        CheckConstraint("weight_kg IS NULL OR weight_kg > 0", name="ck_products_weight"),
    )


# ============================================================
# SUPPLIER PRODUCTS (who sells what, at what cost and terms)
# ============================================================

class SupplierProduct(Base):
    """
    One supplier's offer for one product. A product can have offers from
    several suppliers, and one supplier several offers over time (price
    changes) as long as their validity periods do not overlap.

    is_preferred mirrors products.supplier_id (kept for older callers):
    core.sourcing keeps the two in step.
    """

    __tablename__ = "supplier_products"

    id = Column(Integer, primary_key=True)

    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    supplier_id = Column(Integer, nullable=False)
    product_id = Column(Integer, nullable=False)

    supplier_sku = Column(String(100), nullable=True)

    # Bought in purchase_uom: 1 purchase unit = uom_factor base units of the
    # product. unit_cost, moq and order_multiple are per PURCHASE unit.
    purchase_uom = Column(String(10), nullable=False, default="EA")
    uom_factor = Column(UomFactor, nullable=False, default=1)

    unit_cost = Column(Money, nullable=True)  # NULL: cost not known yet
    currency = Column(String(3), nullable=False, default="USD")
    lead_time_days = Column(Float, nullable=True)  # NULL: the supplier's default lead time
    moq = Column(Quantity, nullable=True)
    order_multiple = Column(Quantity, nullable=True)
    is_preferred = Column(Boolean, nullable=False, default=False)
    valid_from = Column(Date, nullable=True)  # NULL: open-ended
    valid_to = Column(Date, nullable=True)

    # Landed cost inputs (3.6, migration 0021). country_of_origin / hs_code override the product's.
    # freight_per_unit and other_fees_per_unit are per PURCHASE unit in `currency` (like unit_cost);
    # insurance_percent is a percentage of unit cost + freight. NULL: not charged / not known.
    country_of_origin = Column(String(2), nullable=True)
    hs_code = Column(String(10), nullable=True)
    freight_per_unit = Column(Money, nullable=True)
    insurance_percent = Column(DutyRatePercent, nullable=True)
    other_fees_per_unit = Column(Money, nullable=True)

    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        CheckConstraint("freight_per_unit IS NULL OR freight_per_unit >= 0", name="ck_supplier_products_freight"),
        CheckConstraint("other_fees_per_unit IS NULL OR other_fees_per_unit >= 0", name="ck_supplier_products_fees"),
        CheckConstraint(
            "insurance_percent IS NULL OR (insurance_percent >= 0 AND insurance_percent <= 100)",
            name="ck_supplier_products_insurance",
        ),
        ForeignKeyConstraint(
            ["company_id", "supplier_id"],
            ["suppliers.company_id", "suppliers.id"],
            name="fk_supplier_products_supplier",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "product_id"],
            ["products.company_id", "products.id"],
            name="fk_supplier_products_product",
            ondelete="CASCADE",
        ),
        Index("ix_supplier_products_company_product", "company_id", "product_id"),
        Index("ix_supplier_products_company_supplier", "company_id", "supplier_id"),
        CheckConstraint("unit_cost IS NULL OR unit_cost >= 0", name="ck_supplier_products_unit_cost"),
        CheckConstraint(
            "lead_time_days IS NULL OR (lead_time_days >= 0 AND lead_time_days <= 365)",
            name="ck_supplier_products_lead_time",
        ),
        CheckConstraint("moq IS NULL OR moq > 0", name="ck_supplier_products_moq"),
        CheckConstraint("order_multiple IS NULL OR order_multiple > 0", name="ck_supplier_products_multiple"),
        CheckConstraint(
            "valid_from IS NULL OR valid_to IS NULL OR valid_to >= valid_from",
            name="ck_supplier_products_validity",
        ),
        CheckConstraint("uom_factor > 0", name="ck_supplier_products_uom_factor"),
    )


# ============================================================
# FX RATES (company-entered, or global from the operator)
# ============================================================

class FxRate(Base):
    """
    1 from_currency = rate to_currency, from effective_date until the next
    rate for the same pair. company_id NULL: a global rate (operator-loaded,
    e.g. ECB reference rates); a company's own rate for a pair wins over it.
    """

    __tablename__ = "fx_rates"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=True)
    from_currency = Column(String(3), nullable=False)
    to_currency = Column(String(3), nullable=False)
    rate = Column(FxRateValue, nullable=False)
    effective_date = Column(Date, nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        # One rate per pair and day: partial indexes, because NULL company_id
        # (global) rows would never collide in a plain unique constraint.
        Index(
            "uq_fx_rates_company", "company_id", "from_currency", "to_currency", "effective_date",
            unique=True, postgresql_where=text("company_id IS NOT NULL"),
            sqlite_where=text("company_id IS NOT NULL"),
        ),
        Index(
            "uq_fx_rates_global", "from_currency", "to_currency", "effective_date",
            unique=True, postgresql_where=text("company_id IS NULL"),
            sqlite_where=text("company_id IS NULL"),
        ),
        CheckConstraint("rate > 0", name="ck_fx_rates_positive"),
        CheckConstraint("from_currency <> to_currency", name="ck_fx_rates_pair"),
    )


# ============================================================
# LOCATION (warehouse, distribution centre, store, factory)
# ============================================================

class Location(Base):
    __tablename__ = "locations"

    id = Column(Integer, primary_key=True)

    company_id = Column(
        Integer,
        ForeignKey("companies.id"),
        nullable=False,
        index=True,
    )

    code = Column(String(50), nullable=False)
    name = Column(String(200), nullable=False)
    type = Column(String(20), nullable=False, default="WAREHOUSE")
    country = Column(String(2), nullable=True)  # ISO 3166-1 alpha-2
    city = Column(String(120), nullable=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    # Street address and geocoding bookkeeping (3.4, migration 0019); see Supplier.
    address = Column(String(255), nullable=True)
    postal_code = Column(String(20), nullable=True)
    geocoded_at = Column(DateTime, nullable=True)
    geocode_source = Column(String(30), nullable=True)
    timezone = Column(String(64), nullable=True)  # IANA name, e.g. America/Toronto
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    # The ERP this location is synced from (integrations, 2.9); NULL: entered by hand.
    external_id = Column(String(200), nullable=True)
    source = Column(String(50), nullable=True)

    __table_args__ = (
        *external_key("locations"),
        UniqueConstraint("company_id", "code", name="uq_location_company_code"),
        UniqueConstraint("company_id", "id", name="uq_location_company_id"),
        CheckConstraint(
            "type IN ('WAREHOUSE', 'DC', 'STORE', 'FACTORY')",
            name="ck_location_type",
        ),
        CheckConstraint(
            "latitude IS NULL OR (latitude >= -90 AND latitude <= 90)",
            name="ck_location_latitude",
        ),
        CheckConstraint(
            "longitude IS NULL OR (longitude >= -180 AND longitude <= 180)",
            name="ck_location_longitude",
        ),
    )


# ============================================================
# INVENTORY LEVELS (stock of one product at one location)
# ============================================================

class InventoryLevel(Base):
    __tablename__ = "inventory_levels"

    id = Column(Integer, primary_key=True)

    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    product_id = Column(Integer, nullable=False)
    location_id = Column(Integer, nullable=False)

    # In the product's base unit of measure.
    on_hand = Column(Quantity, nullable=False, default=0)
    reserved = Column(Quantity, nullable=False, default=0)
    safety_stock_override = Column(Quantity, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        # Also serves as the company_id and (company_id, product_id) index.
        UniqueConstraint("company_id", "product_id", "location_id", name="uq_inventory_level"),
        ForeignKeyConstraint(
            ["company_id", "product_id"],
            ["products.company_id", "products.id"],
            name="fk_inventory_levels_product",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "location_id"],
            ["locations.company_id", "locations.id"],
            name="fk_inventory_levels_location",
        ),
        Index("ix_inventory_levels_company_location", "company_id", "location_id"),
        CheckConstraint("on_hand >= 0", name="ck_inventory_on_hand"),
        CheckConstraint("reserved >= 0", name="ck_inventory_reserved"),
        CheckConstraint(
            "safety_stock_override IS NULL OR safety_stock_override >= 0",
            name="ck_inventory_safety_stock",
        ),
    )


# ============================================================
# INVENTORY LEDGER (every stock movement; on_hand is its running result)
# ============================================================

class InventoryTransaction(Base):
    """
    One stock movement at one location, append-only. inventory_levels.on_hand
    always equals the sum of `quantity` for its product and location, and is
    updated in the same database transaction as the row (core.ledger).
    Mistakes are corrected with a new, reversing row, never by editing one.
    """

    __tablename__ = "inventory_transactions"

    id = Column(Integer, primary_key=True)

    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    product_id = Column(Integer, nullable=False)
    location_id = Column(Integer, nullable=False)

    type = Column(String(20), nullable=False)
    quantity = Column(Quantity, nullable=False)  # signed, base unit of measure
    balance_after = Column(Quantity, nullable=False)  # on_hand right after this row was posted
    reason_code = Column(String(20), nullable=True)  # required for ADJUSTMENT and COUNT

    # What caused it: PURCHASE_ORDER, TRANSFER_ORDER, IMPORT, MANUAL, MIGRATION...
    reference_type = Column(String(30), nullable=True)
    reference_id = Column(Integer, nullable=True)

    # Lot / batch: the code as entered (any product), and the lot itself for
    # lot-tracked products (lots.id; lot_levels holds the per-lot balance).
    lot_code = Column(String(100), nullable=True)
    lot_id = Column(Integer, nullable=True)
    occurred_at = Column(DateTime, nullable=False, default=utcnow)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)  # NULL: system / migration
    note = Column(String(500), nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "product_id"],
            ["products.company_id", "products.id"],
            name="fk_inventory_transactions_product",
        ),
        ForeignKeyConstraint(
            ["company_id", "location_id"],
            ["locations.company_id", "locations.id"],
            name="fk_inventory_transactions_location",
        ),
        ForeignKeyConstraint(
            ["company_id", "lot_id"],
            ["lots.company_id", "lots.id"],
            name="fk_inventory_transactions_lot",
        ),
        Index("ix_inventory_tx_company_lot", "company_id", "lot_id"),
        # Per product and location by time (statements, reconcile), company by
        # time (the movements list), and by what caused the movement.
        Index("ix_inventory_tx_company_product_location", "company_id", "product_id", "location_id", "occurred_at"),
        Index("ix_inventory_tx_company_occurred", "company_id", "occurred_at"),
        Index("ix_inventory_tx_company_location", "company_id", "location_id", "occurred_at"),
        Index("ix_inventory_tx_company_reference", "company_id", "reference_type", "reference_id"),
        Index("ix_inventory_tx_created_by", "created_by"),
        CheckConstraint(
            "type IN ('RECEIPT', 'SHIPMENT', 'ADJUSTMENT', 'TRANSFER_OUT', 'TRANSFER_IN', 'COUNT')",
            name="ck_inventory_tx_type",
        ),
        CheckConstraint("balance_after >= 0", name="ck_inventory_tx_balance"),
        # Direction is part of the type.
        CheckConstraint(
            "(type IN ('RECEIPT', 'TRANSFER_IN') AND quantity > 0) "
            "OR (type IN ('SHIPMENT', 'TRANSFER_OUT') AND quantity < 0) "
            "OR type IN ('ADJUSTMENT', 'COUNT')",
            name="ck_inventory_tx_sign",
        ),
        CheckConstraint(
            "type NOT IN ('ADJUSTMENT', 'COUNT') OR reason_code IS NOT NULL", name="ck_inventory_tx_reason"
        ),
    )


# ============================================================
# TRANSFER ORDERS (stock moved between two locations)
# ============================================================

class TransferOrder(Base):
    """
    A move of one product from one location to another. Completed
    immediately: its TRANSFER_OUT and TRANSFER_IN ledger rows are posted in
    the same transaction and both reference this row.
    """

    __tablename__ = "transfer_orders"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    product_id = Column(Integer, nullable=False)
    from_location_id = Column(Integer, nullable=False)
    to_location_id = Column(Integer, nullable=False)
    quantity = Column(Quantity, nullable=False)  # base unit of measure
    status = Column(String(20), nullable=False, default="COMPLETED")
    lot_code = Column(String(100), nullable=True)  # the lot moved, when one was named
    note = Column(String(500), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "product_id"], ["products.company_id", "products.id"],
            name="fk_transfer_orders_product",
        ),
        ForeignKeyConstraint(
            ["company_id", "from_location_id"], ["locations.company_id", "locations.id"],
            name="fk_transfer_orders_from_location",
        ),
        ForeignKeyConstraint(
            ["company_id", "to_location_id"], ["locations.company_id", "locations.id"],
            name="fk_transfer_orders_to_location",
        ),
        Index("ix_transfer_orders_company_created", "company_id", "created_at"),
        Index("ix_transfer_orders_company_product", "company_id", "product_id"),
        Index("ix_transfer_orders_company_from", "company_id", "from_location_id"),
        Index("ix_transfer_orders_company_to", "company_id", "to_location_id"),
        Index("ix_transfer_orders_created_by", "created_by"),
        CheckConstraint("quantity > 0", name="ck_transfer_orders_quantity"),
        CheckConstraint("from_location_id <> to_location_id", name="ck_transfer_orders_locations"),
        CheckConstraint("status IN ('COMPLETED')", name="ck_transfer_orders_status"),
    )


# ============================================================
# LOTS (lot / batch with expiry, for products with track_lots)
# ============================================================

class Lot(Base):
    """
    A lot (batch) of one product. Created on its first receipt (or ahead of
    it); expiry_date is the last day it may be used or sold.
    """

    __tablename__ = "lots"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    product_id = Column(Integer, nullable=False)
    lot_code = Column(String(100), nullable=False)
    expiry_date = Column(Date, nullable=True)  # NULL: does not expire
    received_at = Column(DateTime, nullable=True)  # first receipt
    supplier_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("company_id", "product_id", "lot_code", name="uq_lots_company_product_code"),
        # Target of composite tenant foreign keys.
        UniqueConstraint("company_id", "id", name="uq_lots_company_id"),
        ForeignKeyConstraint(
            ["company_id", "product_id"], ["products.company_id", "products.id"], name="fk_lots_product",
        ),
        ForeignKeyConstraint(
            ["company_id", "supplier_id"], ["suppliers.company_id", "suppliers.id"], name="fk_lots_supplier",
        ),
        Index("ix_lots_company_expiry", "company_id", "expiry_date"),
        Index("ix_lots_company_supplier", "company_id", "supplier_id"),
    )


class LotLevel(Base):
    """
    Stock of one lot at one location: the running sum of the ledger rows
    for that lot and location, updated in the same transaction (core.ledger).
    The lots of a product at a location never add up to more than its
    inventory_levels.on_hand; the rest is stock without a lot (from before
    lot tracking was switched on).
    """

    __tablename__ = "lot_levels"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    lot_id = Column(Integer, nullable=False)
    product_id = Column(Integer, nullable=False)
    location_id = Column(Integer, nullable=False)
    on_hand = Column(Quantity, nullable=False, default=0)
    updated_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("company_id", "lot_id", "location_id", name="uq_lot_levels_company_lot_location"),
        ForeignKeyConstraint(["company_id", "lot_id"], ["lots.company_id", "lots.id"], name="fk_lot_levels_lot"),
        ForeignKeyConstraint(
            ["company_id", "product_id"], ["products.company_id", "products.id"], name="fk_lot_levels_product",
        ),
        ForeignKeyConstraint(
            ["company_id", "location_id"], ["locations.company_id", "locations.id"], name="fk_lot_levels_location",
        ),
        Index("ix_lot_levels_company_product_location", "company_id", "product_id", "location_id"),
        Index("ix_lot_levels_company_location", "company_id", "location_id"),
        CheckConstraint("on_hand >= 0", name="ck_lot_levels_on_hand"),
    )


# ============================================================
# BILLS OF MATERIALS (manufacturers)
# ============================================================

class BomLine(Base):
    """
    One line of a bill of materials: one base unit of the parent product
    needs quantity_per base units of the component (in the component's own
    base unit), plus scrap: gross = quantity_per / (1 - scrap_rate).

    Lines for the same parent and component may not overlap in time, and the
    structure may never contain a cycle; both are enforced by core.bom under
    a company-wide lock.
    """

    __tablename__ = "boms"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    parent_product_id = Column(Integer, nullable=False)
    component_product_id = Column(Integer, nullable=False)
    quantity_per = Column(Quantity, nullable=False)
    scrap_rate = Column(Numeric(5, 4), nullable=False, default=0)
    valid_from = Column(Date, nullable=True)  # NULL: open-ended
    valid_to = Column(Date, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        # Deleting a product removes its own BOM; a product still used as a
        # component cannot be deleted (no cascade on that key).
        ForeignKeyConstraint(
            ["company_id", "parent_product_id"], ["products.company_id", "products.id"],
            name="fk_boms_parent", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "component_product_id"], ["products.company_id", "products.id"],
            name="fk_boms_component",
        ),
        Index("ix_boms_company_parent", "company_id", "parent_product_id"),
        Index("ix_boms_company_component", "company_id", "component_product_id"),
        CheckConstraint("parent_product_id <> component_product_id", name="ck_boms_not_self"),
        CheckConstraint("quantity_per > 0", name="ck_boms_quantity"),
        CheckConstraint("scrap_rate >= 0 AND scrap_rate < 1", name="ck_boms_scrap"),
        CheckConstraint(
            "valid_from IS NULL OR valid_to IS NULL OR valid_to >= valid_from", name="ck_boms_validity",
        ),
    )


# ============================================================
# DEMAND HISTORY (one row per product per day)
# ============================================================

class DemandHistory(Base):
    __tablename__ = "demand_history"

    id = Column(Integer, primary_key=True)

    # Indexed by ix_demand_history_company_date (company_id leads).
    company_id = Column(
        Integer,
        ForeignKey("companies.id"),
        nullable=False,
    )

    # Indexed by uq_demand_product_date (product_id leads).
    product_id = Column(
        Integer,
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
    )

    # Where the demand happened. NULL only for rows written by pre-0003
    # code; those are treated as the company's default location.
    location_id = Column(Integer, nullable=True)

    date = Column(Date, nullable=False)
    quantity = Column(Quantity, nullable=False)  # base unit of measure

    __table_args__ = (
        # product_id leads, so this also indexes the product foreign key.
        UniqueConstraint("product_id", "location_id", "date", name="uq_demand_product_location_date"),
        # Serves the per-company date-range scans in core.services
        # (demand variability, daily-demand refresh).
        Index("ix_demand_history_company_date", "company_id", "date"),
        Index("ix_demand_history_company_location", "company_id", "location_id"),
        ForeignKeyConstraint(
            ["company_id", "location_id"],
            ["locations.company_id", "locations.id"],
            name="fk_demand_history_location",
        ),
    )


# ============================================================
# PURCHASE ORDERS (inbound replenishment pipeline)
# ============================================================

class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"

    id = Column(Integer, primary_key=True)

    company_id = Column(
        Integer,
        ForeignKey("companies.id"),
        nullable=False,
        index=True,
    )

    product_id = Column(
        Integer,
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    supplier_id = Column(
        Integer,
        ForeignKey("suppliers.id"),
        nullable=True,
        index=True,
    )

    # Receiving location. NULL only for orders written by pre-0003 code;
    # those are treated as the company's default location.
    location_id = Column(Integer, nullable=True)

    quantity = Column(Quantity, nullable=False)  # base unit of measure

    # Agreed cost per BASE unit, captured from the supplier offer when the
    # order is placed. NULL for orders placed before 0005 or without a cost.
    unit_cost = Column(Money, nullable=True)
    currency = Column(String(3), nullable=True)

    order_date = Column(Date, nullable=False)
    expected_date = Column(Date, nullable=False)  # the date promised when the order was placed
    status = Column(String(20), nullable=False, default="DRAFT", server_default=text("'DRAFT'"), index=True)
    received_at = Column(DateTime, nullable=True)  # the final receipt
    created_at = Column(DateTime, nullable=False, default=utcnow)

    # The ERP this order is synced from (integrations, 2.9); NULL: entered by hand.
    external_id = Column(String(200), nullable=True)
    source = Column(String(50), nullable=True)

    # Workflow (3.9, migration 0024; see core/po_workflow.py). quantity_received grows with each
    # (partial) receipt and never exceeds quantity. The supplier confirms a date (and the quantity),
    # may propose other ones (accepted or rejected by the company) and keeps an ETA up to date:
    # arrival = supplier_eta, else confirmed_date, else expected_date. User ids: NULL for system,
    # ERP or pre-3.9 orders.
    quantity_received = Column(Quantity, nullable=False, default=0, server_default=text("0"))
    confirmed_date = Column(Date, nullable=True)
    confirmed_quantity = Column(Quantity, nullable=True)
    confirmed_at = Column(DateTime, nullable=True)
    supplier_eta = Column(Date, nullable=True)
    proposed_date = Column(Date, nullable=True)
    proposed_quantity = Column(Quantity, nullable=True)
    proposal_note = Column(String(500), nullable=True)
    proposed_at = Column(DateTime, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    submitted_at = Column(DateTime, nullable=True)
    approval_required_role = Column(String(10), nullable=True)  # set while an approval rule applies
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    sent_at = Column(DateTime, nullable=True)
    cancelled_at = Column(DateTime, nullable=True)

    __table_args__ = (
        *external_key("purchase_orders"),
        # Target of the order events' composite tenant key.
        UniqueConstraint("company_id", "id", name="uq_purchase_orders_company_id"),
        Index("ix_purchase_orders_created_by", "created_by"),
        Index("ix_purchase_orders_approved_by", "approved_by"),
        CheckConstraint(
            "status IN ('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'SENT', 'CONFIRMED', 'PARTIALLY_RECEIVED', "
            "'RECEIVED', 'CANCELLED')",
            name="ck_purchase_orders_status",
        ),
        CheckConstraint(
            "quantity_received >= 0 AND quantity_received <= quantity", name="ck_purchase_orders_quantity_received",
        ),
        CheckConstraint(
            "confirmed_quantity IS NULL OR confirmed_quantity > 0", name="ck_purchase_orders_confirmed_quantity",
        ),
        CheckConstraint(
            "proposed_quantity IS NULL OR proposed_quantity > 0", name="ck_purchase_orders_proposed_quantity",
        ),
        CheckConstraint(
            "approval_required_role IS NULL OR approval_required_role IN ('ADMIN', 'OWNER')",
            name="ck_purchase_orders_approval_role",
        ),
        Index("ix_purchase_orders_company_location", "company_id", "location_id"),
        ForeignKeyConstraint(
            ["company_id", "location_id"],
            ["locations.company_id", "locations.id"],
            name="fk_purchase_orders_location",
        ),
        CheckConstraint("unit_cost IS NULL OR unit_cost >= 0", name="ck_purchase_orders_unit_cost"),
        CheckConstraint(
            "(unit_cost IS NULL) = (currency IS NULL)", name="ck_purchase_orders_cost_currency"
        ),
    )

    @property
    def open_quantity(self):
        """What is still to arrive (zero once received or cancelled)."""

        if self.status not in PO_INBOUND_STATUSES:
            return 0 * (self.quantity or 0)

        return (self.quantity or 0) - (self.quantity_received or 0)

    @property
    def arrival_date(self):
        """The supplier's ETA, else the confirmed date, else the date promised at ordering (3.9)."""

        return self.supplier_eta or self.confirmed_date or self.expected_date

    @property
    def promised_date(self):
        """What on-time performance is measured against: the confirmed date when there is one."""

        return self.confirmed_date or self.expected_date


# ============================================================
# AUDIT LOG
# ============================================================

class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    action = Column(String(100), nullable=False, index=True)
    method = Column(String(10), nullable=False)
    path = Column(String(500), nullable=False)
    status_code = Column(Integer, nullable=True)
    ip_address = Column(String(100), nullable=True)
    user_agent = Column(String(1000), nullable=True)
    details = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow, index=True)


# ============================================================
# BILLING (plans, subscriptions, usage metering, webhook events)
# ============================================================

SUBSCRIPTION_STATUSES = ("trialing", "active", "past_due", "paused", "canceled", "expired")

BILLING_PROVIDERS = ("none", "paddle", "stripe")


class Plan(Base):
    """
    A subscription plan and its limits. limits is a JSON object with
    max_products, max_locations, max_users, ai_queries_per_month (null =
    unlimited) and integrations_allowed. Price ids are not stored here:
    they come from the environment per provider (PADDLE_PRICE_<CODE>).
    Global (not per company): every company reads the same catalogue.
    """

    __tablename__ = "plans"

    code = Column(String(30), primary_key=True)
    name = Column(String(100), nullable=False)
    limits = Column(JSON, nullable=False)
    is_public = Column(Boolean, nullable=False, default=True)  # false: internal (UNLIMITED), never sold
    sort_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class Subscription(Base):
    """
    One per company. provider "none" means the row is managed by this
    installation (trial, grandfathered plan); otherwise by the payment
    provider through signature-verified webhooks.
    """

    __tablename__ = "subscriptions"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    plan_code = Column(String(30), ForeignKey("plans.code"), nullable=False)
    status = Column(String(20), nullable=False, default="trialing")
    provider = Column(String(20), nullable=False, default="none")
    provider_customer_id = Column(String(100), nullable=True)
    provider_subscription_id = Column(String(100), nullable=True)
    # Random reference sent with our checkout (custom data) and required on
    # the first webhook of a new provider subscription; cleared once bound.
    checkout_ref = Column(String(64), nullable=True)
    current_period_end = Column(DateTime, nullable=True)
    trial_ends_at = Column(DateTime, nullable=True)
    seats = Column(Integer, nullable=True)
    last_event_at = Column(DateTime, nullable=True)  # occurred_at of the newest applied webhook
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        # One subscription per company; also the company_id index.
        UniqueConstraint("company_id", name="uq_subscriptions_company"),
        Index(
            "uq_subscriptions_provider_subscription", "provider", "provider_subscription_id",
            unique=True, postgresql_where=text("provider_subscription_id IS NOT NULL"),
            sqlite_where=text("provider_subscription_id IS NOT NULL"),
        ),
        Index("ix_subscriptions_provider_customer", "provider", "provider_customer_id"),
        Index("ix_subscriptions_plan", "plan_code"),
        CheckConstraint(
            "status IN ('trialing', 'active', 'past_due', 'paused', 'canceled', 'expired')",
            name="ck_subscriptions_status",
        ),
        CheckConstraint("provider IN ('none', 'paddle', 'stripe')", name="ck_subscriptions_provider"),
        CheckConstraint("seats IS NULL OR seats > 0", name="ck_subscriptions_seats"),
    )


class UsageCounter(Base):
    """Per company and calendar month (UTC, 'YYYY-MM'): AI queries and API calls."""

    __tablename__ = "usage_counters"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    period = Column(String(7), nullable=False)
    metric = Column(String(30), nullable=False)
    count = Column(BigInteger, nullable=False, default=0)
    updated_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        # Also the company_id index.
        UniqueConstraint("company_id", "period", "metric", name="uq_usage_counters_company_period_metric"),
        CheckConstraint("count >= 0", name="ck_usage_counters_count"),
    )


class BillingEvent(Base):
    """
    Webhook events already handled, so a redelivered event is never applied
    twice. company_id is NULL for events that matched no company (ignored).
    """

    __tablename__ = "billing_events"

    id = Column(Integer, primary_key=True)
    provider = Column(String(20), nullable=False)
    event_id = Column(String(100), nullable=False)
    event_type = Column(String(100), nullable=False)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=True)
    occurred_at = Column(DateTime, nullable=True)
    outcome = Column(String(20), nullable=False)  # applied, ignored, stale
    received_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("provider", "event_id", name="uq_billing_events_provider_event"),
        Index("ix_billing_events_company", "company_id"),
    )


# ============================================================
# BACKGROUND JOBS, RISK SNAPSHOTS AND ALERTS (2.7)
# ============================================================

JOB_STATUSES = ("RUNNING", "SUCCEEDED", "FAILED")

ALERT_TYPES = (
    "STOCKOUT_WITHIN_DAYS", "BELOW_REORDER_POINT", "PO_OVERDUE",
    "SUPPLIER_RELIABILITY_DROP", "FORECAST_SPIKE", "EXPIRY_RISK", "EXTERNAL_EVENT",
)

ALERT_CHANNELS = ("NONE", "EMAIL", "SLACK", "TEAMS")  # NONE: in-app inbox only

ALERT_STATUSES = ("OPEN", "ACKNOWLEDGED", "RESOLVED")

ALERT_SEVERITIES = ("INFO", "WARNING", "CRITICAL")

# Big tables: 64-bit ids on PostgreSQL; SQLite (tests) only autoincrements INTEGER.
BigId = BigInteger().with_variant(Integer(), "sqlite")


class JobRun(Base):
    """
    One run of a background job for one company (company_id NULL: the
    global sweep over all companies) and one run_key (the date for nightly
    jobs). Unique per (company, job, run_key): the same nightly run can
    never run twice at once or be repeated; a FAILED run, or a RUNNING one
    whose worker died (older than JOB_STALE_MINUTES), can be claimed again.
    """

    __tablename__ = "job_runs"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=True)
    job = Column(String(50), nullable=False)
    run_key = Column(String(50), nullable=False)
    status = Column(String(20), nullable=False, default="RUNNING")
    trigger = Column(String(20), nullable=False, default="schedule")  # schedule, cli, api
    attempts = Column(Integer, nullable=False, default=1)
    started_at = Column(DateTime, nullable=False, default=utcnow)
    finished_at = Column(DateTime, nullable=True)
    counts = Column(JSON, nullable=True)
    error = Column(String(300), nullable=True)  # exception class only: never data, URLs or emails

    __table_args__ = (
        Index(
            "uq_job_runs_company", "company_id", "job", "run_key", unique=True,
            postgresql_where=text("company_id IS NOT NULL"), sqlite_where=text("company_id IS NOT NULL"),
        ),
        Index(
            "uq_job_runs_global", "job", "run_key", unique=True,
            postgresql_where=text("company_id IS NULL"), sqlite_where=text("company_id IS NULL"),
        ),
        Index("ix_job_runs_company_started", "company_id", "started_at"),
        CheckConstraint("status IN ('RUNNING', 'SUCCEEDED', 'FAILED')", name="ck_job_runs_status"),
    )


class RiskSnapshot(Base):
    """
    Key figures of one product on one day, written by the nightly job:
    one NETWORK row per product (location_id NULL) plus one row per
    location that is not LOW risk or needs a reorder (at-risk rows only,
    so 10,000 products x 20 locations stay ~10-30k rows a day, not 200k).
    """

    __tablename__ = "risk_snapshots"

    id = Column(BigId, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    snapshot_date = Column(Date, nullable=False)
    product_id = Column(Integer, nullable=False)
    location_id = Column(Integer, nullable=True)  # NULL: network row
    on_hand = Column(Quantity, nullable=False)
    available = Column(Quantity, nullable=False)
    daily_demand = Column(Quantity, nullable=False)
    recent_demand = Column(Quantity, nullable=True)  # last 7 days' average (network rows)
    demand_trend = Column(Float, nullable=True)  # recent / previous 28 days' average
    coverage_days = Column(Float, nullable=True)
    risk = Column(String(10), nullable=False)
    stockout_risk = Column(String(10), nullable=False)
    overall_risk = Column(String(10), nullable=False)
    safety_stock = Column(Quantity, nullable=True)
    reorder_point = Column(Quantity, nullable=True)
    recommended_qty = Column(Quantity, nullable=True)
    action = Column(String(20), nullable=True)
    inventory_value = Column(Money, nullable=True)  # at cost, base currency

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "product_id"], ["products.company_id", "products.id"],
            name="fk_risk_snapshots_product", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "location_id"], ["locations.company_id", "locations.id"],
            name="fk_risk_snapshots_location", ondelete="CASCADE",
        ),
        # A day's rows (and deleting them on a re-run); a product's history.
        Index("ix_risk_snapshots_company_date", "company_id", "snapshot_date"),
        Index("ix_risk_snapshots_company_product_date", "company_id", "product_id", "snapshot_date"),
        Index("ix_risk_snapshots_company_location", "company_id", "location_id"),
    )


class RiskSnapshotSummary(Base):
    """Company-level totals of one nightly snapshot (the trend chart)."""

    __tablename__ = "risk_snapshot_summaries"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    snapshot_date = Column(Date, nullable=False)
    products = Column(Integer, nullable=False)
    high_risk = Column(Integer, nullable=False)
    medium_risk = Column(Integer, nullable=False)
    stockout_high = Column(Integer, nullable=False)
    reorder_now = Column(Integer, nullable=False)
    locations_at_risk = Column(Integer, nullable=False)  # product-location pairs at HIGH risk
    inventory_value = Column(Money, nullable=True)
    open_alerts = Column(Integer, nullable=False, default=0)
    base_currency = Column(String(3), nullable=True)
    supplier_reliability = Column(JSON, nullable=True)  # {supplier_id: reliability} that day
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        # Also the company_id index.
        UniqueConstraint("company_id", "snapshot_date", name="uq_risk_snapshot_summaries_company_date"),
    )


class AlertRule(Base):
    """
    What to watch and who to tell. threshold means, per type:
        STOCKOUT_WITHIN_DAYS       days of cover (default 7)
        BELOW_REORDER_POINT        unused
        PO_OVERDUE                 days past the expected date (default 0)
        SUPPLIER_RELIABILITY_DROP  reliability floor, 0-1 (default: the company's HIGH-risk level)
        FORECAST_SPIKE             relative rise of the last 7 days over the 28 before (default 0.5 = +50%)
        EXPIRY_RISK                look-ahead days (default 30)
        EXTERNAL_EVENT             unused (3.5: events matched to suppliers / locations; see signal_settings)
    webhook_url (Slack / Teams) is a credential: never returned in full or logged.
    """

    __tablename__ = "alert_rules"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    name = Column(String(100), nullable=False)
    type = Column(String(30), nullable=False)
    threshold = Column(Float, nullable=True)
    channel = Column(String(10), nullable=False, default="NONE")
    recipients = Column(JSON, nullable=True)  # EMAIL: list of addresses
    webhook_url = Column(String(1000), nullable=True)  # SLACK / TEAMS incoming webhook
    digest = Column(Boolean, nullable=False, default=False)  # one daily message instead of one per run
    is_active = Column(Boolean, nullable=False, default=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        # Target of composite tenant foreign keys; also the company_id index.
        UniqueConstraint("company_id", "id", name="uq_alert_rules_company_id"),
        Index("ix_alert_rules_created_by", "created_by"),
        CheckConstraint(
            "type IN ('STOCKOUT_WITHIN_DAYS', 'BELOW_REORDER_POINT', 'PO_OVERDUE', "
            "'SUPPLIER_RELIABILITY_DROP', 'FORECAST_SPIKE', 'EXPIRY_RISK', 'EXTERNAL_EVENT')",
            name="ck_alert_rules_type",
        ),
        CheckConstraint("channel IN ('NONE', 'EMAIL', 'SLACK', 'TEAMS')", name="ck_alert_rules_channel"),
    )


class Alert(Base):
    """
    One condition found by a rule. dedupe_key identifies the subject (type,
    product, location and, where needed, the purchase order, supplier or
    lot); while an alert is OPEN or ACKNOWLEDGED no second one with the same
    key exists for the rule (partial unique index), so the nightly job
    updates it instead of raising (and sending) it again.
    """

    __tablename__ = "alerts"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    rule_id = Column(Integer, nullable=False)
    type = Column(String(30), nullable=False)
    dedupe_key = Column(String(200), nullable=False)
    product_id = Column(Integer, nullable=True)
    location_id = Column(Integer, nullable=True)
    supplier_id = Column(Integer, nullable=True)
    severity = Column(String(10), nullable=False, default="WARNING")
    message = Column(String(500), nullable=False)
    details = Column(JSON, nullable=True)
    status = Column(String(15), nullable=False, default="OPEN")
    created_at = Column(DateTime, nullable=False, default=utcnow)
    last_seen_at = Column(DateTime, nullable=False, default=utcnow)
    acknowledged_at = Column(DateTime, nullable=True)
    acknowledged_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    resolved_at = Column(DateTime, nullable=True)
    resolved_by = Column(Integer, ForeignKey("users.id"), nullable=True)  # NULL with resolution AUTO
    resolution = Column(String(20), nullable=True)  # AUTO, USER, RULE_DISABLED
    notified_at = Column(DateTime, nullable=True)
    notify_attempts = Column(Integer, nullable=False, default=0)

    __table_args__ = (
        UniqueConstraint("company_id", "id", name="uq_alerts_company_id"),
        Index(
            "uq_alerts_open_dedupe", "company_id", "rule_id", "dedupe_key", unique=True,
            postgresql_where=text("status IN ('OPEN', 'ACKNOWLEDGED')"),
            sqlite_where=text("status IN ('OPEN', 'ACKNOWLEDGED')"),
        ),
        ForeignKeyConstraint(
            ["company_id", "rule_id"], ["alert_rules.company_id", "alert_rules.id"],
            name="fk_alerts_rule", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "product_id"], ["products.company_id", "products.id"],
            name="fk_alerts_product", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "location_id"], ["locations.company_id", "locations.id"],
            name="fk_alerts_location", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "supplier_id"], ["suppliers.company_id", "suppliers.id"],
            name="fk_alerts_supplier", ondelete="CASCADE",
        ),
        Index("ix_alerts_company_status_created", "company_id", "status", "created_at"),
        Index("ix_alerts_company_rule", "company_id", "rule_id"),
        Index("ix_alerts_company_product", "company_id", "product_id"),
        Index("ix_alerts_company_location", "company_id", "location_id"),
        Index("ix_alerts_company_supplier", "company_id", "supplier_id"),
        Index("ix_alerts_acknowledged_by", "acknowledged_by"),
        Index("ix_alerts_resolved_by", "resolved_by"),
        CheckConstraint("status IN ('OPEN', 'ACKNOWLEDGED', 'RESOLVED')", name="ck_alerts_status"),
        CheckConstraint("severity IN ('INFO', 'WARNING', 'CRITICAL')", name="ck_alerts_severity"),
    )


class AlertNotification(Base):
    """
    Every attempt to send alerts out: one alert batch of a rule, or a
    daily digest for one destination. destination is a hash (never the
    address or webhook URL); error is a short class / HTTP status only.
    """

    __tablename__ = "alert_notifications"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    rule_id = Column(Integer, nullable=True)  # NULL: a digest covering several rules
    channel = Column(String(10), nullable=False)
    kind = Column(String(10), nullable=False)  # ALERTS, DIGEST, TEST
    destination = Column(String(64), nullable=False)
    digest_date = Column(Date, nullable=True)
    alerts_count = Column(Integer, nullable=False, default=0)
    status = Column(String(10), nullable=False)  # SENT, FAILED, SKIPPED
    error = Column(String(300), nullable=True)
    attempted_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "rule_id"], ["alert_rules.company_id", "alert_rules.id"],
            name="fk_alert_notifications_rule", ondelete="CASCADE",
        ),
        Index("ix_alert_notifications_company_attempted", "company_id", "attempted_at"),
        Index("ix_alert_notifications_company_rule", "company_id", "rule_id"),
        Index("ix_alert_notifications_digest", "company_id", "destination", "digest_date"),
        CheckConstraint("status IN ('SENT', 'FAILED', 'SKIPPED')", name="ck_alert_notifications_status"),
        CheckConstraint("kind IN ('ALERTS', 'DIGEST', 'TEST')", name="ck_alert_notifications_kind"),
    )

# ============================================================
# FORECAST ACCURACY (2.8)
# ============================================================

class PublishedForecast(Base):
    """
    One published forecast value: what the nightly job forecast for one
    target day of one product (location_id NULL: the network series), kept
    so it can be compared with the demand that really happened. Re-running
    a day replaces that day's rows (generated_on).
    """

    __tablename__ = "published_forecasts"

    id = Column(BigId, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    product_id = Column(Integer, nullable=False)
    location_id = Column(Integer, nullable=True)  # NULL: network
    generated_at = Column(DateTime, nullable=False, default=utcnow)
    generated_on = Column(Date, nullable=False)  # the job's run date (idempotency key)
    target_date = Column(Date, nullable=False)
    horizon = Column(Integer, nullable=False)  # 1 = the first forecast day
    point = Column(Quantity, nullable=False)
    lower = Column(Quantity, nullable=False)
    upper = Column(Quantity, nullable=False)
    model = Column(String(20), nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "product_id"], ["products.company_id", "products.id"],
            name="fk_published_forecasts_product", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "location_id"], ["locations.company_id", "locations.id"],
            name="fk_published_forecasts_location", ondelete="CASCADE",
        ),
        Index("ix_published_forecasts_company_generated", "company_id", "generated_on"),
        Index("ix_published_forecasts_company_target", "company_id", "target_date"),
        Index("ix_published_forecasts_company_product_target", "company_id", "product_id", "target_date"),
        Index("ix_published_forecasts_company_location", "company_id", "location_id"),
    )


class ForecastAccuracy(Base):
    """
    Accuracy of the published forecasts of one product, location (NULL:
    network) and model over the last window_days days, as of one day.
    The raw sums are kept so any set of rows can be combined exactly.
    Ratios are fractions (0.12 = 12%); NULL when undefined (no demand).
    """

    __tablename__ = "forecast_accuracy"

    id = Column(BigId, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    product_id = Column(Integer, nullable=False)
    location_id = Column(Integer, nullable=True)
    model = Column(String(20), nullable=False)
    window_days = Column(Integer, nullable=False)
    as_of = Column(Date, nullable=False)
    n_points = Column(Integer, nullable=False)
    n_nonzero = Column(Integer, nullable=False)  # points with actual demand > 0 (the MAPE points)
    sum_abs_error = Column(Quantity, nullable=False)
    sum_actual = Column(Quantity, nullable=False)
    sum_error = Column(Quantity, nullable=False)  # forecast - actual
    sum_ape = Column(Float, nullable=False)
    covered = Column(Integer, nullable=False)
    mape = Column(Float, nullable=True)
    wmape = Column(Float, nullable=True)
    bias = Column(Float, nullable=True)
    coverage = Column(Float, nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "product_id"], ["products.company_id", "products.id"],
            name="fk_forecast_accuracy_product", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "location_id"], ["locations.company_id", "locations.id"],
            name="fk_forecast_accuracy_location", ondelete="CASCADE",
        ),
        Index("ix_forecast_accuracy_company_asof", "company_id", "as_of", "window_days"),
        Index("ix_forecast_accuracy_company_product", "company_id", "product_id", "as_of"),
        Index("ix_forecast_accuracy_company_location", "company_id", "location_id"),
        CheckConstraint("window_days IN (7, 30, 90)", name="ck_forecast_accuracy_window"),
    )


class ForecastAccuracySummary(Base):
    """Company-level accuracy (network rows only) per day and window: the WMAPE trend."""

    __tablename__ = "forecast_accuracy_summaries"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    as_of = Column(Date, nullable=False)
    window_days = Column(Integer, nullable=False)
    products = Column(Integer, nullable=False)
    n_points = Column(Integer, nullable=False)
    mape = Column(Float, nullable=True)
    wmape = Column(Float, nullable=True)
    bias = Column(Float, nullable=True)
    coverage = Column(Float, nullable=True)

    __table_args__ = (
        # Also the company_id index.
        UniqueConstraint("company_id", "as_of", "window_days", name="uq_forecast_accuracy_summaries"),
    )


class ProductForecastModel(Base):
    """The forecast model chosen for a product by backtesting, and why."""

    __tablename__ = "product_forecast_models"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    product_id = Column(Integer, nullable=False)
    model = Column(String(20), nullable=False)
    reason = Column(String(500), nullable=False)
    metrics = Column(JSON, nullable=True)  # per model: wmape, mape, bias, coverage, mae
    selected_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        # One choice per product; also indexes the company_id and product foreign keys.
        UniqueConstraint("company_id", "product_id", name="uq_product_forecast_models_product"),
        ForeignKeyConstraint(
            ["company_id", "product_id"], ["products.company_id", "products.id"],
            name="fk_product_forecast_models_product", ondelete="CASCADE",
        ),
        CheckConstraint(
            "model IN ('holt_winters', 'holt', 'mean', 'seasonal_naive')", name="ck_product_forecast_models_model"
        ),
    )


# ============================================================
# PUBLIC API KEYS AND OUTBOUND WEBHOOKS (2.8, migration 0014)
# ============================================================

API_KEY_SCOPES = ("read", "write", "admin")

WEBHOOK_EVENTS = ("alert.created", "purchase_order.received", "risk.changed", "import.completed")

WEBHOOK_DELIVERY_STATUSES = ("PENDING", "SUCCEEDED", "FAILED", "CANCELLED")


class ApiKey(Base):
    """
    A company's key for the public API. Only the prefix (the public, unique
    lookup part) and an HMAC-SHA256 of the whole key with the server's
    API_KEY_PEPPER are stored; the key itself is shown once, at creation.
    """

    __tablename__ = "api_keys"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    name = Column(String(100), nullable=False)
    prefix = Column(String(16), nullable=False)
    hashed_key = Column(String(64), nullable=False)
    scopes = Column(JSON, nullable=False)  # ["read"], ["read", "write"], ...
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    last_used_at = Column(DateTime, nullable=True)  # updated at most once a minute
    expires_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)
    revoked_by = Column(Integer, ForeignKey("users.id"), nullable=True)

    __table_args__ = (
        UniqueConstraint("prefix", name="uq_api_keys_prefix"),
        Index("ix_api_keys_company_created", "company_id", "created_at"),
        Index("ix_api_keys_created_by", "created_by"),
        Index("ix_api_keys_revoked_by", "revoked_by"),
    )


class WebhookEndpoint(Base):
    """
    Where a company's events are POSTed. secret signs every delivery (it is
    needed in clear to sign, like an incoming-webhook URL, and is never
    returned after creation or rotation). The endpoint is switched off after
    WEBHOOK_DISABLE_AFTER consecutive deliveries that used up all their retries.
    """

    __tablename__ = "webhook_endpoints"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    url = Column(String(1000), nullable=False)
    description = Column(String(200), nullable=True)
    secret = Column(String(100), nullable=False)
    events = Column(JSON, nullable=False)  # subset of WEBHOOK_EVENTS
    is_active = Column(Boolean, nullable=False, default=True)
    consecutive_failures = Column(Integer, nullable=False, default=0)
    disabled_reason = Column(String(100), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)
    secret_rotated_at = Column(DateTime, nullable=True)

    __table_args__ = (
        # Target of the deliveries' composite tenant key; also the company_id index.
        UniqueConstraint("company_id", "id", name="uq_webhook_endpoints_company_id"),
        Index("ix_webhook_endpoints_created_by", "created_by"),
    )


class WebhookDelivery(Base):
    """
    One event for one endpoint, and its delivery attempts (the delivery
    log). payload is the exact JSON body sent (ids and codes only, no
    personal data); its SHA-256 and size are kept for support. One row per
    (endpoint, event_id): an event re-emitted by a re-run is not sent twice.
    """

    __tablename__ = "webhook_deliveries"

    id = Column(BigId, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    endpoint_id = Column(Integer, nullable=False)
    delivery_id = Column(String(36), nullable=False)  # X-SCDT-Delivery
    event = Column(String(40), nullable=False)
    event_id = Column(String(64), nullable=False)
    payload = Column(Text, nullable=False)
    payload_sha256 = Column(String(64), nullable=False)
    payload_size = Column(Integer, nullable=False)
    status = Column(String(10), nullable=False, default="PENDING")
    attempts = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime, nullable=True)
    last_attempt_at = Column(DateTime, nullable=True)
    last_status_code = Column(Integer, nullable=True)
    last_error = Column(String(300), nullable=True)  # exception class or HTTP status only
    created_at = Column(DateTime, nullable=False, default=utcnow)
    delivered_at = Column(DateTime, nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "endpoint_id"], ["webhook_endpoints.company_id", "webhook_endpoints.id"],
            name="fk_webhook_deliveries_endpoint", ondelete="CASCADE",
        ),
        UniqueConstraint("delivery_id", name="uq_webhook_deliveries_delivery_id"),
        UniqueConstraint("endpoint_id", "event_id", name="uq_webhook_deliveries_endpoint_event"),
        # The worker's queue: due PENDING rows.
        Index("ix_webhook_deliveries_due", "status", "next_attempt_at"),
        Index("ix_webhook_deliveries_company_endpoint_created", "company_id", "endpoint_id", "created_at"),
        Index("ix_webhook_deliveries_created", "created_at"),
        CheckConstraint(
            "status IN ('PENDING', 'SUCCEEDED', 'FAILED', 'CANCELLED')", name="ck_webhook_deliveries_status"
        ),
    )


# ============================================================
# ERP CONNECTORS (2.9, migration 0015)
# ============================================================

INTEGRATION_STATUSES = ("ACTIVE", "PAUSED")

SYNC_RUN_STATUSES = ("RUNNING", "SUCCEEDED", "PARTIAL", "FAILED")

SYNC_TRIGGERS = ("SCHEDULED", "MANUAL")


class Integration(Base):
    """
    A company's connection to an external system (an ERP, an e-commerce
    platform, a CSV drop folder). type names the connector (integrations/).
    credentials_encrypted is a Fernet token over the credentials JSON (key
    from INTEGRATIONS_ENCRYPTION_KEY): never returned by the API, never
    logged, never backed up. settings holds the non-secret configuration:
    field mappings, the locations to include, the sync interval, connector
    options. cursors holds, per entity, where the incremental sync resumes.
    """

    __tablename__ = "integrations"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    type = Column(String(30), nullable=False)
    name = Column(String(100), nullable=False)
    status = Column(String(10), nullable=False, default="ACTIVE")
    credentials_encrypted = Column(Text, nullable=True)
    credentials_updated_at = Column(DateTime, nullable=True)
    settings = Column(JSON, nullable=False)
    cursors = Column(JSON, nullable=False)
    last_sync_at = Column(DateTime, nullable=True)  # start of the newest run that did not fail outright
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        # Target of the runs' composite tenant key; also the company_id index.
        UniqueConstraint("company_id", "id", name="uq_integrations_company_id"),
        UniqueConstraint("company_id", "name", name="uq_integrations_company_name"),
        Index("ix_integrations_created_by", "created_by"),
        CheckConstraint("status IN ('ACTIVE', 'PAUSED')", name="ck_integrations_status"),
    )


class SyncRun(Base):
    """
    One sync of one integration. counts is {entity: {created, updated,
    unchanged, skipped, failed}}; errors holds the first records that failed
    ({entity, external_id, message}: never credentials or personal data),
    errors_total how many there were. At most one RUNNING run per integration
    (partial unique index): a second sync is refused.
    """

    __tablename__ = "sync_runs"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    integration_id = Column(Integer, nullable=False)
    status = Column(String(10), nullable=False, default="RUNNING")
    trigger = Column(String(10), nullable=False, default="MANUAL")
    triggered_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    started_at = Column(DateTime, nullable=False, default=utcnow)
    finished_at = Column(DateTime, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    counts = Column(JSON, nullable=True)
    errors = Column(JSON, nullable=True)
    errors_total = Column(Integer, nullable=False, default=0)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "integration_id"], ["integrations.company_id", "integrations.id"],
            name="fk_sync_runs_integration", ondelete="CASCADE",
        ),
        Index(
            "uq_sync_runs_running", "integration_id", unique=True,
            postgresql_where=text("status = 'RUNNING'"), sqlite_where=text("status = 'RUNNING'"),
        ),
        Index("ix_sync_runs_company_integration_started", "company_id", "integration_id", "started_at"),
        Index("ix_sync_runs_triggered_by", "triggered_by"),
        CheckConstraint("status IN ('RUNNING', 'SUCCEEDED', 'PARTIAL', 'FAILED')", name="ck_sync_runs_status"),
        CheckConstraint("trigger IN ('SCHEDULED', 'MANUAL')", name="ck_sync_runs_trigger"),
    )


# ============================================================
# SHOPIFY CONNECTOR (2.11, migration 0016)
# ============================================================

SHOPIFY_EVENT_KINDS = ("WEBHOOK", "OAUTH_STATE")


class ShopifyEvent(Base):
    """
    Short-lived bookkeeping of the Shopify connector. WEBHOOK: the id of a
    webhook delivery already received (Shopify may deliver one twice; the
    unique key makes the second a no-op). OAUTH_STATE: the install flow's
    one-time state (key is the SHA-256 of the random value, never the value
    itself; data names the shop and the admin who started it). Rows are
    purged after a few days; no payloads and no personal data are stored.
    """

    __tablename__ = "shopify_events"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    integration_id = Column(Integer, nullable=False)
    kind = Column(String(12), nullable=False)
    key = Column(String(128), nullable=False)
    data = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "integration_id"], ["integrations.company_id", "integrations.id"],
            name="fk_shopify_events_integration", ondelete="CASCADE",
        ),
        UniqueConstraint("integration_id", "kind", "key", name="uq_shopify_events_key"),
        Index("ix_shopify_events_company_integration", "company_id", "integration_id"),
        Index("ix_shopify_events_kind_key", "kind", "key"),
        Index("ix_shopify_events_created_at", "created_at"),
        CheckConstraint("kind IN ('WEBHOOK', 'OAUTH_STATE')", name="ck_shopify_events_kind"),
    )


# ============================================================
# SSO, DOMAINS AND SCIM (3.1, migration 0017)
# ============================================================

SSO_PROTOCOLS = ("OIDC", "SAML")

SSO_EVENT_KINDS = ("STATE", "LOGIN_CODE", "SAML_ASSERTION", "OIDC_NONCE")

# Roles an identity provider may grant (SSO default role, SCIM group mapping): never OWNER.
IDP_ROLES = ("VIEWER", "BUYER", "ADMIN")  # BUYER: 3.9, migration 0024


class CompanyDomain(Base):
    """
    An email domain a company claims for SSO and SCIM. verified_at is set once
    the TXT record _scdt-verification.<domain> holds "scdt-verification=<token>".
    A domain can be verified by one company only (partial unique index).
    """

    __tablename__ = "company_domains"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    domain = Column(String(253), nullable=False)
    verification_token = Column(String(64), nullable=False)
    verified_at = Column(DateTime, nullable=True)
    last_checked_at = Column(DateTime, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        # Also the company_id index.
        UniqueConstraint("company_id", "domain", name="uq_company_domains_company_domain"),
        Index(
            "uq_company_domains_verified_domain", "domain", unique=True,
            postgresql_where=text("verified_at IS NOT NULL"), sqlite_where=text("verified_at IS NOT NULL"),
        ),
        Index("ix_company_domains_created_by", "created_by"),
    )


class SsoConfig(Base):
    """
    A company's identity provider. OIDC: issuer, client_id, the client secret
    (Fernet token, SSO_ENCRYPTION_KEY: never returned, logged or backed up)
    and an optional discovery URL. SAML: issuer is the IdP entity id,
    idp_sso_url its HTTP-Redirect sign-in URL and idp_certificates its
    signing certificates (PEM, public). attribute_mapping names the claim /
    attribute holding the email. enforce_sso: password sign-in is refused
    (except break-glass owners with MFA) while an active config has it.
    """

    __tablename__ = "sso_configs"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    name = Column(String(100), nullable=False)
    protocol = Column(String(4), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)
    enforce_sso = Column(Boolean, nullable=False, default=False)
    issuer = Column(String(500), nullable=False)
    client_id = Column(String(255), nullable=True)
    client_secret_encrypted = Column(Text, nullable=True)
    discovery_url = Column(String(1000), nullable=True)
    idp_sso_url = Column(String(1000), nullable=True)
    idp_certificates = Column(JSON, nullable=True)
    attribute_mapping = Column(JSON, nullable=False)
    default_role = Column(String(10), nullable=False, default="VIEWER")
    jit_provisioning = Column(Boolean, nullable=False, default=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        # Target of the events' composite tenant key; also the company_id index.
        UniqueConstraint("company_id", "id", name="uq_sso_configs_company_id"),
        UniqueConstraint("company_id", "name", name="uq_sso_configs_company_name"),
        Index("ix_sso_configs_created_by", "created_by"),
        CheckConstraint("protocol IN ('OIDC', 'SAML')", name="ck_sso_configs_protocol"),
        CheckConstraint("default_role IN ('VIEWER', 'BUYER', 'ADMIN')", name="ck_sso_configs_default_role"),
    )


class SsoEvent(Base):
    """
    Short-lived SSO bookkeeping, keyed by the SHA-256 of a random value (never
    the value): STATE (a sign-in in progress: nonce, PKCE verifier, SAML
    request id), LOGIN_CODE (the one-time code the dashboard exchanges for
    tokens), SAML_ASSERTION / OIDC_NONCE (ids already used: a replay hits the
    unique key). Rows are deleted when used or purged after expires_at.
    """

    __tablename__ = "sso_events"

    id = Column(BigId, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    sso_config_id = Column(Integer, nullable=False)
    kind = Column(String(16), nullable=False)
    key = Column(String(64), nullable=False)
    data = Column(JSON, nullable=True)
    expires_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "sso_config_id"], ["sso_configs.company_id", "sso_configs.id"],
            name="fk_sso_events_config", ondelete="CASCADE",
        ),
        UniqueConstraint("kind", "key", name="uq_sso_events_kind_key"),
        Index("ix_sso_events_company_config", "company_id", "sso_config_id"),
        Index("ix_sso_events_expires_at", "expires_at"),
        CheckConstraint(
            "kind IN ('STATE', 'LOGIN_CODE', 'SAML_ASSERTION', 'OIDC_NONCE')", name="ck_sso_events_kind"
        ),
    )


class ScimToken(Base):
    """
    A company's SCIM bearer token (scdt_scim_<prefix>_<secret>). Only the
    prefix and the SHA-256 of the whole token are stored; it is shown once.
    """

    __tablename__ = "scim_tokens"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    name = Column(String(100), nullable=False)
    prefix = Column(String(16), nullable=False)
    hashed_token = Column(String(64), nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    last_used_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)
    revoked_by = Column(Integer, ForeignKey("users.id"), nullable=True)

    __table_args__ = (
        UniqueConstraint("prefix", name="uq_scim_tokens_prefix"),
        Index("ix_scim_tokens_company_created", "company_id", "created_at"),
        Index("ix_scim_tokens_created_by", "created_by"),
        Index("ix_scim_tokens_revoked_by", "revoked_by"),
    )


class ScimGroup(Base):
    """
    A group pushed by the identity provider. role (set by the OWNER, never
    OWNER itself) is what membership grants: a member's role is ADMIN when
    one of their groups maps to ADMIN, else VIEWER.
    """

    __tablename__ = "scim_groups"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    display_name = Column(String(255), nullable=False)
    external_id = Column(String(255), nullable=True)
    role = Column(String(10), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        # Target of the members' composite tenant key; also the company_id index.
        UniqueConstraint("company_id", "id", name="uq_scim_groups_company_id"),
        UniqueConstraint("company_id", "display_name", name="uq_scim_groups_company_name"),
        CheckConstraint("role IS NULL OR role IN ('VIEWER', 'BUYER', 'ADMIN')", name="ck_scim_groups_role"),
    )


class ScimGroupMember(Base):
    __tablename__ = "scim_group_members"

    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    group_id = Column(Integer, primary_key=True)
    user_id = Column(Integer, primary_key=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "group_id"], ["scim_groups.company_id", "scim_groups.id"],
            name="fk_scim_group_members_group", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "user_id"], ["users.company_id", "users.id"],
            name="fk_scim_group_members_user", ondelete="CASCADE",
        ),
        Index("ix_scim_group_members_company_user", "company_id", "user_id"),
    )


# ============================================================
# PRIVACY: RETENTION AND ACCOUNT DELETION (3.2, migration 0018)
# ============================================================

class PrivacySettings(Base):
    """
    A company's retention rules, applied by the nightly privacy job
    (core/privacy.py). A NULL retention keeps rows forever (the behaviour
    before 3.2); minimums are enforced by core.privacy.validate_settings.
    Audit-log IP addresses are masked (IPv4 /24, IPv6 /48) and user agents
    removed once a row is older than ip_mask_after_days.
    """

    __tablename__ = "privacy_settings"

    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True)
    audit_log_retention_days = Column(Integer, nullable=True)
    demand_history_retention_days = Column(Integer, nullable=True)
    alert_retention_days = Column(Integer, nullable=True)  # RESOLVED alerts and the notification log
    ip_mask_after_days = Column(Integer, nullable=False, default=30)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)
    updated_by = Column(Integer, ForeignKey("users.id"), nullable=True)

    __table_args__ = (
        Index("ix_privacy_settings_updated_by", "updated_by"),
        CheckConstraint("ip_mask_after_days >= 1", name="ck_privacy_settings_ip_mask"),
    )


class CompanyDeletionLog(Base):
    """
    The record that a company was hard-deleted, kept after the deletion
    (deliberately NO foreign key and no company_id column: the company is
    gone). No personal data: the former id, region, timestamps, how many rows
    each table lost, and the billing follow-up when the provider subscription
    could not be cancelled automatically (provider + opaque subscription id).
    """

    __tablename__ = "company_deletion_log"

    id = Column(Integer, primary_key=True)
    former_company_id = Column(Integer, nullable=False)
    region = Column(String(16), nullable=False)
    requested_at = Column(DateTime, nullable=True)
    scheduled_for = Column(DateTime, nullable=True)
    deleted_at = Column(DateTime, nullable=False, default=utcnow)
    row_counts = Column(JSON, nullable=False)
    total_rows = Column(Integer, nullable=False, default=0)
    billing_status = Column(String(20), nullable=False, default="NOT_NEEDED")  # NOT_NEEDED, CANCELLED, MANUAL
    billing_reference = Column(String(150), nullable=True)  # "<provider>:<subscription id>" when MANUAL
    backups_expire_at = Column(DateTime, nullable=True)  # the last backup holding the company rotates out

    __table_args__ = (
        Index("ix_company_deletion_log_former_company", "former_company_id"),
        CheckConstraint(
            "billing_status IN ('NOT_NEEDED', 'CANCELLED', 'MANUAL')", name="ck_company_deletion_log_billing"
        ),
    )


# ============================================================
# NETWORK MAP: GEOCODE CACHE (3.4)
# ============================================================

class GeocodeCache(Base):
    """
    Result of one address lookup, per company: addresses can be sensitive, so a lookup is never
    shared between companies. The address itself is not stored, only the SHA-256 of its normalised
    text (lookup_key). latitude / longitude NULL: the provider found nothing (retried after a week).
    """

    __tablename__ = "geocode_cache"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    provider = Column(String(30), nullable=False)
    lookup_key = Column(String(64), nullable=False)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        # Also the company_id index.
        UniqueConstraint("company_id", "provider", "lookup_key", name="uq_geocode_cache_company_provider_key"),
        CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL)", name="ck_geocode_cache_coordinates",
        ),
    )


# ============================================================
# EXTERNAL RISK SIGNALS (3.5)
# ============================================================

SIGNAL_EVENT_TYPES = ("WEATHER", "DISASTER", "NEWS", "PORT_CONGESTION", "GEOPOLITICAL")
SIGNAL_MATCH_KINDS = ("RADIUS", "COUNTRY", "NAME")


class ExternalEvent(Base):
    """
    One outside-world event from a signal provider (core/external_signals.py).

    company_id NULL: a GLOBAL event from a public feed (NWS, GDACS, ...). It holds no customer data, is fetched
    once for everybody and is visible to a company only through its signal_matches. company_id set: a news item
    from that company's own configured feed, stored only when it matched one of the company's suppliers; it is
    that company's data (exported and deleted with it). Unique per provider and external id (per company for
    news). The footprint is simplified to a point plus radius_km; events without a point match by country.
    """

    __tablename__ = "external_events"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=True)
    provider = Column(String(30), nullable=False)
    external_id = Column(String(300), nullable=False)
    type = Column(String(20), nullable=False)
    severity = Column(String(10), nullable=False)  # INFO, WARNING, CRITICAL
    severity_label = Column(String(40), nullable=True)  # the feed's own wording ("Red", "Severe")
    category = Column(String(100), nullable=True)  # "flood", "Tornado Warning", "news"
    title = Column(String(300), nullable=False)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    radius_km = Column(Float, nullable=False, default=0.0)
    country = Column(String(2), nullable=True)
    starts_at = Column(DateTime, nullable=True)
    ends_at = Column(DateTime, nullable=True)
    source_url = Column(String(500), nullable=True)
    fetched_at = Column(DateTime, nullable=False, default=utcnow)  # last time the feed listed it
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        Index(
            "uq_external_events_global", "provider", "external_id", unique=True,
            postgresql_where=text("company_id IS NULL"), sqlite_where=text("company_id IS NULL"),
        ),
        Index(
            "uq_external_events_company", "company_id", "provider", "external_id", unique=True,
            postgresql_where=text("company_id IS NOT NULL"), sqlite_where=text("company_id IS NOT NULL"),
        ),
        Index("ix_external_events_ends", "ends_at"),
        Index("ix_external_events_fetched", "fetched_at"),
        CheckConstraint(
            "type IN ('WEATHER', 'DISASTER', 'NEWS', 'PORT_CONGESTION', 'GEOPOLITICAL')", name="ck_external_events_type"
        ),
        CheckConstraint("severity IN ('INFO', 'WARNING', 'CRITICAL')", name="ck_external_events_severity"),
        CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL) AND (latitude IS NULL OR "
            "(latitude >= -90 AND latitude <= 90 AND longitude >= -180 AND longitude <= 180))",
            name="ck_external_events_coordinates",
        ),
    )


class SignalMatch(Base):
    """
    An event that touches one of a company's suppliers or locations: by distance (RADIUS), by country
    (COUNTRY, events with no point) or by supplier name (NAME, news). Unique per company, event and node, so a
    re-run never duplicates a match or its alert. alert_id: the EXTERNAL_EVENT alert raised for it.
    """

    __tablename__ = "signal_matches"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    event_id = Column(Integer, ForeignKey("external_events.id", ondelete="CASCADE"), nullable=False)
    supplier_id = Column(Integer, nullable=True)
    location_id = Column(Integer, nullable=True)
    match_kind = Column(String(10), nullable=False)
    distance_km = Column(Float, nullable=True)
    alert_id = Column(Integer, ForeignKey("alerts.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    last_seen_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "supplier_id"], ["suppliers.company_id", "suppliers.id"],
            name="fk_signal_matches_supplier", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "location_id"], ["locations.company_id", "locations.id"],
            name="fk_signal_matches_location", ondelete="CASCADE",
        ),
        Index(
            "uq_signal_matches_supplier", "company_id", "event_id", "supplier_id", unique=True,
            postgresql_where=text("supplier_id IS NOT NULL"), sqlite_where=text("supplier_id IS NOT NULL"),
        ),
        Index(
            "uq_signal_matches_location", "company_id", "event_id", "location_id", unique=True,
            postgresql_where=text("location_id IS NOT NULL"), sqlite_where=text("location_id IS NOT NULL"),
        ),
        Index("ix_signal_matches_event", "event_id"),
        Index("ix_signal_matches_company_supplier", "company_id", "supplier_id"),
        Index("ix_signal_matches_company_location", "company_id", "location_id"),
        Index("ix_signal_matches_alert", "alert_id"),
        CheckConstraint("(supplier_id IS NULL) <> (location_id IS NULL)", name="ck_signal_matches_node"),
        CheckConstraint("match_kind IN ('RADIUS', 'COUNTRY', 'NAME')", name="ck_signal_matches_kind"),
    )


class SignalFetchState(Base):
    """
    Cache and rate-limit state of one feed: ETag / Last-Modified for conditional requests, when it was last
    tried, and the failure count that backs the next attempt off. company_id NULL: a global provider feed
    (fetched once for all companies); set: one of that company's news feeds (source_key = SHA-256 of the URL).
    """

    __tablename__ = "signal_fetch_state"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=True)
    provider = Column(String(30), nullable=False)
    source_key = Column(String(64), nullable=False)
    etag = Column(String(300), nullable=True)
    last_modified = Column(String(100), nullable=True)
    last_attempt_at = Column(DateTime, nullable=True)
    last_success_at = Column(DateTime, nullable=True)
    last_status = Column(String(15), nullable=True)  # OK, NOT_MODIFIED, ERROR
    last_error = Column(String(300), nullable=True)  # safe text, never a URL with a query
    last_count = Column(Integer, nullable=False, default=0)
    failures = Column(Integer, nullable=False, default=0)

    __table_args__ = (
        Index(
            "uq_signal_fetch_state_global", "provider", "source_key", unique=True,
            postgresql_where=text("company_id IS NULL"), sqlite_where=text("company_id IS NULL"),
        ),
        Index(
            "uq_signal_fetch_state_company", "company_id", "provider", "source_key", unique=True,
            postgresql_where=text("company_id IS NOT NULL"), sqlite_where=text("company_id IS NOT NULL"),
        ),
    )


class SignalSettings(Base):
    """
    Per-company signal settings (a row is created on first use). external_risk_weight 0 switches the external
    component off (0-1, default 0.2). Radii are added to the event's own footprint. news_feeds: https URLs of
    RSS / Atom feeds (validated, SSRF-checked on every fetch). alert_min_severity: lowest severity that raises
    an alert (the risk score always counts all active matches).
    """

    __tablename__ = "signal_settings"

    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True)
    enabled = Column(Boolean, nullable=False, default=True)
    external_risk_weight = Column(Float, nullable=False, default=0.2)
    weather_radius_km = Column(Float, nullable=False, default=50.0)
    disaster_radius_km = Column(Float, nullable=False, default=100.0)
    news_feeds = Column(JSON, nullable=True)
    alert_min_severity = Column(String(10), nullable=False, default="WARNING")
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        CheckConstraint("external_risk_weight >= 0 AND external_risk_weight <= 1", name="ck_signal_settings_weight"),
        CheckConstraint("weather_radius_km >= 0 AND disaster_radius_km >= 0", name="ck_signal_settings_radius"),
        CheckConstraint("alert_min_severity IN ('INFO', 'WARNING', 'CRITICAL')", name="ck_signal_settings_severity"),
    )


# ============================================================
# TARIFFS (3.6): duty rates the customer maintains
# ============================================================

class DutyRate(Base):
    """
    Import duty for goods of an HS code prefix, from origin_country into
    destination_country, in percent of the customs value, for
    [effective_from, effective_to] (NULL ends are open). Entered by the
    customer or imported from CSV: no rate is built in. For one
    (prefix, origin, destination) the periods may not overlap (checked by
    core/duty_rates.py); the longest matching prefix wins at lookup time.
    """

    __tablename__ = "duty_rates"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)

    hs_code_prefix = Column(String(10), nullable=False)
    origin_country = Column(String(2), nullable=False)
    destination_country = Column(String(2), nullable=False)
    rate_percent = Column(DutyRatePercent, nullable=False)
    effective_from = Column(Date, nullable=True)  # NULL: since always
    effective_to = Column(Date, nullable=True)  # NULL: no end date
    note = Column(String(200), nullable=True)

    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        Index("ix_duty_rates_company_lookup", "company_id", "origin_country", "destination_country"),
        CheckConstraint("rate_percent >= 0 AND rate_percent <= 1000", name="ck_duty_rates_rate"),
        CheckConstraint(
            "effective_from IS NULL OR effective_to IS NULL OR effective_to >= effective_from",
            name="ck_duty_rates_window",
        ),
        CheckConstraint("origin_country <> destination_country", name="ck_duty_rates_countries"),
    )


# ============================================================
# ESG (3.7): emission factors and supplier lanes
# ============================================================

class EmissionFactor(Base):
    """
    An emission factor the customer is licensed to use (nothing is built in; `source` says where it comes
    from). SPEND: kgCO2e per unit of `currency` spent on `category` (optionally for suppliers in `country`),
    `factor_year` is the price year of the currency. TRANSPORT: kgCO2e per tonne-km for `mode`
    (ROAD, RAIL, SEA, AIR), optionally for suppliers in `country`. Valid [valid_from, valid_to] (NULL ends
    are open). For one (kind, category or mode, country) the periods may not overlap (core/emissions.py);
    the most specific factor (country given) wins at lookup time.
    """

    __tablename__ = "emission_factors"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)

    kind = Column(String(10), nullable=False)  # SPEND | TRANSPORT
    category = Column(String(100), nullable=True)  # SPEND only
    mode = Column(String(10), nullable=True)  # TRANSPORT only
    country = Column(String(2), nullable=True)  # NULL: any country
    unit = Column(String(40), nullable=False)  # "kgCO2e/<currency>" or "kgCO2e/tkm"
    currency = Column(String(3), nullable=True)  # SPEND only: the currency the factor is per unit of
    factor_year = Column(Integer, nullable=True)
    value = Column(EmissionValue, nullable=False)
    source = Column(String(200), nullable=True)
    notes = Column(String(500), nullable=True)
    valid_from = Column(Date, nullable=True)
    valid_to = Column(Date, nullable=True)

    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        Index("ix_emission_factors_company_kind", "company_id", "kind"),
        CheckConstraint("kind IN ('SPEND', 'TRANSPORT')", name="ck_emission_factors_kind"),
        CheckConstraint(
            "(kind = 'SPEND' AND category IS NOT NULL AND currency IS NOT NULL AND mode IS NULL) OR "
            "(kind = 'TRANSPORT' AND mode IS NOT NULL AND category IS NULL AND currency IS NULL)",
            name="ck_emission_factors_shape",
        ),
        CheckConstraint(
            "mode IS NULL OR mode IN ('ROAD', 'RAIL', 'SEA', 'AIR')", name="ck_emission_factors_mode",
        ),
        CheckConstraint("value >= 0", name="ck_emission_factors_value"),
        CheckConstraint(
            "valid_from IS NULL OR valid_to IS NULL OR valid_to >= valid_from", name="ck_emission_factors_window",
        ),
    )


class SupplierLane(Base):
    """
    How goods travel from a supplier to a receiving location: the transport mode and, optionally, the
    distance in km. Without distance_km the great-circle distance between the two coordinates times the
    detour factor is used (core/emissions.py). One lane per supplier and location.
    """

    __tablename__ = "supplier_lanes"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    supplier_id = Column(Integer, nullable=False)
    location_id = Column(Integer, nullable=False)

    mode = Column(String(10), nullable=False)
    distance_km = Column(Numeric(14, 4), nullable=True)
    notes = Column(String(500), nullable=True)

    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "supplier_id"], ["suppliers.company_id", "suppliers.id"],
            name="fk_supplier_lanes_supplier", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "location_id"], ["locations.company_id", "locations.id"],
            name="fk_supplier_lanes_location", ondelete="CASCADE",
        ),
        UniqueConstraint("company_id", "supplier_id", "location_id", name="uq_supplier_lanes_pair"),
        Index("ix_supplier_lanes_company_location", "company_id", "location_id"),
        CheckConstraint("mode IN ('ROAD', 'RAIL', 'SEA', 'AIR')", name="ck_supplier_lanes_mode"),
        CheckConstraint("distance_km IS NULL OR distance_km > 0", name="ck_supplier_lanes_distance"),
    )


# ============================================================
# ROI DASHBOARD (3.8, migration 0023)
# ============================================================

ROI_BASELINE_SOURCES = ("IMPORT", "FIRST_SNAPSHOT", "MANUAL")


class RoiBaseline(Base):
    """
    The company's onboarding baseline, captured once (never overwritten by the system; only an OWNER
    can recapture it): stock value, excess stock value, product count and forecast WMAPE as they were when
    the company started, in the base currency of that day. The ROI dashboard measures improvement against it.
    detail lists the products carrying the most excess value, so the baseline can be traced too.
    """

    __tablename__ = "roi_baselines"

    id = Column(Integer, primary_key=True)
    # Unique: one baseline per company (also the company_id index).
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    captured_at = Column(DateTime, nullable=False, default=utcnow)
    as_of = Column(Date, nullable=False)  # the day the figures describe
    source = Column(String(20), nullable=False)  # IMPORT (first import), FIRST_SNAPSHOT (history), MANUAL (recapture)
    method_version = Column(String(20), nullable=False)
    base_currency = Column(String(3), nullable=False)
    inventory_value = Column(Money, nullable=False)  # at cost
    excess_value = Column(Money, nullable=False)  # above reorder point + excess_cover_days of demand
    excess_cover_days = Column(Integer, nullable=False)
    products = Column(Integer, nullable=False)
    products_valued = Column(Integer, nullable=False)  # products with a cost, i.e. counted in the values
    products_with_demand = Column(Integer, nullable=False)  # products that can have excess (demand known)
    forecast_wmape = Column(Float, nullable=True)  # NULL: no accuracy figure existed yet
    forecast_wmape_as_of = Column(Date, nullable=True)
    detail = Column(JSON, nullable=True)
    captured_by = Column(Integer, ForeignKey("users.id"), nullable=True)  # NULL: automatic

    __table_args__ = (
        UniqueConstraint("company_id", name="uq_roi_baselines_company"),
        Index("ix_roi_baselines_captured_by", "captured_by"),
        CheckConstraint("source IN ('IMPORT', 'FIRST_SNAPSHOT', 'MANUAL')", name="ck_roi_baselines_source"),
        CheckConstraint("inventory_value >= 0 AND excess_value >= 0", name="ck_roi_baselines_values"),
    )


class RoiMonthly(Base):
    """A computed month of ROI metrics (cache): written by the nightly job for the current and previous month."""

    __tablename__ = "roi_monthly"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    month = Column(Date, nullable=False)  # first day of the month
    metrics = Column(JSON, nullable=False)
    computed_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        # Also the company_id index.
        UniqueConstraint("company_id", "month", name="uq_roi_monthly_company_month"),
    )


# ============================================================
# PURCHASE ORDER WORKFLOW AND SUPPLIER PORTAL (3.9, migration 0024)
# ============================================================

PO_EVENT_ACTIONS = (
    "CREATE", "EDIT", "SUBMIT", "APPROVE", "REJECT", "SEND", "CONFIRM", "PROPOSE", "ACCEPT_PROPOSAL",
    "REJECT_PROPOSAL", "ETA", "RECEIVE", "CLOSE", "CANCEL", "SYNC",
)
PO_ACTOR_TYPES = ("USER", "API_KEY", "SUPPLIER", "SYSTEM", "INTEGRATION")
PO_APPROVER_ROLES = ("ADMIN", "OWNER")


class PurchaseOrderEvent(Base):
    """
    The history of a purchase order: one row per transition or supplier update, append-only (the
    application never updates or deletes a row; rows go with their order or their company). actor_type
    says who acted: a USER (actor_user_id), an API_KEY (actor_user_id = its creator, data.api_key_id), a
    SUPPLIER contact (actor_contact_id), the SYSTEM or an INTEGRATION (ERP sync). note: free text from
    the actor; internal (company side only) except the supplier's own notes.
    """

    __tablename__ = "purchase_order_events"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    purchase_order_id = Column(Integer, nullable=False)
    action = Column(String(20), nullable=False)
    from_status = Column(String(20), nullable=True)  # NULL: the order was created
    to_status = Column(String(20), nullable=False)
    actor_type = Column(String(12), nullable=False)
    actor_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    actor_contact_id = Column(Integer, ForeignKey("supplier_contacts.id", ondelete="SET NULL"), nullable=True)
    note = Column(String(1000), nullable=True)
    data = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "purchase_order_id"], ["purchase_orders.company_id", "purchase_orders.id"],
            name="fk_purchase_order_events_order", ondelete="CASCADE",
        ),
        # Also the company_id index.
        Index("ix_purchase_order_events_company_order", "company_id", "purchase_order_id", "id"),
        Index("ix_purchase_order_events_actor_user", "actor_user_id"),
        Index("ix_purchase_order_events_actor_contact", "actor_contact_id"),
        CheckConstraint(
            "actor_type IN ('USER', 'API_KEY', 'SUPPLIER', 'SYSTEM', 'INTEGRATION')",
            name="ck_purchase_order_events_actor_type",
        ),
    )


class PoApprovalRule(Base):
    """
    Orders whose value (quantity x unit cost, in the company's base currency) is at least min_amount
    need approval by required_role (ADMIN: an ADMIN or the OWNER; OWNER: the OWNER). The strictest
    active rule that applies wins. An order without a cost needs the strictest role of all active rules.
    Managed by the OWNER.
    """

    __tablename__ = "po_approval_rules"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    min_amount = Column(Money, nullable=False)
    required_role = Column(String(10), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        Index("ix_po_approval_rules_created_by", "created_by"),
        CheckConstraint("min_amount >= 0", name="ck_po_approval_rules_amount"),
        CheckConstraint("required_role IN ('ADMIN', 'OWNER')", name="ck_po_approval_rules_role"),
    )


class SupplierContact(Base):
    """
    A person at a supplier who uses the supplier portal (/portal). A separate principal: never a row
    in users, so no user-role code path can grant it company access. Scoped to ONE supplier of ONE
    company; sees only that supplier's placed orders. Invited by an ADMIN: the invitation token is
    stored as a SHA-256 hash only, single use, expiring; accepting it sets the password (Argon2).
    session_version is in every portal access token and is bumped on deactivation and password changes,
    so old tokens stop working at once. failed_logins / locked_until: lockout after repeated failures.
    """

    __tablename__ = "supplier_contacts"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    supplier_id = Column(Integer, nullable=False)
    email = Column(String(320), nullable=False)  # lower case
    name = Column(String(200), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    password_hash = Column(String(255), nullable=True)  # NULL until the invitation is accepted
    invite_token_hash = Column(String(64), nullable=True)
    invite_expires_at = Column(DateTime, nullable=True)
    invited_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    invited_at = Column(DateTime, nullable=True)
    accepted_at = Column(DateTime, nullable=True)
    last_login_at = Column(DateTime, nullable=True)
    failed_logins = Column(Integer, nullable=False, default=0, server_default=text("0"))
    locked_until = Column(DateTime, nullable=True)
    session_version = Column(Integer, nullable=False, default=0, server_default=text("0"))
    deactivated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "supplier_id"], ["suppliers.company_id", "suppliers.id"],
            name="fk_supplier_contacts_supplier", ondelete="CASCADE",
        ),
        # Also the company_id index.
        UniqueConstraint("company_id", "email", name="uq_supplier_contacts_company_email"),
        # Target of the portal sessions' composite tenant key.
        UniqueConstraint("company_id", "id", name="uq_supplier_contacts_company_id"),
        Index("ix_supplier_contacts_company_supplier", "company_id", "supplier_id"),
        Index("ix_supplier_contacts_email", "email"),
        Index("uq_supplier_contacts_invite_token", "invite_token_hash", unique=True),
        Index("ix_supplier_contacts_invited_by", "invited_by"),
        CheckConstraint("failed_logins >= 0", name="ck_supplier_contacts_failed_logins"),
    )


class SupplierPortalSession(Base):
    """A supplier contact's refresh token (its jti), rotated on every use; revoked on logout or deactivation."""

    __tablename__ = "supplier_portal_sessions"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    contact_id = Column(Integer, nullable=False)
    jti = Column(String(64), nullable=False, unique=True)
    expires_at = Column(DateTime, nullable=False)
    revoked_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "contact_id"], ["supplier_contacts.company_id", "supplier_contacts.id"],
            name="fk_supplier_portal_sessions_contact", ondelete="CASCADE",
        ),
        # Also the company_id index.
        Index("ix_supplier_portal_sessions_company_contact", "company_id", "contact_id"),
    )


# 3.10: saved what-if scenarios.
SCENARIO_SCOPES = ("PRODUCT", "LOCATION", "SUPPLIER", "NETWORK")
SCENARIO_KINDS = ("SIMULATION", "DISRUPTION")
SCENARIO_STATUSES = ("DRAFT", "QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED")
SCENARIO_VISIBILITIES = ("PRIVATE", "COMPANY")


class Scenario(Base):
    """
    A saved what-if (3.10): scope (one product, a location, a supplier or the whole network), the engine
    (kind: SIMULATION = core.simulation per product, DISRUPTION = a supplier / location closure over the
    products it affects), validated parameters and the bounded results of the last run. Small scopes run
    inline; large ones are QUEUED and picked up by the worker (core/scenarios.py), which reports progress.
    visibility PRIVATE: its creator and the company's OWNER / ADMIN; COMPANY: every user of the company,
    read-only. updated_at doubles as the worker's heartbeat (a RUNNING scenario that stops updating is
    retried, then failed).
    """

    __tablename__ = "scenarios"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    name = Column(String(120), nullable=False)
    description = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    scope = Column(String(10), nullable=False)
    product_id = Column(Integer, nullable=True)
    location_id = Column(Integer, nullable=True)
    supplier_id = Column(Integer, nullable=True)
    kind = Column(String(12), nullable=False)
    parameters = Column(JSON, nullable=False)
    results = Column(JSON, nullable=True)
    status = Column(String(10), nullable=False, default="DRAFT", server_default=text("'DRAFT'"))
    progress = Column(Integer, nullable=False, default=0, server_default=text("0"))
    processed_items = Column(Integer, nullable=False, default=0, server_default=text("0"))
    total_items = Column(Integer, nullable=False, default=0, server_default=text("0"))
    attempts = Column(Integer, nullable=False, default=0, server_default=text("0"))
    cancel_requested = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    error = Column(String(300), nullable=True)  # exception class only: never data
    visibility = Column(String(10), nullable=False, default="PRIVATE", server_default=text("'PRIVATE'"))
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)
    queued_at = Column(DateTime, nullable=True)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "product_id"], ["products.company_id", "products.id"],
            name="fk_scenarios_product", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "location_id"], ["locations.company_id", "locations.id"],
            name="fk_scenarios_location", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "supplier_id"], ["suppliers.company_id", "suppliers.id"],
            name="fk_scenarios_supplier", ondelete="CASCADE",
        ),
        Index("ix_scenarios_company_status", "company_id", "status"),
        Index("ix_scenarios_company_created_by", "company_id", "created_by"),
        Index("ix_scenarios_created_by", "created_by"),
        Index("ix_scenarios_status_updated", "status", "updated_at"),
        CheckConstraint("scope IN ('PRODUCT', 'LOCATION', 'SUPPLIER', 'NETWORK')", name="ck_scenarios_scope"),
        CheckConstraint("kind IN ('SIMULATION', 'DISRUPTION')", name="ck_scenarios_kind"),
        CheckConstraint(
            "status IN ('DRAFT', 'QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')", name="ck_scenarios_status"
        ),
        CheckConstraint("visibility IN ('PRIVATE', 'COMPANY')", name="ck_scenarios_visibility"),
        CheckConstraint("progress >= 0 AND progress <= 100", name="ck_scenarios_progress"),
        CheckConstraint(
            "(scope = 'PRODUCT' AND product_id IS NOT NULL AND supplier_id IS NULL)"
            " OR (scope = 'LOCATION' AND location_id IS NOT NULL AND product_id IS NULL AND supplier_id IS NULL)"
            " OR (scope = 'SUPPLIER' AND supplier_id IS NOT NULL AND product_id IS NULL AND location_id IS NULL)"
            " OR (scope = 'NETWORK' AND product_id IS NULL AND location_id IS NULL AND supplier_id IS NULL)",
            name="ck_scenarios_scope_ids",
        ),
    )
