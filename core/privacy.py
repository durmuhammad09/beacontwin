"""
GDPR, data residency and privacy (3.2).

Data residency
    Each regional stack serves only companies whose companies.region equals
    its DEPLOYMENT_REGION (database/region.py). Sign-in, tokens, API keys,
    SCIM and the background jobs refuse or skip any other company, so a
    misplaced row (a backup restored into the wrong region, a shared
    database by mistake) is never served. See docs/deployment.md.

Export (POST /privacy/export)
    A ZIP of every row of every table that references the company (found
    through the SQLAlchemy metadata, so a new table is exported without code
    changes), as JSON and CSV per table plus manifest.json. Credential-like
    columns are never read: they come out as "[redacted]" (or null when
    empty). Written to a temporary file table by table, so memory stays flat.

Account deletion
    The OWNER schedules it (re-authenticated in the router); the company is
    locked at once: only the OWNER can sign in, read, export and cancel. After
    DELETION_GRACE_DAYS the nightly privacy job cancels the billing
    subscription (best effort), deletes every company row of every table in
    foreign-key-safe order (children first, derived from the metadata), then
    the users and the company, and writes a company_deletion_log row without
    personal data. Backups holding the company rotate out after
    BACKUP_RETENTION_DAYS.

Retention (privacy_settings, nightly)
    Per company: audit logs, demand history and resolved alerts older than
    their retention are deleted in batches; audit-log IP addresses are masked
    (IPv4 /24, IPv6 /48) and user agents removed after ip_mask_after_days.
    Rows without a company (failed sign-ins, unauthenticated requests) follow
    SYSTEM_AUDIT_LOG_RETENTION_DAYS and PRIVACY_IP_MASK_DAYS.
"""

import csv
import glob
import io
import ipaddress
import json
import logging
import os
import re
import tempfile
import time
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Callable, Dict, List, Optional, Tuple

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.orm import Session

from core.errors import AccessRefusedError, ConflictError
from database.models import (
    Alert,
    AlertNotification,
    AuditLog,
    Base,
    Company,
    CompanyDeletionLog,
    DemandHistory,
    PrivacySettings,
    Subscription,
    User,
)
from database.region import deployment_region
from database.session import utcnow


logger = logging.getLogger("supply_chain_worker")

PRIVACY = "privacy"  # job name in job_runs (worker.py run-once --job privacy)

BATCH = 5000

# ============================================================
# SETTINGS FROM THE ENVIRONMENT
# ============================================================


def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        raise RuntimeError(f"{name} must be a whole number.") from None

    if not low <= value <= high:
        raise RuntimeError(f"{name} must be between {low} and {high}.")

    return value


def grace_days() -> int:
    """Days between the deletion request and the hard delete."""

    return _int_env("DELETION_GRACE_DAYS", 30, 1, 90)


def backup_retention_days() -> int:
    """How long the operator keeps backups (scripts/backup_db.py prune); stated in the deletion answer."""

    return _int_env("BACKUP_RETENTION_DAYS", 35, 1, 3650)


def system_audit_retention_days() -> int:
    """Audit rows without a company (failed sign-ins, unauthenticated requests)."""

    return _int_env("SYSTEM_AUDIT_LOG_RETENTION_DAYS", 365, 30, 3650)


def default_ip_mask_days() -> int:
    return _int_env("PRIVACY_IP_MASK_DAYS", 30, 1, 365)


def validate_env() -> None:
    """RuntimeError on a malformed value (the API and the worker refuse to start)."""

    deployment_region()
    grace_days()
    backup_retention_days()
    system_audit_retention_days()
    default_ip_mask_days()


# ============================================================
# ACCESS: REGION AND THE DELETION LOCK
# ============================================================

READ_METHODS = {"GET", "HEAD", "OPTIONS"}

# What the OWNER of a company pending deletion can still do besides reading.
LOCK_EXEMPT_PREFIXES = ("/privacy", "/auth/")

