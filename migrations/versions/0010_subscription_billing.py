"""Subscription billing.

Upgrade
    1. plans: the plan catalogue with limits, seeded with STARTER, GROWTH,
       ENTERPRISE and the internal UNLIMITED plan (missing codes only; a
       plan the operator already edited is left alone).
    2. subscriptions: one per company. Every EXISTING company gets an
       "active" subscription on UNLIMITED (grandfathered, managed by hand,
       provider "none"), so upgrading never limits or locks out a current
       customer. New registrations get the 14-day trial.
    3. usage_counters: AI queries and API calls per company and month.
    4. billing_events: provider webhook events already processed
       (idempotency), unique per (provider, event_id).

Downgrade
    Drops the four tables. Subscriptions, provider ids and usage counts are
    lost (no business data is touched). Back up first if billing is live.

Revision ID: 0010
Revises: 0009
Create Date: 2026-10-17
"""

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op


revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


# A frozen copy of core.billing.DEFAULT_PLANS as of this revision.
PLANS = [
    {
        "code": "STARTER", "name": "Starter", "is_public": True, "sort_order": 10,
        "limits": {"max_products": 500, "max_locations": 3, "max_users": 3,
                   "ai_queries_per_month": 300, "integrations_allowed": False},
    },
    {
        "code": "GROWTH", "name": "Growth", "is_public": True, "sort_order": 20,
        "limits": {"max_products": 5000, "max_locations": 15, "max_users": 15,
                   "ai_queries_per_month": 3000, "integrations_allowed": True},
    },
    {
        "code": "ENTERPRISE", "name": "Enterprise", "is_public": True, "sort_order": 30,
        "limits": {"max_products": None, "max_locations": None, "max_users": None,
                   "ai_queries_per_month": None, "integrations_allowed": True},
    },
    {
        "code": "UNLIMITED", "name": "Unlimited (internal)", "is_public": False, "sort_order": 90,
        "limits": {"max_products": None, "max_locations": None, "max_users": None,
                   "ai_queries_per_month": None, "integrations_allowed": True},
    },
]


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _utcnow():
    # Written by us in UTC, like every application timestamp (not the server's now()).
    return datetime.now(timezone.utc).replace(tzinfo=None)


def upgrade() -> None:
    tables = _tables()

    if "plans" not in tables:
        op.create_table(
            "plans",
            sa.Column("code", sa.String(30), primary_key=True),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("limits", sa.JSON(), nullable=False),
            sa.Column("is_public", sa.Boolean(), nullable=False),
            sa.Column("sort_order", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )

    if "subscriptions" not in tables:
        op.create_table(
            "subscriptions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("plan_code", sa.String(30), sa.ForeignKey("plans.code"), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("provider", sa.String(20), nullable=False),
            sa.Column("provider_customer_id", sa.String(100), nullable=True),
            sa.Column("provider_subscription_id", sa.String(100), nullable=True),
            sa.Column("checkout_ref", sa.String(64), nullable=True),
            sa.Column("current_period_end", sa.DateTime(), nullable=True),
            sa.Column("trial_ends_at", sa.DateTime(), nullable=True),
            sa.Column("seats", sa.Integer(), nullable=True),
            sa.Column("last_event_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", name="uq_subscriptions_company"),
            sa.CheckConstraint(
                "status IN ('trialing', 'active', 'past_due', 'paused', 'canceled', 'expired')",
                name="ck_subscriptions_status",
            ),
            sa.CheckConstraint("provider IN ('none', 'paddle', 'stripe')", name="ck_subscriptions_provider"),
            sa.CheckConstraint("seats IS NULL OR seats > 0", name="ck_subscriptions_seats"),
        )
        op.create_index(
            "uq_subscriptions_provider_subscription", "subscriptions", ["provider", "provider_subscription_id"],
            unique=True, postgresql_where=sa.text("provider_subscription_id IS NOT NULL"),
            sqlite_where=sa.text("provider_subscription_id IS NOT NULL"),
        )
        op.create_index(
            "ix_subscriptions_provider_customer", "subscriptions", ["provider", "provider_customer_id"]
        )
        op.create_index("ix_subscriptions_plan", "subscriptions", ["plan_code"])

    if "usage_counters" not in tables:
        op.create_table(
            "usage_counters",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("period", sa.String(7), nullable=False),
            sa.Column("metric", sa.String(30), nullable=False),
            sa.Column("count", sa.BigInteger(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", "period", "metric", name="uq_usage_counters_company_period_metric"),
            sa.CheckConstraint("count >= 0", name="ck_usage_counters_count"),
        )

    if "billing_events" not in tables:
        op.create_table(
            "billing_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("provider", sa.String(20), nullable=False),
            sa.Column("event_id", sa.String(100), nullable=False),
            sa.Column("event_type", sa.String(100), nullable=False),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=True),
            sa.Column("occurred_at", sa.DateTime(), nullable=True),
            sa.Column("outcome", sa.String(20), nullable=False),
            sa.Column("received_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("provider", "event_id", name="uq_billing_events_provider_event"),
        )
        op.create_index("ix_billing_events_company", "billing_events", ["company_id"])

    bind = op.get_bind()
    now = _utcnow()

    # Seed missing plans (re-runnable; edited plans are kept).
    plans = sa.table(
        "plans",
        sa.column("code", sa.String), sa.column("name", sa.String), sa.column("limits", sa.JSON),
        sa.column("is_public", sa.Boolean), sa.column("sort_order", sa.Integer), sa.column("created_at", sa.DateTime),
    )
    existing = {row[0] for row in bind.execute(sa.text("SELECT code FROM plans"))}
    missing = [{**plan, "created_at": now} for plan in PLANS if plan["code"] not in existing]

    if missing:
        bind.execute(plans.insert(), missing)

    # Existing companies: grandfathered on UNLIMITED, active, never locked out.
    bind.execute(
        sa.text(
            "INSERT INTO subscriptions (company_id, plan_code, status, provider, created_at, updated_at) "
            "SELECT c.id, 'UNLIMITED', 'active', 'none', :now, :now FROM companies c "
            "WHERE NOT EXISTS (SELECT 1 FROM subscriptions s WHERE s.company_id = c.id)"
        ),
        {"now": now},
    )


def downgrade() -> None:
    tables = _tables()

    if "billing_events" in tables:
        op.drop_table("billing_events")

    if "usage_counters" in tables:
        op.drop_table("usage_counters")

    if "subscriptions" in tables:
        op.drop_table("subscriptions")

    if "plans" in tables:
        op.drop_table("plans")
