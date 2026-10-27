from datetime import date
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from ai import config as ai_config
from api.schemas import AuditLogOut, CurrencyRates, CurrencyRatesOut, SettingsOut, SettingsUpdate
from core import fx
from core.services import get_or_create_settings
from core.stock import get_location
from database.models import AuditLog, User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(tags=["administration"])


def _settings_view(settings) -> SettingsOut:
    """The stored settings plus the AI providers this server offers (read-only)."""

    config = ai_config.load()
    return SettingsOut.model_validate(settings).model_copy(
        update={"ai_server_provider": config.provider, "ai_available_providers": list(config.configured)}
    )


@router.get("/settings", response_model=SettingsOut)
@limiter.limit("60/minute")
def read_settings(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return _settings_view(get_or_create_settings(db, current_user.company_id))


@router.put("/settings", response_model=SettingsOut)
@limiter.limit("20/minute")
def update_settings(
    request: Request,
    payload: SettingsUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    settings = get_or_create_settings(db, current_user.company_id)
    changes = payload.model_dump(exclude_unset=True)

    if changes.get("default_location_id") is not None:
        # Must be one of the caller's own active locations (404 otherwise).
        location = get_location(db, current_user.company_id, changes["default_location_id"])

        if not location.is_active:
            raise HTTPException(status_code=409, detail="The default location must be active.")

    # AI provider override: only providers configured on this server; "default" clears it.
    if "ai_provider" in changes:
        choice = changes.pop("ai_provider")

        if choice == "default":
            settings.ai_provider = None
        elif choice is not None:
            available = ai_config.load().configured

            if choice not in available:
                raise HTTPException(
                    status_code=422,
                    detail=f"AI provider '{choice}' is not configured on this server. Available: {', '.join(available)}.",
                )

            settings.ai_provider = choice

    # FX rates are explicit currency pairs, so the base currency can change at
    # any time: reports then convert into the new base with whatever rates exist.
    for field, value in changes.items():
        if value is not None:
            setattr(settings, field, value)

    # Tariffs (3.6): an empty / null destination country clears the company default.
    if "default_destination_country" in changes:
        settings.default_destination_country = changes["default_destination_country"]

    # HIGH must be the stricter threshold in every pair.
    problems = []

    if settings.supplier_high_reliability > settings.supplier_medium_reliability:
        problems.append("supplier_high_reliability must be ≤ supplier_medium_reliability")

    if settings.supplier_high_lead_time < settings.supplier_medium_lead_time:
        problems.append("supplier_high_lead_time must be ≥ supplier_medium_lead_time")

    if settings.coverage_high_days > settings.coverage_medium_days:
        problems.append("coverage_high_days must be ≤ coverage_medium_days")

    if settings.concentration_high_share < settings.concentration_medium_share:
        problems.append("concentration_high_share must be ≥ concentration_medium_share")

    if problems:
        db.rollback()
        raise HTTPException(status_code=422, detail="; ".join(problems))

    db.commit()
    db.refresh(settings)

    return _settings_view(settings)


def _currency_rates_view(db: Session, company_id: int) -> dict:
    return {
        "base_currency": fx.base_currency(db, company_id),
        "rates": fx.latest_company_rates_to_base(db, company_id),
    }


@router.get("/settings/currency-rates", response_model=CurrencyRatesOut, deprecated=True)
@limiter.limit("60/minute")
def read_currency_rates(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """DEPRECATED: use GET /fx-rates. Today's company rate of each currency to the base currency."""

    return _currency_rates_view(db, current_user.company_id)


@router.put("/settings/currency-rates", response_model=CurrencyRatesOut, deprecated=True)
@limiter.limit("20/minute")
def replace_currency_rates(
    request: Request,
    payload: CurrencyRates,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    DEPRECATED: use POST /fx-rates/bulk. Records each rate to the base
    currency effective today. Rates are dated history now, so currencies not
    listed are no longer deleted.
    """

    company_id = current_user.company_id
    base = fx.base_currency(db, company_id)
    today = date.today()

    for item in payload.rates:
        if item.currency == base:
            raise HTTPException(status_code=422, detail=f"{base} is the base currency; it does not need a rate.")

    _, _, errors = fx.upsert_rates(
        db,
        company_id,
        [
            {"from_currency": r.currency, "to_currency": base, "rate": r.rate_to_base, "effective_date": today}
            for r in payload.rates
        ],
    )

    if errors:
        db.rollback()
        raise HTTPException(status_code=422, detail={"errors": errors[:200]})

    db.commit()
    return _currency_rates_view(db, company_id)


@router.get("/audit-logs", response_model=List[AuditLogOut])
@limiter.limit("30/minute")
def audit_logs(
    request: Request,
    limit: int = Query(200, ge=1, le=1000),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    return (
        db.query(AuditLog)
        .filter(AuditLog.company_id == current_user.company_id)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(limit)
        .all()
    )
