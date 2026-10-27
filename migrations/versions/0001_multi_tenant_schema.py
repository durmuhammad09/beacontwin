"""Multi-tenant schema, demand history, purchase orders, settings, refresh tokens.

Works on both an empty database and the legacy v1.x database, where
suppliers/products had no company_id and globally unique names/codes.
Legacy rows are assigned to the oldest company (one is created if
none exists).

Revision ID: 0001
Revises:
Create Date: 2026-10-15
"""

import sqlalchemy as sa
from alembic import op


revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def _inspector():
    return sa.inspect(op.get_bind())


def _tables():
    return set(_inspector().get_table_names())


def _columns(table):
    return {c["name"] for c in _inspector().get_columns(table)}


def _unique_names(table):
    return {u["name"] for u in _inspector().get_unique_constraints(table)}


def _index_names(table):
    return {i["name"] for i in _inspector().get_indexes(table)}


def _fk_names(table):
    return {f["name"] for f in _inspector().get_foreign_keys(table)}


def _default_company_id():
    bind = op.get_bind()
    company_id = bind.execute(sa.text("SELECT MIN(id) FROM companies")).scalar()

    if company_id is None:
        company_id = bind.execute(
            sa.text(
                "INSERT INTO companies (name, is_active, created_at) "
                "VALUES ('Default Company', true, CURRENT_TIMESTAMP) RETURNING id"
            )
        ).scalar()

    return company_id


def _add_company_column(table):
    """
    Add company_id to a legacy table and assign existing rows to
    the default company.
    """

    if "company_id" in _columns(table):
        return

    op.add_column(table, sa.Column("company_id", sa.Integer(), nullable=True))
    op.execute(sa.text(f"UPDATE {table} SET company_id = :cid").bindparams(cid=_default_company_id()))
    op.alter_column(table, "company_id", nullable=False)
    op.create_foreign_key(f"fk_{table}_company_id", table, "companies", ["company_id"], ["id"])
    op.create_index(f"ix_{table}_company_id", table, ["company_id"])


