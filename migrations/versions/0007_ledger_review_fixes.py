"""Inventory ledger review fixes: location indexes, opening balances in UTC.

Upgrade
    1. Indexes for lookups by location, which 0006 left to sequential scans:
       ix_inventory_tx_company_location   movements filtered by location, the
                                          "has movements" check before a
                                          location is deleted, and the
                                          location foreign key
       ix_transfer_orders_company_from    transfers from / to a location and
       ix_transfer_orders_company_to      the two location foreign keys
    2. 0006 stamped the opening balances with the database server's LOCAL
       time (CURRENT_TIMESTAMP), while the application stores UTC. On a server
       east of UTC they sorted after movements posted right after the upgrade.
       They are converted to UTC using the server's time zone (no change on
       a server running in UTC, nor on SQLite, which already uses UTC).
       Run 0007 against the same server as 0006 (normally one
       "alembic upgrade head" does both).

Downgrade
    Drops the three indexes and converts the opening balances back to
    server local time, as 0006 wrote them.

Revision ID: 0007
Revises: 0006
Create Date: 2026-10-16
"""

import sqlalchemy as sa
from alembic import op


revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


INDEXES = (
    ("ix_inventory_tx_company_location", "inventory_transactions", ["company_id", "location_id", "occurred_at"]),
    ("ix_transfer_orders_company_from", "transfer_orders", ["company_id", "from_location_id"]),
    ("ix_transfer_orders_company_to", "transfer_orders", ["company_id", "to_location_id"]),
)

# Only the rows 0006 wrote: the API cannot send reference_type MIGRATION.
OPENING_ROWS = "reference_type = 'MIGRATION' AND reason_code = 'OPENING' AND created_by IS NULL"


def _indexes(table):
    return {ix["name"] for ix in sa.inspect(op.get_bind()).get_indexes(table)}


def _is_postgresql():
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    for name, table, columns in INDEXES:
        if name not in _indexes(table):
            op.create_index(name, table, columns)

    if _is_postgresql():
        # local wall time -> timestamptz (in the server's zone) -> UTC wall time
        op.execute(
            "UPDATE inventory_transactions SET "
            "occurred_at = (occurred_at AT TIME ZONE current_setting('TimeZone')) AT TIME ZONE 'UTC', "
            "created_at = (created_at AT TIME ZONE current_setting('TimeZone')) AT TIME ZONE 'UTC' "
            f"WHERE {OPENING_ROWS}"
        )


def downgrade() -> None:
    if _is_postgresql():
        op.execute(
            "UPDATE inventory_transactions SET "
            "occurred_at = (occurred_at AT TIME ZONE 'UTC') AT TIME ZONE current_setting('TimeZone'), "
            "created_at = (created_at AT TIME ZONE 'UTC') AT TIME ZONE current_setting('TimeZone') "
            f"WHERE {OPENING_ROWS}"
        )

    for name, table, _ in reversed(INDEXES):
        if name in _indexes(table):
            op.drop_index(name, table_name=table)
