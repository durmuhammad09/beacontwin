"""
Encrypted, redacted, streaming database backups.

Each run writes ONE file: backups/backup_<timestamp>.scdtbk

File format (version 3):
    b"SCDTBK3\\n" magic
    then frames of: 4-byte big-endian length + Fernet token
Each token decrypts to gzip-compressed JSON:
    seq 0      {"kind": "header", ...}                format, created_at, revision, columns
    seq 1..n-1 {"kind": "rows", "table": ..., "rows": [...]}   at most CHUNK_ROWS rows
    seq n      {"kind": "footer", "chunks": n, "row_counts": {...}}
Fernet authenticates every frame; the sequence numbers and footer
detect frames that were dropped, reordered or cut off.

Memory use is constant: rows are read with a server-side cursor
and written chunk by chunk, so 10M+ rows back up on a small machine.

Credentials are never exported:
    - refresh_tokens is not backed up at all
    - users.password_hash, and any column whose name looks like a
      credential (password / secret / token / jti / hash / api key),
      is never even SELECTed
After restoring from a backup, users must be given new passwords.

Requires BACKUP_ENCRYPTION_KEY in .env. Generate one with:
    py -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
Store it in a password manager / vault, NOT next to the backups:
without it, backups cannot be read.

Usage:
    py scripts/backup_db.py                                 # create a backup
    py scripts/backup_db.py decrypt FILE --out OUT.jsonl    # plaintext JSON Lines
    py scripts/backup_db.py seal-legacy backups/20261015_100650 [--delete-plaintext]
    py scripts/backup_db.py prune [--days 35]               # rotation: delete backups older than BACKUP_RETENTION_DAYS
"""

import argparse
import gzip
import json
import os
import re
import secrets
import shutil
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from dotenv import load_dotenv
from sqlalchemy import MetaData, Table, create_engine, inspect, select, text
from sqlalchemy.engine import Engine


PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKUP_DIR = PROJECT_ROOT / "backups"

FORMAT = "scdt-backup"
FORMAT_VERSION = 3
MAGIC = b"SCDTBK3\n"
SUFFIX = ".scdtbk"
CHUNK_ROWS = 20_000
MAX_FRAME_BYTES = 256 * 1024 * 1024

# Allowlist: only these tables are exported, in this order (parents before
# children, so a restore can load them in sequence). Every model table must
# be here or in EXCLUDED_TABLES; tests/test_backup.py fails otherwise.
TABLES = [
    "companies",
    "locations",
    "company_settings",
    "users",
    "suppliers",
    "products",
    "supplier_products",
    "boms",
    "lots",
    "fx_rates",
    "inventory_levels",
    "lot_levels",
    "demand_history",
    "purchase_orders",
    "inventory_transactions",
    "transfer_orders",
    "audit_logs",
    # Billing (0010): plans before subscriptions.
    "plans",
    "subscriptions",
    "usage_counters",
    "billing_events",
    # Jobs, snapshots and alerts (0011): rules before alerts before notifications.
    "job_runs",
    "risk_snapshots",
    "risk_snapshot_summaries",
    "alert_rules",
    "alerts",
    "alert_notifications",
    # Forecast accuracy (0013): forecasts, then what they are judged by.
    "published_forecasts",
    "forecast_accuracy",
    "forecast_accuracy_summaries",
    "product_forecast_models",
    # SCIM groups and their role mapping (0017): no secrets; members after users and groups.
    "scim_groups",
    "scim_group_members",
    # Privacy (0018): retention settings; the deletion log holds no personal data and outlives the company.
    "privacy_settings",
    "company_deletion_log",
    # Network map (0019): cached geocoding results (address hashes and coordinates, no address text).
    "geocode_cache",
    # External risk signals (3.5): public-feed events (no customer data) and a company's own news items, their
    # matches (after alerts), the feed cache state (ETags) and the settings. Feed URLs are not credentials.
    "external_events",
    "signal_matches",
    "signal_fetch_state",
    "signal_settings",
    # Tariffs (3.6): the customer's own duty rates (no credentials, no personal data).
    "duty_rates",
    # ESG (3.7): the customer's own emission factors and supplier lanes (no credentials, no personal data).
    "emission_factors",
    "supplier_lanes",
    # ROI dashboard (3.8): the onboarding baseline and cached monthly metrics (no credentials, no personal data).
    "roi_baselines",
    "roi_monthly",
    # PO workflow and supplier portal (3.9): approval rules, portal contacts (password / invitation hashes are
    # never read: contacts must be re-invited after a restore) and the order history (after its parents).
    "po_approval_rules",
    "supplier_contacts",
    "purchase_order_events",
    # Saved scenarios (3.10): parameters and bounded results (no credentials, no personal data); after users and
    # the products / locations / suppliers they point at.
    "scenarios",
]

