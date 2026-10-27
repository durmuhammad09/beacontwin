"""Saved scenarios (3.10): what-if scenarios planners save, run in the background, compare, share and export.

Upgrade
    New table scenarios (empty): company-scoped, composite tenant keys to products / locations / suppliers, checks on
    scope, kind, status, visibility and progress. Nothing is backfilled; no existing table changes.

Downgrade
    Drops scenarios (saved scenarios and their results are lost).

Revision ID: 0025
Revises: 0024
Create Date: 2026-10-26
"""

import sqlalchemy as sa
from alembic import op


revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "scenarios" in _tables():
        return

    op.create_table(
        "scenarios",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("scope", sa.String(10), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=True),
        sa.Column("location_id", sa.Integer(), nullable=True),
        sa.Column("supplier_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column("results", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(10), nullable=False, server_default=sa.text("'DRAFT'")),
        sa.Column("progress", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("processed_items", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("total_items", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("error", sa.String(300), nullable=True),
        sa.Column("visibility", sa.String(10), nullable=False, server_default=sa.text("'PRIVATE'")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("queued_at", sa.DateTime(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["company_id", "product_id"], ["products.company_id", "products.id"],
            name="fk_scenarios_product", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "location_id"], ["locations.company_id", "locations.id"],
            name="fk_scenarios_location", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "supplier_id"], ["suppliers.company_id", "suppliers.id"],
            name="fk_scenarios_supplier", ondelete="CASCADE",
        ),
        sa.CheckConstraint("scope IN ('PRODUCT', 'LOCATION', 'SUPPLIER', 'NETWORK')", name="ck_scenarios_scope"),
        sa.CheckConstraint("kind IN ('SIMULATION', 'DISRUPTION')", name="ck_scenarios_kind"),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')", name="ck_scenarios_status"
        ),
        sa.CheckConstraint("visibility IN ('PRIVATE', 'COMPANY')", name="ck_scenarios_visibility"),
        sa.CheckConstraint("progress >= 0 AND progress <= 100", name="ck_scenarios_progress"),
        sa.CheckConstraint(
            "(scope = 'PRODUCT' AND product_id IS NOT NULL AND supplier_id IS NULL)"
            " OR (scope = 'LOCATION' AND location_id IS NOT NULL AND product_id IS NULL AND supplier_id IS NULL)"
            " OR (scope = 'SUPPLIER' AND supplier_id IS NOT NULL AND product_id IS NULL AND location_id IS NULL)"
            " OR (scope = 'NETWORK' AND product_id IS NULL AND location_id IS NULL AND supplier_id IS NULL)",
            name="ck_scenarios_scope_ids",
        ),
    )
    op.create_index("ix_scenarios_company_status", "scenarios", ["company_id", "status"])
    op.create_index("ix_scenarios_company_created_by", "scenarios", ["company_id", "created_by"])
    op.create_index("ix_scenarios_created_by", "scenarios", ["created_by"])
    op.create_index("ix_scenarios_status_updated", "scenarios", ["status", "updated_at"])


def downgrade() -> None:
    if "scenarios" in _tables():
        op.drop_table("scenarios")
