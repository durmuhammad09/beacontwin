"""
Background jobs: tenant-aware, idempotent runs recorded in job_runs.

A run is identified by (company, job, run_key); the nightly job's run_key
is the date (UTC). Claiming a run INSERTs its row; the unique index makes
a second claim fail, so the same run can never execute twice at once,
whichever worker, CLI call or API request starts it. Then:

    existing row     claim
    SUCCEEDED        refused (JobDone) unless force=True (a manual re-run)
    RUNNING          refused (JobBusy), unless older than JOB_STALE_MINUTES:
                     its worker died, so it is taken over
    FAILED           taken over (a retry); attempts counts the tries

Taking a row over is a compare-and-swap UPDATE on its previous status,
start time and attempt count, so two takers cannot both win.

The nightly job for one company (run_company):
    1. analyse risk, replenishment and demand once (core.snapshots)
    2. replace that day's risk snapshot
    3. evaluate the alert rules (core.alerts) - one commit per rule
    4. send notifications - one commit per message
    5. forecast accuracy: judge earlier forecasts, choose models, publish new
       forecasts (core.forecast_accuracy; a failure here is recorded in the
       counts, it does not fail the run)
    6. ROI: the onboarding baseline when none exists, and the cached months (core.roi; same failure rule)
Each step is idempotent, so a crashed run can simply run again.
"""

import logging
import os
import time
from datetime import date, datetime, timedelta
from typing import Callable, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import alerts, forecast_accuracy, roi, snapshots, webhooks
from core.errors import ConflictError
from database.models import Company, JobRun, RiskSnapshotSummary
from database.region import deployment_region
from database.session import utcnow
from observability import metrics


logger = logging.getLogger("supply_chain_worker")

NIGHTLY = "nightly"
JOBS = (NIGHTLY,)

# The scheduled ERP syncs (core/integration_sync.py) run from the same worker,
# each integration on its own interval; `worker.py run-once --job integrations`.
INTEGRATIONS = "integrations"
# 3.2: retention purge, IP masking and due account deletions (core/privacy.py), once a day.
PRIVACY = "privacy"
# 3.5: external risk signals (core/external_signals.py): public feeds on their intervals, then each company's matches and alerts.
SIGNALS = "signals"
# 3.8: the monthly ROI summary email (core/roi_report.py): first days of the month, for the month before.
ROI_REPORT = "roi_report"
# 3.10: queued saved scenarios (core/scenarios.py): claimed one by one from the scenarios table (FOR UPDATE SKIP
# LOCKED), every worker poll; the table is the queue, so these runs are not rows in job_runs.
SCENARIOS = "scenarios"
# 3.12: self sign-ups never confirmed by email (core/email_verification.py), removed after 72 hours; once a day.
UNVERIFIED_SIGNUPS = "unverified_signups"
WORKER_JOBS = (NIGHTLY, INTEGRATIONS, PRIVACY, SIGNALS, ROI_REPORT, SCENARIOS, UNVERIFIED_SIGNUPS)


class JobBusy(ConflictError):
    """The run is already in progress (HTTP 409)."""


class JobDone(Exception):
    """The run already succeeded (not forced)."""


def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        raise RuntimeError(f"{name} must be a whole number.") from None

    if not low <= value <= high:
        raise RuntimeError(f"{name} must be between {low} and {high}.")

    return value


def stale_minutes() -> int:
    return _int_env("JOB_STALE_MINUTES", 120, 5, 24 * 60)


def max_attempts() -> int:
    return _int_env("JOB_MAX_ATTEMPTS", 3, 1, 20)


def run_key_for(day: date) -> str:
    return day.isoformat()


# ============================================================
# CLAIM / FINISH
# ============================================================

def _find(db: Session, company_id: Optional[int], job: str, run_key: str) -> Optional[JobRun]:
    query = db.query(JobRun).filter(JobRun.job == job, JobRun.run_key == run_key)
    query = query.filter(JobRun.company_id.is_(None) if company_id is None else JobRun.company_id == company_id)
    return query.first()


