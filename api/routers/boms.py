"""
Bills of materials: lines (CRUD and import), the exploded tree of a product
and the where-used view. Business rules live in core.bom / core.bom_reports;
this module is HTTP only.
"""

from datetime import date
from decimal import Decimal
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from api.schemas import BomBulk, BomLineCreate, BomLineOut, BomLineUpdate, BulkResult
from core import bom, bom_reports, webhooks
from core.services import get_product
from database.models import BomLine, User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(tags=["bills of materials"])


@router.get("/boms", response_model=List[BomLineOut])
@limiter.limit("60/minute")
def list_bom_lines(
    request: Request,
    response: Response,
    parent_id: Optional[int] = Query(None, ge=1, description="Lines of this product's bill of materials."),
    component_id: Optional[int] = Query(None, ge=1, description="Lines using this component (one level)."),
    active_only: bool = Query(False, description="Only lines valid today."),
    limit: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    company_id = current_user.company_id
    query = db.query(BomLine).filter(BomLine.company_id == company_id)

    for product_id, column in ((parent_id, BomLine.parent_product_id), (component_id, BomLine.component_product_id)):
        if product_id is not None:
            get_product(db, company_id, product_id)
            query = query.filter(column == product_id)

    if active_only:
        query = query.filter(bom.active_filter())

    response.headers["X-Total-Count"] = str(query.count())
    rows = query.order_by(BomLine.parent_product_id, BomLine.component_product_id, BomLine.valid_from, BomLine.id)
    return bom.lines_out(db, company_id, rows.offset(offset).limit(limit).all())


@router.post("/boms", response_model=BomLineOut, status_code=201)
@limiter.limit("60/minute")
def create_bom_line(
    request: Request,
    payload: BomLineCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Add a component to a product's bill of materials (409 on a cycle, overlap or wrong product type)."""

    try:
        line = bom.create_line(db, current_user.company_id, payload.model_dump())
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))

    db.commit()
    return bom.lines_out(db, current_user.company_id, [line])[0]


@router.post("/boms/bulk", response_model=BulkResult)
@limiter.limit("10/minute")
def bulk_upsert_bom_lines(
    request: Request,
    payload: BomBulk,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Import lines by product code in one transaction. A row with the same
    parent, component and valid_from as an existing line updates it.
    Nothing is written if any row is invalid.
    """

    created, updated, errors = bom.bulk_upsert(
        db, current_user.company_id, [item.model_dump() for item in payload.items], payload.update_existing
    )

    if errors:
        db.rollback()
        raise HTTPException(status_code=422, detail={"errors": errors[:200]})

    webhooks.emit_import_completed(db, current_user.company_id, "boms", created, updated)
    db.commit()
    return BulkResult(created=created, updated=updated)


@router.get("/boms/where-used")
@limiter.limit("30/minute")
def where_used(
    request: Request,
    component_id: Optional[int] = Query(None, ge=1, description="Products that need this component (any level)."),
    supplier_id: Optional[int] = Query(None, ge=1, description="Products that need components from this supplier."),
    finished_only: bool = Query(False, description="Only FINISHED products."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Which products are affected if a component (or a supplier's components) is short, with paths and risk."""

    try:
        return bom_reports.where_used(
            db, current_user.company_id, component_id=component_id, supplier_id=supplier_id, finished_only=finished_only
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/boms/{bom_id}", response_model=BomLineOut)
@limiter.limit("60/minute")
def read_bom_line(
    request: Request,
    bom_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return bom.lines_out(db, current_user.company_id, [bom.get_line(db, current_user.company_id, bom_id)])[0]


@router.patch("/boms/{bom_id}", response_model=BomLineOut)
@limiter.limit("60/minute")
def update_bom_line(
    request: Request,
    bom_id: int,
    payload: BomLineUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    changes = payload.model_dump(exclude_unset=True)

    for field in ("quantity_per", "scrap_rate"):
        if field in changes and changes[field] is None:
            raise HTTPException(status_code=422, detail=f"{field} cannot be empty.")

    try:
        line = bom.update_line(db, current_user.company_id, bom_id, changes)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))

    db.commit()
    return bom.lines_out(db, current_user.company_id, [line])[0]


@router.delete("/boms/{bom_id}", status_code=204)
@limiter.limit("30/minute")
def delete_bom_line(
    request: Request,
    bom_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    bom.delete_line(db, current_user.company_id, bom_id)
    db.commit()


@router.get("/products/{product_id}/bom")
@limiter.limit("30/minute")
def product_bom_tree(
    request: Request,
    product_id: int,
    quantity: Decimal = Query(Decimal(1), gt=0, le=Decimal(1_000_000_000), description="Units of the product."),
    on: Optional[date] = Query(None, description="Lines valid on this day (default today)."),
    location_id: Optional[int] = Query(None, ge=1, description="Component stock at this location; omit for network."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The multi-level bill of materials, the gross quantity of every component for `quantity` units, and stock."""

    return bom_reports.explode(db, current_user.company_id, product_id, quantity, on=on, location_id=location_id)
