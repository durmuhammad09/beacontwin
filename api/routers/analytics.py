"""
Analytics. Every stock report has two views:

    no location_id   network: one row per product, stock summed over all
                     locations, with a per-location breakdown ("locations")
    location_id=X    the same report for one location only
"""

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from api.schemas import AlternativeSupplierRequest, ForecastRequest, ScenarioRequest
from core import services
from core.forecasting import forecast_series
from database.models import User
from database.session import get_db
from security.dependencies import get_current_user
from security.middleware import limiter


router = APIRouter(tags=["analytics"])

LOCATION = Query(None, ge=1, description="Omit for the whole network.")

Breakdown = Literal["at_risk", "all", "none"]
SelectionRule = Literal["PREFERRED", "CHEAPEST", "FASTEST", "BEST_SCORE"]
BREAKDOWN = Query(
    "at_risk",
    description=(
        "Network view only. Per-location rows to include: at_risk (locations needing attention, "
        "default), all (every location; large for many products x locations) or none."
    ),
)


@router.get("/inventory-risk")
@limiter.limit("30/minute")
def inventory_risk(
    request: Request,
    location_id: Optional[int] = LOCATION,
    breakdown: Breakdown = BREAKDOWN,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return services.inventory_risk_report(db, current_user.company_id, location_id=location_id, breakdown=breakdown)


@router.get("/supplier-risk")
@limiter.limit("30/minute")
def supplier_risk(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return services.supplier_risk_report(db, current_user.company_id)


@router.get("/supplier-concentration")
@limiter.limit("30/minute")
def supplier_concentration(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Share of estimated spend and SKUs per supplier, and single-sourced products."""

    return services.supplier_concentration(db, current_user.company_id)


@router.get("/predict-stockout/{product_id}")
@limiter.limit("60/minute")
def predict_stockout(
    request: Request,
    product_id: int,
    location_id: Optional[int] = LOCATION,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return services.stockout_for_product(db, current_user.company_id, product_id, location_id=location_id)


@router.get("/products/{product_id}/forecast")
@limiter.limit("30/minute")
def product_forecast(
    request: Request,
    product_id: int,
    days: int = Query(14, ge=1, le=365),
    location_id: Optional[int] = LOCATION,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return services.product_forecast(db, current_user.company_id, product_id, days, location_id=location_id)


@router.post("/forecast")
@limiter.limit("30/minute")
def adhoc_forecast(
    request: Request,
    payload: ForecastRequest,
    current_user: User = Depends(get_current_user),
):
    try:
        result = forecast_series(payload.historical_demand, payload.forecast_days)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    return {"company_id": current_user.company_id, **result}


@router.get("/replenishment")
@limiter.limit("20/minute")
def replenishment(
    request: Request,
    actionable_only: bool = False,
    location_id: Optional[int] = LOCATION,
    breakdown: Breakdown = BREAKDOWN,
    rule: Optional[SelectionRule] = Query(
        None,
        description=(
            "Supplier selection rule for this report: PREFERRED, CHEAPEST (landed cost in base currency), "
            "FASTEST or BEST_SCORE. Omit to use the company setting."
        ),
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return services.replenishment_report(
        db,
        current_user.company_id,
        actionable_only=actionable_only,
        location_id=location_id,
        breakdown=breakdown,
        rule=rule,
    )


@router.post("/simulate-scenario")
@limiter.limit("20/minute")
def simulate_scenario(
    request: Request,
    payload: ScenarioRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return services.simulate_product(
            db,
            current_user.company_id,
            payload.product_id,
            scenario=payload.scenario_type,
            disruption_days=payload.disruption_days,
            demand_multiplier=payload.demand_multiplier,
            horizon_days=payload.horizon_days,
            runs=payload.monte_carlo_runs,
            replenish=payload.replenish,
            location_id=payload.location_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/find-alternative-suppliers")
@limiter.limit("30/minute")
def find_alternative_suppliers(
    request: Request,
    payload: AlternativeSupplierRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return services.alternative_suppliers(
        db,
        current_user.company_id,
        payload.product_id,
        max_lead_time=payload.max_lead_time,
        min_reliability=payload.min_reliability,
        location_id=payload.location_id,
    )


@router.get("/business-intelligence")
@limiter.limit("20/minute")
def business_intelligence(
    request: Request,
    location_id: Optional[int] = LOCATION,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return services.business_intelligence(db, current_user.company_id, location_id=location_id)