def claim(
    db: Session, company_id: Optional[int], job: str, run_key: str, trigger: str = "schedule",
    force: bool = False, now: Optional[datetime] = None,
) -> JobRun:
    """Take the run (committed) or raise JobBusy / JobDone."""

    now = now or utcnow()
    run = JobRun(
        company_id=company_id, job=job, run_key=run_key, status="RUNNING", trigger=trigger,
        attempts=1, started_at=now,
    )
    db.add(run)

    try:
        db.commit()
        return run
    except IntegrityError:
        db.rollback()

    existing = _find(db, company_id, job, run_key)

    if existing is None:  # deleted in between: let the caller retry later
        raise JobBusy("This job is starting elsewhere. Try again in a moment.")

    if existing.status == "RUNNING" and existing.started_at > now - timedelta(minutes=stale_minutes()):
        raise JobBusy("This job is already running. Try again when it has finished.")

    if existing.status == "SUCCEEDED" and not force:
        raise JobDone()

    taken = (
        db.query(JobRun)
        .filter(
            JobRun.id == existing.id,
            JobRun.status == existing.status,
            JobRun.started_at == existing.started_at,
            JobRun.attempts == existing.attempts,
        )
        .update(
            {
                JobRun.status: "RUNNING", JobRun.trigger: trigger, JobRun.attempts: existing.attempts + 1,
                JobRun.started_at: now, JobRun.finished_at: None, JobRun.counts: None, JobRun.error: None,
            },
            synchronize_session=False,
        )
    )
    db.commit()

    if taken != 1:
        raise JobBusy("This job is already running. Try again when it has finished.")

    db.expire_all()
    return db.get(JobRun, existing.id)


def finish(db: Session, run_id: int, status: str, counts: Optional[dict] = None, error: Optional[str] = None) -> JobRun:
    run = db.get(JobRun, run_id)
    run.status, run.finished_at, run.counts, run.error = status, utcnow(), counts, (error or None) and error[:300]
    db.commit()
    db.refresh(run)
    return run


# ============================================================
# THE NIGHTLY JOB
# ============================================================

def nightly(db: Session, company_id: int, today: date, now: Optional[datetime] = None) -> dict:
    """Snapshot, alerts and notifications for one company (the claim is the caller's)."""

    now = now or utcnow()
    analysis = snapshots.analyse(db, company_id, today)
    counts = snapshots.write(db, analysis)
    # risk.changed webhooks against the previous snapshot, committed with today's.
    counts["risk_changed_events"] = webhooks.emit_risk_changes(db, company_id, today, analysis.risk_rows)
    db.commit()

    counts["alerts"] = alerts.evaluate_rules(db, analysis, now)
    open_alerts = alerts.open_count(db, company_id)
    db.query(RiskSnapshotSummary).filter(
        RiskSnapshotSummary.company_id == company_id, RiskSnapshotSummary.snapshot_date == today
    ).update({RiskSnapshotSummary.open_alerts: open_alerts}, synchronize_session=False)
    db.commit()
    counts["open_alerts"] = open_alerts

    counts["notifications"] = alerts.notify_company(db, company_id, today, now)

    try:
        counts.update(forecast_accuracy.run_nightly(db, company_id, today, now))
    except Exception as exc:  # alerts are already out: keep the run, name the failure (class only)
        db.rollback()
        logger.error("Forecast accuracy step failed for company %s: %s", company_id, type(exc).__name__)
        counts["forecast_error"] = type(exc).__name__

    try:  # 3.8: ROI baseline (if none yet) and the cached months; a failure is named, it does not fail the run
        roi.ensure_baseline_from_history(db, company_id)
        db.commit()
        counts["roi_months"] = roi.refresh_cache(db, company_id, today)
    except Exception as exc:
        db.rollback()
        logger.error("ROI step failed for company %s: %s", company_id, type(exc).__name__)
        counts["roi_error"] = type(exc).__name__

    return counts


def run_company(
    db: Session, company_id: int, job: str = NIGHTLY, today: Optional[date] = None,
    trigger: str = "schedule", force: bool = False,
) -> JobRun:
    """
    Claim and run one company's job. Raises JobBusy / JobDone when the run
    is taken or done; returns the finished run (SUCCEEDED or FAILED) otherwise.
    Errors inside the job are recorded on the run, never raised.
    """

    if job not in JOBS:
        raise ValueError(f"Unknown job {job}.")

    company = db.get(Company, company_id)

    if company is None or not company.is_active:
        raise ValueError("Company not found or inactive.")

    if company.region != deployment_region() or company.deletion_scheduled_for is not None:
        raise ValueError("Company is in another region or pending deletion.")

    today = today or utcnow().date()
    run = claim(db, company_id, job, run_key_for(today), trigger, force)
    run_id = run.id
    started = time.monotonic()

    try:
        counts = nightly(db, company_id, today)
    except Exception as exc:
        db.rollback()
        metrics.record_job(job, False, time.monotonic() - started)
        # Class name only: messages could carry data.
        logger.error("Job %s failed for company %s: %s", job, company_id, type(exc).__name__)
        return finish(db, run_id, "FAILED", error=type(exc).__name__)

    metrics.record_job(job, True, time.monotonic() - started)
    logger.info("Job %s done for company %s", job, company_id)
    return finish(db, run_id, "SUCCEEDED", counts)


