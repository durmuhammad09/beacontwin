"""Index demand_history by (company_id, date); drop two redundant indexes.

At 10,000 products x 2 years (7.3M rows for one tenant, 11M total) the
demand-variability query in core.services did a sequential scan of the
whole table. The composite index serves it with a range scan.

    ix_demand_history_company_id  -> covered by (company_id, date)
    ix_demand_history_product_id  -> covered by uq_demand_product_date (product_id, date)

Indexes are built and dropped CONCURRENTLY on PostgreSQL, so a live
database keeps accepting writes while this runs. If a concurrent build
is interrupted it can leave an INVALID index; re-running the upgrade
drops and rebuilds it.

Revision ID: 0002
Revises: 0001
Create Date: 2026-10-15
"""

import sqlalchemy as sa
from alembic import op


revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


NEW_INDEX = "ix_demand_history_company_date"


def _is_postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _indexes() -> dict:
    return {i["name"]: i for i in sa.inspect(op.get_bind()).get_indexes("demand_history")}


def _drop_invalid(name: str) -> None:
    """Remove a leftover INVALID index from an interrupted concurrent build."""

    if not _is_postgres():
        return

    invalid = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :name AND NOT i.indisvalid"
        ),
        {"name": name},
    ).scalar()

    if invalid:
        op.drop_index(name, table_name="demand_history", postgresql_concurrently=True)


def upgrade() -> None:
    with op.get_context().autocommit_block():
        _drop_invalid(NEW_INDEX)

        if NEW_INDEX not in _indexes():
            op.create_index(
                NEW_INDEX,
                "demand_history",
                ["company_id", "date"],
                postgresql_concurrently=True,
            )

        for redundant in ("ix_demand_history_company_id", "ix_demand_history_product_id"):
            if redundant in _indexes():
                op.drop_index(redundant, table_name="demand_history", postgresql_concurrently=True)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, column in (
            ("ix_demand_history_company_id", "company_id"),
            ("ix_demand_history_product_id", "product_id"),
        ):
            _drop_invalid(name)

            if name not in _indexes():
                op.create_index(name, "demand_history", [column], postgresql_concurrently=True)

        if NEW_INDEX in _indexes():
            op.drop_index(NEW_INDEX, table_name="demand_history", postgresql_concurrently=True)
