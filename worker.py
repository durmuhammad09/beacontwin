"""
Background worker: scheduled jobs (nightly risk snapshot, alerts and
notifications for every company).

    py worker.py                                          # scheduler loop (runs until stopped)
    py worker.py run-once --job nightly                   # every company, once, now
    py worker.py run-once --job nightly --company 7       # one company
    py worker.py run-once --job nightly --force           # re-run although today's run succeeded
    py worker.py run-once --job integrations              # sync every integration whose interval has passed
    py worker.py run-once --job integrations --company 7  # ... of one company (--force: all, interval or not)
    py worker.py run-once --job privacy                   # retention purge, IP masking, due account deletions (3.2)
    py worker.py run-once --job roi_report                # email last month's ROI summary PDF to owners / admins (3.8; --force sends again)
    py worker.py run-once --job scenarios                 # run the queued saved scenarios once (3.10; every poll in the loop)
    py worker.py run-once --job signals                  # external risk signals: fetch due feeds, match, alert (3.5; --force ignores intervals)
    py worker.py run-once --job unverified_signups       # remove self sign-ups never confirmed by email within 72 hours (3.12)

The loop is a small dependency-free scheduler: every WORKER_POLL_SECONDS it
checks whether the nightly time (NIGHTLY_JOB_HOUR_UTC:NIGHTLY_JOB_MINUTE_UTC)
has passed today and, if so, runs the sweep and retries failed companies.
Runs are claimed in job_runs, so several workers, a cron / Task Scheduler
"run-once" and the loop can all be pointed at the same database without a
run ever happening twice. Exit code of run-once: 0 done (or already done
today), 1 failed or busy.
"""

import argparse
import logging
import signal
import sys
import time
from datetime import datetime

from dotenv import load_dotenv

load_dotenv()

from core import integration_sync, jobs  # noqa: E402  (load .env before modules read it)
from core import external_signals  # noqa: E402
import signals  # noqa: E402
from core import webhooks  # noqa: E402
from core import privacy  # noqa: E402
from core import email_verification  # noqa: E402
from core import roi, roi_report, scenarios  # noqa: E402
from database.session import SessionLocal, utcnow  # noqa: E402
from observability import health, logs, metrics, telemetry, worker_side  # noqa: E402


# 3.3: same structured, redacting logging as the API (LOG_FORMAT, LOG_LEVEL).
logs.configure_logging()
logger = logging.getLogger("supply_chain_worker")


def _setting(name: str, default: int, low: int, high: int) -> int:
    return jobs._int_env(name, default, low, high)


def schedule() -> dict:
    """Validated scheduler settings (RuntimeError on a bad value: the worker does not start)."""

    webhooks.validate_settings()
    integration_sync.validate_env()
    privacy.validate_env()
    signals.validate_env()
    roi.validate_env()
    scenarios.validate_env()

    return {
        "hour": _setting("NIGHTLY_JOB_HOUR_UTC", 2, 0, 23),
        "minute": _setting("NIGHTLY_JOB_MINUTE_UTC", 0, 0, 59),
        "poll": _setting("WORKER_POLL_SECONDS", 60, 5, 3600),
    }


def is_due(now: datetime, hour: int, minute: int) -> bool:
    return (now.hour, now.minute) >= (hour, minute)


def deliver_webhooks(now: datetime) -> dict:
    """Send due webhook deliveries (all companies) and purge old ones. Never raises."""

    try:
        counts = webhooks.deliver_due(SessionLocal, now=now)

        with SessionLocal() as db:
            webhooks.purge_old(db, now)
    except Exception as exc:  # a database outage must not stop the nightly job
        logger.error("Webhook delivery step failed: %s", type(exc).__name__)
        return {}

    if counts:
        logger.info("Webhook deliveries: %s", counts)

    return counts


def sync_integrations(now: datetime) -> dict:
    """Sync the integrations that are due (each on its own interval). Never raises."""

    try:
        with metrics.job_timer(jobs.INTEGRATIONS):
            counts = integration_sync.run_due(SessionLocal, now=now)
    except Exception as exc:  # a database outage must not stop the nightly job
        logger.error("Integration sync step failed: %s", type(exc).__name__)
        return {}

    if counts.get("due"):
        logger.info("Integration syncs: %s", counts)

    return counts


