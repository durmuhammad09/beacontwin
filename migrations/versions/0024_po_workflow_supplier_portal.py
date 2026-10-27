"""Purchase order workflow, approval rules, BUYER role and supplier portal (3.9).

Upgrade
    purchase_orders: statuses are trimmed and upper-cased, then OPEN becomes SENT (an open order was already
    placed with the supplier); RECEIVED and CANCELLED stay. Any other status stops the migration before anything
    changes (fix it by hand first). New columns: quantity_received (backfilled with quantity for RECEIVED orders,
    else 0), confirmed date / quantity, supplier ETA, the supplier's proposal, created_by, submitted / approved /
    sent / cancelled timestamps, approval_required_role. The status default becomes DRAFT and the statuses, the
    received quantity and the approval role are checked. A (company_id, id) unique key is added as the target
    of the order events' composite tenant key.
    company_settings.po_approval_segregation (default true); suppliers.reliability_updated_at /
    reliability_basis_orders (NULL: reliability still as entered). SSO default role and SCIM group roles may be
    BUYER. New tables: purchase_order_events (history, empty: existing orders have no history), po_approval_rules
    (empty: no approval needed until the OWNER adds a rule), supplier_contacts, supplier_portal_sessions.

Downgrade
    Drops the new tables (history, rules, supplier contacts and their sessions are lost) and columns. Statuses
    go back to the 3.8 set: APPROVED / SENT / CONFIRMED / PARTIALLY_RECEIVED become OPEN (a partially received
    order keeps only its open quantity, since the received part is already in stock), DRAFT and
    PENDING_APPROVAL become CANCELLED (they were never placed). BUYER users become VIEWER, BUYER SCIM group
    roles become NULL and a BUYER SSO default role becomes VIEWER.

Revision ID: 0024
Revises: 0023
Create Date: 2026-10-26
"""

import sqlalchemy as sa
from alembic import op


revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


NEW_STATUSES = (
    "DRAFT", "PENDING_APPROVAL", "APPROVED", "SENT", "CONFIRMED", "PARTIALLY_RECEIVED", "RECEIVED", "CANCELLED",
)
STATUS_CHECK = "status IN (" + ", ".join(f"'{s}'" for s in NEW_STATUSES) + ")"

PO_COLUMNS = (
    ("quantity_received", lambda: sa.Column("quantity_received", sa.Numeric(18, 4), nullable=False, server_default=sa.text("0"))),
    ("confirmed_date", lambda: sa.Column("confirmed_date", sa.Date(), nullable=True)),
    ("confirmed_quantity", lambda: sa.Column("confirmed_quantity", sa.Numeric(18, 4), nullable=True)),
    ("confirmed_at", lambda: sa.Column("confirmed_at", sa.DateTime(), nullable=True)),
    ("supplier_eta", lambda: sa.Column("supplier_eta", sa.Date(), nullable=True)),
    ("proposed_date", lambda: sa.Column("proposed_date", sa.Date(), nullable=True)),
    ("proposed_quantity", lambda: sa.Column("proposed_quantity", sa.Numeric(18, 4), nullable=True)),
    ("proposal_note", lambda: sa.Column("proposal_note", sa.String(500), nullable=True)),
    ("proposed_at", lambda: sa.Column("proposed_at", sa.DateTime(), nullable=True)),
    ("created_by", lambda: sa.Column("created_by", sa.Integer(), nullable=True)),
    ("submitted_at", lambda: sa.Column("submitted_at", sa.DateTime(), nullable=True)),
    ("approval_required_role", lambda: sa.Column("approval_required_role", sa.String(10), nullable=True)),
    ("approved_by", lambda: sa.Column("approved_by", sa.Integer(), nullable=True)),
    ("approved_at", lambda: sa.Column("approved_at", sa.DateTime(), nullable=True)),
    ("sent_at", lambda: sa.Column("sent_at", sa.DateTime(), nullable=True)),
    ("cancelled_at", lambda: sa.Column("cancelled_at", sa.DateTime(), nullable=True)),
)