REGION_REFUSED = (
    "This company account is hosted in another data region. Sign in at the address of that region."
)
LOCKED_REFUSED = (
    "This company account is scheduled for deletion. Only the account owner can sign in, to export data or "
    "cancel the deletion."
)
LOCKED_WRITE_REFUSED = (
    "This company account is scheduled for deletion and is read-only. Cancel the deletion under Privacy to make "
    "changes."
)


def serves(company: Optional[Company]) -> bool:
    """This stack serves the company's region."""

    return company is not None and company.region == deployment_region()


def check_company_access(company: Company, role: Optional[str], method: str = "GET", path: str = "/") -> None:
    """
    Raise AccessRefusedError (403) when the request may not be served.
    role None: a credential that is not a signed-in user (API key, SCIM token).
    """

    if not serves(company):
        raise AccessRefusedError(REGION_REFUSED)

    if company.deletion_scheduled_for is None:
        return

    if role != "OWNER":
        raise AccessRefusedError(LOCKED_REFUSED)

    if method not in READ_METHODS and not (path == "/privacy" or path.startswith(LOCK_EXEMPT_PREFIXES)):
        raise AccessRefusedError(LOCKED_WRITE_REFUSED)


def check_sign_in(db: Session, user: User) -> None:
    """Tokens are only issued for a company this stack serves and that is not locked (owners excepted)."""

    check_company_access(db.get(Company, user.company_id), user.role)


def serviceable_companies():
    """SQL criteria: companies of this region that are not pending deletion (the background jobs' scope)."""

    return and_(Company.region == deployment_region(), Company.deletion_scheduled_for.is_(None))


# ============================================================
# RETENTION SETTINGS
# ============================================================

MAX_RETENTION_DAYS = 3650
MIN_AUDIT_LOG_DAYS = 90  # security investigations need a quarter of history
MIN_ALERT_DAYS = 30


def min_demand_history_days() -> int:
    """Forecasts and backtests read HISTORY_DAYS, demand statistics 90 days: never purge inside those windows."""

    from core.forecast_accuracy import HISTORY_DAYS
    from core.services import DEMAND_STATS_WINDOW_DAYS

    return max(HISTORY_DAYS, DEMAND_STATS_WINDOW_DAYS)


SETTING_FIELDS = ("audit_log_retention_days", "demand_history_retention_days", "alert_retention_days", "ip_mask_after_days")


def get_settings(db: Session, company_id: int) -> PrivacySettings:
    """The stored settings, or the defaults (not saved) when the company never changed them."""

    settings = db.get(PrivacySettings, company_id)

    if settings is None:
        settings = PrivacySettings(company_id=company_id, ip_mask_after_days=default_ip_mask_days())

    return settings


def validate_settings(values: dict) -> List[str]:
    problems = []
    minimums = {
        "audit_log_retention_days": MIN_AUDIT_LOG_DAYS,
        "demand_history_retention_days": min_demand_history_days(),
        "alert_retention_days": MIN_ALERT_DAYS,
    }

    for field, minimum in minimums.items():
        value = values.get(field)

        if value is not None and not minimum <= value <= MAX_RETENTION_DAYS:
            problems.append(f"{field} must be empty (keep forever) or between {minimum} and {MAX_RETENTION_DAYS} days")

    mask = values.get("ip_mask_after_days")

    if mask is None or not 1 <= mask <= 365:
        problems.append("ip_mask_after_days must be between 1 and 365 days")
    elif values.get("audit_log_retention_days") is not None and mask > values["audit_log_retention_days"]:
        problems.append("ip_mask_after_days must not be longer than audit_log_retention_days")

    return problems


