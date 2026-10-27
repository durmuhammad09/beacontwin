"""ESG (3.7): Scope 3 emissions estimate. Product category and weight, emission factors, supplier lanes.

Upgrade
    products get nullable category and weight_kg; new tables emission_factors (the customer's own factors, empty:
    none are built in) and supplier_lanes (transport mode and optional distance per supplier and location, empty).
    Nothing changes until the customer enters factors; no existing report or calculation reads the new columns.

Downgrade
    Drops supplier_lanes, emission_factors and the two product columns (the data entered since is lost).

Revision ID: 0022
Revises: 0021
Create Date: 2026-10-19
"""

import sqlalchemy as sa
from alembic import op


revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def _columns(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _checks(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_check_constraints(table)}


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "category" not in _columns("products"):
        op.add_column("products", sa.Column("category", sa.String(100), nullable=True))

    if "weight_kg" not in _columns("products"):
        op.add_column("products", sa.Column("weight_kg", sa.Numeric(18, 6), nullable=True))

    if "ck_products_weight" not in _checks("products"):
        op.create_check_constraint("ck_products_weight", "products", "weight_kg IS NULL OR weight_kg > 0")

    if "emission_factors" not in _tables():
        op.create_table(
            "emission_factors",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("kind", sa.String(10), nullable=False),
            sa.Column("category", sa.String(100), nullable=True),
            sa.Column("mode", sa.String(10), nullable=True),
            sa.Column("country", sa.String(2), nullable=True),
            sa.Column("unit", sa.String(40), nullable=False),
            sa.Column("currency", sa.String(3), nullable=True),
            sa.Column("factor_year", sa.Integer(), nullable=True),
            sa.Column("value", sa.Numeric(20, 10), nullable=False),
            sa.Column("source", sa.String(200), nullable=True),
            sa.Column("notes", sa.String(500), nullable=True),
            sa.Column("valid_from", sa.Date(), nullable=True),
            sa.Column("valid_to", sa.Date(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("kind IN ('SPEND', 'TRANSPORT')", name="ck_emission_factors_kind"),
            sa.CheckConstraint(
                "(kind = 'SPEND' AND category IS NOT NULL AND currency IS NOT NULL AND mode IS NULL) OR "
                "(kind = 'TRANSPORT' AND mode IS NOT NULL AND category IS NULL AND currency IS NULL)",
                name="ck_emission_factors_shape",
            ),
            sa.CheckConstraint("mode IS NULL OR mode IN ('ROAD', 'RAIL', 'SEA', 'AIR')", name="ck_emission_factors_mode"),
            sa.CheckConstraint("value >= 0", name="ck_emission_factors_value"),
            sa.CheckConstraint(
                "valid_from IS NULL OR valid_to IS NULL OR valid_to >= valid_from", name="ck_emission_factors_window",
            ),
        )
        op.create_index("ix_emission_factors_company_kind", "emission_factors", ["company_id", "kind"])

    if "supplier_lanes" not in _tables():
        op.create_table(
            "supplier_lanes",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("supplier_id", sa.Integer(), nullable=False),
            sa.Column("location_id", sa.Integer(), nullable=False),
            sa.Column("mode", sa.String(10), nullable=False),
            sa.Column("distance_km", sa.Numeric(14, 4), nullable=True),
            sa.Column("notes", sa.String(500), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["company_id", "supplier_id"], ["suppliers.company_id", "suppliers.id"],
                name="fk_supplier_lanes_supplier", ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "location_id"], ["locations.company_id", "locations.id"],
                name="fk_supplier_lanes_location", ondelete="CASCADE",
            ),
            sa.UniqueConstraint("company_id", "supplier_id", "location_id", name="uq_supplier_lanes_pair"),
            sa.CheckConstraint("mode IN ('ROAD', 'RAIL', 'SEA', 'AIR')", name="ck_supplier_lanes_mode"),
            sa.CheckConstraint("distance_km IS NULL OR distance_km > 0", name="ck_supplier_lanes_distance"),
        )
        op.create_index("ix_supplier_lanes_company_location", "supplier_lanes", ["company_id", "location_id"])


def downgrade() -> None:
    tables = _tables()

    if "supplier_lanes" in tables:
        op.drop_table("supplier_lanes")

    if "emission_factors" in tables:
        op.drop_table("emission_factors")

    if "ck_products_weight" in _checks("products"):
        op.drop_constraint("ck_products_weight", "products", type_="check")

    for name in ("weight_kg", "category"):
        if name in _columns("products"):
            op.drop_column("products", name)
