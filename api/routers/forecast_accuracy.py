"""
Forecast accuracy: how good are the published forecasts, per product, location
and model, and which model suits each product (backtest). See core.forecast_accuracy.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from api.schemas import BacktestRequest
from core import forecast_accuracy, services, stock
from database.models import User
from database.session import get_db, utcnow
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(tags=["forecast accuracy"])

WINDOW = Query(30, description="Days looked back: 7, 30 or 90.")
LOCATION = Query(None, ge=1, description="Omit for the whole network.")


def _check_location(db: Session, company_id: int, location_id: Optional[int]) -> None:
    if location_id is not None:
        stock.get_location(db, company_id, location_id)  # 404 for another company's location


def _window(value: int) -> int:
    if value not in forecast_accuracy.WINDOWS:
        raise HTTPException(status_code=422, detail="window_days must be 7, 30 or 90.")

    return value


@router.get("/forecast-accuracy")
@limiter.limit("60/minute")
def accuracy(
    request: Request,
    window_days: int = WINDOW,
    location_id: Optional[int] = LOCATION,
    limit: int = Query(10, ge=1, le=forecast_accuracy.WORST_LIMIT_MAX, description="Worst products to list."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Latest MAPE / WMAPE / bias / coverage for 7, 30 and 90 days, per model, and the worst products."""

    _check_location(db, current_user.company_id, location_id)
    return forecast_accuracy.accuracy_report(
        db, current_user.company_id, _window(window_days), location_id=location_id, limit=limit
    )


@router.get("/forecast-accuracy/trend")
@limiter.limit("60/minute")
def accuracy_trend(
    request: Request,
    window_days: int = WINDOW,
    days: int = Query(90, ge=7, le=400, description="How far back the trend goes."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Company-level accuracy per day (oldest first): the WMAPE trend."""

    return forecast_accuracy.accuracy_trend(
        db, current_user.company_id, _window(window_days), days, today=utcnow().date()
    )


@router.get("/forecast-accuracy/products/{product_id}")
@limiter.limit("60/minute")
def product_accuracy(
    request: Request,
    product_id: int,
    location_id: Optional[int] = LOCATION,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    services.get_product(db, current_user.company_id, product_id)
    _check_location(db, current_user.company_id, location_id)
    return forecast_accuracy.product_accuracy(db, current_user.company_id, product_id, location_id)


@router.get("/forecast-models")
@limiter.limit("60/minute")
def forecast_models(
    request: Request,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The model chosen for each product by backtesting, with the reason."""

    return forecast_accuracy.list_selections(db, current_user.company_id, limit, offset)


@router.post("/forecast/backtest")
@limiter.limit("10/minute")
def backtest(
    request: Request,
    payload: BacktestRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Rolling-origin backtest of Holt-Winters, Holt, mean and seasonal naive on the
    product's history (last 180 days; at most 6 folds x 14 days). The best model by
    WMAPE and the reason are returned; apply=true stores it for the product.
    """

    company_id = current_user.company_id
    product = services.get_product(db, company_id, payload.product_id)
    _check_location(db, company_id, payload.location_id)

    if payload.apply and payload.location_id is not None:
        raise HTTPException(status_code=422, detail="apply is only supported for the network series (omit location_id).")

    series = services.demand_series(
        db, company_id, product.id, days=forecast_accuracy.HISTORY_DAYS, location_id=payload.location_id
    )

    try:
        result = forecast_accuracy.backtest([q for _, q in series], payload.horizon, payload.folds)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    applied = False

    if payload.apply:
        forecast_accuracy.save_selection(db, company_id, product.id, result)
        db.commit()
        applied = True

    return {
        "product_id": product.id, "product_code": product.product_code, "location_id": payload.location_id,
        "applied": applied, **result,
    }

