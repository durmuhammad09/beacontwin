from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from api.schemas import BulkResult, SupplierBulk, SupplierCreate, SupplierOut, SupplierUpdate
from core import geocoding, supplier_portal, webhooks
from core.services import get_supplier
from database.models import Product, PurchaseOrder, Supplier, SupplierProduct, User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(prefix="/suppliers", tags=["suppliers"])


def _name_taken(db: Session, company_id: int, name: str, exclude_id: Optional[int] = None) -> bool:
    query = db.query(Supplier.id).filter(
        Supplier.company_id == company_id,
        func.lower(Supplier.name) == name.lower(),
    )

    if exclude_id is not None:
        query = query.filter(Supplier.id != exclude_id)

    return query.first() is not None


@router.get("", response_model=List[SupplierOut])
@limiter.limit("60/minute")
def list_suppliers(
    request: Request,
    response: Response,
    limit: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    search: Optional[str] = Query(None, max_length=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    query = db.query(Supplier).filter(Supplier.company_id == current_user.company_id)

    if search:
        pattern = f"%{search.strip()}%"
        query = query.filter(or_(Supplier.name.ilike(pattern), Supplier.location.ilike(pattern)))

    response.headers["X-Total-Count"] = str(query.count())

    return query.order_by(Supplier.id).offset(offset).limit(limit).all()


@router.post("", response_model=SupplierOut, status_code=201)
@limiter.limit("60/minute")
def create_supplier(
    request: Request,
    payload: SupplierCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    if _name_taken(db, current_user.company_id, payload.name):
        raise HTTPException(status_code=409, detail="A supplier with this name already exists.")

    supplier = Supplier(company_id=current_user.company_id, **payload.model_dump())
    geocoding.stamp(supplier, [k for k, v in payload.model_dump().items() if v is not None])
    db.add(supplier)
    db.commit()
    db.refresh(supplier)

    return supplier


@router.post("/bulk", response_model=BulkResult)
@limiter.limit("10/minute")
def bulk_upsert_suppliers(
    request: Request,
    payload: SupplierBulk,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Create or update suppliers by name in one transaction.
    """

    company_id = current_user.company_id

    existing = {
        s.name.lower(): s
        for s in db.query(Supplier).filter(Supplier.company_id == company_id).all()
    }

    seen = set()
    errors = []

    for index, item in enumerate(payload.items, start=1):
        key = item.name.lower()

        if key in seen:
            errors.append(f"Row {index}: duplicate supplier name '{item.name}' in file.")

        seen.add(key)

        if key in existing and not payload.update_existing:
            errors.append(f"Row {index}: supplier '{item.name}' already exists.")

    if errors:
        raise HTTPException(status_code=422, detail={"errors": errors[:200]})

    created = updated = 0

    for item in payload.items:
        supplier = existing.get(item.name.lower())

        if supplier is None:
            new = Supplier(company_id=company_id, **item.model_dump())
            geocoding.stamp(new, [k for k, v in item.model_dump().items() if v is not None])
            db.add(new)
            created += 1
        else:
            supplier.location = item.location
            supplier.lead_time = item.lead_time
            supplier.reliability = item.reliability
            updated += 1

    webhooks.emit_import_completed(db, current_user.company_id, "suppliers", created, updated)
    db.commit()

    return BulkResult(created=created, updated=updated)


@router.get("/{supplier_id}", response_model=SupplierOut)
@limiter.limit("60/minute")
def read_supplier(
    request: Request,
    supplier_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return get_supplier(db, current_user.company_id, supplier_id)


@router.patch("/{supplier_id}", response_model=SupplierOut)
@limiter.limit("60/minute")
def update_supplier(
    request: Request,
    supplier_id: int,
    payload: SupplierUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    supplier = get_supplier(db, current_user.company_id, supplier_id)
    changes = payload.model_dump(exclude_unset=True)

    if "name" in changes:
        if not changes["name"]:
            raise HTTPException(status_code=422, detail="Supplier name is required.")

        if _name_taken(db, current_user.company_id, changes["name"], exclude_id=supplier.id):
            raise HTTPException(status_code=409, detail="A supplier with this name already exists.")

    for field, value in changes.items():
        if field in ("lead_time", "reliability") and value is None:
            continue

        setattr(supplier, field, value)

    if (supplier.latitude is None) != (supplier.longitude is None):
        raise HTTPException(status_code=422, detail="latitude and longitude must be given together.")

    geocoding.stamp(supplier, changes)
    db.commit()
    db.refresh(supplier)

    return supplier


@router.delete("/{supplier_id}", status_code=204)
@limiter.limit("30/minute")
def delete_supplier(
    request: Request,
    supplier_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    supplier = get_supplier(db, current_user.company_id, supplier_id)

    in_use = (
        db.query(Product.id)
        .filter(Product.company_id == current_user.company_id, Product.supplier_id == supplier.id)
        .count()
    )

    # 3.9: any order not yet received or cancelled (drafts and orders waiting for approval too).
    open_orders = (
        db.query(PurchaseOrder.id)
        .filter(
            PurchaseOrder.company_id == current_user.company_id, PurchaseOrder.supplier_id == supplier.id,
            PurchaseOrder.status.notin_(("RECEIVED", "CANCELLED")),
        )
        .count()
    )

    if in_use or open_orders:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Supplier is used by {in_use} product(s) and {open_orders} open purchase order(s). "
                "Reassign them first."
            ),
        )

    (
        db.query(PurchaseOrder)
        .filter(PurchaseOrder.company_id == current_user.company_id, PurchaseOrder.supplier_id == supplier.id)
        .update({PurchaseOrder.supplier_id: None})
    )

    # 3.9: its supplier portal contacts (and their sessions) go with it.
    supplier_portal.delete_supplier_contacts(db, current_user.company_id, supplier.id)

    # Its offers go with it (it is nobody's preferred supplier at this point).
    db.query(SupplierProduct).filter(
        SupplierProduct.company_id == current_user.company_id, SupplierProduct.supplier_id == supplier.id
    ).delete()

    db.delete(supplier)
    db.commit()
