"""External risk signals (3.5): events from public feeds, their matches to suppliers / locations, fetch cache
state, per-company settings and the EXTERNAL_EVENT alert type.

Upgrade
    New tables external_events (company_id NULL: a global event from a public feed; set: a news item from the
    company's own feed), signal_matches (per company; composite tenant keys to suppliers and locations, unique
    per company, event and node), signal_fetch_state (ETag / Last-Modified cache and backoff) and
    signal_settings (per company; created on first use, so every existing company keeps its behaviour). The
    alert_rules type check also accepts EXTERNAL_EVENT. No existing row changes; nothing is fetched until the
    operator sets SIGNALS_ENABLED=true.

Downgrade
    Drops the four tables (fetched events and matches are lost; they are re-fetched), deletes EXTERNAL_EVENT
    alert rules (their alerts go with them) and restores the old alert type check.

Revision ID: 0020
Revises: 0019
Create Date: 2026-10-19
"""

import sqlalchemy as sa
from alembic import op


revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


OLD_TYPES = (
    "'STOCKOUT_WITHIN_DAYS', 'BELOW_REORDER_POINT', 'PO_OVERDUE', "
    "'SUPPLIER_RELIABILITY_DROP', 'FORECAST_SPIKE', 'EXPIRY_RISK'"
)
NEW_TYPES = OLD_TYPES + ", 'EXTERNAL_EVENT'"


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _set_rule_type_check(types: str) -> None:
    checks = {c["name"] for c in sa.inspect(op.get_bind()).get_check_constraints("alert_rules")}

    if "ck_alert_rules_type" in checks:
        op.drop_constraint("ck_alert_rules_type", "alert_rules", type_="check")

    op.create_check_constraint("ck_alert_rules_type", "alert_rules", f"type IN ({types})")


