"""
Tariffs and landed cost (3.6): duty rates, landed cost per supplier offer, and
the tariff what-if. Business rules live in core.duty_rates, core.landed_cost
and core.tariff_scenarios; this module is HTTP only.
"""

from datetime import date
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from api.schemas import (
    BulkResult,
    DutyRateBulk,
    DutyRateCreate,
    DutyRateOut,
    DutyRateUpdate,
    LandedCostOut,
    TariffScenarioOut,
    TariffScenarioRequest,
)
from core import countries, duty_rates, landed_cost, tariff_scenarios, webhooks
from database.models import User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(tags=["tariffs"])


# ============================================================
# DUTY RATES
# ============================================================

@router.get("/duty-rates", response_model=List[DutyRateOut])
@limiter.limit("60/minute")
def list_duty_rates(
    request: Request,
    response: Response,
    origin_country: Optional[str] = Query(None, min_length=2, max_length=2),
    destination_country: Optional[str] = Query(None, min_length=2, max_length=2),
    hs_code_prefix: Optional[str] = Query(None, max_length=20),
    active_on: Optional[date] = Query(None, description="Only rates in force on this date."),
    limit: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        rows, total = duty_rates.list_rates(
            db,
            current_user.company_id,
            countries.normalise(origin_country, "origin_country"),
            countries.normalise(destination_country, "destination_country"),
            countries.normalise_hs_prefix(hs_code_prefix),
            active_on,
            limit,
            offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    response.headers["X-Total-Count"] = str(total)
    return rows


@router.post("/duty-rates", response_model=DutyRateOut, status_code=201)
@limiter.limit("60/minute")
def create_duty_rate(
    request: Request,
    payload: DutyRateCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    try:
        rate = duty_rates.create_rate(db, current_user.company_id, payload.model_dump())
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))

    db.commit()
    db.refresh(rate)
    return rate


@router.post("/duty-rates/bulk", response_model=BulkResult)
@limiter.limit("10/minute")
def bulk_upsert_duty_rates(
    request: Request,
    payload: DutyRateBulk,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Create or update duty rates by (hs_code_prefix, origin_country,
    destination_country, effective_from) in one transaction. Nothing is
    written if any row is invalid (errors are listed by row).
    """

    # Only the columns present in the file are written to existing rates.
    items = [item.model_dump(exclude_unset=True) for item in payload.items]
    created, updated, errors = duty_rates.bulk_upsert(db, current_user.company_id, items, payload.update_existing)

    if errors:
        db.rollback()
        raise HTTPException(status_code=422, detail={"errors": errors[:200]})

    webhooks.emit_import_completed(db, current_user.company_id, "duty_rates", created, updated)
    db.commit()
    return BulkResult(created=created, updated=updated)


@router.get("/duty-rates/{rate_id}", response_model=DutyRateOut)
@limiter.limit("60/minute")
def read_duty_rate(
    request: Request,
    rate_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return duty_rates.get_rate(db, current_user.company_id, rate_id)


@router.patch("/duty-rates/{rate_id}", response_model=DutyRateOut)
@limiter.limit("60/minute")
def update_duty_rate(
    request: Request,
    rate_id: int,
    payload: DutyRateUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    try:
        rate = duty_rates.update_rate(db, current_user.company_id, rate_id, payload.model_dump(exclude_unset=True))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))

    db.commit()
    db.refresh(rate)
    return rate


@router.delete("/duty-rates/{rate_id}", status_code=204)
@limiter.limit("30/minute")
def delete_duty_rate(
    request: Request,
    rate_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    duty_rates.delete_rate(db, current_user.company_id, rate_id)
    db.commit()


# ============================================================
# LANDED COST
# ============================================================

@router.get("/landed-cost", response_model=List[LandedCostOut])
@limiter.limit("60/minute")
def read_landed_cost(
    request: Request,
    response: Response,
    product_id: Optional[int] = Query(None, ge=1),
    supplier_id: Optional[int] = Query(None, ge=1),
    location_id: Optional[int] = Query(None, ge=1, description="Receiving location; its country is the destination."),
    on: Optional[date] = Query(None, description="Offers valid, duty rates in force and FX rates of this date; default today."),
    limit: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Landed cost per base unit (unit cost + freight + insurance + duty + fees) of each supplier offer valid on `on`."""

    rows, total = landed_cost.landed_cost_report(
        db, current_user.company_id, product_id, supplier_id, location_id, on, limit, offset
    )
    response.headers["X-Total-Count"] = str(total)
    return rows


# ============================================================
# TARIFF SCENARIO (read-only: VIEWER allowed, like /simulate-scenario)
# ============================================================

@router.post("/tariff-scenarios/simulate", response_model=TariffScenarioOut)
@limiter.limit("10/minute")
def simulate_tariff_scenario(
    request: Request,
    payload: TariffScenarioRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    What if the duty on goods from `origin_country` changes from `effective_from`? Per SKU: landed cost and
    margin before and after, the annual cost impact, and the alternative suppliers that become cheaper.
    Nothing is stored.
    """

    try:
        return tariff_scenarios.simulate(
            db,
            current_user.company_id,
            payload.origin_country,
            increase_percent_points=payload.increase_percent_points,
            rate_multiplier=payload.rate_multiplier,
            effective_from=payload.effective_from,
            destination_country=payload.destination_country,
            hs_code_prefix=payload.hs_code_prefix,
            location_id=payload.location_id,
            limit=payload.limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
