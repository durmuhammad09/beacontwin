"""
ROI dashboard (3.8): the money value of the product per month - stockouts predicted and avoided, revenue
protected, working capital and excess freed against the onboarding baseline, forecast accuracy gained - every
figure labelled "measured" or "estimate" and traceable to its products, alerts and purchase orders.
See core/roi.py for the definitions.

    GET  /roi/summary?from=2026-01&to=2026-09          any role (default: the last 12 months)
    GET  /roi/months/{yyyy-mm}                         any role
    GET  /roi/metrics/{metric}/details?month=2026-09   any role: the products / alerts / orders behind a figure
    GET  /roi/baseline                                 any role
    POST /roi/baseline/recapture                       OWNER: replace the baseline with today's figures (audited)
    GET  /roi/report.pdf?month=2026-09                 any role: the one-page executive summary
    GET  /roi/settings, PUT /roi/settings              ADMIN / OWNER: the monthly email on or off
"""

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from api.schemas import RoiSettings
from core import roi, roi_report
from core.errors import NotFoundError
from database.models import User
from database.session import get_db, utcnow
from security.audit import create_audit_log
from security.dependencies import get_current_user, require_admin, require_owner
from security.middleware import client_ip, limiter


router = APIRouter(prefix="/roi", tags=["roi"])


def _month(text: Optional[str], default: Optional[date] = None) -> date:
    if text is None:
        if default is None:
            raise HTTPException(status_code=422, detail="The month must look like 2026-09.")

        return default

    try:
        return roi.parse_month(text)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/summary")
@limiter.limit("30/minute")
def roi_summary(
    request: Request,
    from_month: Optional[str] = Query(None, alias="from", description="First month, 2026-01 (default: 11 months before 'to')."),
    to_month: Optional[str] = Query(None, alias="to", description="Last month, 2026-09 (default: the current month)."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Monthly metrics for a range (at most 24 months), their totals, the baseline and the label of each metric."""

    first = _month(from_month, default=None) if from_month else None
    last = _month(to_month, default=None) if to_month else None

    try:
        return roi.summary(db, current_user.company_id, first, last, utcnow().date())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/months/{month}")
@limiter.limit("60/minute")
def roi_month(request: Request, month: str, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return roi.get_month(db, current_user.company_id, _month(month), utcnow().date())


@router.get("/metrics/{metric}/details")
@limiter.limit("60/minute")
def roi_metric_details(
    request: Request,
    metric: str,
    month: str = Query(..., description="2026-09"),
    limit: int = Query(200, ge=1, le=roi.DETAIL_LIMIT_MAX),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The rows behind one figure: for stockouts the products with their alert, order, dates and outcome; for stock value the products at month end."""

    return roi.metric_details(db, current_user.company_id, metric, _month(month), limit, offset, utcnow().date())


@router.get("/baseline")
@limiter.limit("60/minute")
def roi_baseline(request: Request, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    baseline = roi.baseline_out(roi.get_baseline(db, current_user.company_id))

    if baseline is None:
        raise NotFoundError("No baseline has been captured yet. It is captured after the first stock import.")

    return baseline


@router.post("/baseline/recapture")
@limiter.limit("5/hour")
def recapture_baseline(request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_owner)):
    """
    Replace the baseline with the company's figures as they are now (OWNER only: it moves the yardstick every
    improvement is measured against, e.g. after loading the full stock and demand history). The previous
    baseline's key figures go to the audit log.
    """

    previous = roi.baseline_out(roi.get_baseline(db, current_user.company_id))
    baseline = roi.capture_baseline(db, current_user.company_id, "MANUAL", current_user.id, replace=True)
    db.commit()
    db.refresh(baseline)
    create_audit_log(
        company_id=current_user.company_id, user_id=current_user.id, action="ROI_BASELINE_RECAPTURED",
        method=request.method, path=request.url.path, status_code=200, ip_address=client_ip(request),
        details={
            "previous": {k: previous[k] for k in ("as_of", "source", "inventory_value", "excess_value", "forecast_wmape")} if previous else None,
            "inventory_value": baseline.inventory_value, "excess_value": baseline.excess_value,
        },
    )
    return roi.baseline_out(baseline)


@router.get("/report.pdf")
@limiter.limit("20/minute")
def roi_report_pdf(
    request: Request,
    month: Optional[str] = Query(None, description="2026-09 (default: last month)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The one-page executive summary of a month as a PDF (company name and aggregate figures only)."""

    today = utcnow().date()
    chosen = _month(month, default=roi.previous_month(today.replace(day=1)))
    pdf = roi_report.report_for(db, current_user.company_id, chosen, today)
    return Response(
        content=pdf, media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="roi-summary-{roi.month_key(chosen)}.pdf"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/settings")
@limiter.limit("60/minute")
def read_roi_settings(request: Request, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return {"monthly_email": roi.email_enabled(db, current_user.company_id)}


@router.put("/settings")
@limiter.limit("20/minute")
def update_roi_settings(
    request: Request, payload: RoiSettings, db: Session = Depends(get_db), current_user: User = Depends(require_admin),
):
    return {"monthly_email": roi.set_email_enabled(db, current_user.company_id, payload.monthly_email)}
