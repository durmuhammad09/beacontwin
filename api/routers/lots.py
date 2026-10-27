"""
Lots (batches with expiry dates) and the expiry-risk report.
Business rules live in core.lots / core.expiry; this module is HTTP only.
"""

from datetime import date, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from api.schemas import LotBalanceOut, LotCreate, LotOut, LotUpdate
from core import expiry, lots, stock
from core.money import ZERO, q4
from core.services import get_product
from database.models import Location, Lot, LotLevel, Product, User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(tags=["lots and expiry"])


def _status(expiry_date: Optional[date], today: date) -> str:
    if expiry_date is None:
        return "NO_EXPIRY"

    return "EXPIRED" if expiry_date < today else "OK"


def _out_many(db: Session, company_id: int, rows: List[Lot]) -> List[LotOut]:
    """Lots with their balances: two queries for the whole page."""

    today = date.today()
    ids = [lot.id for lot in rows]
    codes = dict(
        db.query(Product.id, Product.product_code)
        .filter(Product.company_id == company_id, Product.id.in_({lot.product_id for lot in rows}))
    ) if rows else {}
    balances = {}

    if ids:
        for lot_id, location_id, location_code, on_hand in (
            db.query(LotLevel.lot_id, LotLevel.location_id, Location.code, LotLevel.on_hand)
            .join(Location, (Location.id == LotLevel.location_id) & (Location.company_id == LotLevel.company_id))
            .filter(LotLevel.company_id == company_id, LotLevel.lot_id.in_(ids), LotLevel.on_hand != 0)
            .order_by(Location.code)
        ):
            balances.setdefault(lot_id, []).append(
                LotBalanceOut(location_id=location_id, location_code=location_code, on_hand=q4(on_hand))
            )

    return [
        LotOut(
            id=lot.id,
            product_id=lot.product_id,
            product_code=codes.get(lot.product_id, ""),
            lot_code=lot.lot_code,
            expiry_date=lot.expiry_date,
            status=_status(lot.expiry_date, today),
            days_to_expiry=(lot.expiry_date - today).days if lot.expiry_date else None,
            received_at=lot.received_at,
            supplier_id=lot.supplier_id,
            on_hand=q4(sum((b.on_hand for b in balances.get(lot.id, [])), ZERO)),
            balances=balances.get(lot.id, []),
        )
        for lot in rows
    ]


@router.get("/lots", response_model=List[LotOut])
@limiter.limit("60/minute")
def list_lots(
    request: Request,
    response: Response,
    product_id: Optional[int] = Query(None, ge=1),
    location_id: Optional[int] = Query(None, ge=1, description="Only lots with stock at this location."),
    expiring_within_days: Optional[int] = Query(
        None, ge=0, le=3650, description="Only lots expiring within this many days (expired lots included)."
    ),
    in_stock: bool = Query(True, description="Only lots with stock (false: every lot, also used up)."),
    limit: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Lots, earliest expiry first, with their stock per location."""

    company_id = current_user.company_id
    query = db.query(Lot).filter(Lot.company_id == company_id)

    if product_id is not None:
        get_product(db, company_id, product_id)
        query = query.filter(Lot.product_id == product_id)

    if location_id is not None:
        stock.get_location(db, company_id, location_id)

    if expiring_within_days is not None:
        query = query.filter(Lot.expiry_date <= date.today() + timedelta(days=expiring_within_days))

    if in_stock or location_id is not None:
        stocked = db.query(LotLevel.lot_id).filter(LotLevel.company_id == company_id, LotLevel.on_hand > 0)

        if location_id is not None:
            stocked = stocked.filter(LotLevel.location_id == location_id)

        query = query.filter(Lot.id.in_(stocked))

    response.headers["X-Total-Count"] = str(query.count())
    rows = (
        query.order_by(Lot.expiry_date.is_(None), Lot.expiry_date, Lot.product_id, Lot.lot_code)
        .offset(offset).limit(limit).all()
    )
    return _out_many(db, company_id, rows)


@router.post("/lots", response_model=LotOut, status_code=201)
@limiter.limit("60/minute")
def create_lot(
    request: Request,
    payload: LotCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Register a lot before its stock arrives (receipts can also create lots)."""

    company_id = current_user.company_id
    product = get_product(db, company_id, payload.product_id)

    if not product.track_lots:
        raise HTTPException(status_code=409, detail=f"{product.product_code} does not track lots.")

    try:
        lot = lots.create_lot(db, company_id, product, payload.lot_code, payload.expiry_date, payload.supplier_id)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))

    db.commit()
    return _out_many(db, company_id, [lot])[0]


@router.get("/lots/{lot_id}", response_model=LotOut)
@limiter.limit("60/minute")
def read_lot(
    request: Request,
    lot_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return _out_many(db, current_user.company_id, [lots.get_lot(db, current_user.company_id, lot_id)])[0]


@router.patch("/lots/{lot_id}", response_model=LotOut)
@limiter.limit("60/minute")
def update_lot(
    request: Request,
    lot_id: int,
    payload: LotUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Correct a lot's expiry date or supplier (recorded in the audit log)."""

    company_id = current_user.company_id
    lot = lots.get_lot(db, company_id, lot_id)
    changes = payload.model_dump(exclude_unset=True)

    if "supplier_id" in changes:
        lots._check_supplier(db, company_id, changes["supplier_id"])

    for field, value in changes.items():
        setattr(lot, field, value)

    db.commit()
    return _out_many(db, company_id, [lot])[0]


@router.get("/expiry-risk")
@limiter.limit("30/minute")
def expiry_risk(
    request: Request,
    location_id: Optional[int] = Query(None, ge=1),
    days: int = Query(30, ge=1, le=730, description="Lots expiring within this many days."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Stock of lot-tracked products that will expire before it is used, if
    demand takes the earliest-expiring lots first (FEFO), plus lots already
    expired. Values at unit cost in the base currency.
    """

    company_id = current_user.company_id

    if location_id is not None:
        stock.get_location(db, company_id, location_id)

    return expiry.expiry_risk_report(db, company_id, location_id, days)