def _serviceable():
    """3.2: only this region's companies, and none that is locked pending deletion."""

    return Company.region == deployment_region(), Company.deletion_scheduled_for.is_(None)


def active_company_ids(db: Session):
    return [
        cid for (cid,) in db.query(Company.id).filter(Company.is_active.is_(True), *_serviceable()).order_by(Company.id)
    ]


def run_all(
    session_factory: Callable[[], Session], job: str = NIGHTLY, today: Optional[date] = None,
    trigger: str = "schedule", force: bool = False,
) -> dict:
    """
    The sweep: every active company in turn, each in its own session and
    claim. One company failing never stops the others. The sweep itself is
    a run (company_id NULL), so two workers do not both sweep.
    """

    today = today or utcnow().date()
    key = run_key_for(today)
    result = {"status": None, "companies": 0, "succeeded": 0, "failed": 0, "skipped": 0}

    with session_factory() as db:
        done = _find(db, None, job, key)

        if done is not None and done.status == "SUCCEEDED" and not force:
            result["status"] = "ALREADY_DONE"
            return result

        try:
            sweep = claim(db, None, job, key, trigger, force)
        except JobBusy:
            result["status"] = "BUSY"
            return result
        except JobDone:
            result["status"] = "ALREADY_DONE"
            return result

        sweep_id = sweep.id
        company_ids = active_company_ids(db)

    for company_id in company_ids:
        result["companies"] += 1

        with session_factory() as db:
            try:
                run = run_company(db, company_id, job, today, trigger, force)
            except (JobBusy, JobDone):
                result["skipped"] += 1
                continue
            except Exception as exc:  # the claim itself failed (e.g. database hiccup)
                db.rollback()
                logger.error("Job %s could not start for company %s: %s", job, company_id, type(exc).__name__)
                result["failed"] += 1
                continue

            result["succeeded" if run.status == "SUCCEEDED" else "failed"] += 1

    with session_factory() as db:
        counts = {k: v for k, v in result.items() if k != "status"}
        finish(db, sweep_id, "SUCCEEDED", counts)

    result["status"] = "SUCCEEDED"
    logger.info("Job %s sweep %s: %s", job, key, counts)
    return result


def retry_failed(session_factory: Callable[[], Session], job: str = NIGHTLY, today: Optional[date] = None) -> int:
    """Re-run today's FAILED company runs that have attempts left. Returns how many were retried."""

    today = today or utcnow().date()

    with session_factory() as db:
        failed = [
            cid for (cid,) in db.query(JobRun.company_id).filter(
                JobRun.job == job, JobRun.run_key == run_key_for(today), JobRun.status == "FAILED",
                JobRun.company_id.isnot(None), JobRun.attempts < max_attempts(),
            )
        ]

    retried = 0

    for company_id in failed:
        with session_factory() as db:
            company = db.get(Company, company_id)

            if company is None or not company.is_active:
                continue

            try:
                run_company(db, company_id, job, today, trigger="retry")
                retried += 1
            except (JobBusy, JobDone, ValueError):  # ValueError: another region or pending deletion (3.2)
                continue

    return retried


def recent_runs(db: Session, company_id: int, limit: int = 30):
    return (
        db.query(JobRun)
        .filter(JobRun.company_id == company_id)
        .order_by(JobRun.started_at.desc(), JobRun.id.desc())
        .limit(limit)
        .all()
    )


def last_run(db: Session, company_id: int, job: str = NIGHTLY) -> Optional[JobRun]:
    return (
        db.query(JobRun)
        .filter(JobRun.company_id == company_id, JobRun.job == job)
        .order_by(JobRun.started_at.desc())
        .first()
    )