PO_CHECKS = (
    ("ck_purchase_orders_status", STATUS_CHECK),
    ("ck_purchase_orders_quantity_received", "quantity_received >= 0 AND quantity_received <= quantity"),
    ("ck_purchase_orders_confirmed_quantity", "confirmed_quantity IS NULL OR confirmed_quantity > 0"),
    ("ck_purchase_orders_proposed_quantity", "proposed_quantity IS NULL OR proposed_quantity > 0"),
    ("ck_purchase_orders_approval_role", "approval_required_role IS NULL OR approval_required_role IN ('ADMIN', 'OWNER')"),
)

NEW_TABLES = ("purchase_order_events", "po_approval_rules", "supplier_portal_sessions", "supplier_contacts")


def _inspector():
    return sa.inspect(op.get_bind())


def _columns(table: str) -> set:
    return {c["name"] for c in _inspector().get_columns(table)}


def _tables() -> set:
    return set(_inspector().get_table_names())


def _checks(table: str) -> set:
    return {c["name"] for c in _inspector().get_check_constraints(table)}


def _uniques(table: str) -> set:
    return {c["name"] for c in _inspector().get_unique_constraints(table)}


def _indexes(table: str) -> set:
    return {i["name"] for i in _inspector().get_indexes(table)}


def _foreign_keys(table: str) -> set:
    return {fk["name"] for fk in _inspector().get_foreign_keys(table)}


def _replace_check(table: str, name: str, condition: str) -> None:
    if name in _checks(table):
        op.drop_constraint(name, table, type_="check")

    op.create_check_constraint(name, table, condition)


def _upgrade_purchase_orders() -> None:
    bind = op.get_bind()
    columns = _columns("purchase_orders")

    if "ck_purchase_orders_status" not in _checks("purchase_orders"):
        # Pre-check before anything changes: only the 3.8 statuses (any case / spacing) can be mapped.
        bind.execute(sa.text("UPDATE purchase_orders SET status = UPPER(TRIM(status)) WHERE status <> UPPER(TRIM(status))"))
        known = ", ".join(f"'{s}'" for s in ("OPEN",) + NEW_STATUSES)
        unknown = bind.execute(sa.text(
            f"SELECT DISTINCT status FROM purchase_orders WHERE status NOT IN ({known})"  # noqa: S608 - constants only
        )).scalars().all()

        if unknown:
            raise RuntimeError(
                "purchase_orders has statuses 3.9 cannot map: " + ", ".join(sorted(str(s)[:20] for s in unknown))
                + ". Set them to OPEN, RECEIVED or CANCELLED, then run the migration again."
            )

    for name, column in PO_COLUMNS:
        if name not in columns:
            op.add_column("purchase_orders", column())

    bind.execute(sa.text("UPDATE purchase_orders SET status = 'SENT' WHERE status = 'OPEN'"))
    bind.execute(sa.text(
        "UPDATE purchase_orders SET quantity_received = quantity WHERE status = 'RECEIVED' AND quantity_received = 0"
    ))
    op.alter_column("purchase_orders", "status", server_default=sa.text("'DRAFT'"))

    foreign_keys = _foreign_keys("purchase_orders")

    for column in ("created_by", "approved_by"):
        if f"purchase_orders_{column}_fkey" not in foreign_keys:
            op.create_foreign_key(f"purchase_orders_{column}_fkey", "purchase_orders", "users", [column], ["id"])

        if f"ix_purchase_orders_{column}" not in _indexes("purchase_orders"):
            op.create_index(f"ix_purchase_orders_{column}", "purchase_orders", [column])

    if "uq_purchase_orders_company_id" not in _uniques("purchase_orders"):
        op.create_unique_constraint("uq_purchase_orders_company_id", "purchase_orders", ["company_id", "id"])

    existing = _checks("purchase_orders")

    for name, condition in PO_CHECKS:
        if name not in existing:
            op.create_check_constraint(name, "purchase_orders", condition)


