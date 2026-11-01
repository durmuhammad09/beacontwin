"""
Alert rules, alerts and notifications.

Lifecycle
- The nightly job evaluates every active rule of a company against that
  night's analysis (core.snapshots) and gets a list of findings, each with
  a dedupe key (type + subject: product and location, purchase order,
  supplier or lot).
- A finding with no OPEN / ACKNOWLEDGED alert for the same rule and key
  creates one (OPEN). One that already has an alert only refreshes it
  (severity, message, last_seen_at): it is not raised or sent again.
  A partial unique index enforces "one live alert per rule and key".
- An OPEN / ACKNOWLEDGED alert whose condition no longer holds is
  RESOLVED automatically (resolution AUTO).
- Re-opening: a RESOLVED alert is never reopened. If the condition comes
  back (or a user resolved it while it still held), the next run raises a
  NEW alert, which is notified again. ACKNOWLEDGED means "known, stop
  telling me": it stays live, is not notified, and resolves by itself.
- Disabling a rule resolves its live alerts (RULE_DISABLED); deleting it
  deletes its alerts.

Notifications (after evaluation)
- Immediate rules: one message per rule per run listing its OPEN alerts
  not yet notified (first 50 lines, then a count).
- Digest rules: one message per destination (channel + recipients or
  webhook) per company per day, listing the OPEN alerts of all digest
  rules for that destination not yet notified. A second run on the same
  day does not send another digest.
- Every attempt is recorded in alert_notifications (SENT / FAILED /
  SKIPPED, short error). A failed send never stops the job; its alerts stay
  un-notified and are retried on later runs, up to MAX_NOTIFY_ATTEMPTS.
- Skipped: companies in billing read-only mode, plans without
  integrations (billing on), email without SMTP configured.
"""

import logging
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Dict, Iterable, List, Optional, Sequence

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import func
from sqlalchemy.orm import Session

from core import billing, notify, snapshots, webhooks
from core.errors import ConflictError, NotFoundError
from database.models import (
    PO_INBOUND_STATUSES,
    ALERT_CHANNELS,
    ALERT_TYPES,
    Alert,
    AlertNotification,
    AlertRule,
    Company,
    Location,
    Product,
    PurchaseOrder,
    Supplier,
    User,
)
from database.session import utcnow


logger = logging.getLogger("supply_chain_api")


LIVE = ("OPEN", "ACKNOWLEDGED")
SEVERITY_ORDER = {"CRITICAL": 0, "WARNING": 1, "INFO": 2}

MAX_RECIPIENTS = 20
MAX_NOTIFY_ATTEMPTS = 3
MAX_MESSAGE_LINES = 50
# New alerts one rule may raise in one run (the most severe first). Alerts
# beyond it are counted, and raised on a later run once others resolve.
MAX_NEW_ALERTS_PER_RULE = 1000

FOOTER = "Open Alerts in the Control Tower to acknowledge or resolve them."


# ============================================================
# RULES: thresholds and validation
# ============================================================

# type -> (default, minimum, maximum); None default for the reliability
# floor means "the company's HIGH-risk reliability setting".
THRESHOLDS = {
    "STOCKOUT_WITHIN_DAYS": (7.0, 0.5, 365.0),
    "BELOW_REORDER_POINT": (None, None, None),
    "PO_OVERDUE": (0.0, 0.0, 365.0),
    "SUPPLIER_RELIABILITY_DROP": (None, 0.01, 1.0),
    "FORECAST_SPIKE": (0.5, 0.05, 100.0),
    "EXPIRY_RISK": (30.0, 1.0, 730.0),
    "EXTERNAL_EVENT": (None, None, None),  # 3.5: tuned in signal_settings
}


# 3.12: the rules a new company starts with (and the "Add recommended rules"
# button adds), in-app only: email, Slack and Teams need a destination the
# company chooses itself. (name, type, threshold; None = the type's default)
RECOMMENDED_RULES = (
    ("Stock-out within 7 days", "STOCKOUT_WITHIN_DAYS", 7.0),
    ("Below reorder point", "BELOW_REORDER_POINT", None),
    ("Purchase order overdue", "PO_OVERDUE", 0.0),
    ("Supplier reliability drop", "SUPPLIER_RELIABILITY_DROP", None),
    ("Demand spike (+50%)", "FORECAST_SPIKE", 0.5),
    ("Stock expiring within 30 days", "EXPIRY_RISK", 30.0),
)


