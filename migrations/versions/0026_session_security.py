"""Session security (3.12): token versions and per-account sign-in throttling.

Upgrade
    users gains three columns, all with defaults so existing rows need no backfill:
      token_version       INTEGER NOT NULL DEFAULT 0   in every access / refresh token; bumped when all sessions of a
                                                       user are revoked (password change, MFA on/off, deactivation,
                                                       "sign out everywhere"), which ends every token issued before.
      failed_login_count  INTEGER NOT NULL DEFAULT 0   consecutive wrong passwords; reset by a successful sign-in.
      locked_until        TIMESTAMP NULL               sign-in refused until then (growing delay after 5 failures).
    Tokens issued before this migration carry no version and count as version 0, so nobody is signed out.

Downgrade
    Drops the three columns (throttling state and token versions are lost; tokens keep working until they expire).

Revision ID: 0026
Revises: 0025
Create Date: 2026-10-29
"""

import sqlalchemy as sa
from alembic import op


revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

COLUMNS = ("token_version", "failed_login_count", "locked_until")


def _columns() -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("users")}


def upgrade() -> None:
    existing = _columns()

    with op.batch_alter_table("users") as batch:
        if "token_version" not in existing:
            batch.add_column(sa.Column("token_version", sa.Integer(), nullable=False, server_default=sa.text("0")))

        if "failed_login_count" not in existing:
            batch.add_column(sa.Column("failed_login_count", sa.Integer(), nullable=False, server_default=sa.text("0")))

        if "locked_until" not in existing:
            batch.add_column(sa.Column("locked_until", sa.DateTime(), nullable=True))

    with op.batch_alter_table("users") as batch:
        batch.create_check_constraint("ck_users_token_version", "token_version >= 0")
        batch.create_check_constraint("ck_users_failed_login_count", "failed_login_count >= 0")


def downgrade() -> None:
    existing = _columns()

    with op.batch_alter_table("users") as batch:
        batch.drop_constraint("ck_users_failed_login_count", type_="check")
        batch.drop_constraint("ck_users_token_version", type_="check")

        for name in reversed(COLUMNS):
            if name in existing:
                batch.drop_column(name)