def update_signals(now: datetime, force: bool = False) -> dict:
    """3.5: fetch the external-signal feeds that are due, then match and alert per company. Never raises."""

    try:
        with metrics.job_timer(jobs.SIGNALS):
            counts = external_signals.run_due(SessionLocal, now=now, force=force)
    except Exception as exc:  # a feed or database outage must not stop the nightly job
        logger.error("Signals step failed: %s", type(exc).__name__)
        return {}

    if any(v == "OK" for v in counts.get("public", {}).values()) or counts.get("failed"):
        logger.info("External signals: %s", counts)

    return counts


def run_scenarios(now: datetime) -> dict:
    """3.10: run the queued saved scenarios (and requeue stalled ones), every poll. Never raises."""

    try:
        with metrics.job_timer(jobs.SCENARIOS):
            counts = scenarios.run_queued(SessionLocal, now=now)
    except Exception as exc:  # a database outage must not stop the nightly job
        logger.error("Scenario step failed: %s", type(exc).__name__)
        return {}

    if counts.get("ran") or counts.get("recovered"):
        logger.info("Saved scenarios: %s", counts)

    return counts


def tick(now: datetime, settings: dict) -> None:
    """One scheduler step: due webhooks and integration syncs; today's sweep once it is due, then retries of failed companies."""

    deliver_webhooks(now)
    sync_integrations(now)
    update_signals(now)
    run_scenarios(now)
    deliver_webhooks(utcnow())  # events the syncs just emitted

    if not is_due(now, settings["hour"], settings["minute"]):
        return

    today = now.date()
    result = jobs.run_all(SessionLocal, jobs.NIGHTLY, today)

    if result["status"] == "SUCCEEDED":
        logger.info("Nightly sweep %s finished: %s", today, result)

    retried = jobs.retry_failed(SessionLocal, jobs.NIGHTLY, today)

    if retried:
        logger.info("Retried %s failed company run(s)", retried)

    deliver_webhooks(utcnow())  # events the sweep just emitted
    run_privacy(now)
    remove_unverified_signups(now)

    if now.day <= 7:  # the first week of the month; each company's report is claimed once per month
        send_roi_reports(now)


def send_roi_reports(now: datetime, trigger: str = "schedule", force: bool = False) -> dict:
    """3.8: last month's ROI summary, emailed on the first days of the month (once per company and month). Never raises."""

    try:
        with metrics.job_timer(jobs.ROI_REPORT):
            result = roi_report.run_monthly(SessionLocal, now=now, trigger=trigger, force=force)
    except Exception as exc:  # a database or mail outage must not stop the worker
        logger.error("ROI report job failed: %s", type(exc).__name__)
        return {}

    if result.get("status") in ("SUCCEEDED", "FAILED"):
        logger.info("ROI report job: %s", result)

    return result


def run_privacy(now: datetime) -> dict:
    """3.2: retention purge, IP masking and due account deletions, once a day. Never raises."""

    try:
        with metrics.job_timer(jobs.PRIVACY):
            result = privacy.run(SessionLocal, now=now)
    except Exception as exc:  # a database outage must not stop the worker
        logger.error("Privacy job failed: %s", type(exc).__name__)
        return {}

    if result.get("status") in ("SUCCEEDED", "FAILED"):
        logger.info("Privacy job: %s", result)

    return result


def remove_unverified_signups(now: datetime) -> dict:
    """3.12: delete self-registered companies whose only user never confirmed the email (72 hours). Never raises."""

    try:
        with metrics.job_timer(jobs.UNVERIFIED_SIGNUPS):
            result = email_verification.cleanup_unverified(SessionLocal, now=now)
    except Exception as exc:  # a database outage must not stop the worker
        logger.error("Unverified sign-up cleanup failed: %s", type(exc).__name__)
        return {}

    if result.get("deleted_companies") or result.get("failed"):
        logger.info("Unverified sign-ups removed: %s", result)

    return result


