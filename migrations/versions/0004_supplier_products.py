"""Several suppliers per product: supplier_products, currency_rates, sourcing settings.

Upgrade
    1. UNIQUE (company_id, id) on suppliers, the target of composite tenant FKs
    2. company_settings: supplier_selection_rule (PREFERRED), base_currency (USD),
       concentration_high_share (0.50), concentration_medium_share (0.30)
    3. currency_rates table
    4. supplier_products table; each product's current supplier_id becomes a
       preferred offer in the company's base currency, with no known cost and
       the supplier's default lead time. products.supplier_id is kept and stays
       equal to the preferred supplier.

    Products whose supplier_id points at another company's supplier (possible
    only in data written before tenant checks existed) get no offer; their
    number is printed so they can be fixed by hand.

Every step checks whether it already ran, so an interrupted upgrade can be re-run.

Downgrade
    Drops the new tables and columns. products.supplier_id still holds the
    preferred supplier; extra offers, costs and terms are lost.

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-16
"""

import sqlalchemy as sa
from alembic import op


revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def _insp():
    return sa.inspect(op.get_bind())


def _tables():
    return set(_insp().get_table_names())


def _columns(table):
    return {c["name"] for c in _insp().get_columns(table)}


def _uniques(table):
    return {u["name"] for u in _insp().get_unique_constraints(table)}


def _checks(table):
    return {c["name"] for c in _insp().get_check_constraints(table)}


SETTINGS_COLUMNS = [
    ("supplier_selection_rule", sa.String(20), "PREFERRED"),
    ("base_currency", sa.String(3), "USD"),
    ("concentration_high_share", sa.Float(), "0.5"),
    ("concentration_medium_share", sa.Float(), "0.3"),
]


def upgrade() -> None:
    tables = _tables()

    # 1. Composite-FK target on suppliers ------------------------------
    if "uq_supplier_company_id" not in _uniques("suppliers"):
        op.create_unique_constraint("uq_supplier_company_id", "suppliers", ["company_id", "id"])

    # 2. Sourcing settings (server defaults fill existing rows) ---------
    existing = _columns("company_settings")

    for name, type_, default in SETTINGS_COLUMNS:
        if name not in existing:
            op.add_column(
                "company_settings",
                sa.Column(name, type_, nullable=False, server_default=default),
            )

    if "ck_settings_selection_rule" not in _checks("company_settings"):
        op.create_check_constraint(
            "ck_settings_selection_rule",
            "company_settings",
            "supplier_selection_rule IN ('PREFERRED', 'CHEAPEST', 'FASTEST', 'BEST_SCORE')",
        )

    # 3. currency_rates ---------------------------------------------------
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

    # 4. supplier_products -----------------------------------------------
    if "supplier_products" not in tables:
        op.create_table(
            "supplier_products",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("supplier_id", sa.Integer(), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=False),
            sa.Column("supplier_sku", sa.String(100), nullable=True),
            sa.Column("unit_cost", sa.Float(), nullable=True),
            sa.Column("currency", sa.String(3), nullable=False, server_default="USD"),
            sa.Column("lead_time_days", sa.Float(), nullable=True),
            sa.Column("moq", sa.Float(), nullable=True),
            sa.Column("order_multiple", sa.Float(), nullable=True),
            sa.Column("is_preferred", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("valid_from", sa.Date(), nullable=True),
            sa.Column("valid_to", sa.Date(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(
                ["company_id", "supplier_id"],
                ["suppliers.company_id", "suppliers.id"],
                name="fk_supplier_products_supplier",
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "product_id"],
                ["products.company_id", "products.id"],
                name="fk_supplier_products_product",
                ondelete="CASCADE",
            ),
            sa.CheckConstraint("unit_cost IS NULL OR unit_cost >= 0", name="ck_supplier_products_unit_cost"),
            sa.CheckConstraint(
                "lead_time_days IS NULL OR (lead_time_days >= 0 AND lead_time_days <= 365)",
                name="ck_supplier_products_lead_time",
            ),
            sa.CheckConstraint("moq IS NULL OR moq > 0", name="ck_supplier_products_moq"),
            sa.CheckConstraint("order_multiple IS NULL OR order_multiple > 0", name="ck_supplier_products_multiple"),
            sa.CheckConstraint(
                "valid_from IS NULL OR valid_to IS NULL OR valid_to >= valid_from",
                name="ck_supplier_products_validity",
            ),
        )
        op.create_index(
            "ix_supplier_products_company_product", "supplier_products", ["company_id", "product_id"]
        )
        op.create_index(
            "ix_supplier_products_company_supplier", "supplier_products", ["company_id", "supplier_id"]
        )

    # Backfill: the current supplier becomes the preferred offer. The join
    # requires the supplier to belong to the product's company.
    op.execute(
        "INSERT INTO supplier_products "
        "(company_id, supplier_id, product_id, currency, is_preferred, created_at, updated_at) "
        "SELECT p.company_id, p.supplier_id, p.id, COALESCE(cs.base_currency, 'USD'), true, "
        "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP "
        "FROM products p "
        "JOIN suppliers s ON s.id = p.supplier_id AND s.company_id = p.company_id "
        "LEFT JOIN company_settings cs ON cs.company_id = p.company_id "
        "WHERE NOT EXISTS (SELECT 1 FROM supplier_products sp "
        "                  WHERE sp.company_id = p.company_id AND sp.product_id = p.id "
        "                    AND sp.supplier_id = p.supplier_id)"
    )

    skipped = op.get_bind().execute(
        sa.text(
            "SELECT count(*) FROM products p JOIN suppliers s ON s.id = p.supplier_id "
            "WHERE s.company_id <> p.company_id"
        )
    ).scalar()

    if skipped:
        print(
            f"WARNING: {skipped} product(s) reference another company's supplier and got no "
            "supplier offer. Find them with: SELECT p.id, p.company_id FROM products p JOIN suppliers s "
            "ON s.id = p.supplier_id WHERE s.company_id <> p.company_id"
        )


def downgrade() -> None:
    tables = _tables()

    if "supplier_products" in tables:
        op.drop_table("supplier_products")

    if "currency_rates" in tables:
        op.drop_table("currency_rates")

    if "ck_settings_selection_rule" in _checks("company_settings"):
        op.drop_constraint("ck_settings_selection_rule", "company_settings", type_="check")

    existing = _columns("company_settings")

    for name, _, _ in SETTINGS_COLUMNS:
        if name in existing:
            op.drop_column("company_settings", name)

    if "uq_supplier_company_id" in _uniques("suppliers"):
        op.drop_constraint("uq_supplier_company_id", "suppliers", type_="unique")
