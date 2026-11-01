"""Password reset by email and acceptance of the terms at sign-up (3.12).

Upgrade
    users gains four columns:
      password_reset_token_hash  VARCHAR(64) NULL  SHA-256 of the emailed one-time reset token (the token itself is never
                                                   stored); unique index uq_users_password_reset_token.
      password_reset_sent_at     TIMESTAMP NULL    when the current reset link was sent: its expiry and the cooldown.
      terms_accepted_at          TIMESTAMP NULL    when the user accepted the Terms of Service and Privacy Policy at
                                                   self sign-up. NULL for everyone created before, or another way.
      terms_version              VARCHAR(20) NULL  which version they accepted (core.legal.TERMS_VERSION).
    No backfill: nothing existed to accept before.

Downgrade
    Drops the index and the four columns (pending reset links stop working).

Revision ID: 0028
Revises: 0027
Create Date: 2026-11-02
"""

import sqlalchemy as sa
from alembic import op


revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None

COLUMNS = (
    ("password_reset_token_hash", sa.String(64)),
    ("password_reset_sent_at", sa.DateTime()),
    ("terms_accepted_at", sa.DateTime()),
    ("terms_version", sa.String(20)),
)
INDEX = "uq_users_password_reset_token"


def _columns() -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("users")}


def upgrade() -> None:
    existing = _columns()

    with op.batch_alter_table("users") as batch:
        for name, type_ in COLUMNS:
            if name not in existing:
                batch.add_column(sa.Column(name, type_, nullable=True))

    op.create_index(INDEX, "users", ["password_reset_token_hash"], unique=True)


def downgrade() -> None:
    op.drop_index(INDEX, table_name="users")
    existing = _columns()

    with op.batch_alter_table("users") as batch:
        for name, _ in reversed(COLUMNS):
            if name in existing:
                batch.drop_column(name)