def recommended_rules_on_signup() -> bool:
    """ALERT_RULES_ON_SIGNUP (default true): a self-registered company starts with RECOMMENDED_RULES."""

    value = os.getenv("ALERT_RULES_ON_SIGNUP", "true").strip().lower()

    if value not in ("true", "false"):
        raise RuntimeError("ALERT_RULES_ON_SIGNUP must be true or false.")

    return value == "true"


def add_recommended_rules(db: Session, company_id: int, created_by: Optional[int] = None) -> List[AlertRule]:
    """
    Add each recommended rule whose type the company has no rule of yet (so a
    rule the company changed, or switched off, is never duplicated). Returns
    the rules added; the caller commits.
    """

    existing = {t for (t,) in db.query(AlertRule.type).filter(AlertRule.company_id == company_id)}
    added = []

    for name, rule_type, threshold in RECOMMENDED_RULES:
        if rule_type in existing:
            continue

        rule = AlertRule(
            company_id=company_id, name=name, type=rule_type, threshold=check_threshold(rule_type, threshold),
            channel="NONE", recipients=None, webhook_url=None, digest=False, is_active=True, created_by=created_by,
        )
        db.add(rule)
        added.append(rule)

    db.flush()
    return added


def check_threshold(rule_type: str, threshold: Optional[float]) -> Optional[float]:
    default, low, high = THRESHOLDS[rule_type]

    if threshold is None:
        return default

    if low is None:
        raise ValueError(f"{rule_type} rules take no threshold.")

    if not low <= threshold <= high:
        raise ValueError(f"threshold for {rule_type} must be between {low:g} and {high:g}.")

    return float(threshold)


def _allowed_recipients(db: Session, company_id: int):
    """(emails, domains) of the company's active users."""

    emails = {
        e.lower() for (e,) in db.query(User.email).filter(User.company_id == company_id, User.is_active.is_(True))
    }
    return emails, {e.rsplit("@", 1)[-1] for e in emails}


def check_recipients(db: Session, company_id: int, recipients: Optional[Sequence[str]]) -> List[str]:
    """
    Email recipients: 1-20 valid addresses, each an active user of the
    company or at the email domain of one (a team mailbox such as
    planning@yourcompany.com). Anything else could turn alerts into spam
    to strangers, so it is refused.
    """

    if not recipients:
        raise ValueError("Email rules need at least one recipient.")

    if len(recipients) > MAX_RECIPIENTS:
        raise ValueError(f"At most {MAX_RECIPIENTS} recipients per rule.")

    emails, domains = _allowed_recipients(db, company_id)
    clean = []

    for n, raw in enumerate(recipients, start=1):
        try:
            address = validate_email(str(raw), check_deliverability=False).normalized.lower()
        except EmailNotValidError:
            # The address itself is not echoed back.
            raise ValueError(f"Recipient {n} is not a valid email address.") from None

        if address not in emails and address.rsplit("@", 1)[-1] not in domains:
            raise ValueError(
                f"Recipient {n} must be a user of your company or use your company's email domain."
            )

        if address not in clean:
            clean.append(address)

    return clean


def validate_rule(
    db: Session, company_id: int, values: dict, check_destination: bool = True, check_plan: bool = True,
) -> dict:
    """
    Normalised rule fields (type, threshold, channel, recipients,
    webhook_url, digest). ValueError (422) for bad input; 402 when an
    outbound channel is not in the plan (billing on).

    check_destination / check_plan False (an update that leaves the
    destination alone, e.g. renaming or switching a rule off) keeps the
    stored recipients / URL as they are and skips the plan check, so a
    downgraded company can still switch its rules off.
    """

    if not check_destination:
        result = dict(values)
        result["threshold"] = check_threshold(values["type"], values.get("threshold"))

        if result.get("channel", "NONE") == "NONE":
            result["digest"] = False

        return result

    rule_type, channel = values["type"], values.get("channel") or "NONE"

    if rule_type not in ALERT_TYPES:
        raise ValueError(f"type must be one of {', '.join(ALERT_TYPES)}.")

    if channel not in ALERT_CHANNELS:
        raise ValueError(f"channel must be one of {', '.join(ALERT_CHANNELS)}.")

    result = dict(values)
    result["channel"] = channel
    result["threshold"] = check_threshold(rule_type, values.get("threshold"))

    if channel == "EMAIL":
        result["recipients"] = check_recipients(db, company_id, values.get("recipients"))
        result["webhook_url"] = None
    elif channel in ("SLACK", "TEAMS"):
        result["webhook_url"] = notify.validate_webhook_url(channel, values.get("webhook_url"))
        result["recipients"] = None
    else:
        result["recipients"] = None
        result["webhook_url"] = None
        result["digest"] = False

    if channel != "NONE" and check_plan:
        # Email, Slack and Teams are integrations: plan-gated when billing is on.
        billing.require_feature(db, company_id)

    return result


