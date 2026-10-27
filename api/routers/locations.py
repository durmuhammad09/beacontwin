from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import or_
from sqlalchemy.orm import Session

from api.schemas import BulkResult, LocationBulk, LocationCreate, LocationOut, LocationUpdate
from core import billing, geocoding, ledger, stock, webhooks
from database.models import DemandHistory, InventoryLevel, Location, PurchaseOrder, User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(prefix="/locations", tags=["locations"])


def _out(location: Location, default_id: int) -> LocationOut:
    return LocationOut.model_validate(location).model_copy(update={"is_default": location.id == default_id})


def _code_taken(db: Session, company_id: int, code: str, exclude_id: Optional[int] = None) -> bool:
    query = db.query(Location.id).filter(Location.company_id == company_id, Location.code == code)

    if exclude_id is not None:
        query = query.filter(Location.id != exclude_id)

    return query.first() is not None


@router.get("", response_model=List[LocationOut])
@limiter.limit("60/minute")
def list_locations(
    request: Request,
    response: Response,
    active_only: bool = False,
    search: Optional[str] = Query(None, max_length=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    query = db.query(Location).filter(Location.company_id == current_user.company_id)

    if active_only:
        query = query.filter(Location.is_active.is_(True))

    if search:
        pattern = f"%{search.strip()}%"
        query = query.filter(or_(Location.code.ilike(pattern), Location.name.ilike(pattern), Location.city.ilike(pattern)))

    locations = query.order_by(Location.code).all()
    response.headers["X-Total-Count"] = str(len(locations))
    default_id = stock.default_location_id(db, current_user.company_id)

    return [_out(location, default_id) for location in locations]


@router.post("", response_model=LocationOut, status_code=201)
@limiter.limit("60/minute")
def create_location(
    request: Request,
    payload: LocationCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    if _code_taken(db, current_user.company_id, payload.code):
        raise HTTPException(status_code=409, detail="A location with this code already exists.")

    # Plan limit (402; no-op when billing is off).
    billing.check_limit(db, current_user.company_id, "max_locations")

    location = Location(company_id=current_user.company_id, **payload.model_dump())
    geocoding.stamp(location, [k for k, v in payload.model_dump().items() if v is not None])
    db.add(location)
    db.commit()
    db.refresh(location)

    return _out(location, stock.default_location_id(db, current_user.company_id))


@router.post("/bulk", response_model=BulkResult)
@limiter.limit("10/minute")
def bulk_upsert_locations(
    request: Request,
    payload: LocationBulk,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Create or update locations by code in one transaction.
    Nothing is written if any row is invalid.
    """

    company_id = current_user.company_id
    default_id = stock.default_location_id(db, company_id)
    existing = {loc.code: loc for loc in db.query(Location).filter(Location.company_id == company_id)}

    errors, seen = [], set()

    for index, item in enumerate(payload.items, start=1):
        if item.code in seen:
            errors.append(f"Row {index}: duplicate location code '{item.code}' in file.")

        seen.add(item.code)

        if item.code in existing and not payload.update_existing:
            errors.append(f"Row {index}: location '{item.code}' already exists.")

        current = existing.get(item.code)

        if current is not None and current.id == default_id and not item.is_active:
            errors.append(f"Row {index}: '{item.code}' is the default location and cannot be deactivated.")

    if errors:
        raise HTTPException(status_code=422, detail={"errors": errors[:200]})

    # Plan limit for the new locations, before anything is written (402).
    billing.check_limit(db, company_id, "max_locations", adding=sum(1 for item in payload.items if item.code not in existing))

    created = updated = 0

    for item in payload.items:
        location = existing.get(item.code)

        if location is None:
            new = Location(company_id=company_id, **item.model_dump())
            geocoding.stamp(new, [k for k, v in item.model_dump().items() if v is not None])
            db.add(new)
            created += 1
        else:
            values = item.model_dump(exclude={"code"})

            for field, value in values.items():
                setattr(location, field, value)

            geocoding.stamp(location, list(values))
            updated += 1

    webhooks.emit_import_completed(db, current_user.company_id, "locations", created, updated)
    db.commit()
    return BulkResult(created=created, updated=updated)


@router.get("/{location_id}", response_model=LocationOut)
@limiter.limit("60/minute")
def read_location(
    request: Request,
    location_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    location = stock.get_location(db, current_user.company_id, location_id)
    return _out(location, stock.default_location_id(db, current_user.company_id))


@router.patch("/{location_id}", response_model=LocationOut)
@limiter.limit("60/minute")
def update_location(
    request: Request,
    location_id: int,
    payload: LocationUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    company_id = current_user.company_id
    location = stock.get_location(db, company_id, location_id)
    default_id = stock.default_location_id(db, company_id)
    changes = payload.model_dump(exclude_unset=True)

    for field in ("code", "name", "type", "is_active"):
        if field in changes and changes[field] is None:
            raise HTTPException(status_code=422, detail=f"{field} cannot be empty.")

    if changes.get("code") and _code_taken(db, company_id, changes["code"], exclude_id=location.id):
        raise HTTPException(status_code=409, detail="A location with this code already exists.")

    if changes.get("is_active") is False and location.id == default_id:
        raise HTTPException(
            status_code=409,
            detail="The default location cannot be deactivated. Choose another default in Settings first.",
        )

    latitude = changes.get("latitude", location.latitude)
    longitude = changes.get("longitude", location.longitude)

    if (latitude is None) != (longitude is None):
        raise HTTPException(status_code=422, detail="latitude and longitude must be given together.")

    for field, value in changes.items():
        setattr(location, field, value)

    geocoding.stamp(location, changes)
    db.commit()
    db.refresh(location)

    return _out(location, default_id)


@router.delete("/{location_id}", status_code=204)
@limiter.limit("30/minute")
def delete_location(
    request: Request,
    location_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    company_id = current_user.company_id
    location = stock.get_location(db, company_id, location_id)

    if location.id == stock.default_location_id(db, company_id):
        raise HTTPException(status_code=409, detail="The default location cannot be deleted.")

    stocked = (
        db.query(InventoryLevel.id)
        .filter(
            InventoryLevel.company_id == company_id,
            InventoryLevel.location_id == location.id,
            (InventoryLevel.on_hand > 0) | (InventoryLevel.reserved > 0),
        )
        .count()
    )
    orders = (
        db.query(PurchaseOrder.id)
        .filter(PurchaseOrder.company_id == company_id, PurchaseOrder.location_id == location.id)
        .count()
    )
    history = (
        db.query(DemandHistory.id)
        .filter(DemandHistory.company_id == company_id, DemandHistory.location_id == location.id)
        .limit(1)
        .count()
    )

    movements = ledger.has_movements(db, company_id, location_id=location.id)

    if stocked or orders or history or movements:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{location.code} holds stock for {stocked} product(s), {orders} purchase order(s)"
                f"{' and demand history' if history else ''}"
                f"{' and stock movements in the inventory ledger' if movements else ''}. "
                "Deactivate it instead of deleting it."
            ),
        )

    db.query(InventoryLevel).filter(
        InventoryLevel.company_id == company_id, InventoryLevel.location_id == location.id
    ).delete()
    db.delete(location)
    db.commit()
