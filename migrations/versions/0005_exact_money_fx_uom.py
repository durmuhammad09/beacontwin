"""Exact money and quantities, dated FX rates, units of measure, product unit cost.

Upgrade
    0. Pre-check: abort (changing nothing) if any value cannot be stored as
       NUMERIC(18,4): NaN, +/-Infinity, |value| >= 1e14, or a negative price.
    1. Money and quantity columns Float -> NUMERIC(18,4). Each ALTER runs in
       its own transaction, so the long demand_history rewrite does not keep
       the other tables locked. demand_history is rewritten in full and is
       locked against reads and writes while that runs: plan a maintenance
       window (README: Upgrading).
    2. products: base_uom ('EA'), unit_cost (NULL), price_currency and
       cost_currency (the company's base currency).
    3. supplier_products: purchase_uom (the product's base unit) and
       uom_factor (1), so existing offers mean exactly what they did.
    4. purchase_orders: unit_cost and currency (NULL for existing orders).
    5. fx_rates, filled from currency_rates (1 X = rate base) as rates
       effective since 1900-01-01, so current reports do not change;
       currency_rates is dropped.

Every step checks whether it already ran, so an interrupted upgrade can be re-run.

Downgrade
    Converts offers bought in another unit back to per-base-unit cost, MOQ
    and multiple (their meaning before 0005), goes back to double precision,
    drops the new columns and fx_rates, and rebuilds currency_rates from
    each company's latest rate to its base currency. Product base units,
    product standard costs, PO costs and rate history are lost.

Revision ID: 0005
Revises: 0004
Create Date: 2026-10-16
"""

import sqlalchemy as sa
from alembic import op


revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


NUMERIC_COLUMNS = [
    # (table, column, precision, scale); demand_history last: the long one
    ("products", "price", 18, 4),
    ("products", "inventory", 18, 4),
    ("products", "daily_demand", 18, 4),
    ("supplier_products", "unit_cost", 18, 4),
    ("supplier_products", "moq", 18, 4),
    ("supplier_products", "order_multiple", 18, 4),
    ("inventory_levels", "on_hand", 18, 4),
    ("inventory_levels", "reserved", 18, 4),
    ("inventory_levels", "safety_stock_override", 18, 4),
    ("purchase_orders", "quantity", 18, 4),
    ("demand_history", "quantity", 18, 4),
]

LIMIT = "99999999999999"  # largest magnitude NUMERIC(18,4) can hold, rounded down


def _insp():
    return sa.inspect(op.get_bind())


def _tables():
    return set(_insp().get_table_names())


def _columns(table):
    return {c["name"]: c for c in _insp().get_columns(table)}


def _checks(table):
    return {c["name"] for c in _insp().get_check_constraints(table)}


def _indexes(table):
    return {i["name"] for i in _insp().get_indexes(table)}


def _is_numeric(table, column):
    return isinstance(_columns(table)[column]["type"], sa.Numeric) and not isinstance(
        _columns(table)[column]["type"], sa.Float
    )


def _precheck() -> None:
    problems = []
    bind = op.get_bind()

    for table, column, _, _ in NUMERIC_COLUMNS:
        if _is_numeric(table, column):
            continue

        # NaN compares greater than every number in PostgreSQL, so it fails
        # the BETWEEN as well; so do +/-Infinity.
        bad = bind.execute(
            sa.text(
                f"SELECT count(*) FROM {table} WHERE {column} IS NOT NULL "  # noqa: S608 (fixed names)
                f"AND NOT ({column} BETWEEN -{LIMIT} AND {LIMIT})"
            )
        ).scalar()

        if bad:
            problems.append(f"{table}.{column}: {bad} row(s) are NaN, infinite or too large")

    if not _is_numeric("products", "price"):
        negative = bind.execute(sa.text("SELECT count(*) FROM products WHERE price < 0")).scalar()

        if negative:
            problems.append(f"products.price: {negative} negative price(s)")

    if problems:
        raise RuntimeError(
            "Migration 0005 stopped before changing anything. Fix these values first "
            "(set them to a valid number), then run the upgrade again:\n  - " + "\n  - ".join(problems)
        )