# Never exported, even if someone adds them to TABLES. API keys (hashes) and
# webhook endpoints (signing secrets) are credentials: after a restore the
# owner creates new ones; the delivery log depends on the endpoints.
EXCLUDED_TABLES = frozenset({
    "refresh_tokens", "api_keys", "webhook_endpoints", "webhook_deliveries",
    # ERP connections hold encrypted credentials; their runs depend on them. Re-create after a restore.
    "integrations", "sync_runs", "shopify_events",
    # SSO (0017): IdP configs hold encrypted client secrets, SCIM tokens are credentials, sso_events are
    # one-time states / replay memory, and domains must be re-verified (DNS) after a restore.
    "sso_configs", "sso_events", "scim_tokens", "company_domains",
    # Supplier portal refresh sessions (3.9) are credentials.
    "supplier_portal_sessions",
})

# Columns removed explicitly...
REDACTED_COLUMNS = {
    # MFA (0017): the secret and recovery codes are caught by the pattern below; the state goes too,
    # so a restored user never has MFA "on" without a secret (they enrol again).
    "users": frozenset({"password_hash", "mfa_enabled_at", "mfa_last_used_step"}),
}

# ...and, as a safety net, any column whose name looks like a credential.
SENSITIVE_COLUMN = re.compile(r"(password|passwd|secret|token|jti|hash|api_?key)", re.IGNORECASE)

# Matches the pattern but is not a credential. users.token_version (0026) must survive a restore: reset to 0,
# access tokens revoked before the backup would be accepted again until they expire.
KEPT_COLUMNS = {"users": frozenset({"token_version"})}

KEY_HINT = (
    'generate one with: py -c "from cryptography.fernet import Fernet; '
    'print(Fernet.generate_key().decode())"'
)


class BackupError(RuntimeError):
    pass


# ============================================================
# REDACTION
# ============================================================

def is_sensitive_column(table: str, column: str) -> bool:
    if column in KEPT_COLUMNS.get(table, ()):
        return False

    return column in REDACTED_COLUMNS.get(table, ()) or bool(SENSITIVE_COLUMN.search(column))


def check_table_allowed(table: str) -> None:
    if table in EXCLUDED_TABLES:
        raise BackupError(f"Table '{table}' must never be backed up.")


def split_columns(table: str, columns) -> tuple:
    """
    Return (kept_columns, removed_columns) for a table.
    """

    check_table_allowed(table)
    kept = [c for c in columns if not is_sensitive_column(table, c)]
    removed = sorted(c for c in columns if is_sensitive_column(table, c))
    return kept, removed


def redact_rows(table: str, rows: list) -> tuple:
    """
    Redact already-loaded rows (used for legacy plaintext backups).
    Return (clean_rows, removed_columns).
    """

    check_table_allowed(table)

    removed = set()
    clean = []

    for row in rows:
        kept = {}

        for column, value in row.items():
            if is_sensitive_column(table, column):
                removed.add(column)
            else:
                kept[column] = value

        clean.append(kept)

    return clean, sorted(removed)


# ============================================================
# ENCRYPTION
# ============================================================

def get_fernet(key=None) -> Fernet:
    key = key if key is not None else os.getenv("BACKUP_ENCRYPTION_KEY")

    if not key or not key.strip():
        raise BackupError(f"BACKUP_ENCRYPTION_KEY is not set; {KEY_HINT}")

    try:
        return Fernet(key.strip().encode())
    except (ValueError, TypeError) as exc:
        raise BackupError(f"BACKUP_ENCRYPTION_KEY is not a valid Fernet key; {KEY_HINT}") from exc


def _seal(obj: dict, fernet: Fernet) -> bytes:
    raw = json.dumps(obj, default=str, separators=(",", ":")).encode("utf-8")
    return fernet.encrypt(gzip.compress(raw, compresslevel=6))