def update_settings(db: Session, company_id: int, changes: dict, user_id: int) -> PrivacySettings:
    """Apply the given fields (a None retention means keep forever). ValueError with every problem."""

    settings = db.get(PrivacySettings, company_id)
    current = get_settings(db, company_id)
    values = {field: getattr(current, field) for field in SETTING_FIELDS}
    values.update({k: v for k, v in changes.items() if k in SETTING_FIELDS})
    problems = validate_settings(values)

    if problems:
        raise ValueError("; ".join(problems))

    if settings is None:
        settings = PrivacySettings(company_id=company_id)
        db.add(settings)

    for field, value in values.items():
        setattr(settings, field, value)

    settings.updated_by = user_id
    settings.updated_at = utcnow()
    db.commit()
    db.refresh(settings)
    return settings


# ============================================================
# IP MASKING
# ============================================================

def mask_ip(value: Optional[str]) -> Optional[str]:
    """
    203.0.113.77 -> 203.0.113.0/24, 2001:db8:1:2::5 -> 2001:db8:1::/48. A masked
    value (it has a "/") is kept; anything that is not an address becomes None.
    """

    if not value:
        return None

    value = value.strip()

    if "/" in value:
        return value

    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None

    if address.version == 6 and address.ipv4_mapped is not None:
        address = address.ipv4_mapped

    prefix = 24 if address.version == 4 else 48
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False))


# ============================================================
# EXPORT
# ============================================================

EXPORT_FORMAT = "scdt-company-export"
EXPORT_VERSION = 1
EXPORT_PREFIX = "scdt_export_"
REDACTED = "[redacted]"

# Short-lived security bookkeeping (no customer content): one-time sign-in
# states, replay memory and webhook ids. Listed in the manifest with their counts.
EXPORT_EXCLUDED_TABLES = {
    "sso_events": "one-time SSO sign-in states and replay protection, deleted within minutes",
    "shopify_events": "Shopify webhook ids already received and one-time install states, purged after days",
}

# Credentials and anything named like one are never read from the database.
SECRET_COLUMN = re.compile(r"(password|passwd|secret|token|jti|hash|api_?key|credential|encrypted)", re.IGNORECASE)
EXPLICIT_SECRET_COLUMNS = {
    ("alert_rules", "webhook_url"),  # Slack / Teams incoming-webhook URLs are bearer credentials
    ("users", "mfa_last_used_step"),
    ("subscriptions", "checkout_ref"),
}


def is_secret_column(table: str, column: str) -> bool:
    return (table, column) in EXPLICIT_SECRET_COLUMNS or bool(SECRET_COLUMN.search(column))


def company_tables() -> List[Tuple[object, object]]:
    """
    (table, column) for every table with a column referencing companies.id,
    parents first (Base.metadata.sorted_tables order). New tables are found
    automatically.
    """

    found = []

    for table in Base.metadata.sorted_tables:
        if table.name == "companies":
            continue

        for column in table.columns:
            if any(fk.column.table.name == "companies" for fk in column.foreign_keys):
                found.append((table, column))
                break

    return found


def _json_value(value):
    if isinstance(value, Decimal):
        return str(value)

    if isinstance(value, (datetime, date)):
        return value.isoformat()

    if isinstance(value, bytes):
        return REDACTED

    return value


def _csv_value(value):
    if value is None:
        return ""

    if isinstance(value, bool):
        return "true" if value else "false"

    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str, separators=(",", ":"))

    # Text a spreadsheet would run as a formula (synced or typed by other users) is neutralised,
    # the same rule as the ledger and emissions CSVs (core.emissions.csv_cell).
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value

    return _json_value(value)


def _export_statement(table, column, company_id: int):
    kept, redacted, select_list = [], [], []

    for col in table.columns:
        if is_secret_column(table.name, col.name):
            # Only whether a value is set is read, never the value.
            redacted.append(col.name)
            select_list.append(col.isnot(None).label(col.name))
        else:
            kept.append(col.name)
            select_list.append(col)

    order = list(table.primary_key.columns) or [table.columns[0]]
    statement = select(*select_list).where(column == company_id).order_by(*order)
    return statement.execution_options(yield_per=1000), [c.name for c in table.columns], set(redacted)


def _rows(db: Session, statement, names, redacted):
    for row in db.execute(statement):
        values = row._mapping
        yield {name: ((REDACTED if values[name] else None) if name in redacted else values[name]) for name in names}