def get_rule(db: Session, company_id: int, rule_id: int) -> AlertRule:
    rule = db.query(AlertRule).filter(AlertRule.company_id == company_id, AlertRule.id == rule_id).first()

    if rule is None:
        raise NotFoundError("Alert rule not found.")

    return rule


def disable_rule(db: Session, rule: AlertRule, now: Optional[datetime] = None) -> int:
    """Switch a rule off and resolve its live alerts. Does not commit."""

    now = now or utcnow()
    rule.is_active = False
    return (
        db.query(Alert)
        .filter(Alert.company_id == rule.company_id, Alert.rule_id == rule.id, Alert.status.in_(LIVE))
        .update({Alert.status: "RESOLVED", Alert.resolved_at: now, Alert.resolution: "RULE_DISABLED"},
                synchronize_session=False)
    )


# ============================================================
# ALERTS: user actions
# ============================================================

def get_alert(db: Session, company_id: int, alert_id: int) -> Alert:
    alert = db.query(Alert).filter(Alert.company_id == company_id, Alert.id == alert_id).first()

    if alert is None:
        raise NotFoundError("Alert not found.")

    return alert


def acknowledge(db: Session, company_id: int, alert_id: int, user_id: int) -> Alert:
    alert = get_alert(db, company_id, alert_id)

    if alert.status == "RESOLVED":
        raise ConflictError("This alert is already resolved.")

    if alert.status == "OPEN":
        alert.status, alert.acknowledged_at, alert.acknowledged_by = "ACKNOWLEDGED", utcnow(), user_id

    return alert


def resolve(db: Session, company_id: int, alert_id: int, user_id: int) -> Alert:
    alert = get_alert(db, company_id, alert_id)

    if alert.status != "RESOLVED":
        alert.status, alert.resolved_at, alert.resolved_by, alert.resolution = "RESOLVED", utcnow(), user_id, "USER"

    return alert


def open_count(db: Session, company_id: int) -> int:
    return db.query(Alert).filter(Alert.company_id == company_id, Alert.status.in_(LIVE)).count()


# ============================================================
# EVALUATION
# ============================================================

@dataclass
class Finding:
    key: str
    severity: str
    message: str
    product_id: Optional[int] = None
    location_id: Optional[int] = None
    supplier_id: Optional[int] = None
    details: Optional[dict] = None
    rank: float = 0.0  # within a severity, lower first (e.g. days of cover)


def _num(value) -> Optional[float]:
    return None if value is None else round(float(value), 4)


def _fmt(value) -> str:
    return f"{float(value):,.1f}".rstrip("0").rstrip(".")


def _loc_code(analysis, location_id) -> str:
    location = analysis.ctx.locations.get(location_id)
    return location.code if location is not None else "?"


def _stockout(db, rule, analysis) -> List[Finding]:
    days = rule.threshold if rule.threshold is not None else THRESHOLDS[rule.type][0]
    found = []

    for row in analysis.risk_rows:
        for loc in row.get("locations", []):
            cover = loc["coverage_days"]

            if cover is None or cover >= days:
                continue

            found.append(Finding(
                key=f"P{row['product_id']}@L{loc['location_id']}",
                severity="CRITICAL" if cover < days / 2 else "WARNING",
                message=(
                    f"{row['product_code']} at {loc['location_code']}: {_fmt(cover)} days of stock left "
                    f"(alert below {days:g})."
                ),
                product_id=row["product_id"], location_id=loc["location_id"],
                details={"coverage_days": cover, "available": _num(loc["available"]),
                         "daily_demand": _num(loc["daily_demand"])},
                rank=cover,
            ))

    return found


