from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from api.schemas import BulkResult, InventoryBulk, InventoryLevelOut, InventoryLevelSet
from core import ledger, roi, stock, webhooks
from core.money import q4
from core.services import get_product
from database.models import InventoryLevel, Location, Product, User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(prefix="/inventory-levels", tags=["inventory levels"])


def _out(level: InventoryLevel, product: Product, location: Location) -> InventoryLevelOut:
    return InventoryLevelOut(
        product_id=product.id,
        product_code=product.product_code,
        product_name=product.name,
        base_uom=product.base_uom,
        location_id=location.id,
        location_code=location.code,
        on_hand=q4(level.on_hand),
        reserved=q4(level.reserved),
        available=q4(stock.available(q4(level.on_hand), q4(level.reserved))),
        safety_stock_override=q4(level.safety_stock_override),
        updated_at=level.updated_at,
    )


@router.get("", response_model=List[InventoryLevelOut])
@limiter.limit("60/minute")
def list_levels(
    request: Request,
    response: Response,
    product_id: Optional[int] = Query(None, ge=1),
    location_id: Optional[int] = Query(None, ge=1),
    limit: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    company_id = current_user.company_id

    # Joins are on (company_id, id) so a row can only ever pair with its
    # own company's product and location.
    query = (
        db.query(InventoryLevel, Product, Location)
        .join(Product, (Product.id == InventoryLevel.product_id) & (Product.company_id == InventoryLevel.company_id))
        .join(Location, (Location.id == InventoryLevel.location_id) & (Location.company_id == InventoryLevel.company_id))
        .filter(InventoryLevel.company_id == company_id)
    )

    if product_id is not None:
        get_product(db, company_id, product_id)
        query = query.filter(InventoryLevel.product_id == product_id)

    if location_id is not None:
        stock.get_location(db, company_id, location_id)
        query = query.filter(InventoryLevel.location_id == location_id)

    response.headers["X-Total-Count"] = str(query.count())
    rows = query.order_by(Product.product_code, Location.code).offset(offset).limit(limit).all()

    return [_out(level, product, location) for level, product, location in rows]


@router.put("", response_model=InventoryLevelOut)
@limiter.limit("120/minute")
def set_level(
    request: Request,
    payload: InventoryLevelSet,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Set reservations and the safety-stock override directly. Setting
    on_hand is a manual stock edit: it needs reason_code and is recorded as
    an ADJUSTMENT in the inventory ledger.
    """

    company_id = current_user.company_id
    product = get_product(db, company_id, payload.product_id)
    location_id = stock.resolve_location_id(db, company_id, payload.location_id)

    sent = payload.model_fields_set
    fields = payload.model_dump(include={"reserved", "safety_stock_override"}, exclude_unset=True)

    for name in ("on_hand", "reserved"):
        if name in sent and getattr(payload, name) is None:
            raise HTTPException(status_code=422, detail=f"{name} cannot be null.")

    if "on_hand" in sent:
        if not payload.reason_code:
            raise HTTPException(
                status_code=422,
                detail="Changing on_hand is a stock adjustment: reason_code is required "
                       f"({', '.join(ledger.REASONS)}).",
            )

        try:
            ledger.set_to(
                db, company_id, product.id, location_id, payload.on_hand,
                user_id=current_user.id, reason_code=payload.reason_code, reference_type="MANUAL",
                note=payload.note,
            )
        except ValueError as exc:
            db.rollback()
            raise HTTPException(status_code=422, detail=str(exc))

    level = stock.set_level(db, company_id, product.id, location_id, **fields)
    db.commit()
    db.refresh(level)

    return _out(level, product, stock.get_location(db, company_id, location_id))


@router.post("/bulk", response_model=BulkResult)
@limiter.limit("10/minute")
def bulk_set_levels(
    request: Request,
    payload: InventoryBulk,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Stock count upload: set stock by product code and location code in one
    transaction. Each product and location whose quantity changes gets a
    COUNT row in the inventory ledger (reason_code, default CORRECTION).
    Nothing is written if any row is invalid.
    """

    company_id = current_user.company_id

    products, tracked = {}, set()

    for code, product_id, track_lots in db.query(Product.product_code, Product.id, Product.track_lots).filter(
        Product.company_id == company_id
    ):
        products[code] = product_id

        if track_lots:
            tracked.add(product_id)

    locations = dict(
        db.query(Location.code, Location.id).filter(Location.company_id == company_id).all()
    )

    errors, seen, resolved = [], set(), []

    for index, item in enumerate(payload.items, start=1):
        product_id = products.get(item.product_code)
        location_id = locations.get(item.location_code)

        if product_id is None:
            errors.append(f"Row {index}: unknown product code '{item.product_code}'.")

        if location_id is None:
            errors.append(f"Row {index}: unknown location code '{item.location_code}'.")

        if product_id in tracked and not item.lot_code:
            errors.append(f"Row {index}: {item.product_code} tracks lots; give the lot code (one row per lot).")

        if product_id is not None and product_id not in tracked and (item.lot_code or item.expiry_date):
            errors.append(f"Row {index}: {item.product_code} does not track lots; leave lot code and expiry empty.")

        key = (item.product_code, item.location_code, item.lot_code)

        if key in seen:
            lot = f" lot {item.lot_code}" if item.lot_code else ""
            errors.append(f"Row {index}: duplicate row for {item.product_code}{lot} at {item.location_code}.")

        seen.add(key)

        if product_id and location_id:
            resolved.append((item, product_id, location_id))

    if errors:
        raise HTTPException(status_code=422, detail={"errors": errors[:200]})

    product_ids = sorted({product_id for _, product_id, _ in resolved})
    existed = set()

    for start in range(0, len(product_ids), 5000):
        existed.update(
            db.query(InventoryLevel.product_id, InventoryLevel.location_id)
            .filter(InventoryLevel.company_id == company_id, InventoryLevel.product_id.in_(product_ids[start:start + 5000]))
            .all()
        )

    # Stock changes go through the ledger (creates and locks the stock rows).
    # Lot-tracked products: each row is a count of one lot at one location.
    note = payload.note or "Stock levels import"

    try:
        ledger.set_many(
            db, company_id, [(p, loc, item.on_hand) for item, p, loc in resolved if p not in tracked],
            type_="COUNT", reason_code=payload.reason_code, user_id=current_user.id,
            reference_type="IMPORT", note=note,
        )

        lot_rows = [r for r in resolved if r[1] in tracked]
        # Stock rows locked in id order first (the order every multi-row writer uses).
        stock.lock_levels(db, company_id, [(p, loc) for _, p, loc in lot_rows])

        for item, p, loc in lot_rows:
            ledger.set_to(
                db, company_id, p, loc, item.on_hand, type_="COUNT", reason_code=payload.reason_code,
                user_id=current_user.id, reference_type="IMPORT", note=note,
                lot_code=item.lot_code, expiry_date=item.expiry_date,
            )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))

    levels = {}

    for start in range(0, len(product_ids), 5000):
        for level in db.query(InventoryLevel).filter(
            InventoryLevel.company_id == company_id, InventoryLevel.product_id.in_(product_ids[start:start + 5000])
        ):
            levels[(level.product_id, level.location_id)] = level

    created = updated = 0

    for item, product_id, location_id in resolved:
        level = levels[(product_id, location_id)]
        sent = item.model_fields_set

        if "reserved" in sent and item.reserved is not None:
            level.reserved = item.reserved

        if "safety_stock_override" in sent:
            level.safety_stock_override = item.safety_stock_override

        if (product_id, location_id) in existed:
            updated += 1
        else:
            created += 1

    roi.on_import(db, company_id)  # 3.8: the onboarding baseline, captured once after the first stock import
    webhooks.emit_import_completed(db, current_user.company_id, "inventory_levels", created, updated)
    db.commit()

    return BulkResult(created=created, updated=updated)
