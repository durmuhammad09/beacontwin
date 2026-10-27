"""
Restore an encrypted backup (scripts/backup_db.py) into an EMPTY database, and verify it.

    py scripts/restore_db.py verify FILE
        Decrypt and validate the whole file (keys, frame order, footer) and print the row counts.
        Needs no database: use it to check a backup (and the key) at any time.

    py scripts/restore_db.py restore FILE --target-url postgresql://user:pass@host/newdb [--upgrade-head]
        Restore into an empty database in ONE transaction, then compare the row count of every table with the
        backup's footer. Any mismatch or error rolls everything back. If the target has no tables yet, the
        schema is created first by running Alembic to the backup's revision (so the data fits exactly).
        --upgrade-head then rolls the restored database forward to the current revision.

Rules: the target must be empty (no rows in any backed-up table, apart from the reference rows that
migrations insert, which are replaced by the backup's); the target URL is always given explicitly and is never
taken from DATABASE_URL. After a restore, users have NO usable password (the backup holds no credentials):
they use "forgot password" or SSO, and owners create new API keys, webhooks and integration credentials
(see docs/security/backup-dr.md).

Needs BACKUP_ENCRYPTION_KEY (same as the backup).
"""

import argparse
import sys
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import Date, DateTime, MetaData, Numeric, Table, Time, create_engine, func, inspect, select, text
from sqlalchemy.engine import Engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.backup_db import (  # noqa: E402
    EXCLUDED_TABLES,
    PROJECT_ROOT,
    TABLES,
    BackupError,
    get_fernet,
    iter_backup,
)

BATCH = 2000

# Columns the backup deliberately omits that are NOT NULL: restored with a value that no password verifies against.
UNUSABLE_PASSWORD_HASH = "!restored-no-password"  # noqa: S105  (not a secret: matches no hash format)
PLACEHOLDERS = {("users", "password_hash"): UNUSABLE_PASSWORD_HASH}

# Tables migrations fill with reference rows; they are cleared before the restore and replaced by the backup's rows.
REFERENCE_TABLES = ("plans",)


class RestoreError(BackupError):
    pass


# ============================================================
# VERIFY
# ============================================================

def verify_backup(path: Path, fernet) -> dict:
    """Validate the whole file; returns {"revision", "created_at", "row_counts"}."""

    header, footer = None, None

    for frame in iter_backup(path, fernet):
        if frame["kind"] == "header":
            header = frame
        elif frame["kind"] == "footer":
            footer = frame

    return {
        "revision": header.get("alembic_revision"),
        "created_at": header.get("created_at"),
        "row_counts": footer["row_counts"],
    }


# ============================================================
# RESTORE
# ============================================================

def _convert(column, value):
    """Backups are JSON: dates, times and decimals come back as strings; give the driver real types."""

    if value is None:
        return None

    kind = column.type

    if isinstance(kind, DateTime) and isinstance(value, str):
        return datetime.fromisoformat(value)

    if isinstance(kind, Date) and not isinstance(kind, DateTime) and isinstance(value, str):
        return date.fromisoformat(value)

    if isinstance(kind, Time) and isinstance(value, str):
        return time.fromisoformat(value)

    if isinstance(kind, Numeric) and isinstance(value, str):
        return Decimal(value)

    return value


def _ensure_schema(url: str, revision) -> None:
    """If the target has no tables, create the schema with Alembic at the backup's revision."""

    from alembic import command
    from alembic.config import Config

    if not revision:
        raise RestoreError("The target has no schema and the backup carries no revision; run `alembic upgrade head` first.")

    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = url
    command.upgrade(cfg, revision)


def _upgrade_head(url: str) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = url
    command.upgrade(cfg, "head")


def assert_empty(connection, tables) -> None:
    for table in tables:
        if table.name in REFERENCE_TABLES:
            continue

        if connection.execute(select(func.count()).select_from(table)).scalar():
            raise RestoreError(f"The target database is not empty (table {table.name} has rows); restore only into a new database.")