def build_export(db: Session, company_id: int, now: Optional[datetime] = None) -> Tuple[str, dict]:
    """
    Write the company's export ZIP to a temporary file. Returns (path, manifest).
    The caller deletes the file once it has been sent.
    """

    now = now or utcnow()
    company = db.get(Company, company_id)
    fd, path = tempfile.mkstemp(prefix=EXPORT_PREFIX, suffix=".zip")
    os.close(fd)

    manifest = {
        "format": EXPORT_FORMAT, "version": EXPORT_VERSION, "company_id": company_id, "region": company.region,
        "generated_at": now.isoformat() + "Z", "redacted_value": REDACTED, "tables": {}, "redacted_columns": {},
        "excluded_tables": {},
    }
    plan = [(Company.__table__, Company.__table__.c.id)] + company_tables()

    try:
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for table, column in plan:
                if table.name in EXPORT_EXCLUDED_TABLES:
                    count = db.execute(select(func.count()).select_from(table).where(column == company_id)).scalar()
                    manifest["excluded_tables"][table.name] = {"rows": count, "reason": EXPORT_EXCLUDED_TABLES[table.name]}
                    continue

                statement, names, redacted = _export_statement(table, column, company_id)
                count = 0

                with io.TextIOWrapper(archive.open(f"json/{table.name}.json", "w"), encoding="utf-8", newline="") as fh:
                    fh.write("[")

                    for row in _rows(db, statement, names, redacted):
                        fh.write(("\n" if count == 0 else ",\n") + json.dumps(
                            {k: _json_value(v) for k, v in row.items()}, default=str, ensure_ascii=False,
                        ))
                        count += 1

                    fh.write("\n]\n" if count else "]\n")

                with io.TextIOWrapper(archive.open(f"csv/{table.name}.csv", "w"), encoding="utf-8", newline="") as fh:
                    writer = csv.writer(fh)
                    writer.writerow(names)

                    for row in _rows(db, statement, names, redacted):
                        writer.writerow([_csv_value(row[name]) for name in names])

                manifest["tables"][table.name] = count

                if redacted:
                    manifest["redacted_columns"][table.name] = sorted(redacted)

            archive.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
            archive.writestr("README.txt", EXPORT_README)
    except BaseException:
        os.unlink(path)
        raise

    return path, manifest


EXPORT_README = """Supply Chain Digital Twin - company data export

json/<table>.json   every row of the table that belongs to your company (a JSON array)
csv/<table>.csv     the same rows as CSV (JSON values, e.g. settings, as JSON text)
manifest.json       row counts per table, the columns left out and why

Credentials (password hashes, MFA secrets, API key and SCIM token hashes,
integration and SSO client secrets, webhook signing secrets, Slack / Teams
webhook URLs) are never exported: such a column reads "[redacted]" when it
holds a value. Short-lived sign-in bookkeeping tables are listed in
manifest.json under excluded_tables. Global exchange rates and plans are
not your data and are not included.

This file contains personal data (user emails, audit-log IP addresses).
Store it securely and delete it when you no longer need it.
"""


def cleanup_stale_exports(max_age_seconds: int = 3600) -> int:
    """Remove export files left behind by a crash (normally deleted right after sending)."""

    removed = 0
    cutoff = time.time() - max_age_seconds

    for path in glob.glob(os.path.join(tempfile.gettempdir(), f"{EXPORT_PREFIX}*.zip")):
        try:
            if os.path.getmtime(path) < cutoff:
                os.unlink(path)
                removed += 1
        except OSError:
            continue

    return removed


# ============================================================
# ACCOUNT DELETION
# ============================================================

BACKUP_NOTE = (
    "Encrypted backups taken before the deletion still hold the company's data until they rotate out "
    "(BACKUP_RETENTION_DAYS); they are never restored for a deleted company."
)


