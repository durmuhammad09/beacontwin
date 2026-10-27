"""
Readiness checks (3.3) and the worker heartbeat.

The worker beats by upserting ONE row in job_runs (company_id NULL, job
'heartbeat', run_key 'worker'; started_at = finished_at = the last beat), so no
migration is needed and the API, a separate container, can read it. The row is
global (no tenant data) and is also in backups, where it is harmless.

Readiness body: component states only ("ok" / "unavailable" / "stale" / "not_configured" / "unknown"),
never hosts, URLs or error messages (those go to the log).
"""

import logging
import os
from datetime import timedelta
from typing import Optional

from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError

from database.models import JobRun
from database.session import SessionLocal, utcnow

logger = logging.getLogger("supply_chain_api")

HEARTBEAT_JOB = "heartbeat"
HEARTBEAT_KEY = "worker"


def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        raise RuntimeError(f"{name} must be a whole number.") from None

    if not low <= value <= high:
        raise RuntimeError(f"{name} must be between {low} and {high}.")

    return value


def heartbeat_max_age_seconds() -> int:
    return _int_env("WORKER_HEARTBEAT_MAX_AGE_SECONDS", 300, 30, 86400)


def worker_required() -> bool:
    """When true a missing / stale worker makes /health/ready return 503 (default: reported only)."""

    return os.getenv("HEALTH_REQUIRE_WORKER", "false").strip().lower() == "true"


def validate_env() -> None:
    heartbeat_max_age_seconds()


# ============================================================
# HEARTBEAT
# ============================================================

def beat(session_factory=SessionLocal, now=None) -> None:
    """Record 'the worker is alive now'. Never raises (a database outage must not stop the worker)."""

    now = now or utcnow()

    try:
        with session_factory() as db:
            values = {"started_at": now, "finished_at": now, "status": "SUCCEEDED", "counts": {"pid": os.getpid()}}
            where = (JobRun.company_id.is_(None), JobRun.job == HEARTBEAT_JOB, JobRun.run_key == HEARTBEAT_KEY)

            if db.execute(update(JobRun).where(*where).values(**values)).rowcount:
                db.commit()
                return

            db.add(JobRun(company_id=None, job=HEARTBEAT_JOB, run_key=HEARTBEAT_KEY, trigger="schedule", attempts=1, **values))

            try:
                db.commit()
            except IntegrityError:  # another worker inserted it first
                db.rollback()
                db.execute(update(JobRun).where(*where).values(**values))
                db.commit()
    except Exception as exc:
        logger.error("Worker heartbeat failed: %s", type(exc).__name__)


def last_beat(db) -> Optional[object]:
    return (
        db.query(JobRun.finished_at)
        .filter(JobRun.company_id.is_(None), JobRun.job == HEARTBEAT_JOB, JobRun.run_key == HEARTBEAT_KEY)
        .scalar()
    )


# ============================================================
# READINESS
# ============================================================

def check_database() -> str:
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
        return "ok"
    except Exception as exc:
        logger.error("Readiness: database check failed: %s", type(exc).__name__)
        return "unavailable"


def redis_url() -> Optional[str]:
    """Redis is used for shared rate-limit storage (RATE_LIMIT_STORAGE_URI=redis://...)."""

    uri = os.getenv("REDIS_URL") or os.getenv("RATE_LIMIT_STORAGE_URI", "")
    return uri if uri.startswith(("redis://", "rediss://")) else None


def check_redis() -> str:
    url = redis_url()

    if not url:
        return "not_configured"

    try:
        import redis

        client = redis.Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)

        try:
            client.ping()
        finally:
            client.close()

        return "ok"
    except Exception as exc:
        logger.error("Readiness: redis check failed: %s", type(exc).__name__)
        return "unavailable"


def check_worker(now=None) -> str:
    now = now or utcnow()

    try:
        with SessionLocal() as db:
            beat_at = last_beat(db)
    except Exception as exc:
        logger.error("Readiness: worker heartbeat lookup failed: %s", type(exc).__name__)
        return "unknown"

    if beat_at is None:
        return "unknown"  # no worker has ever reported

    return "ok" if now - beat_at <= timedelta(seconds=heartbeat_max_age_seconds()) else "stale"


def readiness(now=None) -> dict:
    components = {"database": check_database(), "redis": check_redis()}
    # The worker lives in the database: skip its lookup when the database is down.
    components["worker"] = check_worker(now) if components["database"] == "ok" else "unknown"

    ready = components["database"] == "ok" and components["redis"] in ("ok", "not_configured")

    if worker_required():
        ready = ready and components["worker"] == "ok"

    return {"ready": ready, "status": "ready" if ready else "not_ready", "components": components}
