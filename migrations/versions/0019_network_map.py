"""Supply network map (3.4): addresses, coordinates and the geocode cache.

Upgrade
    suppliers: address, city, postal_code, country, latitude, longitude,
    geocoded_at, geocode_source (all NULL: no existing supplier changes) and
    range checks on the coordinates. locations: address, postal_code,
    geocoded_at, geocode_source (they already had country, city, latitude,
    longitude). New table geocode_cache: one row per company, provider and
    SHA-256 of a normalised address (the address text itself is not stored).

Downgrade
    Drops the table and the columns. Coordinates entered on suppliers and the
    new location columns are lost; the original location coordinates stay.

Revision ID: 0019
Revises: 0018
Create Date: 2026-10-19
"""

import sqlalchemy as sa
from alembic import op


revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


SUPPLIER_COLUMNS = (
    ("address", sa.String(255)),
    ("city", sa.String(120)),
    ("postal_code", sa.String(20)),
    ("country", sa.String(2)),
    ("latitude", sa.Float()),
    ("longitude", sa.Float()),
    ("geocoded_at", sa.DateTime()),
    ("geocode_source", sa.String(30)),
)

LOCATION_COLUMNS = (
    ("address", sa.String(255)),
    ("postal_code", sa.String(20)),
    ("geocoded_at", sa.DateTime()),
    ("geocode_source", sa.String(30)),
)

SUPPLIER_CHECKS = (
    ("ck_supplier_latitude", "latitude IS NULL OR (latitude >= -90 AND latitude <= 90)"),
    ("ck_supplier_longitude", "longitude IS NULL OR (longitude >= -180 AND longitude <= 180)"),
)


def _add_columns(table, columns):
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}

    for name, type_ in columns:
        if name not in existing:
            op.add_column(table, sa.Column(name, type_, nullable=True))


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())

    _add_columns("suppliers", SUPPLIER_COLUMNS)
    _add_columns("locations", LOCATION_COLUMNS)

    checks = {c["name"] for c in inspector.get_check_constraints("suppliers")}

    for name, condition in SUPPLIER_CHECKS:
        if name not in checks:
            op.create_check_constraint(name, "suppliers", condition)

    if "geocode_cache" not in inspector.get_table_names():
        op.create_table(
            "geocode_cache",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("provider", sa.String(30), nullable=False),
            sa.Column("lookup_key", sa.String(64), nullable=False),
            sa.Column("latitude", sa.Float(), nullable=True),
            sa.Column("longitude", sa.Float(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", "provider", "lookup_key", name="uq_geocode_cache_company_provider_key"),
            sa.CheckConstraint("(latitude IS NULL) = (longitude IS NULL)", name="ck_geocode_cache_coordinates"),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())

    if "geocode_cache" in inspector.get_table_names():
        op.drop_table("geocode_cache")

    checks = {c["name"] for c in inspector.get_check_constraints("suppliers")}

    for name, _ in SUPPLIER_CHECKS:
        if name in checks:
            op.drop_constraint(name, "suppliers", type_="check")

    for table, columns in (("locations", LOCATION_COLUMNS), ("suppliers", SUPPLIER_COLUMNS)):
        existing = {c["name"] for c in inspector.get_columns(table)}

        for name, _ in reversed(columns):
            if name in existing:
                op.drop_column(table, name)
