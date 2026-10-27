from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from api.schemas import BulkResult, DemandBulk, DemandOut, DemandUpload
from core import roi, stock, webhooks
from core.services import demand_history, get_product, refresh_daily_demand
from database.models import DemandHistory, Location, Product, User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(tags=["demand history"])


def _upsert(db: Session, company_id: int, rows) -> BulkResult:
    """
    rows: iterable of (product_id, location_id, date, quantity). Last value
    wins for duplicate (product, location, date) rows. Rows written before
    locations existed (location_id NULL) count as the default location and
    are updated in place, not duplicated.
    """

    default_id = stock.default_location_id(db, company_id)
    latest = {}

    for product_id, location_id, day, quantity in rows:
        latest[(product_id, location_id, day)] = quantity

    if not latest:
        return BulkResult(created=0, updated=0)

    product_ids = sorted({p for p, _, _ in latest})
    dates = [d for _, _, d in latest]
    existing = {}

    for start in range(0, len(product_ids), 5000):
        for row in db.query(DemandHistory).filter(
            DemandHistory.company_id == company_id,
            DemandHistory.product_id.in_(product_ids[start:start + 5000]),
            DemandHistory.date >= min(dates),
            DemandHistory.date <= max(dates),
        ):
            existing[(row.product_id, row.location_id or default_id, row.date)] = row

    created = updated = 0

    for (product_id, location_id, day), quantity in latest.items():
        row = existing.get((product_id, location_id, day))

        if row is None:
            db.add(
                DemandHistory(
                    company_id=company_id,
                    product_id=product_id,
                    location_id=location_id,
                    date=day,
                    quantity=quantity,
                )
            )
            created += 1
        else:
            row.quantity = quantity
            row.location_id = location_id
            updated += 1

    return BulkResult(created=created, updated=updated)


@router.get("/products/{product_id}/demand-history", response_model=List[DemandOut])
@limiter.limit("60/minute")
def read_demand_history(
    request: Request,
    product_id: int,
    days: int = Query(365, ge=1, le=3650),
    location_id: Optional[int] = Query(None, ge=1, description="Omit for every location."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    company_id = current_user.company_id
    get_product(db, company_id, product_id)

    if location_id is not None:
        stock.get_location(db, company_id, location_id)

    default_id = stock.default_location_id(db, company_id)

    return [
        DemandOut(date=row.date, location_id=row.location_id or default_id, quantity=row.quantity)
        for row in demand_history(db, company_id, product_id, days=days, location_id=location_id)
    ]


@router.put("/products/{product_id}/demand-history", response_model=BulkResult)
@limiter.limit("30/minute")
def upload_demand_history(
    request: Request,
    product_id: int,
    payload: DemandUpload,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    company_id = current_user.company_id
    product = get_product(db, company_id, product_id)
    location_id = stock.resolve_location_id(db, company_id, payload.location_id)

    result = _upsert(db, company_id, ((product.id, location_id, p.date, p.quantity) for p in payload.points))

    db.flush()

    if payload.update_daily_demand:
        refresh_daily_demand(db, company_id, [product.id])

    db.commit()
    return result


@router.post("/demand-history/bulk", response_model=BulkResult)
@limiter.limit("10/minute")
def bulk_demand_history(
    request: Request,
    payload: DemandBulk,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Import demand history for many products, matched by product_code and
    (optionally) location_code. Nothing is written if any code is unknown.
    """

    company_id = current_user.company_id
    default_id = stock.default_location_id(db, company_id)

    code_to_id = dict(
        db.query(Product.product_code, Product.id).filter(Product.company_id == company_id).all()
    )
    location_to_id = dict(
        db.query(Location.code, Location.id).filter(Location.company_id == company_id).all()
    )

    unknown_products = sorted({i.product_code for i in payload.items if i.product_code not in code_to_id})
    unknown_locations = sorted(
        {i.location_code for i in payload.items if i.location_code and i.location_code not in location_to_id}
    )

    if unknown_products or unknown_locations:
        errors = [f"Unknown product code: {code}" for code in unknown_products]
        errors += [f"Unknown location code: {code}" for code in unknown_locations]
        raise HTTPException(status_code=422, detail={"errors": errors[:200]})

    rows = [
        (
            code_to_id[i.product_code],
            location_to_id[i.location_code] if i.location_code else default_id,
            i.date,
            i.quantity,
        )
        for i in payload.items
    ]
    result = _upsert(db, company_id, rows)

    db.flush()

    if payload.update_daily_demand:
        refresh_daily_demand(db, company_id, [r[0] for r in rows])

    roi.on_import(db, company_id)  # 3.8: the baseline, if stock exists and none was captured yet
    webhooks.emit_import_completed(db, company_id, "demand_history", result.created, result.updated)
    db.commit()
    return result


@router.delete("/products/{product_id}/demand-history", status_code=204)
@limiter.limit("30/minute")
def clear_demand_history(
    request: Request,
    product_id: int,
    location_id: Optional[int] = Query(None, ge=1, description="Omit to clear every location."),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    company_id = current_user.company_id
    product = get_product(db, company_id, product_id)

    if location_id is not None:
        stock.get_location(db, company_id, location_id)

    for row in demand_history(db, company_id, product.id, days=None, location_id=location_id):
        db.delete(row)

    db.commit()