def _reorder(db, rule, analysis) -> List[Finding]:
    found = []

    for (product_id, location_id), site in analysis.site_plans.items():
        if site.get("action") != "REORDER_NOW":
            continue

        product = analysis.ctx.product_by_id[product_id]
        available = float(site.get("available") or 0)
        found.append(Finding(
            key=f"P{product_id}@L{location_id}",
            severity="CRITICAL" if available <= 0 else "WARNING",
            message=(
                f"{product.product_code} at {_loc_code(analysis, location_id)}: stock position "
                f"{_fmt(site['inventory_position'])} is at or below the reorder point {_fmt(site['reorder_point'])}; "
                f"order {_fmt(site['recommended_order_qty'])} {product.base_uom}."
            ),
            product_id=product_id, location_id=location_id,
            details={"inventory_position": _num(site["inventory_position"]),
                     "reorder_point": _num(site["reorder_point"]),
                     "recommended_order_qty": _num(site["recommended_order_qty"])},
            rank=available,
        ))

    return found


def _po_overdue(db, rule, analysis) -> List[Finding]:
    grace = int(rule.threshold if rule.threshold is not None else 0)
    cutoff = analysis.today - timedelta(days=grace)
    ctx = analysis.ctx
    found = []

    # 3.9: open orders past the date the supplier promised (the confirmed date when there is one).
    orders = (
        db.query(PurchaseOrder)
        .filter(
            PurchaseOrder.company_id == analysis.company_id,
            PurchaseOrder.status.in_(PO_INBOUND_STATUSES),
            func.coalesce(PurchaseOrder.confirmed_date, PurchaseOrder.expected_date) < cutoff,
        )
        .all()
    )

    for po in orders:
        product = ctx.product_by_id.get(po.product_id)

        if product is None:
            continue

        late = (analysis.today - po.promised_date).days
        location_id = po.location_id or ctx.default_id
        # Only ids proven to be the company's own go into tenant foreign keys.
        supplier = ctx.suppliers.get(po.supplier_id)
        found.append(Finding(
            key=f"PO{po.id}",
            severity="CRITICAL" if late >= 7 else "WARNING",
            message=(
                f"Purchase order #{po.id} for {_fmt(po.quantity)} {product.product_code}"
                + (f" from {supplier.name}" if supplier is not None else "")
                + f" was expected on {po.promised_date.isoformat()} ({late} day(s) late)."
            ),
            product_id=product.id,
            location_id=location_id if location_id in ctx.locations else None,
            supplier_id=supplier.id if supplier is not None else None,
            details={"purchase_order_id": po.id, "expected_date": po.promised_date.isoformat(), "days_late": late},
            rank=-late,
        ))

    return found


def _supplier_drop(db, rule, analysis) -> List[Finding]:
    floor = rule.threshold if rule.threshold is not None else analysis.ctx.t.supplier_high_reliability
    before = snapshots.previous_summary(db, analysis.company_id, analysis.today)
    previous = (before.supplier_reliability or {}) if before is not None else {}
    found = []

    for supplier in analysis.ctx.suppliers.values():
        reliability = float(supplier.reliability)

        if reliability >= floor:
            continue

        was = previous.get(str(supplier.id))
        dropped = was is not None and float(was) > reliability
        found.append(Finding(
            key=f"S{supplier.id}",
            severity="CRITICAL" if reliability < floor - 0.10 else "WARNING",
            message=(
                f"Supplier {supplier.name}: reliability {reliability:.0%} is below {floor:.0%}"
                + (f", down from {float(was):.0%} on {before.snapshot_date.isoformat()}" if dropped else "")
                + "."
            ),
            supplier_id=supplier.id,
            details={"reliability": reliability, "floor": floor, "previous": float(was) if was is not None else None},
            rank=reliability,
        ))

    return found


def _spike(db, rule, analysis) -> List[Finding]:
    rise = rule.threshold if rule.threshold is not None else THRESHOLDS[rule.type][0]
    found = []

    for product_id, (recent, baseline, trend) in analysis.signal.items():
        if trend < 1 + rise:
            continue

        product = analysis.ctx.product_by_id.get(product_id)

        if product is None:
            continue

        found.append(Finding(
            key=f"P{product_id}",
            severity="CRITICAL" if trend >= 1 + 2 * rise else "WARNING",
            message=(
                f"{product.product_code}: demand over the last 7 days ({_fmt(recent)}/day) is "
                f"{trend - 1:.0%} above the 28 days before ({_fmt(baseline)}/day)."
            ),
            product_id=product_id,
            details={"recent_daily_demand": round(recent, 4), "baseline_daily_demand": round(baseline, 4),
                     "trend": round(trend, 4)},
            rank=-trend,
        ))

    return found


