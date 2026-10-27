"""
The monthly ROI summary (3.8): a one-page PDF per company and month, and the worker job that emails it to the
company's active OWNER and ADMIN users on the first days of the next month.

The job is idempotent per company and month (job_runs, job "roi_report", run_key "YYYY-MM"), is skipped without SMTP
(nothing is claimed, so it sends once SMTP is configured), and skips companies that opted out (ROI email setting),
have no baseline yet, or have no OWNER / ADMIN user. The PDF carries the company name and aggregate figures only.
"""

import logging
from datetime import date, datetime
from typing import Callable, Optional

from sqlalchemy.orm import Session

from core import jobs, notify, roi
from core.money import dec
from core.simple_pdf import PAGE_HEIGHT, PAGE_WIDTH, SimplePdf
from database.models import Company, User
from database.session import utcnow


logger = logging.getLogger("supply_chain_digital_twin.roi")

MARGIN = 40.0
BOTTOM = PAGE_HEIGHT - 50
ESTIMATE_NOTE = (
    "Figures labelled ESTIMATE rest on the assumptions stated under 'How these figures are calculated'; they are "
    "management estimates, not audited financial results. MEASURED figures are read directly from stored data."
)


def month_title(month: date) -> str:
    return month.strftime("%B %Y")


def _money(value, currency: str) -> str:
    number = dec(value)
    return "n/a" if number is None else f"{currency} {number:,.2f}"


def _headline(metric: dict) -> str:
    value, unit, currency = metric["value"], metric["unit"], metric.get("currency")

    if value is None:
        return "n/a"

    if unit == "money":
        return _money(value, currency or "")

    if unit == "percentage_points":
        number = float(value)
        return f"{number:+.2f} pts"

    return str(value)


def _detail_line(name: str, metric: dict) -> str:
    if not metric["available"]:
        return metric.get("note") or "Not available."

    if name == "stockouts_avoided" and metric.get("provisional"):
        return f"{metric['provisional']} provisional."

    if name in ("working_capital_freed", "excess_reduced") and metric.get("baseline_value") is not None:
        return (
            f"Baseline {_money(metric['baseline_value'], metric['currency'])}, "
            f"month end {_money(metric['month_end_value'], metric['currency'])}."
        )

    if name == "forecast_accuracy_improvement":
        base, now = metric.get("baseline_wmape"), metric.get("month_wmape")
        return f"WMAPE {base * 100:.1f}% at baseline, {now * 100:.1f}% now." if base is not None and now is not None else ""

    if name == "revenue_protected":
        return f"Avoided stockout days capped at {metric.get('days_cap')} each."

    return ""


