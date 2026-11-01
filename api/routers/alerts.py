"""
Alert rules, the alert inbox, risk snapshots (trends) and running the
nightly job on demand. Business rules live in core.alerts, core.snapshots
and core.jobs; this module is HTTP only.

Roles: everyone in the company reads; ADMIN / OWNER manage rules,
acknowledge or resolve alerts and run the job (VIEWER is read-only, as
everywhere else).
"""

from datetime import date, timedelta
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import func
from sqlalchemy.orm import Session

from api.schemas import (
    AlertOut,
    AlertRuleCreate,
    AlertRuleOut,
    AlertRuleUpdate,
    JobRunOut,
    JobRunRequest,
    RuleTestOut,
)
from core import alerts, billing, jobs, notify, snapshots, stock
from core.services import get_product
from database.models import Alert, AlertRule, Product, RiskSnapshot, User
from database.session import get_db, utcnow
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(tags=["alerts and jobs"])


def _rule_out(rule: AlertRule, open_alerts: int = 0) -> AlertRuleOut:
    return AlertRuleOut(
        id=rule.id,
        name=rule.name,
        type=rule.type,
        threshold=rule.threshold,
        channel=rule.channel,
        recipients=rule.recipients,
        webhook_url_masked=notify.mask_url(rule.webhook_url),
        digest=rule.digest,
        is_active=rule.is_active,
        created_at=rule.created_at,
        updated_at=rule.updated_at,
        open_alerts=open_alerts,
    )


def _open_counts(db: Session, company_id: int) -> dict:
    return dict(
        db.query(Alert.rule_id, func.count(Alert.id))
        .filter(Alert.company_id == company_id, Alert.status.in_(alerts.LIVE))
        .group_by(Alert.rule_id)
        .all()
    )


def _invalid(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))


# ============================================================
# ALERT RULES
# ============================================================