def _create_tables() -> None:
    tables = _tables()

    if "supplier_contacts" not in tables:
        op.create_table(
            "supplier_contacts",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("supplier_id", sa.Integer(), nullable=False),
            sa.Column("email", sa.String(320), nullable=False),
            sa.Column("name", sa.String(200), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("password_hash", sa.String(255), nullable=True),
            sa.Column("invite_token_hash", sa.String(64), nullable=True),
            sa.Column("invite_expires_at", sa.DateTime(), nullable=True),
            sa.Column("invited_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("invited_at", sa.DateTime(), nullable=True),
            sa.Column("accepted_at", sa.DateTime(), nullable=True),
            sa.Column("last_login_at", sa.DateTime(), nullable=True),
            sa.Column("failed_logins", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("locked_until", sa.DateTime(), nullable=True),
            sa.Column("session_version", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("deactivated_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["company_id", "supplier_id"], ["suppliers.company_id", "suppliers.id"],
                name="fk_supplier_contacts_supplier", ondelete="CASCADE",
            ),
            sa.UniqueConstraint("company_id", "email", name="uq_supplier_contacts_company_email"),
            sa.UniqueConstraint("company_id", "id", name="uq_supplier_contacts_company_id"),
            sa.CheckConstraint("failed_logins >= 0", name="ck_supplier_contacts_failed_logins"),
        )
        op.create_index("ix_supplier_contacts_company_supplier", "supplier_contacts", ["company_id", "supplier_id"])
        op.create_index("ix_supplier_contacts_email", "supplier_contacts", ["email"])
        op.create_index("uq_supplier_contacts_invite_token", "supplier_contacts", ["invite_token_hash"], unique=True)
        op.create_index("ix_supplier_contacts_invited_by", "supplier_contacts", ["invited_by"])

    if "supplier_portal_sessions" not in tables:
        op.create_table(
            "supplier_portal_sessions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("contact_id", sa.Integer(), nullable=False),
            sa.Column("jti", sa.String(64), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("revoked_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["company_id", "contact_id"], ["supplier_contacts.company_id", "supplier_contacts.id"],
                name="fk_supplier_portal_sessions_contact", ondelete="CASCADE",
            ),
            sa.UniqueConstraint("jti", name="supplier_portal_sessions_jti_key"),
        )
        op.create_index(
            "ix_supplier_portal_sessions_company_contact", "supplier_portal_sessions", ["company_id", "contact_id"]
        )

    if "po_approval_rules" not in tables:
        op.create_table(
            "po_approval_rules",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("min_amount", sa.Numeric(18, 4), nullable=False),
            sa.Column("required_role", sa.String(10), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("min_amount >= 0", name="ck_po_approval_rules_amount"),
            sa.CheckConstraint("required_role IN ('ADMIN', 'OWNER')", name="ck_po_approval_rules_role"),
        )
        op.create_index("ix_po_approval_rules_company_id", "po_approval_rules", ["company_id"])
        op.create_index("ix_po_approval_rules_created_by", "po_approval_rules", ["created_by"])

    if "purchase_order_events" not in tables:
        op.create_table(
            "purchase_order_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("purchase_order_id", sa.Integer(), nullable=False),
            sa.Column("action", sa.String(20), nullable=False),
            sa.Column("from_status", sa.String(20), nullable=True),
            sa.Column("to_status", sa.String(20), nullable=False),
            sa.Column("actor_type", sa.String(12), nullable=False),
            sa.Column("actor_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column(
                "actor_contact_id", sa.Integer(), sa.ForeignKey("supplier_contacts.id", ondelete="SET NULL"), nullable=True,
            ),
            sa.Column("note", sa.String(1000), nullable=True),
            sa.Column("data", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["company_id", "purchase_order_id"], ["purchase_orders.company_id", "purchase_orders.id"],
                name="fk_purchase_order_events_order", ondelete="CASCADE",
            ),
            sa.CheckConstraint(
                "actor_type IN ('USER', 'API_KEY', 'SUPPLIER', 'SYSTEM', 'INTEGRATION')",
                name="ck_purchase_order_events_actor_type",
            ),
        )
        op.create_index(
            "ix_purchase_order_events_company_order", "purchase_order_events", ["company_id", "purchase_order_id", "id"]
        )
        op.create_index("ix_purchase_order_events_actor_user", "purchase_order_events", ["actor_user_id"])
        op.create_index("ix_purchase_order_events_actor_contact", "purchase_order_events", ["actor_contact_id"])


def upgrade() -> None:
    _upgrade_purchase_orders()

    if "po_approval_segregation" not in _columns("company_settings"):
        op.add_column(
            "company_settings",
            sa.Column("po_approval_segregation", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        )

    supplier_columns = _columns("suppliers")

    if "reliability_updated_at" not in supplier_columns:
        op.add_column("suppliers", sa.Column("reliability_updated_at", sa.DateTime(), nullable=True))

    if "reliability_basis_orders" not in supplier_columns:
        op.add_column("suppliers", sa.Column("reliability_basis_orders", sa.Integer(), nullable=True))

    _replace_check("sso_configs", "ck_sso_configs_default_role", "default_role IN ('VIEWER', 'BUYER', 'ADMIN')")
    _replace_check("scim_groups", "ck_scim_groups_role", "role IS NULL OR role IN ('VIEWER', 'BUYER', 'ADMIN')")

    _create_tables()


def downgrade() -> None:
    bind = op.get_bind()
    tables = _tables()

    for table in NEW_TABLES:
        if table in tables:
            op.drop_table(table)

    # Roles 3.8 does not know.
    bind.execute(sa.text("UPDATE users SET role = 'VIEWER' WHERE role = 'BUYER'"))
    bind.execute(sa.text("UPDATE scim_groups SET role = NULL WHERE role = 'BUYER'"))
    bind.execute(sa.text("UPDATE sso_configs SET default_role = 'VIEWER' WHERE default_role = 'BUYER'"))
    _replace_check("sso_configs", "ck_sso_configs_default_role", "default_role IN ('VIEWER', 'ADMIN')")
    _replace_check("scim_groups", "ck_scim_groups_role", "role IS NULL OR role IN ('VIEWER', 'ADMIN')")

    supplier_columns = _columns("suppliers")

    for column in ("reliability_basis_orders", "reliability_updated_at"):
        if column in supplier_columns:
            op.drop_column("suppliers", column)

    if "po_approval_segregation" in _columns("company_settings"):
        op.drop_column("company_settings", "po_approval_segregation")

    existing = _checks("purchase_orders")

    for name, _ in PO_CHECKS:
        if name in existing:
            op.drop_constraint(name, "purchase_orders", type_="check")

    columns = _columns("purchase_orders")

    # Back to the 3.8 statuses (see the module docstring).
    if "quantity_received" in columns:
        bind.execute(sa.text(
            "UPDATE purchase_orders SET quantity = quantity - quantity_received "
            "WHERE status = 'PARTIALLY_RECEIVED' AND quantity_received > 0 AND quantity_received < quantity"
        ))

    bind.execute(sa.text(
        "UPDATE purchase_orders SET status = 'OPEN' WHERE status IN ('APPROVED', 'SENT', 'CONFIRMED', 'PARTIALLY_RECEIVED')"
    ))
    bind.execute(sa.text("UPDATE purchase_orders SET status = 'CANCELLED' WHERE status IN ('DRAFT', 'PENDING_APPROVAL')"))
    op.alter_column("purchase_orders", "status", server_default=sa.text("'OPEN'"))

    if "uq_purchase_orders_company_id" in _uniques("purchase_orders"):
        op.drop_constraint("uq_purchase_orders_company_id", "purchase_orders", type_="unique")

    foreign_keys, indexes = _foreign_keys("purchase_orders"), _indexes("purchase_orders")

    for column in ("created_by", "approved_by"):
        if f"purchase_orders_{column}_fkey" in foreign_keys:
            op.drop_constraint(f"purchase_orders_{column}_fkey", "purchase_orders", type_="foreignkey")

        if f"ix_purchase_orders_{column}" in indexes:
            op.drop_index(f"ix_purchase_orders_{column}", table_name="purchase_orders")

    for name, _ in reversed(PO_COLUMNS):
        if name in columns:
            op.drop_column("purchase_orders", name)