def upgrade() -> None:
    tables = _tables()

    # --------------------------------------------------------
    # companies
    # --------------------------------------------------------

    if "companies" not in tables:
        op.create_table(
            "companies",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(200), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_companies_id", "companies", ["id"])
        op.create_index("ix_companies_name", "companies", ["name"], unique=True)

    # --------------------------------------------------------
    # users  (email becomes globally unique: login is by email)
    # --------------------------------------------------------

    if "users" not in tables:
        op.create_table(
            "users",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("email", sa.String(320), nullable=False),
            sa.Column("password_hash", sa.String(255), nullable=False),
            sa.Column("role", sa.String(20), nullable=False, server_default="VIEWER"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("last_login_at", sa.DateTime(), nullable=True),
        )
        op.create_index("ix_users_id", "users", ["id"])
        op.create_index("ix_users_company_id", "users", ["company_id"])
        op.create_index("ix_users_email", "users", ["email"], unique=True)
    else:
        if "uq_user_company_email" in _unique_names("users"):
            op.drop_constraint("uq_user_company_email", "users", type_="unique")

        if "ix_users_email" in _index_names("users"):
            op.drop_index("ix_users_email", table_name="users")

        op.execute(sa.text("UPDATE users SET email = LOWER(TRIM(email))"))
        op.create_index("ix_users_email", "users", ["email"], unique=True)

    # --------------------------------------------------------
    # company_settings
    # --------------------------------------------------------

    if "company_settings" not in tables:
        op.create_table(
            "company_settings",
            sa.Column(
                "company_id",
                sa.Integer(),
                sa.ForeignKey("companies.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("supplier_high_reliability", sa.Float(), nullable=False, server_default="0.90"),
            sa.Column("supplier_medium_reliability", sa.Float(), nullable=False, server_default="0.94"),
            sa.Column("supplier_high_lead_time", sa.Float(), nullable=False, server_default="8"),
            sa.Column("supplier_medium_lead_time", sa.Float(), nullable=False, server_default="6"),
            sa.Column("coverage_high_days", sa.Float(), nullable=False, server_default="5"),
            sa.Column("coverage_medium_days", sa.Float(), nullable=False, server_default="10"),
            sa.Column("stockout_buffer_days", sa.Float(), nullable=False, server_default="2"),
            sa.Column("service_level", sa.Float(), nullable=False, server_default="0.95"),
            sa.Column("review_period_days", sa.Float(), nullable=False, server_default="7"),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )

    op.execute(
        sa.text(
            "INSERT INTO company_settings (company_id) "
            "SELECT id FROM companies c WHERE NOT EXISTS "
            "(SELECT 1 FROM company_settings s WHERE s.company_id = c.id)"
        )
    )

    # --------------------------------------------------------
    # refresh_tokens
    # --------------------------------------------------------

    if "refresh_tokens" not in tables:
        op.create_table(
            "refresh_tokens",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("jti", sa.String(64), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("revoked_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_refresh_tokens_user_id", "refresh_tokens", ["user_id"])
        op.create_index("ix_refresh_tokens_jti", "refresh_tokens", ["jti"], unique=True)

    # --------------------------------------------------------
    # suppliers
    # --------------------------------------------------------

    if "suppliers" not in tables:
        op.create_table(
            "suppliers",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("name", sa.String(200), nullable=False),
            sa.Column("location", sa.String(200), nullable=True),
            sa.Column("lead_time", sa.Float(), nullable=False),
            sa.Column("reliability", sa.Float(), nullable=False),
            sa.UniqueConstraint("company_id", "name", name="uq_supplier_company_name"),
        )
        op.create_index("ix_suppliers_id", "suppliers", ["id"])
        op.create_index("ix_suppliers_company_id", "suppliers", ["company_id"])
    else:
        _add_company_column("suppliers")

        if "ix_suppliers_id" not in _index_names("suppliers"):
            op.create_index("ix_suppliers_id", "suppliers", ["id"])

        if "suppliers_name_key" in _unique_names("suppliers"):
            op.drop_constraint("suppliers_name_key", "suppliers", type_="unique")

        if "uq_supplier_company_name" not in _unique_names("suppliers"):
            op.create_unique_constraint("uq_supplier_company_name", "suppliers", ["company_id", "name"])

        op.execute(sa.text("UPDATE suppliers SET lead_time = 0 WHERE lead_time IS NULL"))
        op.execute(sa.text("UPDATE suppliers SET reliability = 0.9 WHERE reliability IS NULL"))
        op.alter_column("suppliers", "lead_time", type_=sa.Float(), nullable=False)
        op.alter_column("suppliers", "reliability", nullable=False)
        op.alter_column("suppliers", "name", type_=sa.String(200))
        op.alter_column("suppliers", "location", type_=sa.String(200))

    # --------------------------------------------------------
    # products
    # --------------------------------------------------------

    if "products" not in tables:
        op.create_table(
            "products",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("product_code", sa.String(100), nullable=False),
            sa.Column("name", sa.String(200), nullable=False),
            sa.Column("inventory", sa.Float(), nullable=False, server_default="0"),
            sa.Column("daily_demand", sa.Float(), nullable=False, server_default="0"),
            sa.Column("price", sa.Float(), nullable=False, server_default="0"),
            sa.Column("supplier_id", sa.Integer(), sa.ForeignKey("suppliers.id"), nullable=True),
            sa.UniqueConstraint("company_id", "product_code", name="uq_product_company_code"),
        )
        op.create_index("ix_products_id", "products", ["id"])
        op.create_index("ix_products_company_id", "products", ["company_id"])
        op.create_index("ix_products_supplier_id", "products", ["supplier_id"])
    else:
        _add_company_column("products")

        if "ix_products_id" not in _index_names("products"):
            op.create_index("ix_products_id", "products", ["id"])

        if "products_product_code_key" in _unique_names("products"):
            op.drop_constraint("products_product_code_key", "products", type_="unique")

        if "uq_product_company_code" not in _unique_names("products"):
            op.create_unique_constraint("uq_product_company_code", "products", ["company_id", "product_code"])

        op.execute(sa.text("UPDATE products SET name = product_code WHERE name IS NULL"))

        for column in ("inventory", "daily_demand", "price"):
            op.execute(sa.text(f"UPDATE products SET {column} = 0 WHERE {column} IS NULL"))
            op.alter_column("products", column, type_=sa.Float(), nullable=False)

        op.alter_column("products", "name", type_=sa.String(200), nullable=False)
        op.alter_column("products", "product_code", type_=sa.String(100))

        # Detach products from suppliers that no longer exist, then add the FK.
        op.execute(
            sa.text(
                "UPDATE products SET supplier_id = NULL WHERE supplier_id IS NOT NULL "
                "AND supplier_id NOT IN (SELECT id FROM suppliers)"
            )
        )

        if "fk_products_supplier_id" not in _fk_names("products"):
            op.create_foreign_key("fk_products_supplier_id", "products", "suppliers", ["supplier_id"], ["id"])

        if "ix_products_supplier_id" not in _index_names("products"):
            op.create_index("ix_products_supplier_id", "products", ["supplier_id"])

    # --------------------------------------------------------
    # demand_history
    # --------------------------------------------------------

    if "demand_history" not in tables:
        op.create_table(
            "demand_history",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id", ondelete="CASCADE"), nullable=False),
            sa.Column("date", sa.Date(), nullable=False),
            sa.Column("quantity", sa.Float(), nullable=False),
            sa.UniqueConstraint("product_id", "date", name="uq_demand_product_date"),
        )
        op.create_index("ix_demand_history_company_id", "demand_history", ["company_id"])
        op.create_index("ix_demand_history_product_id", "demand_history", ["product_id"])

    # --------------------------------------------------------
    # purchase_orders
    # --------------------------------------------------------

    if "purchase_orders" not in tables:
        op.create_table(
            "purchase_orders",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id", ondelete="CASCADE"), nullable=False),
            sa.Column("supplier_id", sa.Integer(), sa.ForeignKey("suppliers.id"), nullable=True),
            sa.Column("quantity", sa.Float(), nullable=False),
            sa.Column("order_date", sa.Date(), nullable=False),
            sa.Column("expected_date", sa.Date(), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="OPEN"),
            sa.Column("received_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_purchase_orders_company_id", "purchase_orders", ["company_id"])
        op.create_index("ix_purchase_orders_product_id", "purchase_orders", ["product_id"])
        op.create_index("ix_purchase_orders_supplier_id", "purchase_orders", ["supplier_id"])
        op.create_index("ix_purchase_orders_status", "purchase_orders", ["status"])

    # --------------------------------------------------------
    # audit_logs
    # --------------------------------------------------------

    if "audit_logs" not in tables:
        op.create_table(
            "audit_logs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("action", sa.String(100), nullable=False),
            sa.Column("method", sa.String(10), nullable=False),
            sa.Column("path", sa.String(500), nullable=False),
            sa.Column("status_code", sa.Integer(), nullable=True),
            sa.Column("ip_address", sa.String(100), nullable=True),
            sa.Column("user_agent", sa.String(1000), nullable=True),
            sa.Column("details", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_audit_logs_id", "audit_logs", ["id"])
        op.create_index("ix_audit_logs_company_id", "audit_logs", ["company_id"])
        op.create_index("ix_audit_logs_user_id", "audit_logs", ["user_id"])
        op.create_index("ix_audit_logs_action", "audit_logs", ["action"])
        op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"])


def downgrade() -> None:
    """
    Remove the tables added by this revision. Company scoping on
    suppliers/products is kept, because restoring global uniqueness
    could fail once several companies have data.
    """

    tables = _tables()

    for table in ("purchase_orders", "demand_history", "refresh_tokens", "company_settings"):
        if table in tables:
            op.drop_table(table)