def _open(token: bytes, fernet: Fernet) -> dict:
    try:
        return json.loads(gzip.decompress(fernet.decrypt(token)))
    except InvalidToken as exc:
        raise BackupError("Cannot decrypt: wrong BACKUP_ENCRYPTION_KEY or corrupted file.") from exc


# ============================================================
# WRITER / READER
# ============================================================

class BackupWriter:
    """
    Streams frames to <path>.partial and renames on success, so an
    interrupted run never leaves a file that looks like a backup.
    """

    def __init__(self, path: Path, fernet: Fernet, header: dict):
        self.path = path
        self.partial = path.with_name(path.name + ".partial")
        self.fernet = fernet
        self.seq = 0
        self.row_counts = {}
        # Every frame carries this id, so frames cannot be spliced in
        # from another backup encrypted with the same key.
        self.backup_id = secrets.token_hex(16)

        path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.partial, "wb")  # closed in close() or abort()
        self.fh.write(MAGIC)

        self._frame(
            {
                "kind": "header",
                "format": FORMAT,
                "version": FORMAT_VERSION,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "excluded_tables": sorted(EXCLUDED_TABLES),
                **header,
            }
        )

    def _frame(self, obj: dict) -> None:
        token = _seal({"seq": self.seq, "backup_id": self.backup_id, **obj}, self.fernet)
        self.fh.write(struct.pack(">I", len(token)))
        self.fh.write(token)
        self.seq += 1

    def write_rows(self, table: str, rows: list) -> None:
        if not rows:
            return

        self._frame({"kind": "rows", "table": table, "rows": rows})
        self.row_counts[table] = self.row_counts.get(table, 0) + len(rows)

    def close(self) -> Path:
        self._frame({"kind": "footer", "chunks": self.seq, "row_counts": self.row_counts})
        self.fh.flush()
        os.fsync(self.fh.fileno())
        self.fh.close()

        os.replace(self.partial, self.path)

        try:
            os.chmod(self.path, 0o600)  # owner-only on POSIX; best effort on Windows
        except OSError:
            pass

        return self.path

    def abort(self) -> None:
        self.fh.close()
        self.partial.unlink(missing_ok=True)


def iter_backup(path: Path, fernet: Fernet):
    """
    Yield validated frames in order. Raises BackupError on a wrong key,
    tampering, truncation, or dropped/reordered frames.
    """

    with open(path, "rb") as fh:
        if fh.read(len(MAGIC)) != MAGIC:
            raise BackupError("Not a Supply Chain Digital Twin backup (bad header).")

        expected_seq = 0
        counts = {}
        footer = None

        while True:
            prefix = fh.read(4)

            if not prefix:
                break

            if len(prefix) != 4:
                raise BackupError("Backup is truncated.")

            (length,) = struct.unpack(">I", prefix)

            if length > MAX_FRAME_BYTES:
                raise BackupError("Backup frame too large; file is corrupted.")

            token = fh.read(length)

            if len(token) != length:
                raise BackupError("Backup is truncated.")

            if footer is not None:
                raise BackupError("Unexpected data after the backup footer.")

            frame = _open(token, fernet)

            if frame.get("seq") != expected_seq:
                raise BackupError("Backup frames are missing or out of order.")

            kind = frame.get("kind")

            if expected_seq == 0:
                if kind != "header" or frame.get("format") != FORMAT:
                    raise BackupError("Not a Supply Chain Digital Twin backup.")

                backup_id = frame.get("backup_id")
            elif frame.get("backup_id") != backup_id:
                raise BackupError("Backup contains a frame from a different backup.")
            elif kind == "rows":
                counts[frame["table"]] = counts.get(frame["table"], 0) + len(frame["rows"])
            elif kind == "footer":
                footer = frame
            else:
                raise BackupError(f"Unknown frame type: {kind}")

            expected_seq += 1
            yield frame

        if footer is None:
            raise BackupError("Backup is incomplete (no footer); it may have been cut off.")

        if footer.get("chunks") != expected_seq - 1 or footer.get("row_counts") != counts:
            raise BackupError("Backup contents do not match its footer.")