def _expiry(db, rule, analysis) -> List[Finding]:
    days = int(rule.threshold if rule.threshold is not None else THRESHOLDS[rule.type][0])
    found = []

    for lot in analysis.expiry(db, days)["lots"]:
        expired = lot["status"] == "EXPIRED"
        found.append(Finding(
            key=f"LOT{lot['lot_id']}@L{lot['location_id']}",
            severity="CRITICAL" if expired else "WARNING",
            message=(
                f"{lot['product_code']} lot {lot['lot_code']} at {lot['location_code']}: "
                + (f"expired on {lot['expiry_date'].isoformat()}" if expired
                   else f"expires {lot['expiry_date'].isoformat()}")
                + f", {_fmt(lot['at_risk_quantity'])} units will not be used in time."
            ),
            product_id=lot["product_id"], location_id=lot["location_id"],
            details={"lot_id": lot["lot_id"], "expiry_date": lot["expiry_date"].isoformat(),
                     "at_risk_quantity": _num(lot["at_risk_quantity"])},
            rank=float(lot["days_to_expiry"] or 0),
        ))

    return found


def _external(db, rule, analysis) -> List[Finding]:
    """3.5: one finding per match of an active outside event (see core/external_signals.py)."""

    from core import external_signals  # late: that module imports this one

    return external_signals.findings(db, analysis.company_id)


EVALUATORS = {
    "STOCKOUT_WITHIN_DAYS": _stockout,
    "BELOW_REORDER_POINT": _reorder,
    "PO_OVERDUE": _po_overdue,
    "SUPPLIER_RELIABILITY_DROP": _supplier_drop,
    "FORECAST_SPIKE": _spike,
    "EXPIRY_RISK": _expiry,
    "EXTERNAL_EVENT": _external,
}


def apply_findings(db: Session, rule: AlertRule, findings: List[Finding], now: datetime) -> dict:
    """Create, refresh and auto-resolve the rule's alerts. Does not commit."""

    live = {
        a.dedupe_key: a
        for a in db.query(Alert).filter(
            Alert.company_id == rule.company_id, Alert.rule_id == rule.id, Alert.status.in_(LIVE)
        )
    }
    seen = set()
    created = refreshed = truncated = 0
    new_alerts = []

    findings = sorted(findings, key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.rank))

    for f in findings:
        if f.key in seen:
            continue

        seen.add(f.key)
        alert = live.get(f.key)

        if alert is not None:
            alert.severity, alert.message, alert.details, alert.last_seen_at = f.severity, f.message, f.details, now
            refreshed += 1
            continue

        if created >= MAX_NEW_ALERTS_PER_RULE:
            truncated += 1
            continue

        alert = Alert(
            company_id=rule.company_id, rule_id=rule.id, type=rule.type, dedupe_key=f.key[:200],
            product_id=f.product_id, location_id=f.location_id, supplier_id=f.supplier_id,
            severity=f.severity, message=f.message[:500], details=f.details, status="OPEN",
            created_at=now, last_seen_at=now, notify_attempts=0,
        )
        db.add(alert)
        new_alerts.append(alert)
        created += 1

    resolved = 0

    for key, alert in live.items():
        if key not in seen:
            alert.status, alert.resolved_at, alert.resolution = "RESOLVED", now, "AUTO"
            resolved += 1

    db.flush()
    # alert.created webhooks, committed with the rule's alerts (outbox).
    webhooks.emit_alerts_created(db, rule.company_id, new_alerts)
    return {"created": created, "refreshed": refreshed, "resolved": resolved, "not_raised": truncated}


