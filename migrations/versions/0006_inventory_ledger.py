"""Auditable inventory ledger and transfer orders.

Upgrade
    1. inventory_transactions: every stock movement, append-only.
    2. transfer_orders: moves between locations (each one posts a paired
       TRANSFER_OUT / TRANSFER_IN in the ledger).
    3. Opening balances: one ADJUSTMENT (reason OPENING, reference MIGRATION)
       per existing stock level with on_hand <> 0, so that from the start
       on_hand = SUM(ledger quantity) for every product and location.

Every step checks whether it already ran (the opening balances are only
written for levels that have no ledger rows yet), so it can be re-run.

Downgrade
    Drops both tables. inventory_levels.on_hand keeps its current value;
    the movement history is lost.

Revision ID: 0006
Revises: 0005
Create Date: 2026-10-16
"""

import sqlalchemy as sa
from alembic import op


revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()

    if "inventory_transactions" not in tables:
        op.create_table(
            "inventory_transactions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=False),
            sa.Column("location_id", sa.Integer(), nullable=False),
            sa.Column("type", sa.String(20), nullable=False),
            sa.Column("quantity", sa.Numeric(18, 4), nullable=False),
            sa.Column("balance_after", sa.Numeric(18, 4), nullable=False),
            sa.Column("reason_code", sa.String(20), nullable=True),
            sa.Column("reference_type", sa.String(30), nullable=True),
            sa.Column("reference_id", sa.Integer(), nullable=True),
            sa.Column("lot_id", sa.String(100), nullable=True),
            sa.Column("occurred_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("note", sa.String(500), nullable=True),
            sa.ForeignKeyConstraint(
                ["company_id", "product_id"], ["products.company_id", "products.id"],
                name="fk_inventory_transactions_product",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "location_id"], ["locations.company_id", "locations.id"],
                name="fk_inventory_transactions_location",
            ),
            sa.CheckConstraint(
                "type IN ('RECEIPT', 'SHIPMENT', 'ADJUSTMENT', 'TRANSFER_OUT', 'TRANSFER_IN', 'COUNT')",
                name="ck_inventory_tx_type",
            ),
            sa.CheckConstraint("balance_after >= 0", name="ck_inventory_tx_balance"),
            sa.CheckConstraint(
                "(type IN ('RECEIPT', 'TRANSFER_IN') AND quantity > 0) "
                "OR (type IN ('SHIPMENT', 'TRANSFER_OUT') AND quantity < 0) "
                "OR type IN ('ADJUSTMENT', 'COUNT')",
                name="ck_inventory_tx_sign",
            ),
            sa.CheckConstraint(
                "type NOT IN ('ADJUSTMENT', 'COUNT') OR reason_code IS NOT NULL", name="ck_inventory_tx_reason"
            ),
        )
        op.create_index(
            "ix_inventory_tx_company_product_location", "inventory_transactions",
            ["company_id", "product_id", "location_id", "occurred_at"],
        )
        op.create_index("ix_inventory_tx_company_occurred", "inventory_transactions", ["company_id", "occurred_at"])
        op.create_index(
            "ix_inventory_tx_company_reference", "inventory_transactions",
            ["company_id", "reference_type", "reference_id"],
        )
        op.create_index("ix_inventory_tx_created_by", "inventory_transactions", ["created_by"])

    if "transfer_orders" not in tables:
        op.create_table(
            "transfer_orders",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=False),
            sa.Column("from_location_id", sa.Integer(), nullable=False),
            sa.Column("to_location_id", sa.Integer(), nullable=False),
            sa.Column("quantity", sa.Numeric(18, 4), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="COMPLETED"),
            sa.Column("lot_id", sa.String(100), nullable=True),
            sa.Column("note", sa.String(500), nullable=True),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(
                ["company_id", "product_id"], ["products.company_id", "products.id"],
                name="fk_transfer_orders_product",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "from_location_id"], ["locations.company_id", "locations.id"],
                name="fk_transfer_orders_from_location",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "to_location_id"], ["locations.company_id", "locations.id"],
                name="fk_transfer_orders_to_location",
            ),
            sa.CheckConstraint("quantity > 0", name="ck_transfer_orders_quantity"),
            sa.CheckConstraint("from_location_id <> to_location_id", name="ck_transfer_orders_locations"),
            sa.CheckConstraint("status IN ('COMPLETED')", name="ck_transfer_orders_status"),
        )
        op.create_index("ix_transfer_orders_company_created", "transfer_orders", ["company_id", "created_at"])
        op.create_index("ix_transfer_orders_company_product", "transfer_orders", ["company_id", "product_id"])
        op.create_index("ix_transfer_orders_created_by", "transfer_orders", ["created_by"])

    # Opening balances: the ledger starts from today's stock.
    op.execute(
        "INSERT INTO inventory_transactions "
        "(company_id, product_id, location_id, type, quantity, balance_after, reason_code, "
        " reference_type, occurred_at, created_at, note) "
        "SELECT l.company_id, l.product_id, l.location_id, 'ADJUSTMENT', l.on_hand, l.on_hand, 'OPENING', "
        "       'MIGRATION', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 'Opening balance when the ledger was introduced' "
        "FROM inventory_levels l "
        "WHERE l.on_hand <> 0 AND NOT EXISTS ("
        "  SELECT 1 FROM inventory_transactions t "
        "  WHERE t.company_id = l.company_id AND t.product_id = l.product_id AND t.location_id = l.location_id)"
    )


def downgrade() -> None:
    tables = _tables()

    if "transfer_orders" in tables:
        op.drop_table("transfer_orders")

    if "inventory_transactions" in tables:
        op.drop_table("inventory_transactions")