def deletion_status(company: Company) -> dict:
    scheduled = company.deletion_scheduled_for
    return {
        "pending": scheduled is not None,
        "requested_at": company.deletion_requested_at,
        "scheduled_for": scheduled,
        "grace_days": grace_days(),
        "backup_retention_days": backup_retention_days(),
        "backups_expire_at": scheduled + timedelta(days=backup_retention_days()) if scheduled else None,
        "backup_note": BACKUP_NOTE,
    }


def confirmation_phrase(company: Company) -> str:
    return f"DELETE {company.name}"


def schedule_deletion(db: Session, company: Company, now: Optional[datetime] = None) -> dict:
    """Lock the company now and schedule the hard delete after the grace period."""

    if company.deletion_scheduled_for is not None:
        raise ConflictError("Deletion of this account is already scheduled.")

    now = now or utcnow()
    company.deletion_requested_at = now
    company.deletion_scheduled_for = now + timedelta(days=grace_days())
    db.commit()
    db.refresh(company)
    return deletion_status(company)


def cancel_deletion(db: Session, company: Company) -> dict:
    if company.deletion_scheduled_for is None:
        raise ConflictError("No account deletion is pending.")

    company.deletion_requested_at = None
    company.deletion_scheduled_for = None
    db.commit()
    db.refresh(company)
    return deletion_status(company)


def due_deletions(db: Session, now: Optional[datetime] = None) -> List[int]:
    now = now or utcnow()
    return [
        cid for (cid,) in db.query(Company.id).filter(
            Company.deletion_scheduled_for.isnot(None), Company.deletion_scheduled_for <= now,
            Company.region == deployment_region(),
        ).order_by(Company.id)
    ]


def _cancel_billing(db: Session, company_id: int) -> Tuple[str, Optional[str]]:
    """Best effort: cancel the provider subscription. ("CANCELLED" | "MANUAL" | "NOT_NEEDED", reference)."""

    sub = db.query(Subscription).filter(Subscription.company_id == company_id).first()

    if sub is None or sub.provider == "none" or not sub.provider_subscription_id or sub.status in ("canceled", "expired"):
        return "NOT_NEEDED", None

    reference = f"{sub.provider}:{sub.provider_subscription_id}"[:150]

    try:
        from billing import get_provider

        provider = get_provider()

        if provider.name != sub.provider:
            raise RuntimeError("provider changed")

        provider.cancel_subscription(subscription_id=sub.provider_subscription_id)
    except Exception as exc:  # the deletion goes ahead; the operator cancels by hand
        logger.warning("Billing cancellation for deleted company %s needs a manual step: %s", company_id, type(exc).__name__)
        return "MANUAL", reference

    # Recorded at once, so a retry after a failed delete does not cancel twice.
    sub.status = "canceled"
    db.commit()
    return "CANCELLED", None