def load_backup(path: Path, fernet: Fernet) -> dict:
    """
    Load a whole backup into memory. Convenient for small backups and
    tests; use iter_backup / decrypt for large ones.
    """

    header, footer, tables = None, None, {}

    for frame in iter_backup(path, fernet):
        if frame["kind"] == "header":
            header = frame
        elif frame["kind"] == "rows":
            tables.setdefault(frame["table"], []).extend(frame["rows"])
        else:
            footer = frame

    return {"header": header, "tables": tables, "footer": footer}


# ============================================================
# BACKUP
# ============================================================

def run_backup(engine: Engine, fernet: Fernet, out_dir: Path = BACKUP_DIR, chunk_rows: int = CHUNK_ROWS) -> Path:
    existing = set(inspect(engine).get_table_names())
    metadata = MetaData()
    plan = []
    redacted = {}

    for name in TABLES:
        if name not in existing or name in EXCLUDED_TABLES:
            continue

        table = Table(name, metadata, autoload_with=engine)
        kept, removed = split_columns(name, [c.name for c in table.columns])

        # Only safe columns are ever read from the database.
        columns = [table.c[c] for c in kept]
        order = list(table.primary_key.columns) or columns[:1]
        plan.append((name, select(*columns).order_by(*order), kept))

        if removed:
            redacted[name] = removed

    with engine.connect() as connection:
        revision = None

        if "alembic_version" in existing:
            revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        writer = BackupWriter(
            out_dir / f"backup_{stamp}{SUFFIX}",
            fernet,
            {
                "alembic_revision": revision,
                "redacted_columns": redacted,
                "columns": {name: kept for name, _, kept in plan},
            },
        )

        try:
            for name, statement, _ in plan:
                result = connection.execution_options(stream_results=True, yield_per=chunk_rows).execute(statement)

                for partition in result.mappings().partitions():
                    writer.write_rows(name, [dict(row) for row in partition])

                print(f"{name}: {writer.row_counts.get(name, 0):,} rows")

            return writer.close()

        except BaseException:
            writer.abort()
            raise


# ============================================================
# LEGACY (v1 plaintext folder) â†’ encrypted file
# ============================================================

def seal_legacy(folder: Path, fernet: Fernet, delete_plaintext: bool = False) -> Path:
    if not folder.is_dir():
        raise BackupError(f"{folder} is not a folder.")

    files = [f for f in sorted(folder.glob("*.json")) if f.stem not in EXCLUDED_TABLES]
    loaded, redacted = [], {}

    for file in files:
        rows, removed = redact_rows(file.stem, json.loads(file.read_text(encoding="utf-8")))
        loaded.append((file.stem, rows))

        if removed:
            redacted[file.stem] = removed

    writer = BackupWriter(
        folder.parent / f"legacy_{folder.name}{SUFFIX}",
        fernet,
        {"alembic_revision": None, "sealed_from": folder.name, "redacted_columns": redacted},
    )

    try:
        for table, rows in loaded:
            for start in range(0, len(rows), CHUNK_ROWS):
                writer.write_rows(table, rows[start:start + CHUNK_ROWS])

        path = writer.close()
    except BaseException:
        writer.abort()
        raise

    # Verify the sealed file end to end before deleting anything.
    for _ in iter_backup(path, fernet):
        pass

    if delete_plaintext:
        shutil.rmtree(folder)

    return path


# ============================================================
# DECRYPT
# ============================================================

def decrypt_to_jsonl(path: Path, fernet: Fernet, out: Path, overwrite: bool = False) -> int:
    """
    Stream a backup to JSON Lines: the header, then one
    {"table": ..., "row": {...}} line per row, then the footer.
    The output is only kept if the whole backup validates.
    """

    if out.exists() and not overwrite:
        raise BackupError(f"{out} already exists; choose another --out or pass --overwrite.")

    partial = out.with_name(out.name + ".partial")
    rows = 0

    try:
        with open(partial, "w", encoding="utf-8") as fh:
            for frame in iter_backup(path, fernet):
                if frame["kind"] == "rows":
                    for row in frame["rows"]:
                        fh.write(json.dumps({"table": frame["table"], "row": row}, default=str) + "\n")
                        rows += 1
                else:
                    fh.write(json.dumps(frame, default=str) + "\n")

        os.replace(partial, out)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise

    return rows


# ============================================================
# PRUNE (3.2: backups rotate out, so deleted companies leave them too)
# ============================================================

