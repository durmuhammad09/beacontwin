"""ROI dashboard (3.8): onboarding baselines, cached monthly ROI metrics, monthly-email opt-out.

Upgrade
    New tables roi_baselines (one row per company, empty) and roi_monthly (cache, empty); company_settings gets
    roi_email_enabled (default true). Nothing is backfilled here: a company's baseline is captured by the application
    after its first stock or demand import, or from its first risk snapshot by the nightly job (see core/roi.py), so
    existing companies get one on their next nightly run. No existing report or calculation reads the new objects.

Downgrade
    Drops roi_monthly, roi_baselines and the roi_email_enabled column (the baselines and cached months are lost).

Revision ID: 0023
Revises: 0022
Create Date: 2026-10-26
"""

import sqlalchemy as sa
from alembic import op


revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def _columns(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "roi_email_enabled" not in _columns("company_settings"):
        op.add_column(
            "company_settings",
            sa.Column("roi_email_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        )

    if "roi_baselines" not in _tables():
        op.create_table(
            "roi_baselines",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("captured_at", sa.DateTime(), nullable=False),
            sa.Column("as_of", sa.Date(), nullable=False),
            sa.Column("source", sa.String(20), nullable=False),
            sa.Column("method_version", sa.String(20), nullable=False),
            sa.Column("base_currency", sa.String(3), nullable=False),
            sa.Column("inventory_value", sa.Numeric(18, 4), nullable=False),
            sa.Column("excess_value", sa.Numeric(18, 4), nullable=False),
            sa.Column("excess_cover_days", sa.Integer(), nullable=False),
            sa.Column("products", sa.Integer(), nullable=False),
            sa.Column("products_valued", sa.Integer(), nullable=False),
            sa.Column("products_with_demand", sa.Integer(), nullable=False),
            sa.Column("forecast_wmape", sa.Float(), nullable=True),
            sa.Column("forecast_wmape_as_of", sa.Date(), nullable=True),
            sa.Column("detail", sa.JSON(), nullable=True),
            sa.Column("captured_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.UniqueConstraint("company_id", name="uq_roi_baselines_company"),
            sa.CheckConstraint("source IN ('IMPORT', 'FIRST_SNAPSHOT', 'MANUAL')", name="ck_roi_baselines_source"),
            sa.CheckConstraint("inventory_value >= 0 AND excess_value >= 0", name="ck_roi_baselines_values"),
        )
        op.create_index("ix_roi_baselines_captured_by", "roi_baselines", ["captured_by"])

    if "roi_monthly" not in _tables():
        op.create_table(
            "roi_monthly",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("month", sa.Date(), nullable=False),
            sa.Column("metrics", sa.JSON(), nullable=False),
            sa.Column("computed_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", "month", name="uq_roi_monthly_company_month"),
        )


def downgrade() -> None:
    tables = _tables()

    if "roi_monthly" in tables:
        op.drop_table("roi_monthly")

    if "roi_baselines" in tables:
        op.drop_table("roi_baselines")

    if "roi_email_enabled" in _columns("company_settings"):
        op.drop_column("company_settings", "roi_email_enabled")
