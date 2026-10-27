"""Multiple stock locations: locations, inventory_levels, location_id on demand and orders.

Upgrade
    1. locations table; one "MAIN" location per existing company
    2. company_settings.default_location_id -> MAIN
    3. inventory_levels table; each product's products.inventory is copied
       to MAIN (products.inventory stays as a deprecated network total)
    4. purchase_orders.location_id and demand_history.location_id, nullable,
       backfilled to MAIN. demand_history is backfilled in committed batches
       of BATCH rows so an 11M-row table is never locked in one transaction.
    5. demand_history uniqueness becomes (product, location, date)

Every step checks whether it already ran, so an interrupted upgrade can be
re-run. Composite foreign keys (company_id, x_id) -> x(company_id, id) make
the database reject cross-company references.

Downgrade
    Restores products.inventory from the sum of inventory_levels, merges
    demand recorded at several locations for the same product and day into
    one row (quantities summed, so network totals are preserved), and drops
    the location columns and tables. Per-location detail is lost.

Revision ID: 0003
Revises: 0002
Create Date: 2026-10-16
"""

import sqlalchemy as sa
from alembic import op


revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

BATCH = 50_000
MAIN_CODE = "MAIN"


# ------------------------------------------------------------
# helpers
# ------------------------------------------------------------

def _bind():
    return op.get_bind()


def _insp():
    return sa.inspect(_bind())


def _tables():
    return set(_insp().get_table_names())


def _columns(table):
    return {c["name"] for c in _insp().get_columns(table)}


def _uniques(table):
    return {u["name"] for u in _insp().get_unique_constraints(table)}


def _indexes(table):
    return {i["name"] for i in _insp().get_indexes(table)}


def _fks(table):
    return {f["name"] for f in _insp().get_foreign_keys(table)}


def _is_pg():
    return _bind().dialect.name == "postgresql"


def _add_fk_online(name, table, columns, ref_table, ref_columns):
    """
    Add a foreign key without blocking writes on large tables:
    NOT VALID first (instant), then VALIDATE (scans, but allows writes).
    """

    if name in _fks(table):
        return

    if _is_pg():
        cols = ", ".join(columns)
        refs = ", ".join(ref_columns)
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({cols}) "
            f"REFERENCES {ref_table} ({refs}) NOT VALID"
        )
        op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {name}")
    else:
        op.create_foreign_key(name, table, ref_table, columns, ref_columns)


# ------------------------------------------------------------
# upgrade
# ------------------------------------------------------------