def retention_days() -> int:
    raw = os.getenv("BACKUP_RETENTION_DAYS", "35").strip()

    try:
        days = int(raw)
    except ValueError:
        raise BackupError("BACKUP_RETENTION_DAYS must be a whole number of days.") from None

    if not 1 <= days <= 3650:
        raise BackupError("BACKUP_RETENTION_DAYS must be between 1 and 3650.")

    return days


def prune_backups(out_dir: Path, days: int, now: float = None) -> list:
    """Delete backup files (and leftover .partial files) older than `days`. Returns what was removed."""

    cutoff = (now if now is not None else datetime.now(timezone.utc).timestamp()) - days * 86400
    removed = []

    for path in sorted(out_dir.glob(f"*{SUFFIX}")) + sorted(out_dir.glob(f"*{SUFFIX}.partial")):
        if path.is_file() and path.stat().st_mtime < cutoff:
            path.unlink()
            removed.append(path)

    return removed


# ============================================================
# OFFSITE COPY (3.3, optional)
# ============================================================

def upload_s3(path: Path, bucket: str, prefix: str = "backups/", client=None) -> str:
    """
    Copy a finished backup to an S3 bucket (server-side encrypted with the bucket's KMS key). The file is already
    encrypted with BACKUP_ENCRYPTION_KEY; S3 encryption is a second layer. boto3 is imported only here.
    Credentials come from the environment / the task role (least privilege: s3:PutObject on this prefix).
    """

    if client is None:
        try:
            import boto3
        except ImportError:
            raise BackupError("BACKUP_S3_BUCKET is set but boto3 is not installed (pip install boto3).") from None

        client = boto3.client("s3")

    key = f"{prefix.strip('/')}/{path.name}" if prefix.strip('/') else path.name
    client.upload_file(str(path), bucket, key, ExtraArgs={"ServerSideEncryption": "aws:kms"})
    return f"s3://{bucket}/{key}"


# ============================================================
# CLI
# ============================================================

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("backup", help="create an encrypted backup (default)")

    dec = sub.add_parser("decrypt", help="decrypt a backup to plaintext JSON Lines")
    dec.add_argument("file", type=Path)
    dec.add_argument("--out", type=Path, required=True, help="where to write the plaintext .jsonl")
    dec.add_argument("--overwrite", action="store_true")

    seal = sub.add_parser("seal-legacy", help="encrypt + redact an old plaintext backup folder")
    seal.add_argument("folder", type=Path)
    seal.add_argument("--delete-plaintext", action="store_true", help="delete the folder after verifying")

    prune = sub.add_parser("prune", help="delete backups older than BACKUP_RETENTION_DAYS (default 35)")
    prune.add_argument("--days", type=int, help="override BACKUP_RETENTION_DAYS")

    args = parser.parse_args(argv)
    load_dotenv(PROJECT_ROOT / ".env")

    try:
        if args.command == "prune":
            days = args.days if args.days is not None else retention_days()

            if days < 1:
                raise BackupError("--days must be at least 1.")

            removed = prune_backups(BACKUP_DIR, days)
            print(f"Removed {len(removed)} backup file(s) older than {days} days.")
            return 0

        fernet = get_fernet()

        if args.command == "decrypt":
            rows = decrypt_to_jsonl(args.file, fernet, args.out, args.overwrite)
            print(f"Decrypted {rows:,} rows to {args.out}. It is plaintext: delete it when you are done.")
            return 0

        if args.command == "seal-legacy":
            path = seal_legacy(args.folder, fernet, args.delete_plaintext)
            print(f"Sealed {args.folder} â†’ {path}")

            if not args.delete_plaintext:
                print("The plaintext folder still exists; re-run with --delete-plaintext to remove it.")

            return 0

        database_url = os.getenv("DATABASE_URL")

        if not database_url:
            raise BackupError("DATABASE_URL is not configured.")

        path = run_backup(create_engine(database_url, hide_parameters=True), fernet)
        print(f"Encrypted backup written to {path}")
        bucket = os.getenv("BACKUP_S3_BUCKET", "").strip()

        if bucket:
            print(f"Copied to {upload_s3(path, bucket, os.getenv('BACKUP_S3_PREFIX', 'backups/'))}")

        return 0

    except BackupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