@router.get("/alert-rules", response_model=List[AlertRuleOut])
@limiter.limit("60/minute")
def list_rules(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    company_id = current_user.company_id
    counts = _open_counts(db, company_id)
    rules = db.query(AlertRule).filter(AlertRule.company_id == company_id).order_by(AlertRule.id).all()
    return [_rule_out(rule, counts.get(rule.id, 0)) for rule in rules]


@router.post("/alert-rules", response_model=AlertRuleOut, status_code=201)
@limiter.limit("30/minute")
def create_rule(
    request: Request,
    payload: AlertRuleCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    company_id = current_user.company_id

    try:
        values = alerts.validate_rule(db, company_id, payload.model_dump())
    except ValueError as exc:
        raise _invalid(exc)

    rule = AlertRule(company_id=company_id, created_by=current_user.id, **values)
    db.add(rule)
    db.commit()
    return _rule_out(rule)


@router.post("/alert-rules/recommended", response_model=List[AlertRuleOut])
@limiter.limit("10/minute")
def add_recommended_rules(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """3.12: add the recommended in-app rules the company does not have yet (by type); returns the ones added."""

    added = alerts.add_recommended_rules(db, current_user.company_id, created_by=current_user.id)
    db.commit()
    return [_rule_out(rule) for rule in added]


@router.get("/alert-rules/{rule_id}", response_model=AlertRuleOut)
@limiter.limit("60/minute")
def read_rule(
    request: Request,
    rule_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rule = alerts.get_rule(db, current_user.company_id, rule_id)
    return _rule_out(rule, _open_counts(db, current_user.company_id).get(rule.id, 0))


@router.patch("/alert-rules/{rule_id}", response_model=AlertRuleOut)
@limiter.limit("30/minute")
def update_rule(
    request: Request,
    rule_id: int,
    payload: AlertRuleUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Omitted fields keep their value; webhook_url too (it is never sent back). Switching a rule off resolves its alerts."""

    company_id = current_user.company_id
    rule = alerts.get_rule(db, company_id, rule_id)
    changes = payload.model_dump(exclude_unset=True)
    channel = changes.get("channel") or rule.channel

    values = {
        "type": rule.type,
        "threshold": changes["threshold"] if "threshold" in changes else rule.threshold,
        "channel": channel,
        "recipients": changes["recipients"] if "recipients" in changes else rule.recipients,
        "webhook_url": changes.get("webhook_url") or (rule.webhook_url if channel == rule.channel else None),
        "digest": changes["digest"] if changes.get("digest") is not None else rule.digest,
    }
    reactivating = changes.get("is_active") is True and not rule.is_active
    destination = bool({"channel", "recipients", "webhook_url"} & changes.keys()) or reactivating

    try:
        values = alerts.validate_rule(db, company_id, values, check_destination=destination, check_plan=destination)
    except ValueError as exc:
        raise _invalid(exc)

    for field in ("threshold", "channel", "recipients", "webhook_url", "digest"):
        setattr(rule, field, values[field])

    if changes.get("name"):
        rule.name = changes["name"]

    if changes.get("is_active") is False and rule.is_active:
        alerts.disable_rule(db, rule)
    elif reactivating:
        rule.is_active = True

    db.commit()
    return _rule_out(rule, _open_counts(db, company_id).get(rule.id, 0))


@router.delete("/alert-rules/{rule_id}", status_code=204)
@limiter.limit("30/minute")
def delete_rule(
    request: Request,
    rule_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Deletes the rule with its alerts and notification history (switch it off to keep them)."""

    rule = alerts.get_rule(db, current_user.company_id, rule_id)
    db.query(Alert).filter(Alert.company_id == rule.company_id, Alert.rule_id == rule.id).delete(
        synchronize_session=False
    )
    db.delete(rule)
    db.commit()
    return Response(status_code=204)


@router.post("/alert-rules/{rule_id}/test", response_model=RuleTestOut)
@limiter.limit("5/minute")
def test_rule(
    request: Request,
    rule_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Send a test message to the rule's channel. Delivery errors are reported, never raised."""

    rule = alerts.get_rule(db, current_user.company_id, rule_id)

    if rule.channel == "NONE":
        raise HTTPException(status_code=409, detail="This rule only shows alerts in the app; there is nothing to test.")

    billing.require_feature(db, current_user.company_id)
    return alerts.send_test(db, rule)


# ============================================================
# ALERTS (inbox)
# ============================================================

@router.get("/alerts", response_model=List[AlertOut])
@limiter.limit("60/minute")
def list_alerts(
    request: Request,
    response: Response,
    status: Optional[Literal["OPEN", "ACKNOWLEDGED", "RESOLVED", "LIVE"]] = Query(
        None, description="LIVE = OPEN or ACKNOWLEDGED. Default: all."
    ),
    severity: Optional[Literal["INFO", "WARNING", "CRITICAL"]] = None,
    type: Optional[str] = Query(None, max_length=30),
    rule_id: Optional[int] = Query(None, ge=1),
    product_id: Optional[int] = Query(None, ge=1),
    location_id: Optional[int] = Query(None, ge=1),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Newest first. X-Total-Count has the number of matching alerts."""

    company_id = current_user.company_id
    query = db.query(Alert).filter(Alert.company_id == company_id)

    if status == "LIVE":
        query = query.filter(Alert.status.in_(alerts.LIVE))
    elif status is not None:
        query = query.filter(Alert.status == status)

    if severity is not None:
        query = query.filter(Alert.severity == severity)

    if type is not None:
        query = query.filter(Alert.type == type)

    if rule_id is not None:
        alerts.get_rule(db, company_id, rule_id)
        query = query.filter(Alert.rule_id == rule_id)

    if product_id is not None:
        get_product(db, company_id, product_id)
        query = query.filter(Alert.product_id == product_id)

    if location_id is not None:
        stock.get_location(db, company_id, location_id)
        query = query.filter(Alert.location_id == location_id)

    response.headers["X-Total-Count"] = str(query.count())
    rows = query.order_by(Alert.created_at.desc(), Alert.id.desc()).offset(offset).limit(limit).all()
    return alerts.alert_rows(db, company_id, rows)


@router.get("/alerts/{alert_id}", response_model=AlertOut)
@limiter.limit("60/minute")
def read_alert(
    request: Request,
    alert_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    company_id = current_user.company_id
    return alerts.alert_rows(db, company_id, [alerts.get_alert(db, company_id, alert_id)])[0]


@router.post("/alerts/{alert_id}/acknowledge", response_model=AlertOut)
@limiter.limit("60/minute")
def acknowledge_alert(
    request: Request,
    alert_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Known and being handled: no more notifications; it still resolves by itself when the condition clears."""

    company_id = current_user.company_id
    alert = alerts.acknowledge(db, company_id, alert_id, current_user.id)
    db.commit()
    return alerts.alert_rows(db, company_id, [alert])[0]


@router.post("/alerts/{alert_id}/resolve", response_model=AlertOut)
@limiter.limit("60/minute")
def resolve_alert(
    request: Request,
    alert_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Closed. If the condition still holds at the next nightly run, a new alert is raised."""

    company_id = current_user.company_id
    alert = alerts.resolve(db, company_id, alert_id, current_user.id)
    db.commit()
    return alerts.alert_rows(db, company_id, [alert])[0]


# ============================================================
# RISK SNAPSHOTS (trends)
# ============================================================

@router.get("/risk-snapshots/summary")
@limiter.limit("60/minute")
def snapshot_summary(
    request: Request,
    days: int = Query(90, ge=1, le=3660),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Company totals per nightly snapshot (risk counts, reorders, stock value, open alerts) over time."""

    return snapshots.summary_history(db, current_user.company_id, days)


@router.get("/risk-snapshots/products/{product_id}")
@limiter.limit("60/minute")
def product_snapshots(
    request: Request,
    product_id: int,
    days: int = Query(90, ge=1, le=3660),
    location_id: Optional[int] = Query(None, ge=1, description="A location's rows (stored on days it was at risk)."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    company_id = current_user.company_id

    if location_id is not None:
        stock.get_location(db, company_id, location_id)

    return snapshots.product_history(db, company_id, product_id, days, location_id)


@router.get("/risk-snapshots")
@limiter.limit("30/minute")
def snapshot_rows(
    request: Request,
    response: Response,
    snapshot_date: Optional[date] = Query(None, description="Default: the latest snapshot."),
    overall_risk: Optional[Literal["HIGH", "MEDIUM", "LOW", "UNKNOWN"]] = None,
    location_id: Optional[int] = Query(None, ge=1, description="Only this location's (at-risk) rows."),
    network_only: bool = Query(False, description="Only the network row of each product."),
    limit: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """One day's snapshot rows with product codes."""

    company_id = current_user.company_id
    day = snapshot_date or snapshots.latest_date(db, company_id)
    response.headers["X-Snapshot-Date"] = day.isoformat() if day else ""

    if day is None:
        response.headers["X-Total-Count"] = "0"
        return []

    query = (
        db.query(RiskSnapshot, Product.product_code)
        .join(Product, (Product.id == RiskSnapshot.product_id) & (Product.company_id == RiskSnapshot.company_id))
        .filter(RiskSnapshot.company_id == company_id, RiskSnapshot.snapshot_date == day)
    )

    if location_id is not None:
        stock.get_location(db, company_id, location_id)
        query = query.filter(RiskSnapshot.location_id == location_id)
    elif network_only:
        query = query.filter(RiskSnapshot.location_id.is_(None))

    if overall_risk is not None:
        query = query.filter(RiskSnapshot.overall_risk == overall_risk)

    response.headers["X-Total-Count"] = str(query.count())
    rows = query.order_by(Product.product_code, RiskSnapshot.location_id.is_not(None), RiskSnapshot.location_id)
    return [
        {"product_code": code, **{name: getattr(row, name) for name in snapshots.ROW_FIELDS}}
        for row, code in rows.offset(offset).limit(limit)
    ]


# ============================================================
# JOBS
# ============================================================

def _cooldown_seconds() -> int:
    return jobs._int_env("JOB_API_COOLDOWN_SECONDS", 300, 0, 86400)


@router.post("/jobs/run", response_model=JobRunOut)
@limiter.limit("5/hour")
def run_job(
    request: Request,
    payload: JobRunRequest = JobRunRequest(),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Run the nightly job now for your company only: snapshot, alerts and
    notifications (as the worker does every night). Waits for it to finish.
    409 while a run is in progress; 429 within JOB_API_COOLDOWN_SECONDS of
    the last run.
    """

    company_id = current_user.company_id
    last = jobs.last_run(db, company_id, payload.job)
    cooldown = _cooldown_seconds()

    if last is not None and cooldown and last.status != "RUNNING" and last.started_at > utcnow() - timedelta(seconds=cooldown):
        raise HTTPException(
            status_code=429, detail=f"The job ran less than {cooldown // 60 or 1} minute(s) ago. Please wait."
        )

    return jobs.run_company(db, company_id, payload.job, trigger="api", force=True)


@router.get("/jobs/runs", response_model=List[JobRunOut])
@limiter.limit("60/minute")
def list_runs(
    request: Request,
    limit: int = Query(30, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Your company's recent job runs (status, counts, error class)."""

    return jobs.recent_runs(db, current_user.company_id, limit)

