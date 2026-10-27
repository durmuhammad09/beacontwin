"""Shopify connector: the shopify_events table.

Upgrade
    shopify_events: webhook ids already received (duplicate deliveries are
    ignored) and one-time OAuth install states, with a composite tenant key
    to the integration (ON DELETE CASCADE). Rows are short-lived and hold
    no payloads. Nothing else changes; no integration is created.

Downgrade
    Drops shopify_events (pending installs and the dedupe memory are lost;
    a Shopify retry after that is processed again, which is harmless:
    inventory and demand updates are idempotent).

Revision ID: 0016
Revises: 0015
Create Date: 2026-10-18
"""

import sqlalchemy as sa
from alembic import op


revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "shopify_events" in set(sa.inspect(op.get_bind()).get_table_names()):
        return

    op.create_table(
        "shopify_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        sa.Column("integration_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("key", sa.String(128), nullable=False),
        sa.Column("data", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["company_id", "integration_id"], ["integrations.company_id", "integrations.id"],
            name="fk_shopify_events_integration", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("integration_id", "kind", "key", name="uq_shopify_events_key"),
        sa.CheckConstraint("kind IN ('WEBHOOK', 'OAUTH_STATE')", name="ck_shopify_events_kind"),
    )
    op.create_index("ix_shopify_events_company_integration", "shopify_events", ["company_id", "integration_id"])
    op.create_index("ix_shopify_events_kind_key", "shopify_events", ["kind", "key"])
    op.create_index("ix_shopify_events_created_at", "shopify_events", ["created_at"])


def downgrade() -> None:
    if "shopify_events" in set(sa.inspect(op.get_bind()).get_table_names()):
        op.drop_table("shopify_events")
