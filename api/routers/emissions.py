"""
ESG (3.7): emission factors, supplier lanes and the Scope 3 emissions ESTIMATE. Business rules live in
core.emission_factors and core.emissions; this module is HTTP only. Every emissions result is labelled
as an estimate with its method.
"""

import csv
import io
from datetime import date
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from api.schemas import (
    BulkResult,
    EmissionEstimateOut,
    EmissionFactorBulk,
    EmissionFactorCreate,
    EmissionFactorOut,
    EmissionFactorUpdate,
    SupplierLaneBulk,
    SupplierLaneCreate,
    SupplierLaneOut,
    SupplierLaneUpdate,
    SwitchOptionsOut,
)
from core import countries, emission_factors, emissions, webhooks
from database.models import User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(tags=["esg"])

EXPORT_LIMIT = 100_000


# ============================================================
# EMISSION FACTORS
# ============================================================

@router.get("/emission-factors", response_model=List[EmissionFactorOut])
@limiter.limit("60/minute")
def list_emission_factors(
    request: Request,
    response: Response,
    kind: Optional[Literal["SPEND", "TRANSPORT"]] = Query(None),
    mode: Optional[Literal["ROAD", "RAIL", "SEA", "AIR"]] = Query(None),
    country: Optional[str] = Query(None, min_length=2, max_length=2),
    active_on: Optional[date] = Query(None, description="Only factors in force on this date."),
    limit: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        rows, total = emission_factors.list_factors(
            db, current_user.company_id, kind, mode, countries.normalise(country, "country"), active_on, limit, offset
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    response.headers["X-Total-Count"] = str(total)
    return rows


@router.post("/emission-factors", response_model=EmissionFactorOut, status_code=201)
@limiter.limit("60/minute")
def create_emission_factor(
    request: Request,
    payload: EmissionFactorCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    try:
        factor = emission_factors.create_factor(db, current_user.company_id, payload.model_dump())
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))

    db.commit()
    db.refresh(factor)
    return factor


@router.post("/emission-factors/bulk", response_model=BulkResult)
@limiter.limit("10/minute")
def bulk_upsert_emission_factors(
    request: Request,
    payload: EmissionFactorBulk,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Create or update factors by (kind, category or mode, country, valid_from) in one transaction. Import only
    factors you are licensed to use. Nothing is written if any row is invalid (errors are listed by row).
    """

    items = [item.model_dump() for item in payload.items]
    created, updated, errors = emission_factors.bulk_upsert_factors(db, current_user.company_id, items, payload.update_existing)

    if errors:
        db.rollback()
        raise HTTPException(status_code=422, detail={"errors": errors[:200]})

    webhooks.emit_import_completed(db, current_user.company_id, "emission_factors", created, updated)
    db.commit()
    return BulkResult(created=created, updated=updated)


@router.get("/emission-factors/{factor_id}", response_model=EmissionFactorOut)
@limiter.limit("60/minute")
def read_emission_factor(
    request: Request,
    factor_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return emission_factors.get_factor(db, current_user.company_id, factor_id)


@router.patch("/emission-factors/{factor_id}", response_model=EmissionFactorOut)
@limiter.limit("60/minute")
def update_emission_factor(
    request: Request,
    factor_id: int,
    payload: EmissionFactorUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    try:
        factor = emission_factors.update_factor(db, current_user.company_id, factor_id, payload.model_dump(exclude_unset=True))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))

    db.commit()
    db.refresh(factor)
    return factor


@router.delete("/emission-factors/{factor_id}", status_code=204)
@limiter.limit("30/minute")
def delete_emission_factor(
    request: Request,
    factor_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    emission_factors.delete_factor(db, current_user.company_id, factor_id)
    db.commit()


# ============================================================
# SUPPLIER LANES
# ============================================================

@router.get("/supplier-lanes", response_model=List[SupplierLaneOut])
@limiter.limit("60/minute")
def list_supplier_lanes(
    request: Request,
    response: Response,
    supplier_id: Optional[int] = Query(None, ge=1),
    location_id: Optional[int] = Query(None, ge=1),
    limit: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rows, total = emission_factors.list_lanes(db, current_user.company_id, supplier_id, location_id, limit, offset)
    response.headers["X-Total-Count"] = str(total)
    return rows


@router.post("/supplier-lanes", response_model=SupplierLaneOut, status_code=201)
@limiter.limit("60/minute")
def create_supplier_lane(
    request: Request,
    payload: SupplierLaneCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    lane = emission_factors.create_lane(db, current_user.company_id, payload.model_dump())
    db.commit()
    db.refresh(lane)
    return lane


@router.post("/supplier-lanes/bulk", response_model=BulkResult)
@limiter.limit("10/minute")
def bulk_upsert_supplier_lanes(
    request: Request,
    payload: SupplierLaneBulk,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Create or update lanes by (supplier, location). Suppliers by id or name, locations by id or code. Nothing is
    written if any row is invalid.
    """

    # Only the columns present in the file are written to existing lanes.
    items = [item.model_dump(exclude_unset=True) for item in payload.items]
    created, updated, errors = emission_factors.bulk_upsert_lanes(db, current_user.company_id, items, payload.update_existing)

    if errors:
        db.rollback()
        raise HTTPException(status_code=422, detail={"errors": errors[:200]})

    webhooks.emit_import_completed(db, current_user.company_id, "supplier_lanes", created, updated)
    db.commit()
    return BulkResult(created=created, updated=updated)


@router.get("/supplier-lanes/{lane_id}", response_model=SupplierLaneOut)
@limiter.limit("60/minute")
def read_supplier_lane(
    request: Request,
    lane_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return emission_factors.get_lane(db, current_user.company_id, lane_id)


@router.patch("/supplier-lanes/{lane_id}", response_model=SupplierLaneOut)
@limiter.limit("60/minute")
def update_supplier_lane(
    request: Request,
    lane_id: int,
    payload: SupplierLaneUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    try:
        lane = emission_factors.update_lane(db, current_user.company_id, lane_id, payload.model_dump(exclude_unset=True))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))

    db.commit()
    db.refresh(lane)
    return lane


@router.delete("/supplier-lanes/{lane_id}", status_code=204)
@limiter.limit("30/minute")
def delete_supplier_lane(
    request: Request,
    lane_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    emission_factors.delete_lane(db, current_user.company_id, lane_id)
    db.commit()


# ============================================================
# EMISSIONS (ESTIMATE; read-only: VIEWER allowed)
# ============================================================

def _estimate(db, company_id, date_from, date_to, period, group_by, detour_factor, limit, offset) -> dict:
    try:
        return emissions.estimate(db, company_id, date_from, date_to, period, group_by, detour_factor, limit, offset)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/emissions", response_model=EmissionEstimateOut)
@limiter.limit("20/minute")
def read_emissions(
    request: Request,
    period: Literal["month", "quarter", "year"] = Query("month", description="Bucket of the trend and of group_by=month."),
    date_from: Optional[date] = Query(None, alias="from", description="First order date; default 12 months before `to`."),
    date_to: Optional[date] = Query(None, alias="to", description="Last order date; default today."),
    group_by: Literal["supplier", "product", "month"] = Query("supplier"),
    detour_factor: Optional[float] = Query(None, ge=1, le=3, description="Distance = great-circle x this; default 1.25."),
    limit: int = Query(100, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    ESTIMATED Scope 3 emissions (purchased goods spend-based + inbound transport) of the non-cancelled purchase
    orders in the period, in tCO2e, per supplier, product or period, with coverage and the data gaps. An
    estimate from your own factors: see `method`.
    """

    return _estimate(db, current_user.company_id, date_from, date_to, period, group_by, detour_factor, limit, offset)


@router.get("/emissions/export.csv")
@limiter.limit("10/minute")
def export_emissions(
    request: Request,
    period: Literal["month", "quarter", "year"] = Query("month"),
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    group_by: Literal["supplier", "product", "month"] = Query("supplier"),
    detour_factor: Optional[float] = Query(None, ge=1, le=3),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The same estimate as CSV for reporting (no personal data). Every line says it is an estimate and the method."""

    result = _estimate(db, current_user.company_id, date_from, date_to, period, group_by, detour_factor, EXPORT_LIMIT, 0)
    db.close()

    def chunks():
        for line in emissions.csv_rows(result):
            buffer = io.StringIO()
            csv.writer(buffer).writerow(line)
            yield buffer.getvalue()

    filename = f"emissions-estimate-{group_by}-{result['from_date']}-{result['to_date']}.csv"
    return StreamingResponse(
        chunks(), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/emissions/products/{product_id}/switch-options", response_model=SwitchOptionsOut)
@limiter.limit("20/minute")
def read_switch_options(
    request: Request,
    product_id: int,
    location_id: Optional[int] = Query(None, ge=1, description="Receiving location; default: the default location."),
    on: Optional[date] = Query(None, description="Offers valid, factors and FX rates of this date; default today."),
    detour_factor: Optional[float] = Query(None, ge=1, le=3),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Switch-supplier comparison for one product: landed cost versus ESTIMATED emissions per base unit for each
    supplier with a valid offer, the differences to the current supplier and the cost per tonne CO2e avoided.
    """

    try:
        return emissions.switch_options(db, current_user.company_id, product_id, location_id, on, detour_factor)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