def evaluate_rules(db: Session, analysis, now: Optional[datetime] = None) -> dict:
    """
    Evaluate every active rule of the company and commit each rule's changes.
    A rule that fails is rolled back and counted; the others still run.
    """

    now = now or utcnow()
    totals = {"rules": 0, "created": 0, "refreshed": 0, "resolved": 0, "not_raised": 0, "rule_errors": 0}
    rule_ids = [
        rid for (rid,) in db.query(AlertRule.id).filter(
            AlertRule.company_id == analysis.company_id, AlertRule.is_active.is_(True)
        ).order_by(AlertRule.id)
    ]

    for rule_id in rule_ids:
        rule = get_rule(db, analysis.company_id, rule_id)

        try:
            counts = apply_findings(db, rule, EVALUATORS[rule.type](db, rule, analysis), now)
            db.commit()
        except Exception as exc:
            db.rollback()
            totals["rule_errors"] += 1
            logger.warning(
                "Alert rule %s of company %s failed: %s", rule_id, analysis.company_id, type(exc).__name__
            )
            continue

        totals["rules"] += 1

        for key, value in counts.items():
            totals[key] += value

    return totals


# ============================================================
# NOTIFICATIONS
# ============================================================

def _line(alert: Alert) -> str:
    return f"[{alert.severity}] {alert.message}"


def _message(subject: str, alerts: List[Alert]) -> notify.Message:
    alerts = sorted(alerts, key=lambda a: (SEVERITY_ORDER.get(a.severity, 9), a.id))
    lines = [_line(a) for a in alerts[:MAX_MESSAGE_LINES]]

    if len(alerts) > MAX_MESSAGE_LINES:
        lines.append(f"...and {len(alerts) - MAX_MESSAGE_LINES} more.")

    return notify.Message(subject=subject, lines=lines, footer=FOOTER)


def _deliver(db: Session, rule: AlertRule, message: notify.Message) -> tuple:
    """(status, error) of one send. Never raises."""

    try:
        if rule.channel == "EMAIL":
            emails, domains = _allowed_recipients(db, rule.company_id)
            # Re-checked at send time: a deactivated user no longer receives alerts.
            recipients = [r for r in rule.recipients or [] if r in emails or r.rsplit("@", 1)[-1] in domains]

            if not recipients:
                return "SKIPPED", "No valid recipients"

            notify.send_email(recipients, message)
        elif rule.channel in ("SLACK", "TEAMS"):
            notify.post_webhook(rule.channel, rule.webhook_url, message)
        else:
            return "SKIPPED", "In-app only"
    except notify.NotConfigured as exc:
        return "SKIPPED", str(exc)[:300]
    except notify.DeliveryError as exc:
        return "FAILED", str(exc)[:300]
    except ValueError:
        return "FAILED", "Invalid webhook URL"
    except Exception as exc:  # a channel must never stop the job
        return "FAILED", type(exc).__name__

    return "SENT", None


def _record(db, rule_or_rules, channel, kind, destination, count, status, error, digest_date=None):
    rule_id = rule_or_rules.id if isinstance(rule_or_rules, AlertRule) else None
    company_id = rule_or_rules.company_id if isinstance(rule_or_rules, AlertRule) else rule_or_rules[0].company_id

    db.add(AlertNotification(
        company_id=company_id, rule_id=rule_id, channel=channel, kind=kind, destination=destination,
        digest_date=digest_date, alerts_count=count, status=status, error=error, attempted_at=utcnow(),
    ))


def _pending(db: Session, company_id: int, rule_ids: Iterable[int]) -> List[Alert]:
    return (
        db.query(Alert)
        .filter(
            Alert.company_id == company_id,
            Alert.rule_id.in_(list(rule_ids)),
            Alert.status == "OPEN",
            Alert.notified_at.is_(None),
            Alert.notify_attempts < MAX_NOTIFY_ATTEMPTS,
        )
        .order_by(Alert.id)
        .all()
    )


def _after_send(alerts: List[Alert], status: str, now: datetime) -> None:
    for alert in alerts:
        if status == "SENT":
            alert.notified_at = now
        elif status == "FAILED":
            alert.notify_attempts += 1


