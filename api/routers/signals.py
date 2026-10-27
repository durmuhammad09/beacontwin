"""
External risk signals (3.5): events matched to the company's suppliers and locations, signal settings (ADMIN) and an
on-demand refresh (ADMIN). See core/external_signals.py. Public feeds are global and shared; a company sees only the
events matched to it plus its own news items.
"""

from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from api.schemas import SignalSettingsUpdate
from core import external_signals
from database.models import User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(tags=["signals"])


@router.get("/external-events")
@limiter.limit("60/minute")
def list_external_events(
    request: Request,
    active: bool = Query(True, description="Only events that are in progress now."),
    type: Optional[Literal["WEATHER", "DISASTER", "NEWS", "PORT_CONGESTION", "GEOPOLITICAL"]] = None,
    severity: Optional[Literal["INFO", "WARNING", "CRITICAL"]] = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> List[dict]:
    """Events matched to this company's suppliers / locations, and its own news items, with the matched nodes."""

    return external_signals.list_events(
        db, current_user.company_id, active_only=active, event_type=type, severity=severity, limit=limit, offset=offset
    )


@router.get("/external-events/{event_id}")
@limiter.limit("60/minute")
def get_external_event(
    request: Request,
    event_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """One event (404 unless it is matched to this company or is one of its own news items)."""

    return external_signals.get_event(db, current_user.company_id, event_id)


@router.get("/signals/settings")
@limiter.limit("60/minute")
def read_signal_settings(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return external_signals.settings_view(external_signals.get_settings(db, current_user.company_id))


@router.put("/signals/settings")
@limiter.limit("20/minute")
def update_signal_settings(
    request: Request,
    payload: SignalSettingsUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """External risk weight (0 switches the component off), match radii, minimum alert severity and news feeds."""

    row = external_signals.update_settings(db, current_user.company_id, payload.model_dump(exclude_unset=True))
    db.commit()
    db.refresh(row)
    return external_signals.settings_view(row)


@router.post("/signals/refresh")
@limiter.limit("3/minute")
def refresh_signals(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Fetch what is due (public feeds respect their intervals and are shared by all companies; the company's own
    news feeds are fetched), match the company's suppliers and locations and update its alerts.
    """

    return external_signals.refresh_company(db, current_user.company_id)
