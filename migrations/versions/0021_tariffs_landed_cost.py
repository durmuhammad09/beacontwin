"""Tariffs and landed cost (3.6): country of origin and HS codes, freight / insurance / fees on supplier offers,
duty rates, and the company's default destination country and duty basis.

Upgrade
    products and supplier_products get nullable country_of_origin and hs_code; supplier_products also get
    freight_per_unit, insurance_percent and other_fees_per_unit; company_settings gets default_destination_country
    (NULL) and duty_basis (CIF); new table duty_rates (empty). Every new column is empty or defaults to "no duty,
    no freight", so landed cost equals today's unit cost and supplier selection does not change until the customer
    enters duty rates or freight.

Downgrade
    Drops duty_rates and every column added here (the customs data entered since is lost).

Revision ID: 0021
Revises: 0020
Create Date: 2026-10-19
"""

import sqlalchemy as sa
from alembic import op


revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def _columns(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _checks(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_check_constraints(table)}


def _add(table: str, column: sa.Column) -> None:
    if column.name not in _columns(table):
        op.add_column(table, column)


def _check(table: str, name: str, condition: str) -> None:
    if name not in _checks(table):
        op.create_check_constraint(name, table, condition)


def upgrade() -> None:
    for table in ("products", "supplier_products"):
        _add(table, sa.Column("country_of_origin", sa.String(2), nullable=True))
        _add(table, sa.Column("hs_code", sa.String(10), nullable=True))

    _add("supplier_products", sa.Column("freight_per_unit", sa.Numeric(18, 4), nullable=True))
    _add("supplier_products", sa.Column("insurance_percent", sa.Numeric(9, 4), nullable=True))
    _add("supplier_products", sa.Column("other_fees_per_unit", sa.Numeric(18, 4), nullable=True))
    _check("supplier_products", "ck_supplier_products_freight", "freight_per_unit IS NULL OR freight_per_unit >= 0")
    _check("supplier_products", "ck_supplier_products_fees", "other_fees_per_unit IS NULL OR other_fees_per_unit >= 0")
    _check(
        "supplier_products", "ck_supplier_products_insurance",
        "insurance_percent IS NULL OR (insurance_percent >= 0 AND insurance_percent <= 100)",
    )

    _add("company_settings", sa.Column("default_destination_country", sa.String(2), nullable=True))
    _add("company_settings", sa.Column("duty_basis", sa.String(3), nullable=False, server_default=sa.text("'CIF'")))
    _check("company_settings", "ck_settings_duty_basis", "duty_basis IN ('CIF', 'FOB')")

    if "duty_rates" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "duty_rates",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("hs_code_prefix", sa.String(10), nullable=False),
            sa.Column("origin_country", sa.String(2), nullable=False),
            sa.Column("destination_country", sa.String(2), nullable=False),
            sa.Column("rate_percent", sa.Numeric(9, 4), nullable=False),
            sa.Column("effective_from", sa.Date(), nullable=True),
            sa.Column("effective_to", sa.Date(), nullable=True),
            sa.Column("note", sa.String(200), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("rate_percent >= 0 AND rate_percent <= 1000", name="ck_duty_rates_rate"),
            sa.CheckConstraint(
                "effective_from IS NULL OR effective_to IS NULL OR effective_to >= effective_from",
                name="ck_duty_rates_window",
            ),
            sa.CheckConstraint("origin_country <> destination_country", name="ck_duty_rates_countries"),
        )
        op.create_index(
            "ix_duty_rates_company_lookup", "duty_rates", ["company_id", "origin_country", "destination_country"]
        )


def downgrade() -> None:
    if "duty_rates" in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table("duty_rates")

    if "ck_settings_duty_basis" in _checks("company_settings"):
        op.drop_constraint("ck_settings_duty_basis", "company_settings", type_="check")

    for name in ("duty_basis", "default_destination_country"):
        if name in _columns("company_settings"):
            op.drop_column("company_settings", name)

    for name in ("ck_supplier_products_freight", "ck_supplier_products_fees", "ck_supplier_products_insurance"):
        if name in _checks("supplier_products"):
            op.drop_constraint(name, "supplier_products", type_="check")

    for table, names in (
        ("supplier_products", ("other_fees_per_unit", "insurance_percent", "freight_per_unit", "hs_code", "country_of_origin")),
        ("products", ("hs_code", "country_of_origin")),
    ):
        for name in names:
            if name in _columns(table):
                op.drop_column(table, name)