def upgrade() -> None:
    _set_rule_type_check(NEW_TYPES)
    existing = _tables()

    if "external_events" not in existing:
        op.create_table(
            "external_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=True),
            sa.Column("provider", sa.String(30), nullable=False),
            sa.Column("external_id", sa.String(300), nullable=False),
            sa.Column("type", sa.String(20), nullable=False),
            sa.Column("severity", sa.String(10), nullable=False),
            sa.Column("severity_label", sa.String(40), nullable=True),
            sa.Column("category", sa.String(100), nullable=True),
            sa.Column("title", sa.String(300), nullable=False),
            sa.Column("latitude", sa.Float(), nullable=True),
            sa.Column("longitude", sa.Float(), nullable=True),
            sa.Column("radius_km", sa.Float(), nullable=False, server_default="0"),
            sa.Column("country", sa.String(2), nullable=True),
            sa.Column("starts_at", sa.DateTime(), nullable=True),
            sa.Column("ends_at", sa.DateTime(), nullable=True),
            sa.Column("source_url", sa.String(500), nullable=True),
            sa.Column("fetched_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint(
                "type IN ('WEATHER', 'DISASTER', 'NEWS', 'PORT_CONGESTION', 'GEOPOLITICAL')", name="ck_external_events_type"
            ),
            sa.CheckConstraint("severity IN ('INFO', 'WARNING', 'CRITICAL')", name="ck_external_events_severity"),
            sa.CheckConstraint(
                "(latitude IS NULL) = (longitude IS NULL) AND (latitude IS NULL OR "
                "(latitude >= -90 AND latitude <= 90 AND longitude >= -180 AND longitude <= 180))",
                name="ck_external_events_coordinates",
            ),
        )
        op.create_index(
            "uq_external_events_global", "external_events", ["provider", "external_id"], unique=True,
            postgresql_where=sa.text("company_id IS NULL"),
        )
        op.create_index(
            "uq_external_events_company", "external_events", ["company_id", "provider", "external_id"], unique=True,
            postgresql_where=sa.text("company_id IS NOT NULL"),
        )
        op.create_index("ix_external_events_ends", "external_events", ["ends_at"])
        op.create_index("ix_external_events_fetched", "external_events", ["fetched_at"])

    if "signal_matches" not in existing:
        op.create_table(
            "signal_matches",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("event_id", sa.Integer(), sa.ForeignKey("external_events.id", ondelete="CASCADE"), nullable=False),
            sa.Column("supplier_id", sa.Integer(), nullable=True),
            sa.Column("location_id", sa.Integer(), nullable=True),
            sa.Column("match_kind", sa.String(10), nullable=False),
            sa.Column("distance_km", sa.Float(), nullable=True),
            sa.Column("alert_id", sa.Integer(), sa.ForeignKey("alerts.id", ondelete="SET NULL"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["company_id", "supplier_id"], ["suppliers.company_id", "suppliers.id"],
                name="fk_signal_matches_supplier", ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "location_id"], ["locations.company_id", "locations.id"],
                name="fk_signal_matches_location", ondelete="CASCADE",
            ),
            sa.CheckConstraint("(supplier_id IS NULL) <> (location_id IS NULL)", name="ck_signal_matches_node"),
            sa.CheckConstraint("match_kind IN ('RADIUS', 'COUNTRY', 'NAME')", name="ck_signal_matches_kind"),
        )
        op.create_index(
            "uq_signal_matches_supplier", "signal_matches", ["company_id", "event_id", "supplier_id"], unique=True,
            postgresql_where=sa.text("supplier_id IS NOT NULL"),
        )
        op.create_index(
            "uq_signal_matches_location", "signal_matches", ["company_id", "event_id", "location_id"], unique=True,
            postgresql_where=sa.text("location_id IS NOT NULL"),
        )
        op.create_index("ix_signal_matches_event", "signal_matches", ["event_id"])
        op.create_index("ix_signal_matches_company_supplier", "signal_matches", ["company_id", "supplier_id"])
        op.create_index("ix_signal_matches_company_location", "signal_matches", ["company_id", "location_id"])
        op.create_index("ix_signal_matches_alert", "signal_matches", ["alert_id"])

    if "signal_fetch_state" not in existing:
        op.create_table(
            "signal_fetch_state",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=True),
            sa.Column("provider", sa.String(30), nullable=False),
            sa.Column("source_key", sa.String(64), nullable=False),
            sa.Column("etag", sa.String(300), nullable=True),
            sa.Column("last_modified", sa.String(100), nullable=True),
            sa.Column("last_attempt_at", sa.DateTime(), nullable=True),
            sa.Column("last_success_at", sa.DateTime(), nullable=True),
            sa.Column("last_status", sa.String(15), nullable=True),
            sa.Column("last_error", sa.String(300), nullable=True),
            sa.Column("last_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("failures", sa.Integer(), nullable=False, server_default="0"),
        )
        op.create_index(
            "uq_signal_fetch_state_global", "signal_fetch_state", ["provider", "source_key"], unique=True,
            postgresql_where=sa.text("company_id IS NULL"),
        )
        op.create_index(
            "uq_signal_fetch_state_company", "signal_fetch_state", ["company_id", "provider", "source_key"], unique=True,
            postgresql_where=sa.text("company_id IS NOT NULL"),
        )

    if "signal_settings" not in existing:
        op.create_table(
            "signal_settings",
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("external_risk_weight", sa.Float(), nullable=False, server_default="0.2"),
            sa.Column("weather_radius_km", sa.Float(), nullable=False, server_default="50"),
            sa.Column("disaster_radius_km", sa.Float(), nullable=False, server_default="100"),
            sa.Column("news_feeds", sa.JSON(), nullable=True),
            sa.Column("alert_min_severity", sa.String(10), nullable=False, server_default="WARNING"),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("external_risk_weight >= 0 AND external_risk_weight <= 1", name="ck_signal_settings_weight"),
            sa.CheckConstraint("weather_radius_km >= 0 AND disaster_radius_km >= 0", name="ck_signal_settings_radius"),
            sa.CheckConstraint("alert_min_severity IN ('INFO', 'WARNING', 'CRITICAL')", name="ck_signal_settings_severity"),
        )


def downgrade() -> None:
    existing = _tables()

    for table in ("signal_settings", "signal_fetch_state", "signal_matches", "external_events"):
        if table in existing:
            op.drop_table(table)

    # Alerts of EXTERNAL_EVENT rules go with their rules (alerts.rule_id cascades).
    op.execute("DELETE FROM alerts WHERE type = 'EXTERNAL_EVENT'")
    op.execute("DELETE FROM alert_rules WHERE type = 'EXTERNAL_EVENT'")
    _set_rule_type_check(OLD_TYPES)