def _chunks(values: list, size: int = 500):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def hard_delete_company(db: Session, company_id: int, now: Optional[datetime] = None) -> CompanyDeletionLog:
    """
    Delete every row of the company, its users and the company itself, in one
    transaction, children before parents. Rows of OTHER companies or of no
    company that reference the company's users lose that reference (nullable
    columns) or are deleted. Returns the deletion log row.
    """

    now = now or utcnow()
    company = db.get(Company, company_id)

    if company is None:
        raise ValueError("Company not found.")

    if not serves(company):
        raise AccessRefusedError(REGION_REFUSED)

    billing_status, billing_reference = _cancel_billing(db, company_id)
    requested_at, scheduled_for, region = company.deletion_requested_at, company.deletion_scheduled_for, company.region
    db.expunge_all()

    counts: Dict[str, int] = {}
    tables = company_tables()
    user_ids = [uid for (uid,) in db.execute(select(User.id).where(User.company_id == company_id))]
    users_table = User.__table__

    # 1. References to the company's users from outside the company (or from no company).
    for table in Base.metadata.sorted_tables:
        company_column = next((c for t, c in tables if t is table), None)

        for column in table.columns:
            if not any(fk.column.table is users_table for fk in column.foreign_keys) or table is users_table:
                continue

            for ids in _chunks(user_ids):
                condition = column.in_(ids)

                if company_column is not None:
                    condition = and_(condition, or_(company_column.is_(None), company_column != company_id))

                if table.name == "audit_logs" or not column.nullable:
                    removed = db.execute(delete(table).where(condition)).rowcount
                    counts[table.name] = counts.get(table.name, 0) + max(removed, 0)
                else:
                    db.execute(update(table).where(condition).values({column.name: None}))

    # 2. Every company table, children first.
    for table, column in reversed(tables):
        removed = db.execute(delete(table).where(column == company_id)).rowcount
        counts[table.name] = counts.get(table.name, 0) + max(removed, 0)

    db.execute(delete(Company.__table__).where(Company.__table__.c.id == company_id))
    counts["companies"] = 1
    counts = {name: n for name, n in sorted(counts.items()) if n}

    log = CompanyDeletionLog(
        former_company_id=company_id, region=region, requested_at=requested_at, scheduled_for=scheduled_for,
        deleted_at=now, row_counts=counts, total_rows=sum(counts.values()), billing_status=billing_status,
        billing_reference=billing_reference, backups_expire_at=now + timedelta(days=backup_retention_days()),
    )
    db.add(log)
    db.commit()
    db.refresh(log)
    logger.info("Company %s hard-deleted (%s rows)", company_id, log.total_rows)
    return log


# ============================================================
# RETENTION PURGE
# ============================================================

def _batched_delete(db: Session, model, *criteria) -> int:
    total = 0

    while True:
        ids = [i for (i,) in db.query(model.id).filter(*criteria).order_by(model.id).limit(BATCH)]

        if not ids:
            return total

        db.query(model).filter(model.id.in_(ids)).delete(synchronize_session=False)
        db.commit()
        total += len(ids)

        if len(ids) < BATCH:
            return total


def _mask_audit(db: Session, *criteria, clear_details: bool = False) -> int:
    """Mask IPs and drop user agents (and, for rows without a company, details) of matching rows."""

    pending = or_(
        AuditLog.user_agent.isnot(None),
        and_(AuditLog.ip_address.isnot(None), ~AuditLog.ip_address.like("%/%")),
    )

    if clear_details:
        pending = or_(pending, AuditLog.details.isnot(None))

    total, last_id = 0, 0

    while True:
        rows = (
            db.query(AuditLog.id, AuditLog.ip_address)
            .filter(*criteria, pending, AuditLog.id > last_id)
            .order_by(AuditLog.id)
            .limit(BATCH)
            .all()
        )

        if not rows:
            return total

        changes = []

        for row_id, ip in rows:
            change = {"id": row_id, "ip_address": mask_ip(ip), "user_agent": None}

            if clear_details:
                change["details"] = None

            changes.append(change)

        db.execute(update(AuditLog), changes)
        db.commit()
        total += len(rows)
        last_id = rows[-1][0]


def purge_company(db: Session, company_id: int, now: Optional[datetime] = None) -> dict:
    """Apply the company's retention settings. Idempotent; each batch is committed."""

    now = now or utcnow()
    settings = get_settings(db, company_id)
    counts = {"audit_logs": 0, "demand_history": 0, "alerts": 0, "alert_notifications": 0, "ips_masked": 0}

    if settings.audit_log_retention_days is not None:
        cutoff = now - timedelta(days=settings.audit_log_retention_days)
        counts["audit_logs"] = _batched_delete(db, AuditLog, AuditLog.company_id == company_id, AuditLog.created_at < cutoff)

    if settings.demand_history_retention_days is not None:
        cutoff_day = now.date() - timedelta(days=settings.demand_history_retention_days)
        counts["demand_history"] = _batched_delete(
            db, DemandHistory, DemandHistory.company_id == company_id, DemandHistory.date < cutoff_day,
        )

    if settings.alert_retention_days is not None:
        cutoff = now - timedelta(days=settings.alert_retention_days)
        counts["alerts"] = _batched_delete(
            db, Alert, Alert.company_id == company_id, Alert.status == "RESOLVED", Alert.resolved_at < cutoff,
        )
        counts["alert_notifications"] = _batched_delete(
            db, AlertNotification, AlertNotification.company_id == company_id, AlertNotification.attempted_at < cutoff,
        )

    mask_cutoff = now - timedelta(days=settings.ip_mask_after_days)
    counts["ips_masked"] = _mask_audit(db, AuditLog.company_id == company_id, AuditLog.created_at < mask_cutoff)
    return counts


