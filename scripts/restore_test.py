"""
Restore test (3.3): prove that a backup can be restored, end to end, on a sample database.

    py scripts/restore_test.py --source-url postgresql://.../src --target-url postgresql://.../fresh

1. migrates the SOURCE database to head and seeds a small sample company (skip with --no-seed to use real data),
2. runs scripts/backup_db.py's backup into a temporary folder with a throw-away key,
3. restores that file into the TARGET database (must exist and be empty),
4. compares the row count of every backed-up table between source and target.

Exit code 0 only if all counts match. Used by the `restore-test` CI job; also run it against a copy of production
data (a snapshot restored to a scratch instance) as the periodic restore drill described in docs/security/backup-dr.md.
Never point --target-url at a database you care about: the target must be empty, but treat it as disposable.
"""

import argparse
import os
import sys
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet
from sqlalchemy import MetaData, Table, create_engine, func, inspect, select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def seed(engine) -> None:
    from sqlalchemy.orm import Session

    from database.models import Company, Product, Supplier, User
    from security.password import hash_password

    with Session(engine) as db:
        company = Company(name="Restore Test Co")
        db.add(company)
        db.flush()
        db.add(User(company_id=company.id, email="owner@restore-test.example", password_hash=hash_password("Str0ngPassword!"), role="OWNER"))
        db.add(Supplier(company_id=company.id, name="Sample Supplier", location="Anywhere", lead_time=5, reliability=0.95))
        db.add(Product(company_id=company.id, product_code="SAMPLE-1", name="Sample product", inventory=10, daily_demand=2))
        db.commit()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source-url", required=True)
    parser.add_argument("--target-url", required=True)
    parser.add_argument("--no-seed", action="store_true")
    args = parser.parse_args(argv)

    # The application modules read DATABASE_URL at import time: point them (and Alembic) at the source.
    os.environ["DATABASE_URL"] = args.source_url
    os.environ.setdefault("JWT_SECRET_KEY", "restore-test-only-secret-key-0123456789abcdef")

    from alembic import command
    from alembic.config import Config

    from scripts.backup_db import PROJECT_ROOT, TABLES, run_backup
    from scripts.restore_db import restore_backup

    source = create_engine(args.source_url, hide_parameters=True)
    target = create_engine(args.target_url, hide_parameters=True)

    if not args.no_seed:
        cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
        cfg.attributes["database_url"] = args.source_url
        command.upgrade(cfg, "head")
        seed(source)

    fernet = Fernet(Fernet.generate_key())

    with tempfile.TemporaryDirectory() as folder:
        path = run_backup(source, fernet, Path(folder))
        restore_backup(path, fernet, target, args.target_url, upgrade_head=True)

    bad = []

    for name in TABLES:
        if name not in inspect(source).get_table_names():
            continue

        counts = []

        for engine in (source, target):
            table = Table(name, MetaData(), autoload_with=engine)

            with engine.connect() as connection:
                counts.append(connection.execute(select(func.count()).select_from(table)).scalar())

        print(f"{name}: source {counts[0]}, restored {counts[1]}")

        if counts[0] != counts[1]:
            bad.append(name)

    if bad:
        print(f"RESTORE TEST FAILED: row counts differ in {', '.join(bad)}", file=sys.stderr)
        return 1

    print("Restore test passed: every table has the same number of rows after the restore.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
