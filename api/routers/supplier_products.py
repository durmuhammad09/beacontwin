"""
Supplier offers: which suppliers sell which products, at what cost and terms.
Business rules live in core.sourcing; this module is HTTP only.
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from api.schemas import (
    BulkResult,
    SupplierProductBulk,
    SupplierProductCreate,
    SupplierProductOut,
    SupplierProductUpdate,
)
from core import sourcing, webhooks
from core.services import get_product, get_supplier
from database.models import SupplierProduct, User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(prefix="/supplier-products", tags=["supplier products"])


def _out(rows: List[SupplierProduct], db: Session, company_id: int) -> List[SupplierProductOut]:
    return [
        SupplierProductOut(
            id=row.id,
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            product_id=product.id,
            product_code=product.product_code,
            product_name=product.name,
            supplier_sku=row.supplier_sku,
            base_uom=product.base_uom,
            purchase_uom=row.purchase_uom,
            uom_factor=row.uom_factor,
            unit_cost=row.unit_cost,
            currency=row.currency,
            lead_time_days=row.lead_time_days,
            effective_lead_time=float(row.lead_time_days if row.lead_time_days is not None else supplier.lead_time),
            moq=row.moq,
            order_multiple=row.order_multiple,
            is_preferred=row.is_preferred,
            valid_from=row.valid_from,
            valid_to=row.valid_to,
            is_active=sourcing.is_active(row),
            updated_at=row.updated_at,
            country_of_origin=row.country_of_origin,
            hs_code=row.hs_code,
            freight_per_unit=row.freight_per_unit,
            insurance_percent=row.insurance_percent,
            other_fees_per_unit=row.other_fees_per_unit,
        )
        for row, supplier, product in sourcing.offers_with_suppliers(db, company_id, rows)
    ]


def _one(db: Session, company_id: int, offer: SupplierProduct) -> SupplierProductOut:
    db.refresh(offer)
    return _out([offer], db, company_id)[0]


@router.get("", response_model=List[SupplierProductOut])
@limiter.limit("60/minute")
def list_offers(
    request: Request,
    response: Response,
    product_id: Optional[int] = Query(None, ge=1),
    supplier_id: Optional[int] = Query(None, ge=1),
    active_only: bool = False,
    limit: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    company_id = current_user.company_id
    query = db.query(SupplierProduct).filter(SupplierProduct.company_id == company_id)

    if product_id is not None:
        get_product(db, company_id, product_id)
        query = query.filter(SupplierProduct.product_id == product_id)

    if supplier_id is not None:
        get_supplier(db, company_id, supplier_id)
        query = query.filter(SupplierProduct.supplier_id == supplier_id)

    if active_only:
        query = query.filter(sourcing.active_filter())

    response.headers["X-Total-Count"] = str(query.count())
    rows = (
        query.order_by(SupplierProduct.product_id, SupplierProduct.is_preferred.desc(), SupplierProduct.supplier_id,
                       SupplierProduct.valid_from)
        .offset(offset)
        .limit(limit)
        .all()
    )

    return _out(rows, db, company_id)


@router.post("", response_model=SupplierProductOut, status_code=201)
@limiter.limit("60/minute")
def create_offer(
    request: Request,
    payload: SupplierProductCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    try:
        offer = sourcing.create_offer(db, current_user.company_id, payload.model_dump())
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))

    db.commit()
    return _one(db, current_user.company_id, offer)


@router.post("/bulk", response_model=BulkResult)
@limiter.limit("10/minute")
def bulk_upsert_offers(
    request: Request,
    payload: SupplierProductBulk,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Create or update offers by (product_code, supplier_name, valid_from) in
    one transaction. Nothing is written if any row is invalid.
    """

    # Only the columns present in the file are written to existing offers.
    items = [item.model_dump(exclude_unset=True) for item in payload.items]

    created, updated, errors = sourcing.bulk_upsert(db, current_user.company_id, items, payload.update_existing)

    if errors:
        db.rollback()
        raise HTTPException(status_code=422, detail={"errors": errors[:200]})

    webhooks.emit_import_completed(db, current_user.company_id, "supplier_products", created, updated)
    db.commit()
    return BulkResult(created=created, updated=updated)


@router.get("/{offer_id}", response_model=SupplierProductOut)
@limiter.limit("60/minute")
def read_offer(
    request: Request,
    offer_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    offer = sourcing.get_offer(db, current_user.company_id, offer_id)
    return _out([offer], db, current_user.company_id)[0]


@router.patch("/{offer_id}", response_model=SupplierProductOut)
@limiter.limit("60/minute")
def update_offer(
    request: Request,
    offer_id: int,
    payload: SupplierProductUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    try:
        offer = sourcing.update_offer(db, current_user.company_id, offer_id, payload.model_dump(exclude_unset=True))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))

    db.commit()
    return _one(db, current_user.company_id, offer)


@router.delete("/{offer_id}", status_code=204)
@limiter.limit("30/minute")
def delete_offer(
    request: Request,
    offer_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    sourcing.delete_offer(db, current_user.company_id, offer_id)
    db.commit()
