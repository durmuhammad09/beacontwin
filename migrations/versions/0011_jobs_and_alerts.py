"""Background jobs, risk snapshots and alerts.

Upgrade
    1. job_runs: one row per background job run and company (company_id
       NULL: the worker's sweep over all companies), unique per
       (company, job, run_key), so a nightly run cannot run twice.
    2. risk_snapshots (per product and day: the network row plus at-risk
       locations) and risk_snapshot_summaries (per company and day), with
       composite tenant foreign keys to products and locations.
    3. alert_rules, alerts (a partial unique index keeps one OPEN or
       ACKNOWLEDGED alert per rule and subject) and alert_notifications.
    No existing table or row is changed: there are no rules, so nothing
    is sent until a company creates one.

Downgrade
    Drops the six tables. Snapshots, alert rules (including webhook URLs),
    alerts and job history are lost; business data is not touched.

Revision ID: 0011
Revises: 0010
Create Date: 2026-10-17
"""

import sqlalchemy as sa
from alembic import op


revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


BigId = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
Quantity = sa.Numeric(18, 4)
Money = sa.Numeric(18, 4)

OPEN_STATUSES = sa.text("status IN ('OPEN', 'ACKNOWLEDGED')")


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()

    if "job_runs" not in tables:
        op.create_table(
            "job_runs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=True),
            sa.Column("job", sa.String(50), nullable=False),
            sa.Column("run_key", sa.String(50), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("trigger", sa.String(20), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("counts", sa.JSON(), nullable=True),
            sa.Column("error", sa.String(300), nullable=True),
            sa.CheckConstraint("status IN ('RUNNING', 'SUCCEEDED', 'FAILED')", name="ck_job_runs_status"),
        )
        op.create_index(
            "uq_job_runs_company", "job_runs", ["company_id", "job", "run_key"], unique=True,
            postgresql_where=sa.text("company_id IS NOT NULL"), sqlite_where=sa.text("company_id IS NOT NULL"),
        )
        op.create_index(
            "uq_job_runs_global", "job_runs", ["job", "run_key"], unique=True,
            postgresql_where=sa.text("company_id IS NULL"), sqlite_where=sa.text("company_id IS NULL"),
        )
        op.create_index("ix_job_runs_company_started", "job_runs", ["company_id", "started_at"])

    if "risk_snapshots" not in tables:
        op.create_table(
            "risk_snapshots",
            sa.Column("id", BigId, primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("snapshot_date", sa.Date(), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=False),
            sa.Column("location_id", sa.Integer(), nullable=True),
            sa.Column("on_hand", Quantity, nullable=False),
            sa.Column("available", Quantity, nullable=False),
            sa.Column("daily_demand", Quantity, nullable=False),
            sa.Column("recent_demand", Quantity, nullable=True),
            sa.Column("demand_trend", sa.Float(), nullable=True),
            sa.Column("coverage_days", sa.Float(), nullable=True),
            sa.Column("risk", sa.String(10), nullable=False),
            sa.Column("stockout_risk", sa.String(10), nullable=False),
            sa.Column("overall_risk", sa.String(10), nullable=False),
            sa.Column("safety_stock", Quantity, nullable=True),
            sa.Column("reorder_point", Quantity, nullable=True),
            sa.Column("recommended_qty", Quantity, nullable=True),
            sa.Column("action", sa.String(20), nullable=True),
            sa.Column("inventory_value", Money, nullable=True),
            sa.ForeignKeyConstraint(
                ["company_id", "product_id"], ["products.company_id", "products.id"],
                name="fk_risk_snapshots_product", ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "location_id"], ["locations.company_id", "locations.id"],
                name="fk_risk_snapshots_location", ondelete="CASCADE",
            ),
        )
        op.create_index("ix_risk_snapshots_company_date", "risk_snapshots", ["company_id", "snapshot_date"])
        op.create_index(
            "ix_risk_snapshots_company_product_date", "risk_snapshots", ["company_id", "product_id", "snapshot_date"]
        )
        op.create_index("ix_risk_snapshots_company_location", "risk_snapshots", ["company_id", "location_id"])

    if "risk_snapshot_summaries" not in tables:
        op.create_table(
            "risk_snapshot_summaries",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("snapshot_date", sa.Date(), nullable=False),
            sa.Column("products", sa.Integer(), nullable=False),
            sa.Column("high_risk", sa.Integer(), nullable=False),
            sa.Column("medium_risk", sa.Integer(), nullable=False),
            sa.Column("stockout_high", sa.Integer(), nullable=False),
            sa.Column("reorder_now", sa.Integer(), nullable=False),
            sa.Column("locations_at_risk", sa.Integer(), nullable=False),
            sa.Column("inventory_value", Money, nullable=True),
            sa.Column("open_alerts", sa.Integer(), nullable=False),
            sa.Column("base_currency", sa.String(3), nullable=True),
            sa.Column("supplier_reliability", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", "snapshot_date", name="uq_risk_snapshot_summaries_company_date"),
        )

    if "alert_rules" not in tables:
        op.create_table(
            "alert_rules",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("type", sa.String(30), nullable=False),
            sa.Column("threshold", sa.Float(), nullable=True),
            sa.Column("channel", sa.String(10), nullable=False),
            sa.Column("recipients", sa.JSON(), nullable=True),
            sa.Column("webhook_url", sa.String(1000), nullable=True),
            sa.Column("digest", sa.Boolean(), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", "id", name="uq_alert_rules_company_id"),
            sa.CheckConstraint(
                "type IN ('STOCKOUT_WITHIN_DAYS', 'BELOW_REORDER_POINT', 'PO_OVERDUE', "
                "'SUPPLIER_RELIABILITY_DROP', 'FORECAST_SPIKE', 'EXPIRY_RISK')",
                name="ck_alert_rules_type",
            ),
            sa.CheckConstraint("channel IN ('NONE', 'EMAIL', 'SLACK', 'TEAMS')", name="ck_alert_rules_channel"),
        )
        op.create_index("ix_alert_rules_created_by", "alert_rules", ["created_by"])

    if "alerts" not in tables:
        op.create_table(
            "alerts",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("rule_id", sa.Integer(), nullable=False),
            sa.Column("type", sa.String(30), nullable=False),
            sa.Column("dedupe_key", sa.String(200), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=True),
            sa.Column("location_id", sa.Integer(), nullable=True),
            sa.Column("supplier_id", sa.Integer(), nullable=True),
            sa.Column("severity", sa.String(10), nullable=False),
            sa.Column("message", sa.String(500), nullable=False),
            sa.Column("details", sa.JSON(), nullable=True),
            sa.Column("status", sa.String(15), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(), nullable=False),
            sa.Column("acknowledged_at", sa.DateTime(), nullable=True),
            sa.Column("acknowledged_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("resolved_at", sa.DateTime(), nullable=True),
            sa.Column("resolved_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("resolution", sa.String(20), nullable=True),
            sa.Column("notified_at", sa.DateTime(), nullable=True),
            sa.Column("notify_attempts", sa.Integer(), nullable=False),
            sa.UniqueConstraint("company_id", "id", name="uq_alerts_company_id"),
            sa.ForeignKeyConstraint(
                ["company_id", "rule_id"], ["alert_rules.company_id", "alert_rules.id"],
                name="fk_alerts_rule", ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "product_id"], ["products.company_id", "products.id"],
                name="fk_alerts_product", ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "location_id"], ["locations.company_id", "locations.id"],
                name="fk_alerts_location", ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "supplier_id"], ["suppliers.company_id", "suppliers.id"],
                name="fk_alerts_supplier", ondelete="CASCADE",
            ),
            sa.CheckConstraint("status IN ('OPEN', 'ACKNOWLEDGED', 'RESOLVED')", name="ck_alerts_status"),
            sa.CheckConstraint("severity IN ('INFO', 'WARNING', 'CRITICAL')", name="ck_alerts_severity"),
        )
        op.create_index(
            "uq_alerts_open_dedupe", "alerts", ["company_id", "rule_id", "dedupe_key"], unique=True,
            postgresql_where=OPEN_STATUSES, sqlite_where=OPEN_STATUSES,
        )
        op.create_index("ix_alerts_company_status_created", "alerts", ["company_id", "status", "created_at"])
        op.create_index("ix_alerts_company_rule", "alerts", ["company_id", "rule_id"])
        op.create_index("ix_alerts_company_product", "alerts", ["company_id", "product_id"])
        op.create_index("ix_alerts_company_location", "alerts", ["company_id", "location_id"])
        op.create_index("ix_alerts_company_supplier", "alerts", ["company_id", "supplier_id"])
        op.create_index("ix_alerts_acknowledged_by", "alerts", ["acknowledged_by"])
        op.create_index("ix_alerts_resolved_by", "alerts", ["resolved_by"])

    if "alert_notifications" not in tables:
        op.create_table(
            "alert_notifications",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("rule_id", sa.Integer(), nullable=True),
            sa.Column("channel", sa.String(10), nullable=False),
            sa.Column("kind", sa.String(10), nullable=False),
            sa.Column("destination", sa.String(64), nullable=False),
            sa.Column("digest_date", sa.Date(), nullable=True),
            sa.Column("alerts_count", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(10), nullable=False),
            sa.Column("error", sa.String(300), nullable=True),
            sa.Column("attempted_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["company_id", "rule_id"], ["alert_rules.company_id", "alert_rules.id"],
                name="fk_alert_notifications_rule", ondelete="CASCADE",
            ),
            sa.CheckConstraint("status IN ('SENT', 'FAILED', 'SKIPPED')", name="ck_alert_notifications_status"),
            sa.CheckConstraint("kind IN ('ALERTS', 'DIGEST', 'TEST')", name="ck_alert_notifications_kind"),
        )
        op.create_index(
            "ix_alert_notifications_company_attempted", "alert_notifications", ["company_id", "attempted_at"]
        )
        op.create_index("ix_alert_notifications_company_rule", "alert_notifications", ["company_id", "rule_id"])
        op.create_index(
            "ix_alert_notifications_digest", "alert_notifications", ["company_id", "destination", "digest_date"]
        )


def downgrade() -> None:
    tables = _tables()

    # Children first.
    for name in (
        "alert_notifications", "alerts", "alert_rules", "risk_snapshot_summaries", "risk_snapshots", "job_runs",
    ):
        if name in tables:
            op.drop_table(name)
