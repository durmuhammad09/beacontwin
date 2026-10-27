"""SSO (OIDC / SAML), TOTP MFA and SCIM provisioning.

Upgrade
    users: MFA columns (encrypted TOTP secret, enabled_at, last used time
    step, hashed recovery codes), sso_break_glass (default false),
    scim_external_id, and a unique (company_id, id) key for composite tenant
    foreign keys. Every existing user keeps signing in exactly as before (no
    MFA, no SSO, nothing enforced).
    New tables: company_domains, sso_configs, sso_events, scim_tokens,
    scim_groups, scim_group_members (all with company_id, indexed; events
    and group members use composite tenant keys, ON DELETE CASCADE).

Downgrade
    Drops the new tables and columns. MFA enrolments, break-glass flags,
    verified domains, IdP configurations, SCIM tokens and group mappings are
    lost; users keep their passwords and roles and sign in with passwords.

Revision ID: 0017
Revises: 0016
Create Date: 2026-10-18
"""

import sqlalchemy as sa
from alembic import op


revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


USER_COLUMNS = (
    ("mfa_secret_encrypted", lambda: sa.Column("mfa_secret_encrypted", sa.Text(), nullable=True)),
    ("mfa_enabled_at", lambda: sa.Column("mfa_enabled_at", sa.DateTime(), nullable=True)),
    ("mfa_last_used_step", lambda: sa.Column("mfa_last_used_step", sa.BigInteger(), nullable=True)),
    ("mfa_recovery_code_hashes", lambda: sa.Column("mfa_recovery_code_hashes", sa.Text(), nullable=True)),
    (
        "sso_break_glass",
        lambda: sa.Column("sso_break_glass", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    ),
    ("scim_external_id", lambda: sa.Column("scim_external_id", sa.String(255), nullable=True)),
)

NEW_TABLES = ("scim_group_members", "scim_groups", "scim_tokens", "sso_events", "sso_configs", "company_domains")


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    user_columns = {c["name"] for c in inspector.get_columns("users")}

    for name, column in USER_COLUMNS:
        if name not in user_columns:
            op.add_column("users", column())

    if "uq_users_company_id" not in {u["name"] for u in inspector.get_unique_constraints("users")}:
        op.create_unique_constraint("uq_users_company_id", "users", ["company_id", "id"])

    if "company_domains" not in tables:
        op.create_table(
            "company_domains",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("domain", sa.String(253), nullable=False),
            sa.Column("verification_token", sa.String(64), nullable=False),
            sa.Column("verified_at", sa.DateTime(), nullable=True),
            sa.Column("last_checked_at", sa.DateTime(), nullable=True),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", "domain", name="uq_company_domains_company_domain"),
        )
        op.create_index(
            "uq_company_domains_verified_domain", "company_domains", ["domain"], unique=True,
            postgresql_where=sa.text("verified_at IS NOT NULL"),
        )
        op.create_index("ix_company_domains_created_by", "company_domains", ["created_by"])

    if "sso_configs" not in tables:
        op.create_table(
            "sso_configs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("protocol", sa.String(4), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("enforce_sso", sa.Boolean(), nullable=False),
            sa.Column("issuer", sa.String(500), nullable=False),
            sa.Column("client_id", sa.String(255), nullable=True),
            sa.Column("client_secret_encrypted", sa.Text(), nullable=True),
            sa.Column("discovery_url", sa.String(1000), nullable=True),
            sa.Column("idp_sso_url", sa.String(1000), nullable=True),
            sa.Column("idp_certificates", sa.JSON(), nullable=True),
            sa.Column("attribute_mapping", sa.JSON(), nullable=False),
            sa.Column("default_role", sa.String(10), nullable=False),
            sa.Column("jit_provisioning", sa.Boolean(), nullable=False),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", "id", name="uq_sso_configs_company_id"),
            sa.UniqueConstraint("company_id", "name", name="uq_sso_configs_company_name"),
            sa.CheckConstraint("protocol IN ('OIDC', 'SAML')", name="ck_sso_configs_protocol"),
            sa.CheckConstraint("default_role IN ('VIEWER', 'ADMIN')", name="ck_sso_configs_default_role"),
        )
        op.create_index("ix_sso_configs_created_by", "sso_configs", ["created_by"])

    if "sso_events" not in tables:
        op.create_table(
            "sso_events",
            sa.Column("id", sa.BigInteger(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("sso_config_id", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("key", sa.String(64), nullable=False),
            sa.Column("data", sa.JSON(), nullable=True),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["company_id", "sso_config_id"], ["sso_configs.company_id", "sso_configs.id"],
                name="fk_sso_events_config", ondelete="CASCADE",
            ),
            sa.UniqueConstraint("kind", "key", name="uq_sso_events_kind_key"),
            sa.CheckConstraint(
                "kind IN ('STATE', 'LOGIN_CODE', 'SAML_ASSERTION', 'OIDC_NONCE')", name="ck_sso_events_kind"
            ),
        )
        op.create_index("ix_sso_events_company_config", "sso_events", ["company_id", "sso_config_id"])
        op.create_index("ix_sso_events_expires_at", "sso_events", ["expires_at"])

    if "scim_tokens" not in tables:
        op.create_table(
            "scim_tokens",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("prefix", sa.String(16), nullable=False),
            sa.Column("hashed_token", sa.String(64), nullable=False),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("last_used_at", sa.DateTime(), nullable=True),
            sa.Column("expires_at", sa.DateTime(), nullable=True),
            sa.Column("revoked_at", sa.DateTime(), nullable=True),
            sa.Column("revoked_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.UniqueConstraint("prefix", name="uq_scim_tokens_prefix"),
        )
        op.create_index("ix_scim_tokens_company_created", "scim_tokens", ["company_id", "created_at"])
        op.create_index("ix_scim_tokens_created_by", "scim_tokens", ["created_by"])
        op.create_index("ix_scim_tokens_revoked_by", "scim_tokens", ["revoked_by"])

    if "scim_groups" not in tables:
        op.create_table(
            "scim_groups",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("display_name", sa.String(255), nullable=False),
            sa.Column("external_id", sa.String(255), nullable=True),
            sa.Column("role", sa.String(10), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", "id", name="uq_scim_groups_company_id"),
            sa.UniqueConstraint("company_id", "display_name", name="uq_scim_groups_company_name"),
            sa.CheckConstraint("role IS NULL OR role IN ('VIEWER', 'ADMIN')", name="ck_scim_groups_role"),
        )

    if "scim_group_members" not in tables:
        op.create_table(
            "scim_group_members",
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("group_id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), primary_key=True),
            sa.ForeignKeyConstraint(
                ["company_id", "group_id"], ["scim_groups.company_id", "scim_groups.id"],
                name="fk_scim_group_members_group", ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "user_id"], ["users.company_id", "users.id"],
                name="fk_scim_group_members_user", ondelete="CASCADE",
            ),
        )
        op.create_index("ix_scim_group_members_company_user", "scim_group_members", ["company_id", "user_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())

    for table in NEW_TABLES:
        if table in tables:
            op.drop_table(table)

    if "uq_users_company_id" in {u["name"] for u in inspector.get_unique_constraints("users")}:
        op.drop_constraint("uq_users_company_id", "users", type_="unique")

    user_columns = {c["name"] for c in inspector.get_columns("users")}

    for name, _ in reversed(USER_COLUMNS):
        if name in user_columns:
            op.drop_column("users", name)