def loop() -> int:
    settings = schedule()
    health.validate_env()
    stopping = {"flag": False}
    telemetry.init_sentry("worker")
    metrics_server = worker_side.start_metrics_server()  # noqa: F841  (kept referenced for the process lifetime)
    heartbeat = worker_side.Heartbeat(min(30, settings["poll"])).start()  # read by /health/ready

    def stop(signum, _frame):
        logger.info("Worker stopping (signal %s)", signum)
        stopping["flag"] = True

    signal.signal(signal.SIGINT, stop)

    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, stop)

    logger.info(
        "Worker started: nightly job at %02d:%02d UTC, polling every %ss",
        settings["hour"], settings["minute"], settings["poll"],
    )

    while not stopping["flag"]:
        try:
            tick(utcnow(), settings)
        except Exception as exc:  # a database outage must not kill the worker
            logger.error("Scheduler step failed: %s", type(exc).__name__)

        for _ in range(settings["poll"]):
            if stopping["flag"]:
                break

            time.sleep(1)

    heartbeat.stop()
    return 0


def run_once(job: str, company_id=None, force: bool = False) -> int:
    today = utcnow().date()

    if job == jobs.INTEGRATIONS:
        result = integration_sync.run_due(SessionLocal, company_id=company_id, force=force)
        print(f"{job}: {result}")
        deliver_webhooks(utcnow())
        return 0 if not result["FAILED"] else 1

    if job == jobs.SCENARIOS:  # every company's queued saved scenarios (--company and --force are ignored)
        result = run_scenarios(utcnow())
        print(f"{job}: {result}")
        return 0 if result and not result.get("failed") else 1

    if job == jobs.SIGNALS:  # every company of this region (--company is ignored)
        result = update_signals(utcnow(), force=force)
        print(f"{job}: {result}")
        deliver_webhooks(utcnow())
        return 0 if result and not result.get("failed") else 1

    if job == jobs.ROI_REPORT:  # every company of this region (--company is ignored)
        result = send_roi_reports(utcnow(), trigger="cli", force=force)
        print(f"{job}: {result}")
        return 0 if result.get("status") in ("SUCCEEDED", "ALREADY_DONE", "SKIPPED_NO_SMTP") else 1

    if job == jobs.UNVERIFIED_SIGNUPS:  # every company of this region (--company and --force are ignored)
        result = remove_unverified_signups(utcnow())
        print(f"{job}: {result}")
        return 0 if result and not result.get("failed") else 1

    if job == jobs.PRIVACY:  # every company of this region (--company is ignored)
        result = privacy.run(SessionLocal, trigger="cli", force=force)
        print(f"{job} {today}: {result}")
        return 0 if result["status"] in ("SUCCEEDED", "ALREADY_DONE") else 1

    if company_id is None:
        result = jobs.run_all(SessionLocal, job, today, trigger="cli", force=force)
        print(f"{job} {today}: {result}")
        return 0 if result["status"] in ("SUCCEEDED", "ALREADY_DONE") and not result["failed"] else 1

    with SessionLocal() as db:
        try:
            run = jobs.run_company(db, company_id, job, today, trigger="cli", force=force)
        except jobs.JobDone:
            print(f"{job} {today} for company {company_id}: already done (use --force to run again)")
            return 0
        except (jobs.JobBusy, ValueError) as exc:
            print(f"{job} {today} for company {company_id}: {exc}")
            return 1

        print(f"{job} {today} for company {company_id}: {run.status} {run.counts or run.error}")
        return 0 if run.status == "SUCCEEDED" else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Supply Chain Digital Twin background worker.")
    sub = parser.add_subparsers(dest="command")
    once = sub.add_parser("run-once", help="Run a job once now and exit.")
    once.add_argument("--job", choices=jobs.WORKER_JOBS, default=jobs.NIGHTLY)
    once.add_argument("--company", type=int, help="Only this company id.")
    once.add_argument("--force", action="store_true", help="Run again even if today's run succeeded (integrations: all, interval or not).")
    sub.add_parser("deliver-webhooks", help="Send due webhook deliveries once and exit.")
    args = parser.parse_args(argv)

    if args.command == "run-once":
        return run_once(args.job, args.company, args.force)

    if args.command == "deliver-webhooks":
        print(f"webhooks: {deliver_webhooks(utcnow())}")
        return 0

    return loop()


if __name__ == "__main__":
    sys.exit(main())