def _reset_sequences(connection, tables) -> None:
    if connection.dialect.name != "postgresql":
        return

    for table in tables:
        pk = list(table.primary_key.columns)

        if len(pk) == 1 and pk[0].autoincrement is not False and pk[0].type.python_type is int:
            name = pk[0].name
            # Table and column names come from the reflected schema, never from user input.
            connection.execute(text(
                f"SELECT setval(pg_get_serial_sequence('{table.name}', '{name}'), "  # noqa: S608
                f"COALESCE((SELECT MAX({name}) FROM {table.name}), 1), "
                f"(SELECT MAX({name}) FROM {table.name}) IS NOT NULL) "
                f"WHERE pg_get_serial_sequence('{table.name}', '{name}') IS NOT NULL"
            ))


def restore_backup(path: Path, fernet, engine: Engine, url: str = None, upgrade_head: bool = False, out=print) -> dict:
    """Restore into an empty database; returns the restored row counts. Raises RestoreError on any problem."""

    info = verify_backup(path, fernet)  # fail before touching the target

    if not inspect(engine).get_table_names():
        if not url:
            raise RestoreError("The target has no tables.")

        out(f"Creating the schema at revision {info['revision']} ...")
        _ensure_schema(url, info["revision"])

    existing = set(inspect(engine).get_table_names())
    metadata = MetaData()
    tables = {name: Table(name, metadata, autoload_with=engine) for name in TABLES if name in existing}

    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            assert_empty(connection, tables.values())

            for name in REFERENCE_TABLES:
                if name in tables:
                    connection.execute(tables[name].delete())

            restored = {}

            for frame in iter_backup(path, fernet):
                if frame["kind"] != "rows":
                    continue

                name = frame["table"]

                if name in EXCLUDED_TABLES or name not in tables:
                    raise RestoreError(f"The backup has rows for {name}, which this database does not have or must not restore.")

                table = tables[name]
                rows = []

                for raw in frame["rows"]:
                    unknown = set(raw) - set(table.c.keys())

                    if unknown:
                        raise RestoreError(f"The backup has columns the target {name} table lacks: {sorted(unknown)}.")

                    row = {key: _convert(table.c[key], value) for key, value in raw.items()}

                    for column in table.c:
                        if column.name not in row and not column.nullable and column.default is None and column.server_default is None:
                            placeholder = PLACEHOLDERS.get((name, column.name))

                            if placeholder is None:
                                raise RestoreError(f"Column {name}.{column.name} is required but not in the backup.")

                            row[column.name] = placeholder

                    rows.append(row)

                for start in range(0, len(rows), BATCH):
                    connection.execute(table.insert(), rows[start:start + BATCH])

                restored[name] = restored.get(name, 0) + len(rows)

            for name, expected in info["row_counts"].items():
                actual = connection.execute(select(func.count()).select_from(tables[name])).scalar()

                if actual != expected:
                    raise RestoreError(f"Row count mismatch in {name}: backup {expected}, restored {actual}.")

            _reset_sequences(connection, tables.values())
            transaction.commit()
        except BaseException:
            transaction.rollback()
            raise

    if upgrade_head:
        if not url:
            raise RestoreError("--upgrade-head needs the target URL.")

        _upgrade_head(url)

    return restored


# ============================================================
# CLI
# ============================================================

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("verify", help="validate a backup file and print its row counts")
    check.add_argument("file", type=Path)
    rest = sub.add_parser("restore", help="restore a backup into an empty database")
    rest.add_argument("file", type=Path)
    rest.add_argument("--target-url", required=True, help="SQLAlchemy URL of the EMPTY target database")
    rest.add_argument("--upgrade-head", action="store_true", help="run alembic upgrade head afterwards")
    args = parser.parse_args(argv)
    load_dotenv(PROJECT_ROOT / ".env")

    try:
        fernet = get_fernet()

        if args.command == "verify":
            info = verify_backup(args.file, fernet)
            print(f"OK: backup of {info['created_at']} at revision {info['revision']}")

            for name, count in info["row_counts"].items():
                print(f"{name}: {count:,} rows")

            return 0

        engine = create_engine(args.target_url, hide_parameters=True)
        restored = restore_backup(args.file, fernet, engine, args.target_url, args.upgrade_head)

        for name, count in restored.items():
            print(f"{name}: {count:,} rows restored")

        print("Restore complete; row counts match the backup. Users must reset their passwords.")
        return 0

    except BackupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
