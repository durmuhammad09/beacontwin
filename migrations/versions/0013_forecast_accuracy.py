"""Forecast accuracy tracking.

Upgrade
    1. published_forecasts: every forecast the nightly job publishes (per
       product and day; location NULL = network), with composite tenant keys.
    2. forecast_accuracy (MAPE / WMAPE / bias / coverage sums per product,
       location, model and 7/30/90-day window) and forecast_accuracy_summaries
       (company level, the WMAPE trend).
    3. product_forecast_models: the model chosen per product by backtesting.
    New tables only: no existing table or row is changed, and forecasts keep
    using the automatic model until a product has a stored choice.

Downgrade
    Drops the four tables. Published forecasts, computed accuracy and model
    choices are lost (they are rebuilt by the nightly job); business data is
    not touched.

Revision ID: 0013
Revises: 0012
Create Date: 2026-10-17
"""

import sqlalchemy as sa
from alembic import op


revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


BigId = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
Quantity = sa.Numeric(18, 4)


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()

    if "published_forecasts" not in tables:
        op.create_table(
            "published_forecasts",
            sa.Column("id", BigId, primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=False),
            sa.Column("location_id", sa.Integer(), nullable=True),
            sa.Column("generated_at", sa.DateTime(), nullable=False),
            sa.Column("generated_on", sa.Date(), nullable=False),
            sa.Column("target_date", sa.Date(), nullable=False),
            sa.Column("horizon", sa.Integer(), nullable=False),
            sa.Column("point", Quantity, nullable=False),
            sa.Column("lower", Quantity, nullable=False),
            sa.Column("upper", Quantity, nullable=False),
            sa.Column("model", sa.String(20), nullable=False),
            sa.ForeignKeyConstraint(
                ["company_id", "product_id"], ["products.company_id", "products.id"],
                name="fk_published_forecasts_product", ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "location_id"], ["locations.company_id", "locations.id"],
                name="fk_published_forecasts_location", ondelete="CASCADE",
            ),
        )
        op.create_index("ix_published_forecasts_company_generated", "published_forecasts", ["company_id", "generated_on"])
        op.create_index("ix_published_forecasts_company_target", "published_forecasts", ["company_id", "target_date"])
        op.create_index(
            "ix_published_forecasts_company_product_target", "published_forecasts",
            ["company_id", "product_id", "target_date"],
        )
        op.create_index("ix_published_forecasts_company_location", "published_forecasts", ["company_id", "location_id"])

    if "forecast_accuracy" not in tables:
        op.create_table(
            "forecast_accuracy",
            sa.Column("id", BigId, primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=False),
            sa.Column("location_id", sa.Integer(), nullable=True),
            sa.Column("model", sa.String(20), nullable=False),
            sa.Column("window_days", sa.Integer(), nullable=False),
            sa.Column("as_of", sa.Date(), nullable=False),
            sa.Column("n_points", sa.Integer(), nullable=False),
            sa.Column("n_nonzero", sa.Integer(), nullable=False),
            sa.Column("sum_abs_error", Quantity, nullable=False),
            sa.Column("sum_actual", Quantity, nullable=False),
            sa.Column("sum_error", Quantity, nullable=False),
            sa.Column("sum_ape", sa.Float(), nullable=False),
            sa.Column("covered", sa.Integer(), nullable=False),
            sa.Column("mape", sa.Float(), nullable=True),
            sa.Column("wmape", sa.Float(), nullable=True),
            sa.Column("bias", sa.Float(), nullable=True),
            sa.Column("coverage", sa.Float(), nullable=True),
            sa.ForeignKeyConstraint(
                ["company_id", "product_id"], ["products.company_id", "products.id"],
                name="fk_forecast_accuracy_product", ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "location_id"], ["locations.company_id", "locations.id"],
                name="fk_forecast_accuracy_location", ondelete="CASCADE",
            ),
            sa.CheckConstraint("window_days IN (7, 30, 90)", name="ck_forecast_accuracy_window"),
        )
        op.create_index("ix_forecast_accuracy_company_asof", "forecast_accuracy", ["company_id", "as_of", "window_days"])
        op.create_index("ix_forecast_accuracy_company_product", "forecast_accuracy", ["company_id", "product_id", "as_of"])
        op.create_index("ix_forecast_accuracy_company_location", "forecast_accuracy", ["company_id", "location_id"])

    if "forecast_accuracy_summaries" not in tables:
        op.create_table(
            "forecast_accuracy_summaries",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("as_of", sa.Date(), nullable=False),
            sa.Column("window_days", sa.Integer(), nullable=False),
            sa.Column("products", sa.Integer(), nullable=False),
            sa.Column("n_points", sa.Integer(), nullable=False),
            sa.Column("mape", sa.Float(), nullable=True),
            sa.Column("wmape", sa.Float(), nullable=True),
            sa.Column("bias", sa.Float(), nullable=True),
            sa.Column("coverage", sa.Float(), nullable=True),
            sa.UniqueConstraint("company_id", "as_of", "window_days", name="uq_forecast_accuracy_summaries"),
        )

    if "product_forecast_models" not in tables:
        op.create_table(
            "product_forecast_models",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=False),
            sa.Column("model", sa.String(20), nullable=False),
            sa.Column("reason", sa.String(500), nullable=False),
            sa.Column("metrics", sa.JSON(), nullable=True),
            sa.Column("selected_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", "product_id", name="uq_product_forecast_models_product"),
            sa.ForeignKeyConstraint(
                ["company_id", "product_id"], ["products.company_id", "products.id"],
                name="fk_product_forecast_models_product", ondelete="CASCADE",
            ),
            sa.CheckConstraint(
                "model IN ('holt_winters', 'holt', 'mean', 'seasonal_naive')", name="ck_product_forecast_models_model"
            ),
        )


def downgrade() -> None:
    tables = _tables()

    for name in ("product_forecast_models", "forecast_accuracy_summaries", "forecast_accuracy", "published_forecasts"):
        if name in tables:
            op.drop_table(name)
