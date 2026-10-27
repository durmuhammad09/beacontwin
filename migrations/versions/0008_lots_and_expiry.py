"""Lots and expiry.

Upgrade
    1. products.track_lots (false for every existing product: nothing changes
       for them) and products.shelf_life_days (empty).
    2. lots: one row per lot (batch) of a product, with its expiry date.
    3. lot_levels: stock per lot and location (kept equal to the ledger).
    4. inventory_transactions.lot_id (free-text lot code since 0006) is
       renamed lot_code, and a new lot_id links a row to its lot for
       lot-tracked products. transfer_orders.lot_id is renamed lot_code.
       Existing lot codes are kept as text; no lots are created for them,
       because no product tracks lots yet.

Downgrade
    Drops lots, lot_levels and the two product columns; renames lot_code
    back to lot_id. Every row keeps its lot code, so no movement loses its
    lot text; expiry dates and per-lot balances are lost.

Revision ID: 0008
Revises: 0007
Create Date: 2026-10-17
"""

import sqlalchemy as sa
from alembic import op


revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def _columns(table):
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    columns = _columns("products")

    with op.batch_alter_table("products") as batch:
        if "track_lots" not in columns:
            batch.add_column(sa.Column("track_lots", sa.Boolean(), nullable=False, server_default=sa.false()))

        if "shelf_life_days" not in columns:
            batch.add_column(sa.Column("shelf_life_days", sa.Integer(), nullable=True))
            batch.create_check_constraint(
                "ck_products_shelf_life",
                "shelf_life_days IS NULL OR (shelf_life_days > 0 AND shelf_life_days <= 36500)",
            )

    if "lots" not in _tables():
        op.create_table(
            "lots",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=False),
            sa.Column("lot_code", sa.String(100), nullable=False),
            sa.Column("expiry_date", sa.Date(), nullable=True),
            sa.Column("received_at", sa.DateTime(), nullable=True),
            sa.Column("supplier_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", "product_id", "lot_code", name="uq_lots_company_product_code"),
            sa.UniqueConstraint("company_id", "id", name="uq_lots_company_id"),
            sa.ForeignKeyConstraint(
                ["company_id", "product_id"], ["products.company_id", "products.id"], name="fk_lots_product",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "supplier_id"], ["suppliers.company_id", "suppliers.id"], name="fk_lots_supplier",
            ),
        )
        op.create_index("ix_lots_company_expiry", "lots", ["company_id", "expiry_date"])
        op.create_index("ix_lots_company_supplier", "lots", ["company_id", "supplier_id"])

    if "lot_levels" not in _tables():
        op.create_table(
            "lot_levels",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("lot_id", sa.Integer(), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=False),
            sa.Column("location_id", sa.Integer(), nullable=False),
            sa.Column("on_hand", sa.Numeric(18, 4), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", "lot_id", "location_id", name="uq_lot_levels_company_lot_location"),
            sa.ForeignKeyConstraint(["company_id", "lot_id"], ["lots.company_id", "lots.id"], name="fk_lot_levels_lot"),
            sa.ForeignKeyConstraint(
                ["company_id", "product_id"], ["products.company_id", "products.id"], name="fk_lot_levels_product",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "location_id"], ["locations.company_id", "locations.id"],
                name="fk_lot_levels_location",
            ),
            sa.CheckConstraint("on_hand >= 0", name="ck_lot_levels_on_hand"),
        )
        op.create_index(
            "ix_lot_levels_company_product_location", "lot_levels", ["company_id", "product_id", "location_id"]
        )
        op.create_index("ix_lot_levels_company_location", "lot_levels", ["company_id", "location_id"])

    if "lot_code" not in _columns("inventory_transactions"):
        with op.batch_alter_table("inventory_transactions") as batch:
            batch.alter_column("lot_id", new_column_name="lot_code", existing_type=sa.String(100))

        with op.batch_alter_table("inventory_transactions") as batch:
            batch.add_column(sa.Column("lot_id", sa.Integer(), nullable=True))
            batch.create_foreign_key(
                "fk_inventory_transactions_lot", "lots", ["company_id", "lot_id"], ["company_id", "id"]
            )

        op.create_index("ix_inventory_tx_company_lot", "inventory_transactions", ["company_id", "lot_id"])

    if "lot_code" not in _columns("transfer_orders"):
        with op.batch_alter_table("transfer_orders") as batch:
            batch.alter_column("lot_id", new_column_name="lot_code", existing_type=sa.String(100))


def downgrade() -> None:
    if "lot_code" in _columns("transfer_orders"):
        with op.batch_alter_table("transfer_orders") as batch:
            batch.alter_column("lot_code", new_column_name="lot_id", existing_type=sa.String(100))

    if "lot_code" in _columns("inventory_transactions"):
        op.drop_index("ix_inventory_tx_company_lot", table_name="inventory_transactions")

        with op.batch_alter_table("inventory_transactions") as batch:
            batch.drop_constraint("fk_inventory_transactions_lot", type_="foreignkey")
            batch.drop_column("lot_id")

        with op.batch_alter_table("inventory_transactions") as batch:
            batch.alter_column("lot_code", new_column_name="lot_id", existing_type=sa.String(100))

    tables = _tables()

    if "lot_levels" in tables:
        op.drop_table("lot_levels")

    if "lots" in tables:
        op.drop_table("lots")

    columns = _columns("products")

    with op.batch_alter_table("products") as batch:
        if "shelf_life_days" in columns:
            batch.drop_constraint("ck_products_shelf_life", type_="check")
            batch.drop_column("shelf_life_days")

        if "track_lots" in columns:
            batch.drop_column("track_lots")