def upgrade() -> None:
    tables = _tables()

    # 1. Composite-FK target on products --------------------------------
    if "uq_product_company_id" not in _uniques("products"):
        op.create_unique_constraint("uq_product_company_id", "products", ["company_id", "id"])

    # 2. locations --------------------------------------------------------
    if "locations" not in tables:
        op.create_table(
            "locations",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("code", sa.String(50), nullable=False),
            sa.Column("name", sa.String(200), nullable=False),
            sa.Column("type", sa.String(20), nullable=False, server_default="WAREHOUSE"),
            sa.Column("country", sa.String(2), nullable=True),
            sa.Column("city", sa.String(120), nullable=True),
            sa.Column("latitude", sa.Float(), nullable=True),
            sa.Column("longitude", sa.Float(), nullable=True),
            sa.Column("timezone", sa.String(64), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("company_id", "code", name="uq_location_company_code"),
            sa.UniqueConstraint("company_id", "id", name="uq_location_company_id"),
            sa.CheckConstraint("type IN ('WAREHOUSE', 'DC', 'STORE', 'FACTORY')", name="ck_location_type"),
            sa.CheckConstraint(
                "latitude IS NULL OR (latitude >= -90 AND latitude <= 90)", name="ck_location_latitude"
            ),
            sa.CheckConstraint(
                "longitude IS NULL OR (longitude >= -180 AND longitude <= 180)", name="ck_location_longitude"
            ),
        )
        op.create_index("ix_locations_company_id", "locations", ["company_id"])

    # One MAIN location per company that has none yet.
    op.execute(
        sa.text(
            "INSERT INTO locations (company_id, code, name, type, is_active, created_at) "
            "SELECT c.id, :code, 'Main location', 'WAREHOUSE', true, CURRENT_TIMESTAMP FROM companies c "
            "WHERE NOT EXISTS (SELECT 1 FROM locations l WHERE l.company_id = c.id AND l.code = :code)"
        ).bindparams(code=MAIN_CODE)
    )

    # 3. company_settings.default_location_id ----------------------------
    if "default_location_id" not in _columns("company_settings"):
        op.add_column("company_settings", sa.Column("default_location_id", sa.Integer(), nullable=True))

    # Every company needs a settings row to hold its default location.
    op.execute(
        "INSERT INTO company_settings (company_id) SELECT id FROM companies c "
        "WHERE NOT EXISTS (SELECT 1 FROM company_settings s WHERE s.company_id = c.id)"
    )
    op.execute(
        sa.text(
            "UPDATE company_settings SET default_location_id = "
            "(SELECT l.id FROM locations l WHERE l.company_id = company_settings.company_id AND l.code = :code) "
            "WHERE default_location_id IS NULL"
        ).bindparams(code=MAIN_CODE)
    )

    if "fk_company_settings_default_location" not in _fks("company_settings"):
        op.create_foreign_key(
            "fk_company_settings_default_location",
            "company_settings",
            "locations",
            ["company_id", "default_location_id"],
            ["company_id", "id"],
        )

    # 4. inventory_levels -------------------------------------------------
    if "inventory_levels" not in tables:
        op.create_table(
            "inventory_levels",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=False),
            sa.Column("location_id", sa.Integer(), nullable=False),
            sa.Column("on_hand", sa.Float(), nullable=False, server_default="0"),
            sa.Column("reserved", sa.Float(), nullable=False, server_default="0"),
            sa.Column("safety_stock_override", sa.Float(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("company_id", "product_id", "location_id", name="uq_inventory_level"),
            sa.ForeignKeyConstraint(
                ["company_id", "product_id"],
                ["products.company_id", "products.id"],
                name="fk_inventory_levels_product",
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "location_id"],
                ["locations.company_id", "locations.id"],
                name="fk_inventory_levels_location",
            ),
            sa.CheckConstraint("on_hand >= 0", name="ck_inventory_on_hand"),
            sa.CheckConstraint("reserved >= 0", name="ck_inventory_reserved"),
            sa.CheckConstraint(
                "safety_stock_override IS NULL OR safety_stock_override >= 0", name="ck_inventory_safety_stock"
            ),
        )
        op.create_index(
            "ix_inventory_levels_company_location", "inventory_levels", ["company_id", "location_id"]
        )

    # Copy each product's stock to its company's MAIN location. Negative
    # legacy values cannot exist through the API but are clamped to 0 here
    # so the check constraint cannot abort the migration.
    op.execute(
        sa.text(
            "INSERT INTO inventory_levels (company_id, product_id, location_id, on_hand, reserved, updated_at) "
            "SELECT p.company_id, p.id, l.id, CASE WHEN p.inventory > 0 THEN p.inventory ELSE 0 END, 0, "
            "CURRENT_TIMESTAMP FROM products p "
            "JOIN locations l ON l.company_id = p.company_id AND l.code = :code "
            "WHERE NOT EXISTS (SELECT 1 FROM inventory_levels i "
            "                  WHERE i.company_id = p.company_id AND i.product_id = p.id AND i.location_id = l.id)"
        ).bindparams(code=MAIN_CODE)
    )

    # 5. purchase_orders.location_id (small table: one statement) --------
    if "location_id" not in _columns("purchase_orders"):
        op.add_column("purchase_orders", sa.Column("location_id", sa.Integer(), nullable=True))

    op.execute(
        "UPDATE purchase_orders SET location_id = "
        "(SELECT s.default_location_id FROM company_settings s WHERE s.company_id = purchase_orders.company_id) "
        "WHERE location_id IS NULL"
    )

    if "ix_purchase_orders_company_location" not in _indexes("purchase_orders"):
        op.create_index("ix_purchase_orders_company_location", "purchase_orders", ["company_id", "location_id"])

    _add_fk_online(
        "fk_purchase_orders_location", "purchase_orders", ["company_id", "location_id"], "locations",
        ["company_id", "id"],
    )

    # 6. demand_history.location_id (large table: batched backfill) ------
    if "location_id" not in _columns("demand_history"):
        op.add_column("demand_history", sa.Column("location_id", sa.Integer(), nullable=True))

    with op.get_context().autocommit_block():
        bounds = _bind().execute(
            sa.text("SELECT MIN(id), MAX(id) FROM demand_history WHERE location_id IS NULL")
        ).one()

        if bounds[0] is not None:
            start, end = bounds

            while start <= end:
                _bind().execute(
                    sa.text(
                        "UPDATE demand_history SET location_id = "
                        "(SELECT s.default_location_id FROM company_settings s "
                        " WHERE s.company_id = demand_history.company_id) "
                        "WHERE id >= :lo AND id < :hi AND location_id IS NULL"
                    ),
                    {"lo": start, "hi": start + BATCH},
                )
                start += BATCH

        # Indexes on the large table are built without blocking writes.
        if "ix_demand_history_company_location" not in _indexes("demand_history"):
            op.create_index(
                "ix_demand_history_company_location",
                "demand_history",
                ["company_id", "location_id"],
                postgresql_concurrently=True,
            )

        if "uq_demand_product_location_date" not in _uniques("demand_history") and _is_pg():
            if "uq_demand_product_location_date_idx" not in _indexes("demand_history"):
                op.execute(
                    "CREATE UNIQUE INDEX CONCURRENTLY uq_demand_product_location_date_idx "
                    "ON demand_history (product_id, location_id, date)"
                )

        # The backfill rewrote every row: reclaim the dead tuples and refresh
        # planner statistics. Plain VACUUM does not block reads or writes.
        if _is_pg():
            op.execute("VACUUM (ANALYZE) demand_history")

    # Swap the uniqueness rule: (product, date) -> (product, location, date).
    if "uq_demand_product_location_date" not in _uniques("demand_history"):
        if _is_pg():
            op.execute(
                "ALTER TABLE demand_history ADD CONSTRAINT uq_demand_product_location_date "
                "UNIQUE USING INDEX uq_demand_product_location_date_idx"
            )
        else:
            op.create_unique_constraint(
                "uq_demand_product_location_date", "demand_history", ["product_id", "location_id", "date"]
            )

    if "uq_demand_product_date" in _uniques("demand_history"):
        op.drop_constraint("uq_demand_product_date", "demand_history", type_="unique")

    _add_fk_online(
        "fk_demand_history_location", "demand_history", ["company_id", "location_id"], "locations",
        ["company_id", "id"],
    )


# ------------------------------------------------------------
# downgrade
# ------------------------------------------------------------

def downgrade() -> None:
    tables = _tables()

    # Products get their network total back from the levels table.
    if "inventory_levels" in tables:
        op.execute(
            "UPDATE products SET inventory = COALESCE("
            "(SELECT SUM(i.on_hand) FROM inventory_levels i "
            " WHERE i.company_id = products.company_id AND i.product_id = products.id), 0)"
        )

    # demand_history: merge per-location rows into one row per product/day.
    if "location_id" in _columns("demand_history"):
        if "fk_demand_history_location" in _fks("demand_history"):
            op.drop_constraint("fk_demand_history_location", "demand_history", type_="foreignkey")

        op.execute(
            "UPDATE demand_history SET quantity = merged.total FROM ("
            "  SELECT MIN(id) AS keep_id, SUM(quantity) AS total FROM demand_history "
            "  GROUP BY product_id, date HAVING COUNT(*) > 1"
            ") AS merged WHERE demand_history.id = merged.keep_id"
        )
        op.execute(
            "DELETE FROM demand_history WHERE id IN ("
            "  SELECT d.id FROM demand_history d JOIN ("
            "    SELECT product_id, date, MIN(id) AS keep_id FROM demand_history "
            "    GROUP BY product_id, date HAVING COUNT(*) > 1"
            "  ) dup ON dup.product_id = d.product_id AND dup.date = d.date AND d.id <> dup.keep_id"
            ")"
        )

        if "uq_demand_product_date" not in _uniques("demand_history"):
            op.create_unique_constraint("uq_demand_product_date", "demand_history", ["product_id", "date"])

        if "uq_demand_product_location_date" in _uniques("demand_history"):
            op.drop_constraint("uq_demand_product_location_date", "demand_history", type_="unique")

        if "ix_demand_history_company_location" in _indexes("demand_history"):
            op.drop_index("ix_demand_history_company_location", table_name="demand_history")

        op.drop_column("demand_history", "location_id")

    if "location_id" in _columns("purchase_orders"):
        if "fk_purchase_orders_location" in _fks("purchase_orders"):
            op.drop_constraint("fk_purchase_orders_location", "purchase_orders", type_="foreignkey")

        if "ix_purchase_orders_company_location" in _indexes("purchase_orders"):
            op.drop_index("ix_purchase_orders_company_location", table_name="purchase_orders")

        op.drop_column("purchase_orders", "location_id")

    if "inventory_levels" in tables:
        op.drop_table("inventory_levels")

    if "default_location_id" in _columns("company_settings"):
        if "fk_company_settings_default_location" in _fks("company_settings"):
            op.drop_constraint("fk_company_settings_default_location", "company_settings", type_="foreignkey")

        op.drop_column("company_settings", "default_location_id")

    if "locations" in tables:
        op.drop_table("locations")

    if "uq_product_company_id" in _uniques("products"):
        op.drop_constraint("uq_product_company_id", "products", type_="unique")