def render_pdf(company_name: str, month_data: dict, baseline: Optional[dict], generated: Optional[datetime] = None) -> bytes:
    """The one-page (more if the notes need it) executive summary of one month."""

    generated = generated or utcnow()
    month = roi.parse_month(month_data["month"])
    title = f"ROI summary - {month_title(month)}"
    pdf = SimplePdf(title=f"{title} - {company_name}")
    width = PAGE_WIDTH - 2 * MARGIN
    y = MARGIN

    pdf.text(MARGIN, y, title, size=20, bold=True)
    y += 28
    pdf.text(MARGIN, y, company_name, size=12, bold=True, gray=0.25)
    pdf.text(PAGE_WIDTH - MARGIN - 150, y + 2, f"Generated {generated:%Y-%m-%d} (UTC)", size=8, gray=0.4)
    y += 22
    pdf.rule(MARGIN, y, PAGE_WIDTH - MARGIN)
    y = pdf.paragraph(MARGIN, y + 8, ESTIMATE_NOTE, width, size=8, gray=0.35) + 8

    box_width, box_height, gap = (width - 12) / 2, 78.0, 12.0

    for index, name in enumerate(roi.METRICS):
        metric = month_data["metrics"][name]
        x = MARGIN + (index % 2) * (box_width + gap)
        top = y + (index // 2) * (box_height + gap)
        pdf.box(x, top, box_width, box_height)
        pdf.text(x + 8, top + 7, metric["title"], size=9, bold=True, gray=0.3)
        pdf.text(x + box_width - 62, top + 8, metric["label"].upper(), size=7, bold=True, gray=0.45)
        pdf.text(x + 8, top + 24, _headline(metric), size=16, bold=True)
        pdf.paragraph(x + 8, top + 50, _detail_line(name, metric), box_width - 16, size=7.5, gray=0.35)

    y += 3 * (box_height + gap) + 4

    if baseline:
        line = (
            f"Baseline captured {baseline['as_of']} ({baseline['source'].replace('_', ' ').lower()}): inventory "
            f"{_money(baseline['inventory_value'], baseline['currency'])}, excess "
            f"{_money(baseline['excess_value'], baseline['currency'])}"
        )

        if baseline.get("forecast_wmape") is not None:
            line += f", forecast WMAPE {baseline['forecast_wmape'] * 100:.1f}%"

        y = pdf.paragraph(MARGIN, y, line + ".", width, size=8.5, gray=0.2) + 6
    else:
        y = pdf.paragraph(MARGIN, y, "No baseline has been captured yet, so improvements cannot be measured.", width, size=8.5) + 6

    pdf.text(MARGIN, y, "How these figures are calculated", size=10, bold=True)
    y += 16

    for name in roi.METRICS:
        metric = month_data["metrics"][name]
        text = f"{metric['title']} ({metric['label']}): {metric['method']}"
        needed = len(text) / 100 * 11 + 6

        if y + needed > BOTTOM:
            pdf.new_page()
            y = MARGIN

        y = pdf.paragraph(MARGIN, y, text, width, size=7.5, gray=0.25) + 4

    pdf.text(MARGIN, PAGE_HEIGHT - 32, f"Supply Chain Digital Twin - ROI method version {roi.METHOD_VERSION}", size=7, gray=0.5)
    return pdf.render()


def report_for(db: Session, company_id: int, month: date, today: Optional[date] = None) -> bytes:
    company = db.get(Company, company_id)
    data = roi.get_month(db, company_id, month, today)
    baseline = roi.baseline_out(roi.get_baseline(db, company_id))
    return render_pdf(company.name if company else "", data, baseline)


# ============================================================
# EMAIL
# ============================================================

def _message(month_data: dict, month: date) -> notify.Message:
    lines = []

    for name in roi.METRICS:
        metric = month_data["metrics"][name]
        lines.append(f"{metric['title']}: {_headline(metric)} ({metric['label']})")

    return notify.Message(
        subject=f"ROI summary for {month_title(month)}",
        lines=lines,
        footer="The attached PDF has the method notes. Estimates are not audited results. Turn this email off under ROI settings.",
    )


def recipients(db: Session, company_id: int) -> list:
    return [
        email for (email,) in db.query(User.email)
        .filter(User.company_id == company_id, User.is_active.is_(True), User.role.in_(("OWNER", "ADMIN")))
        .order_by(User.id)
    ]


def send_company_report(db: Session, company_id: int, month: date, today: Optional[date] = None) -> int:
    """Build and email the report; returns the number of recipients. notify.DeliveryError on failure."""

    to = recipients(db, company_id)

    if not to:
        return 0

    pdf = report_for(db, company_id, month, today)
    data = roi.get_month(db, company_id, month, today)
    message = _message(data, month)
    notify.send_email(to, message, attachments=[(f"roi-summary-{roi.month_key(month)}.pdf", pdf, "application/pdf")])
    return len(to)


def _company(
    session_factory: Callable[[], Session], company_id: int, month: date, now: datetime, trigger: str, force: bool,
) -> str:
    key = roi.month_key(month)

    with session_factory() as db:
        if not roi.email_enabled(db, company_id):
            return "OPT_OUT"

        baseline = roi.get_baseline(db, company_id)

        if baseline is None or baseline.as_of > roi._end(month):
            return "NO_BASELINE"

        existing = jobs._find(db, company_id, jobs.ROI_REPORT, key)

        if existing is not None and existing.status == "FAILED" and existing.attempts >= jobs.max_attempts() and not force:
            return "GAVE_UP"

        try:
            run_id = jobs.claim(db, company_id, jobs.ROI_REPORT, key, trigger, force, now=now).id
        except (jobs.JobBusy, jobs.JobDone):
            return "SKIPPED"

        try:
            sent = send_company_report(db, company_id, month, now.date())
        except Exception as exc:  # SMTP down, a bad address, a database hiccup: retried by a later tick
            db.rollback()
            logger.error("ROI report failed for company %s: %s", company_id, type(exc).__name__)
            jobs.finish(db, run_id, "FAILED", error=type(exc).__name__)
            return "FAILED"

        jobs.finish(db, run_id, "SUCCEEDED", {"recipients": sent})
        return "SENT" if sent else "NO_RECIPIENTS"


def run_monthly(
    session_factory: Callable[[], Session], now: Optional[datetime] = None, trigger: str = "schedule", force: bool = False,
) -> dict:
    """
    Email last month's ROI summary to every company of this region that has not had it yet. One global job_runs row
    per month; a company failing never stops the others, and a failed month is retried (JOB_MAX_ATTEMPTS).
    """

    now = now or utcnow()
    month = roi.previous_month(now.date().replace(day=1))
    key = roi.month_key(month)
    result = {"status": None, "month": key, "companies": 0, "sent": 0, "skipped": 0, "failed": 0}

    try:
        configured = notify.smtp_config() is not None
    except notify.NotConfigured:
        configured = False

    if not configured:  # nothing is claimed: the report goes out once email is set up (while the month is still current)
        result["status"] = "SKIPPED_NO_SMTP"
        return result

    with session_factory() as db:
        existing = jobs._find(db, None, jobs.ROI_REPORT, key)

        if existing is not None and existing.status == "FAILED" and existing.attempts >= jobs.max_attempts() and not force:
            result["status"] = "GAVE_UP"
            return result

        try:
            run_id = jobs.claim(db, None, jobs.ROI_REPORT, key, trigger, force, now=now).id
        except jobs.JobBusy:
            result["status"] = "BUSY"
            return result
        except jobs.JobDone:
            result["status"] = "ALREADY_DONE"
            return result

        company_ids = jobs.active_company_ids(db)

    for company_id in company_ids:
        result["companies"] += 1
        outcome = _company(session_factory, company_id, month, now, trigger, force)

        if outcome in ("SENT", "NO_RECIPIENTS"):
            result["sent"] += outcome == "SENT"
        elif outcome == "FAILED":
            result["failed"] += 1
        else:
            result["skipped"] += 1

    counts = {k: v for k, v in result.items() if k not in ("status", "month")}

    with session_factory() as db:
        jobs.finish(db, run_id, "FAILED" if result["failed"] else "SUCCEEDED", counts, "CompanyFailures" if result["failed"] else None)

    result["status"] = "FAILED" if result["failed"] else "SUCCEEDED"
    return result

