"""GDPR, data residency and privacy (3.2).

Upgrade
    companies: region (NOT NULL; every existing company is backfilled with
    this stack's DEPLOYMENT_REGION, default "na" - set it BEFORE upgrading),
    deletion_requested_at and deletion_scheduled_for (NULL: no deletion
    pending), and an index on deletion_scheduled_for (the worker's queue).
    New tables: privacy_settings (per-company retention rules; no row means
    the defaults: keep everything, mask audit IPs after 30 days) and
    company_deletion_log (the record of a hard-deleted company: no foreign
    key, no personal data).

Downgrade
    Drops the new tables and columns. Pending account deletions are
    forgotten (the companies stay, unlocked); retention settings and the
    deletion log are lost. Rows already purged or masked stay purged.

Revision ID: 0018
Revises: 0017
Create Date: 2026-10-18
"""

import os
import re

import sqlalchemy as sa
from alembic import op


revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


NEW_TABLES = ("company_deletion_log", "privacy_settings")


def _region() -> str:
    value = (os.getenv("DEPLOYMENT_REGION") or "na").strip().lower()

    if not re.match(r"^[a-z]{2,8}(-[a-z0-9]{1,8})?$", value):
        raise RuntimeError("DEPLOYMENT_REGION must be a short region code such as eu, na, uk or ca.")

    return value


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    columns = {c["name"] for c in inspector.get_columns("companies")}

    if "region" not in columns:
        op.add_column("companies", sa.Column("region", sa.String(16), nullable=True))
        bind.execute(sa.text("UPDATE companies SET region = :r WHERE region IS NULL"), {"r": _region()})
        op.alter_column("companies", "region", existing_type=sa.String(16), nullable=False)

    if "deletion_requested_at" not in columns:
        op.add_column("companies", sa.Column("deletion_requested_at", sa.DateTime(), nullable=True))

    if "deletion_scheduled_for" not in columns:
        op.add_column("companies", sa.Column("deletion_scheduled_for", sa.DateTime(), nullable=True))

    if "ix_companies_deletion_scheduled_for" not in {i["name"] for i in inspector.get_indexes("companies")}:
        op.create_index("ix_companies_deletion_scheduled_for", "companies", ["deletion_scheduled_for"])

    if "privacy_settings" not in tables:
        op.create_table(
            "privacy_settings",
            sa.Column(
                "company_id", sa.Integer(), sa.ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True,
            ),
            sa.Column("audit_log_retention_days", sa.Integer(), nullable=True),
            sa.Column("demand_history_retention_days", sa.Integer(), nullable=True),
            sa.Column("alert_retention_days", sa.Integer(), nullable=True),
            sa.Column("ip_mask_after_days", sa.Integer(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("updated_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.CheckConstraint("ip_mask_after_days >= 1", name="ck_privacy_settings_ip_mask"),
        )
        op.create_index("ix_privacy_settings_updated_by", "privacy_settings", ["updated_by"])

    if "company_deletion_log" not in tables:
        op.create_table(
            "company_deletion_log",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("former_company_id", sa.Integer(), nullable=False),
            sa.Column("region", sa.String(16), nullable=False),
            sa.Column("requested_at", sa.DateTime(), nullable=True),
            sa.Column("scheduled_for", sa.DateTime(), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=False),
            sa.Column("row_counts", sa.JSON(), nullable=False),
            sa.Column("total_rows", sa.Integer(), nullable=False),
            sa.Column("billing_status", sa.String(20), nullable=False),
            sa.Column("billing_reference", sa.String(150), nullable=True),
            sa.Column("backups_expire_at", sa.DateTime(), nullable=True),
            sa.CheckConstraint(
                "billing_status IN ('NOT_NEEDED', 'CANCELLED', 'MANUAL')", name="ck_company_deletion_log_billing"
            ),
        )
        op.create_index("ix_company_deletion_log_former_company", "company_deletion_log", ["former_company_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())

    for table in NEW_TABLES:
        if table in tables:
            op.drop_table(table)

    if "ix_companies_deletion_scheduled_for" in {i["name"] for i in inspector.get_indexes("companies")}:
        op.drop_index("ix_companies_deletion_scheduled_for", table_name="companies")

    columns = {c["name"] for c in inspector.get_columns("companies")}

    for name in ("deletion_scheduled_for", "deletion_requested_at", "region"):
        if name in columns:
            op.drop_column("companies", name)