def purge_system(db: Session, now: Optional[datetime] = None) -> dict:
    """Audit rows without a company: retention, then masking (details may hold a typed email or query)."""

    now = now or utcnow()
    deleted = _batched_delete(
        db, AuditLog, AuditLog.company_id.is_(None),
        AuditLog.created_at < now - timedelta(days=system_audit_retention_days()),
    )
    masked = _mask_audit(
        db, AuditLog.company_id.is_(None), AuditLog.created_at < now - timedelta(days=default_ip_mask_days()),
        clear_details=True,
    )
    return {"audit_logs": deleted, "ips_masked": masked}


# ============================================================
# THE NIGHTLY PRIVACY JOB
# ============================================================

def run(
    session_factory: Callable[[], Session], now: Optional[datetime] = None, trigger: str = "schedule",
    force: bool = False,
) -> dict:
    """
    Retention for every company of this region (locked ones too), then the
    hard deletes that are due. One global job_runs row per day; a failed day
    is retried up to JOB_MAX_ATTEMPTS times. One company failing never stops
    the others.
    """

    from core import jobs

    now = now or utcnow()
    key = jobs.run_key_for(now.date())
    result = {"status": None, "companies": 0, "failed": 0, "deleted_companies": 0, "purged": {}}

    with session_factory() as db:
        existing = jobs._find(db, None, PRIVACY, key)

        if existing is not None and existing.status == "FAILED" and existing.attempts >= jobs.max_attempts() and not force:
            result["status"] = "GAVE_UP"
            return result

        try:
            run_id = jobs.claim(db, None, PRIVACY, key, trigger, force, now=now).id
        except jobs.JobBusy:
            result["status"] = "BUSY"
            return result
        except jobs.JobDone:
            result["status"] = "ALREADY_DONE"
            return result

        company_ids = [
            cid for (cid,) in db.query(Company.id).filter(Company.region == deployment_region()).order_by(Company.id)
        ]

    def add(counts: dict) -> None:
        for name, value in counts.items():
            result["purged"][name] = result["purged"].get(name, 0) + value

    for company_id in company_ids:
        result["companies"] += 1

        with session_factory() as db:
            try:
                add(purge_company(db, company_id, now))
            except Exception as exc:
                db.rollback()
                logger.error("Privacy purge failed for company %s: %s", company_id, type(exc).__name__)
                result["failed"] += 1

    with session_factory() as db:
        try:
            add({f"system_{k}": v for k, v in purge_system(db, now).items()})
        except Exception as exc:
            db.rollback()
            logger.error("Privacy purge of system audit rows failed: %s", type(exc).__name__)
            result["failed"] += 1

        due = due_deletions(db, now)

    for company_id in due:
        with session_factory() as db:
            try:
                hard_delete_company(db, company_id, now)
                result["deleted_companies"] += 1
            except Exception as exc:
                db.rollback()
                logger.error("Hard delete failed for company %s: %s", company_id, type(exc).__name__)
                result["failed"] += 1

    result["stale_exports_removed"] = cleanup_stale_exports()
    status = "FAILED" if result["failed"] else "SUCCEEDED"

    with session_factory() as db:
        jobs.finish(db, run_id, status, {k: v for k, v in result.items() if k != "status"},
                    error="some companies failed" if result["failed"] else None)

    result["status"] = status
    return result
