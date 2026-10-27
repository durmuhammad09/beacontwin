"""Public API keys and outbound webhooks.

Upgrade
    1. api_keys: a company's keys for the public API (/v1). Only the key's
       prefix (unique) and an HMAC-SHA256 of the key are stored.
    2. webhook_endpoints: where a company's events are sent, with the
       signing secret and the events subscribed to.
    3. webhook_deliveries: one row per event and endpoint (the delivery log
       and retry queue), with a composite tenant foreign key to its endpoint
       and one row per (endpoint, event_id).
    No existing table or row is changed: there are no keys or endpoints, so
    nothing changes until a company creates one.

Downgrade
    Drops the three tables. Every API key stops working, and endpoints and
    the delivery log are lost; business data is not touched.

Revision ID: 0014
Revises: 0013
Create Date: 2026-10-17
"""

import sqlalchemy as sa
from alembic import op


revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


BigId = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()

    if "api_keys" not in tables:
        op.create_table(
            "api_keys",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("prefix", sa.String(16), nullable=False),
            sa.Column("hashed_key", sa.String(64), nullable=False),
            sa.Column("scopes", sa.JSON(), nullable=False),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("last_used_at", sa.DateTime(), nullable=True),
            sa.Column("expires_at", sa.DateTime(), nullable=True),
            sa.Column("revoked_at", sa.DateTime(), nullable=True),
            sa.Column("revoked_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.UniqueConstraint("prefix", name="uq_api_keys_prefix"),
        )
        op.create_index("ix_api_keys_company_created", "api_keys", ["company_id", "created_at"])
        op.create_index("ix_api_keys_created_by", "api_keys", ["created_by"])
        op.create_index("ix_api_keys_revoked_by", "api_keys", ["revoked_by"])

    if "webhook_endpoints" not in tables:
        op.create_table(
            "webhook_endpoints",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("url", sa.String(1000), nullable=False),
            sa.Column("description", sa.String(200), nullable=True),
            sa.Column("secret", sa.String(100), nullable=False),
            sa.Column("events", sa.JSON(), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("consecutive_failures", sa.Integer(), nullable=False),
            sa.Column("disabled_reason", sa.String(100), nullable=True),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("secret_rotated_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("company_id", "id", name="uq_webhook_endpoints_company_id"),
        )
        op.create_index("ix_webhook_endpoints_created_by", "webhook_endpoints", ["created_by"])

    if "webhook_deliveries" not in tables:
        op.create_table(
            "webhook_deliveries",
            sa.Column("id", BigId, primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("endpoint_id", sa.Integer(), nullable=False),
            sa.Column("delivery_id", sa.String(36), nullable=False),
            sa.Column("event", sa.String(40), nullable=False),
            sa.Column("event_id", sa.String(64), nullable=False),
            sa.Column("payload", sa.Text(), nullable=False),
            sa.Column("payload_sha256", sa.String(64), nullable=False),
            sa.Column("payload_size", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(10), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False),
            sa.Column("next_attempt_at", sa.DateTime(), nullable=True),
            sa.Column("last_attempt_at", sa.DateTime(), nullable=True),
            sa.Column("last_status_code", sa.Integer(), nullable=True),
            sa.Column("last_error", sa.String(300), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("delivered_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(
                ["company_id", "endpoint_id"], ["webhook_endpoints.company_id", "webhook_endpoints.id"],
                name="fk_webhook_deliveries_endpoint", ondelete="CASCADE",
            ),
            sa.UniqueConstraint("delivery_id", name="uq_webhook_deliveries_delivery_id"),
            sa.UniqueConstraint("endpoint_id", "event_id", name="uq_webhook_deliveries_endpoint_event"),
            sa.CheckConstraint(
                "status IN ('PENDING', 'SUCCEEDED', 'FAILED', 'CANCELLED')", name="ck_webhook_deliveries_status"
            ),
        )
        op.create_index("ix_webhook_deliveries_due", "webhook_deliveries", ["status", "next_attempt_at"])
        op.create_index(
            "ix_webhook_deliveries_company_endpoint_created", "webhook_deliveries",
            ["company_id", "endpoint_id", "created_at"],
        )
        op.create_index("ix_webhook_deliveries_created", "webhook_deliveries", ["created_at"])


def downgrade() -> None:
    tables = _tables()

    # Children first.
    for name in ("webhook_deliveries", "webhook_endpoints", "api_keys"):
        if name in tables:
            op.drop_table(name)
