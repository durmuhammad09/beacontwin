"""Bills of materials (manufacturers).

Upgrade
    1. products.product_type: RAW, COMPONENT, FINISHED or RESALE. Every
       existing product becomes RESALE (bought and sold as is), so planning
       does not change for any of them.
    2. boms: one row per bill-of-materials line (parent, component, quantity
       per parent unit, scrap rate, validity window), with composite tenant
       foreign keys to products.

Downgrade
    Drops boms and products.product_type. Bills of materials and product
    types are lost; nothing else changes.

Revision ID: 0009
Revises: 0008
Create Date: 2026-10-17
"""

import sqlalchemy as sa
from alembic import op


revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def _columns(table):
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "product_type" not in _columns("products"):
        with op.batch_alter_table("products") as batch:
            batch.add_column(
                sa.Column("product_type", sa.String(20), nullable=False, server_default="RESALE")
            )
            batch.create_check_constraint(
                "ck_products_type", "product_type IN ('RAW', 'COMPONENT', 'FINISHED', 'RESALE')"
            )

    if "boms" not in _tables():
        op.create_table(
            "boms",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("parent_product_id", sa.Integer(), nullable=False),
            sa.Column("component_product_id", sa.Integer(), nullable=False),
            sa.Column("quantity_per", sa.Numeric(18, 4), nullable=False),
            sa.Column("scrap_rate", sa.Numeric(5, 4), nullable=False, server_default="0"),
            sa.Column("valid_from", sa.Date(), nullable=True),
            sa.Column("valid_to", sa.Date(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["company_id", "parent_product_id"], ["products.company_id", "products.id"],
                name="fk_boms_parent", ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "component_product_id"], ["products.company_id", "products.id"],
                name="fk_boms_component",
            ),
            sa.CheckConstraint("parent_product_id <> component_product_id", name="ck_boms_not_self"),
            sa.CheckConstraint("quantity_per > 0", name="ck_boms_quantity"),
            sa.CheckConstraint("scrap_rate >= 0 AND scrap_rate < 1", name="ck_boms_scrap"),
            sa.CheckConstraint(
                "valid_from IS NULL OR valid_to IS NULL OR valid_to >= valid_from", name="ck_boms_validity",
            ),
        )
        op.create_index("ix_boms_company_parent", "boms", ["company_id", "parent_product_id"])
        op.create_index("ix_boms_company_component", "boms", ["company_id", "component_product_id"])


def downgrade() -> None:
    if "boms" in _tables():
        op.drop_table("boms")

    if "product_type" in _columns("products"):
        with op.batch_alter_table("products") as batch:
            batch.drop_constraint("ck_products_type", type_="check")
            batch.drop_column("product_type")