def upgrade() -> None:
    _precheck()

    # 1. Float -> NUMERIC, one committed statement per column ---------------
    with op.get_context().autocommit_block():
        for table, column, precision, scale in NUMERIC_COLUMNS:
            if not _is_numeric(table, column):
                op.alter_column(
                    table,
                    column,
                    type_=sa.Numeric(precision, scale),
                    postgresql_using=f"{column}::numeric({precision},{scale})",
                )

    # 2. products --------------------------------------------------------
    columns = _columns("products")

    if "base_uom" not in columns:
        op.add_column("products", sa.Column("base_uom", sa.String(10), nullable=False, server_default="EA"))

    if "unit_cost" not in columns:
        op.add_column("products", sa.Column("unit_cost", sa.Numeric(18, 4), nullable=True))

    for name in ("price_currency", "cost_currency"):
        if name not in columns:
            op.add_column("products", sa.Column(name, sa.String(3), nullable=False, server_default="USD"))
            op.execute(
                f"UPDATE products SET {name} = COALESCE("  # noqa: S608 (fixed names)
                "(SELECT s.base_currency FROM company_settings s WHERE s.company_id = products.company_id), 'USD')"
            )

    checks = _checks("products")

    if "ck_products_price" not in checks:
        op.create_check_constraint("ck_products_price", "products", "price >= 0")

    if "ck_products_unit_cost" not in checks:
        op.create_check_constraint("ck_products_unit_cost", "products", "unit_cost IS NULL OR unit_cost >= 0")

    # 3. supplier_products -----------------------------------------------
    columns = _columns("supplier_products")

    if "purchase_uom" not in columns:
        op.add_column(
            "supplier_products", sa.Column("purchase_uom", sa.String(10), nullable=False, server_default="EA")
        )
        op.execute(
            "UPDATE supplier_products SET purchase_uom = p.base_uom FROM products p "
            "WHERE p.id = supplier_products.product_id AND p.company_id = supplier_products.company_id"
        )

    if "uom_factor" not in columns:
        op.add_column(
            "supplier_products", sa.Column("uom_factor", sa.Numeric(18, 6), nullable=False, server_default="1")
        )

    if "ck_supplier_products_uom_factor" not in _checks("supplier_products"):
        op.create_check_constraint("ck_supplier_products_uom_factor", "supplier_products", "uom_factor > 0")

    # 4. purchase_orders --------------------------------------------------
    columns = _columns("purchase_orders")

    if "unit_cost" not in columns:
        op.add_column("purchase_orders", sa.Column("unit_cost", sa.Numeric(18, 4), nullable=True))

    if "currency" not in columns:
        op.add_column("purchase_orders", sa.Column("currency", sa.String(3), nullable=True))

    checks = _checks("purchase_orders")

    if "ck_purchase_orders_unit_cost" not in checks:
        op.create_check_constraint(
            "ck_purchase_orders_unit_cost", "purchase_orders", "unit_cost IS NULL OR unit_cost >= 0"
        )

    if "ck_purchase_orders_cost_currency" not in checks:
        op.create_check_constraint(
            "ck_purchase_orders_cost_currency", "purchase_orders", "(unit_cost IS NULL) = (currency IS NULL)"
        )

    # 5. fx_rates ----------------------------------------------------------
    if "fx_rates" not in _tables():
        op.create_table(
            "fx_rates",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=True),
            sa.Column("from_currency", sa.String(3), nullable=False),
            sa.Column("to_currency", sa.String(3), nullable=False),
            sa.Column("rate", sa.Numeric(20, 10), nullable=False),
            sa.Column("effective_date", sa.Date(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.CheckConstraint("rate > 0", name="ck_fx_rates_positive"),
            sa.CheckConstraint("from_currency <> to_currency", name="ck_fx_rates_pair"),
        )

    indexes = _indexes("fx_rates")

    if "uq_fx_rates_company" not in indexes:
        op.create_index(
            "uq_fx_rates_company", "fx_rates", ["company_id", "from_currency", "to_currency", "effective_date"],
            unique=True, postgresql_where=sa.text("company_id IS NOT NULL"),
            sqlite_where=sa.text("company_id IS NOT NULL"),
        )

    if "uq_fx_rates_global" not in indexes:
        op.create_index(
            "uq_fx_rates_global", "fx_rates", ["from_currency", "to_currency", "effective_date"],
            unique=True, postgresql_where=sa.text("company_id IS NULL"),
            sqlite_where=sa.text("company_id IS NULL"),
        )

    if "currency_rates" in _tables():
        op.execute(
            "INSERT INTO fx_rates (company_id, from_currency, to_currency, rate, effective_date, created_at) "
            "SELECT r.company_id, r.currency, s.base_currency, r.rate_to_base, DATE '1900-01-01', CURRENT_TIMESTAMP "
            "FROM currency_rates r JOIN company_settings s ON s.company_id = r.company_id "
            "WHERE r.currency <> s.base_currency "
            "AND NOT EXISTS (SELECT 1 FROM fx_rates f WHERE f.company_id = r.company_id "
            "  AND f.from_currency = r.currency AND f.to_currency = s.base_currency "
            "  AND f.effective_date = DATE '1900-01-01')"
        )
        op.drop_table("currency_rates")


def downgrade() -> None:
    tables = _tables()

    # currency_rates back, from each company's latest rate to its base currency.
    if "currency_rates" not in tables:
        op.create_table(
            "currency_rates",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("currency", sa.String(3), nullable=False),
            sa.Column("rate_to_base", sa.Float(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("company_id", "currency", name="uq_currency_rate"),
            sa.CheckConstraint("rate_to_base > 0", name="ck_currency_rate_positive"),
        )

    if "fx_rates" in tables:
        op.execute(
            "INSERT INTO currency_rates (company_id, currency, rate_to_base, updated_at) "
            "SELECT DISTINCT ON (f.company_id, f.from_currency) f.company_id, f.from_currency, f.rate, CURRENT_TIMESTAMP "
            "FROM fx_rates f JOIN company_settings s ON s.company_id = f.company_id "
            "WHERE f.company_id IS NOT NULL AND f.to_currency = s.base_currency "
            "ORDER BY f.company_id, f.from_currency, f.effective_date DESC"
        )
        op.drop_table("fx_rates")

    # Offers bought in another unit: before 0005 everything was per base unit,
    # so convert cost, MOQ and multiple back instead of silently changing
    # their meaning (627.00 per case of 12 must become 52.25 per each).
    if "uom_factor" in _columns("supplier_products"):
        op.execute(
            "UPDATE supplier_products SET "
            "unit_cost = round(unit_cost / uom_factor, 4), "
            "moq = round(moq * uom_factor, 4), "
            "order_multiple = round(order_multiple * uom_factor, 4) "
            "WHERE uom_factor <> 1"
        )

    for table, names, checks in (
        ("purchase_orders", ("unit_cost", "currency"),
         ("ck_purchase_orders_unit_cost", "ck_purchase_orders_cost_currency")),
        ("supplier_products", ("purchase_uom", "uom_factor"), ("ck_supplier_products_uom_factor",)),
        ("products", ("base_uom", "unit_cost", "price_currency", "cost_currency"),
         ("ck_products_price", "ck_products_unit_cost")),
    ):
        existing_checks = _checks(table)

        for check in checks:
            if check in existing_checks:
                op.drop_constraint(check, table, type_="check")

        existing = _columns(table)

        for name in names:
            if name in existing:
                op.drop_column(table, name)

    with op.get_context().autocommit_block():
        for table, column, _, _ in NUMERIC_COLUMNS:
            if _is_numeric(table, column):
                op.alter_column(
                    table, column, type_=sa.Float(), postgresql_using=f"{column}::double precision"
                )
