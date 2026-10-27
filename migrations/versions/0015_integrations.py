"""ERP connector framework: integrations, sync runs, external ids.

Upgrade
    1. suppliers, products, locations, purchase_orders: nullable external_id
       and source columns (the system a row was synced from and its id
       there), a check that they are set together, and a partial unique
       index (company_id, source, external_id) where external_id is set.
       Every existing row keeps NULL in both: nothing changes for data
       entered by hand.
    2. integrations: a company's connections (type, status, encrypted
       credentials, settings, sync cursors).
    3. sync_runs: one row per sync with counts, errors and duration, a
       composite tenant key to its integration and a partial unique index
       allowing one RUNNING run per integration.
    No integration exists after the upgrade, so nothing is synced until a
    company creates one.

Downgrade
    Drops sync_runs, integrations and the external_id / source columns (the
    link between synced rows and their ERP is lost; the rows stay).

Revision ID: 0015
Revises: 0014
Create Date: 2026-10-17
"""

import sqlalchemy as sa
from alembic import op


revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


EXTERNAL_TABLES = ("suppliers", "products", "locations", "purchase_orders")


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade() -> None:
    inspector = _inspector()

    for table in EXTERNAL_TABLES:
        columns = {c["name"] for c in inspector.get_columns(table)}
        index = f"uq_{table}_company_source_external"
        check = f"ck_{table}_external"

        if "external_id" not in columns:
            op.add_column(table, sa.Column("external_id", sa.String(200), nullable=True))

        if "source" not in columns:
            op.add_column(table, sa.Column("source", sa.String(50), nullable=True))

        existing_checks = {c["name"] for c in inspector.get_check_constraints(table)}

        if check not in existing_checks:
            op.create_check_constraint(check, table, "(external_id IS NULL) = (source IS NULL)")

        if index not in {i["name"] for i in inspector.get_indexes(table)}:
            op.create_index(
                index, table, ["company_id", "source", "external_id"], unique=True,
                postgresql_where=sa.text("external_id IS NOT NULL"), sqlite_where=sa.text("external_id IS NOT NULL"),
            )

    tables = set(inspector.get_table_names())

    if "integrations" not in tables:
        op.create_table(
            "integrations",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("type", sa.String(30), nullable=False),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("status", sa.String(10), nullable=False),
            sa.Column("credentials_encrypted", sa.Text(), nullable=True),
            sa.Column("credentials_updated_at", sa.DateTime(), nullable=True),
            sa.Column("settings", sa.JSON(), nullable=False),
            sa.Column("cursors", sa.JSON(), nullable=False),
            sa.Column("last_sync_at", sa.DateTime(), nullable=True),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", "id", name="uq_integrations_company_id"),
            sa.UniqueConstraint("company_id", "name", name="uq_integrations_company_name"),
            sa.CheckConstraint("status IN ('ACTIVE', 'PAUSED')", name="ck_integrations_status"),
        )
        op.create_index("ix_integrations_created_by", "integrations", ["created_by"])

    if "sync_runs" not in tables:
        op.create_table(
            "sync_runs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("integration_id", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(10), nullable=False),
            sa.Column("trigger", sa.String(10), nullable=False),
            sa.Column("triggered_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("duration_ms", sa.Integer(), nullable=True),
            sa.Column("counts", sa.JSON(), nullable=True),
            sa.Column("errors", sa.JSON(), nullable=True),
            sa.Column("errors_total", sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(
                ["company_id", "integration_id"], ["integrations.company_id", "integrations.id"],
                name="fk_sync_runs_integration", ondelete="CASCADE",
            ),
            sa.CheckConstraint("status IN ('RUNNING', 'SUCCEEDED', 'PARTIAL', 'FAILED')", name="ck_sync_runs_status"),
            sa.CheckConstraint("trigger IN ('SCHEDULED', 'MANUAL')", name="ck_sync_runs_trigger"),
        )
        op.create_index(
            "uq_sync_runs_running", "sync_runs", ["integration_id"], unique=True,
            postgresql_where=sa.text("status = 'RUNNING'"), sqlite_where=sa.text("status = 'RUNNING'"),
        )
        op.create_index(
            "ix_sync_runs_company_integration_started", "sync_runs", ["company_id", "integration_id", "started_at"]
        )
        op.create_index("ix_sync_runs_triggered_by", "sync_runs", ["triggered_by"])


def downgrade() -> None:
    inspector = _inspector()
    tables = set(inspector.get_table_names())

    # Children first.
    for name in ("sync_runs", "integrations"):
        if name in tables:
            op.drop_table(name)

    for table in EXTERNAL_TABLES:
        columns = {c["name"] for c in inspector.get_columns(table)}
        index = f"uq_{table}_company_source_external"

        if index in {i["name"] for i in inspector.get_indexes(table)}:
            op.drop_index(index, table_name=table)

        if f"ck_{table}_external" in {c["name"] for c in inspector.get_check_constraints(table)}:
            op.drop_constraint(f"ck_{table}_external", table, type_="check")

        for column in ("source", "external_id"):
            if column in columns:
                op.drop_column(table, column)
