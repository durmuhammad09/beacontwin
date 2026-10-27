"""AI analyst settings per company (hosted LLM providers).

Upgrade
    company_settings gets three columns:
      ai_provider              NULL (use the server's AI_PROVIDER) or one of
                               none, ollama, anthropic, openai
      ai_narration_enabled     true: existing companies keep LLM narration
                               exactly as before (it still needs AI_PROVIDER)
      ai_tool_calling_enabled  true
    Existing rows get NULL / true / true, so nothing changes for them.

Downgrade
    Drops the three columns (the per-company choices are lost; every company
    then follows AI_PROVIDER again).

Revision ID: 0012
Revises: 0011
Create Date: 2026-10-17
"""

import sqlalchemy as sa
from alembic import op


revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def _columns(table):
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    columns = _columns("company_settings")

    with op.batch_alter_table("company_settings") as batch:
        if "ai_provider" not in columns:
            batch.add_column(sa.Column("ai_provider", sa.String(20), nullable=True))
            batch.create_check_constraint(
                "ck_settings_ai_provider",
                "ai_provider IS NULL OR ai_provider IN ('none', 'ollama', 'anthropic', 'openai')",
            )

        if "ai_narration_enabled" not in columns:
            batch.add_column(sa.Column("ai_narration_enabled", sa.Boolean(), nullable=False, server_default=sa.true()))

        if "ai_tool_calling_enabled" not in columns:
            batch.add_column(
                sa.Column("ai_tool_calling_enabled", sa.Boolean(), nullable=False, server_default=sa.true())
            )


def downgrade() -> None:
    columns = _columns("company_settings")

    with op.batch_alter_table("company_settings") as batch:
        if "ai_provider" in columns:
            batch.drop_constraint("ck_settings_ai_provider", type_="check")
            batch.drop_column("ai_provider")

        if "ai_narration_enabled" in columns:
            batch.drop_column("ai_narration_enabled")

        if "ai_tool_calling_enabled" in columns:
            batch.drop_column("ai_tool_calling_enabled")