def notify_company(db: Session, company_id: int, today: Optional[date] = None, now: Optional[datetime] = None) -> dict:
    """Send what is due for the company's rules. Commits after every send, so nothing is sent twice."""

    now = now or utcnow()
    today = today or now.date()
    counts = {"sent": 0, "failed": 0, "skipped": 0}
    rights = billing.entitlements(db, company_id)

    rules = (
        db.query(AlertRule)
        .filter(AlertRule.company_id == company_id, AlertRule.is_active.is_(True), AlertRule.channel != "NONE")
        .order_by(AlertRule.id)
        .all()
    )

    if not rules:
        return counts

    if rights.enforced and (rights.read_only or not rights.limits.get("integrations_allowed")):
        # Alerts still show in the app; nothing goes out.
        counts["skipped"] = len(rules)
        counts["reason"] = "read_only" if rights.read_only else "plan"
        return counts

    company_name = (db.get(Company, company_id).name or "")[:100]

    for rule in [r for r in rules if not r.digest]:
        pending = _pending(db, company_id, [rule.id])

        if not pending:
            continue

        message = _message(f"[{company_name}] {len(pending)} new alert(s): {rule.name}", pending)
        status, error = _deliver(db, rule, message)
        destination = notify.destination_key(rule.channel, rule.recipients, rule.webhook_url)
        _record(db, rule, rule.channel, "ALERTS", destination, len(pending), status, error)
        _after_send(pending, status, now)
        db.commit()
        counts[status.lower()] += 1

    groups: Dict[str, List[AlertRule]] = {}

    for rule in [r for r in rules if r.digest]:
        groups.setdefault(notify.destination_key(rule.channel, rule.recipients, rule.webhook_url), []).append(rule)

    for destination, group in groups.items():
        already = (
            db.query(AlertNotification.id)
            .filter(
                AlertNotification.company_id == company_id,
                AlertNotification.destination == destination,
                AlertNotification.kind == "DIGEST",
                AlertNotification.digest_date == today,
                AlertNotification.status == "SENT",
            )
            .first()
        )

        if already is not None:
            continue

        pending = _pending(db, company_id, [r.id for r in group])

        if not pending:
            continue

        message = _message(f"[{company_name}] Daily alert digest for {today.isoformat()}: {len(pending)} new alert(s)", pending)
        status, error = _deliver(db, group[0], message)
        _record(db, group[0] if len(group) == 1 else group, group[0].channel, "DIGEST", destination,
                len(pending), status, error, digest_date=today)
        _after_send(pending, status, now)
        db.commit()
        counts[status.lower()] += 1

    return counts


def send_test(db: Session, rule: AlertRule) -> dict:
    """A test message to the rule's destination (recorded). Commits."""

    message = notify.Message(
        subject=f"Test alert from the Control Tower: {rule.name}",
        lines=[f"This {rule.type} rule will send its alerts here."],
        footer=FOOTER,
    )
    status, error = _deliver(db, rule, message)
    destination = notify.destination_key(rule.channel, rule.recipients, rule.webhook_url)
    _record(db, rule, rule.channel, "TEST", destination, 0, status, error)
    db.commit()
    return {"status": status, "error": error}


# ============================================================
# LISTS (API)
# ============================================================

def alert_rows(db: Session, company_id: int, alerts: List[Alert]) -> List[dict]:
    """Alerts with product / location / supplier codes and rule names (four queries per page)."""

    def names(model, column, ids):
        ids = {i for i in ids if i is not None}

        if not ids:
            return {}

        return dict(db.query(model.id, column).filter(model.company_id == company_id, model.id.in_(ids)))

    products = names(Product, Product.product_code, (a.product_id for a in alerts))
    locations = names(Location, Location.code, (a.location_id for a in alerts))
    suppliers = names(Supplier, Supplier.name, (a.supplier_id for a in alerts))
    rules = names(AlertRule, AlertRule.name, (a.rule_id for a in alerts))

    return [
        {
            "id": a.id, "rule_id": a.rule_id, "rule_name": rules.get(a.rule_id), "type": a.type,
            "severity": a.severity, "status": a.status, "message": a.message, "details": a.details,
            "product_id": a.product_id, "product_code": products.get(a.product_id),
            "location_id": a.location_id, "location_code": locations.get(a.location_id),
            "supplier_id": a.supplier_id, "supplier_name": suppliers.get(a.supplier_id),
            "created_at": a.created_at, "last_seen_at": a.last_seen_at,
            "acknowledged_at": a.acknowledged_at, "acknowledged_by": a.acknowledged_by,
            "resolved_at": a.resolved_at, "resolved_by": a.resolved_by, "resolution": a.resolution,
            "notified_at": a.notified_at,
        }
        for a in alerts
    ]
