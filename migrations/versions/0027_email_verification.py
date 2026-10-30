"""Email verification on self sign-up (3.12).

Upgrade
    users gains three columns:
      email_verified_at              TIMESTAMP NULL   set when the address is confirmed (or at creation for SSO / SCIM /
                                                      invited users). A self-registered owner signs in only once it is set.
      email_verification_token_hash  VARCHAR(64) NULL SHA-256 of the emailed one-time token (the token itself is never
                                                      stored); unique index uq_users_email_verification_token.
      email_verification_sent_at     TIMESTAMP NULL   when the current token was sent: its expiry and the resend cooldown.
    Every existing user is backfilled as verified (email_verified_at = created_at, or now() when that is empty), so
    nobody is locked out by the upgrade.

Downgrade
    Drops the index and the three columns (unverified sign-ups pending at that moment become normal accounts).

Revision ID: 0027
Revises: 0026
Create Date: 2026-10-30
"""

import sqlalchemy as sa
from alembic import op


revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None

COLUMNS = ("email_verified_at", "email_verification_token_hash", "email_verification_sent_at")
INDEX = "uq_users_email_verification_token"


def _columns() -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("users")}


def upgrade() -> None:
    existing = _columns()

    with op.batch_alter_table("users") as batch:
        if "email_verified_at" not in existing:
            batch.add_column(sa.Column("email_verified_at", sa.DateTime(), nullable=True))

        if "email_verification_token_hash" not in existing:
            batch.add_column(sa.Column("email_verification_token_hash", sa.String(64), nullable=True))

        if "email_verification_sent_at" not in existing:
            batch.add_column(sa.Column("email_verification_sent_at", sa.DateTime(), nullable=True))

    # Everyone who could sign in before keeps signing in. Timestamps are naive UTC (database.session.utcnow).
    now = "(now() AT TIME ZONE 'utc')" if op.get_bind().dialect.name == "postgresql" else "CURRENT_TIMESTAMP"
    op.execute(f"UPDATE users SET email_verified_at = COALESCE(created_at, {now}) WHERE email_verified_at IS NULL")

    op.create_index(INDEX, "users", ["email_verification_token_hash"], unique=True)


def downgrade() -> None:
    op.drop_index(INDEX, table_name="users")
    existing = _columns()

    with op.batch_alter_table("users") as batch:
        for name in reversed(COLUMNS):
            if name in existing:
                batch.drop_column(name)
