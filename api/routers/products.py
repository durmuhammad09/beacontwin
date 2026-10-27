from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import or_
from sqlalchemy.orm import Session

from api.schemas import (
    BulkResult,
    ProductBulk,
    ProductCreate,
    ProductOut,
    ProductUpdate,
)
from core import billing, bom, fx, ledger, sourcing, stock, units, webhooks
from core.services import get_product
from database.models import DemandHistory, InventoryLevel, Product, PurchaseOrder, Supplier, SupplierProduct, User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(prefix="/products", tags=["products"])


def _code_taken(db: Session, company_id: int, code: str, exclude_id: Optional[int] = None) -> bool:
    query = db.query(Product.id).filter(
        Product.company_id == company_id,
        Product.product_code == code,
    )

    if exclude_id is not None:
        query = query.filter(Product.id != exclude_id)

    return query.first() is not None


def _check_supplier(db: Session, company_id: int, supplier_id: Optional[int]) -> None:
    if supplier_id is None:
        return

    exists = (
        db.query(Supplier.id)
        .filter(Supplier.id == supplier_id, Supplier.company_id == company_id)
        .first()
    )

    if not exists:
        raise HTTPException(status_code=400, detail="Supplier does not belong to your company.")


OPTIONAL_COLUMNS = (
    "base_uom", "price_currency", "unit_cost", "cost_currency", "track_lots", "shelf_life_days", "product_type",
    "country_of_origin", "hs_code", "category", "weight_kg",
)

# Columns where an empty value clears the stored one (others: empty = keep).
CLEARABLE_COLUMNS = ("unit_cost", "shelf_life_days")

LOTS_NEED_RECEIPTS = (
    "tracks lots, so its stock comes in with a lot: receive a purchase order, record an adjustment with "
    "lot_code, or import stock levels with a lot code (not the Inventory column)."
)


def _with_defaults(values: dict, base_currency: str) -> dict:
    """New products: unit EA and both currencies = the company's base currency unless given."""

    values["base_uom"] = values.get("base_uom") or units.DEFAULT_UNIT
    values["price_currency"] = values.get("price_currency") or base_currency
    values["cost_currency"] = values.get("cost_currency") or base_currency
    return values


def _has_quantities(db: Session, company_id: int, product_id: int) -> bool:
    """True once stock, demand, orders or BOM lines are recorded in the product's base unit."""

    if bom.has_lines(db, company_id, product_id):
        return True

    for model in (InventoryLevel, DemandHistory, PurchaseOrder):
        query = db.query(model.id).filter(model.company_id == company_id, model.product_id == product_id)

        if model is InventoryLevel:
            query = query.filter((InventoryLevel.on_hand != 0) | (InventoryLevel.reserved != 0))

        if query.first() is not None:
            return True

    return False


@router.get("", response_model=List[ProductOut])
@limiter.limit("60/minute")
def list_products(
    request: Request,
    response: Response,
    limit: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    search: Optional[str] = Query(None, max_length=100),
    supplier_id: Optional[int] = Query(None, ge=1),
    product_type: Optional[Literal["RAW", "COMPONENT", "FINISHED", "RESALE"]] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    query = db.query(Product).filter(Product.company_id == current_user.company_id)

    if search:
        pattern = f"%{search.strip()}%"
        query = query.filter(or_(Product.name.ilike(pattern), Product.product_code.ilike(pattern)))

    if supplier_id is not None:
        query = query.filter(Product.supplier_id == supplier_id)

    if product_type is not None:
        query = query.filter(Product.product_type == product_type)

    response.headers["X-Total-Count"] = str(query.count())

    return query.order_by(Product.id).offset(offset).limit(limit).all()


@router.post("", response_model=ProductOut, status_code=201)
@limiter.limit("60/minute")
def create_product(
    request: Request,
    payload: ProductCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    _check_supplier(db, current_user.company_id, payload.supplier_id)

    if _code_taken(db, current_user.company_id, payload.product_code):
        raise HTTPException(status_code=409, detail="Product code already exists.")

    if payload.track_lots and payload.inventory > 0:
        raise HTTPException(status_code=422, detail=f"{payload.product_code} {LOTS_NEED_RECEIPTS}")

    # Plan limit (402; no-op when billing is off).
    billing.check_limit(db, current_user.company_id, "max_products")

    values = _with_defaults(payload.model_dump(exclude={"inventory"}), fx.base_currency(db, current_user.company_id))
    product = Product(company_id=current_user.company_id, **values, inventory=0)
    db.add(product)
    db.flush()

    # Initial stock (deprecated field) goes to the default location.
    stock.set_legacy_total(
        db, current_user.company_id, product, payload.inventory, user_id=current_user.id, reason_code="OPENING"
    )
    # supplier_id (preferred supplier) gets a matching supplier offer.
    sourcing.ensure_offers_for_products(db, current_user.company_id, [product.id])
    db.commit()
    db.refresh(product)

    return product


@router.post("/bulk", response_model=BulkResult)
@limiter.limit("10/minute")
def bulk_upsert_products(
    request: Request,
    payload: ProductBulk,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Create or update products by product_code in one transaction.

    Suppliers may be referenced by supplier_id or supplier_name.
    Nothing is written if any row is invalid.
    """

    company_id = current_user.company_id

    suppliers = db.query(Supplier).filter(Supplier.company_id == company_id).all()
    supplier_ids = {s.id for s in suppliers}
    supplier_by_name = {s.name.lower(): s.id for s in suppliers}

    existing = {
        p.product_code: p
        for p in db.query(Product).filter(Product.company_id == company_id).all()
    }

    default_id = stock.default_location_id(db, company_id)

    # Products with stock outside the default location: their (deprecated)
    # inventory column can no longer be set from a product import.
    multi_location = {
        product_id
        for (product_id,) in db.query(InventoryLevel.product_id).filter(
            InventoryLevel.company_id == company_id,
            InventoryLevel.location_id != default_id,
            (InventoryLevel.on_hand > 0) | (InventoryLevel.reserved > 0),
        )
    }

    errors = []
    resolved = []
    seen = set()
    # Products with a bill of materials must stay FINISHED or COMPONENT.
    with_bom = bom.parents_with_bom(db, company_id)

    for index, item in enumerate(payload.items, start=1):
        if item.product_code in seen:
            errors.append(f"Row {index}: duplicate product code '{item.product_code}' in file.")

        seen.add(item.product_code)

        if item.product_code in existing and not payload.update_existing:
            errors.append(f"Row {index}: product code '{item.product_code}' already exists.")

        current = existing.get(item.product_code)
        tracked = item.track_lots if "track_lots" in item.model_fields_set else bool(current and current.track_lots)

        if tracked and "inventory" in item.model_fields_set and (item.inventory > 0 or current is not None):
            errors.append(f"Row {index}: {item.product_code} {LOTS_NEED_RECEIPTS}")

        if current is not None and "inventory" in item.model_fields_set and current.id in multi_location:
            errors.append(
                f"Row {index}: {item.product_code} is stocked at several locations; import stock "
                "per location (Stock levels import) instead of the Inventory column."
            )

        if (
            current is not None
            and item.base_uom
            and item.base_uom != current.base_uom
            and _has_quantities(db, company_id, current.id)
        ):
            errors.append(
                f"Row {index}: {item.product_code} already has stock, demand or orders in "
                f"{current.base_uom}; its base unit cannot change to {item.base_uom}."
            )

        if current is not None and "product_type" in item.model_fields_set:
            problem = bom.type_change_error(current, item.product_type, current.id in with_bom)

            if problem:
                errors.append(f"Row {index}: {problem}")

        supplier_id = item.supplier_id

        if supplier_id is not None and supplier_id not in supplier_ids:
            errors.append(f"Row {index}: supplier id {supplier_id} does not exist.")
            supplier_id = None

        if supplier_id is None and item.supplier_name:
            supplier_id = supplier_by_name.get(item.supplier_name.lower())

            if supplier_id is None:
                errors.append(f"Row {index}: supplier '{item.supplier_name}' does not exist.")

        resolved.append((item, supplier_id))

    if errors:
        raise HTTPException(status_code=422, detail={"errors": errors[:200]})

    # Plan limit for the new products, before anything is written (402).
    billing.check_limit(db, company_id, "max_products", adding=sum(1 for item, _ in resolved if item.product_code not in existing))

    created = updated = 0
    stock_updates = []
    touched = []
    existing_ids = {p.id for p in existing.values()}
    base_currency = fx.base_currency(db, company_id)

    for item, supplier_id in resolved:
        values = item.model_dump(exclude={"supplier_name", "inventory"})
        values["supplier_id"] = supplier_id

        # Optional columns change only when the file has them. An empty
        # unit_cost clears the standard cost; empty codes keep the current value.
        for key in OPTIONAL_COLUMNS:
            if key not in item.model_fields_set or (values[key] is None and key not in CLEARABLE_COLUMNS):
                values.pop(key)

        product = existing.get(item.product_code)

        if product is None:
            product = Product(company_id=company_id, inventory=0, **_with_defaults(values, base_currency))
            db.add(product)
            touched.append(product)
            stock_updates.append((product, item.inventory))
            created += 1
        else:
            for field, value in values.items():
                setattr(product, field, value)

            touched.append(product)

            if "inventory" in item.model_fields_set:
                stock_updates.append((product, item.inventory))

            updated += 1

    db.flush()

    # Deprecated inventory column -> default location, through the ledger
    # (OPENING for new products, CORRECTION for existing ones). Lot-tracked
    # products are left out: their rows were refused above unless empty.
    stock_updates = [(p, q) for p, q in stock_updates if not p.track_lots]

    for reason, rows in (
        ("OPENING", [(p.id, default_id, q) for p, q in stock_updates if p.id not in existing_ids]),
        ("CORRECTION", [(p.id, default_id, q) for p, q in stock_updates if p.id in existing_ids]),
    ):
        ledger.set_many(
            db, company_id, rows, type_="ADJUSTMENT", reason_code=reason, user_id=current_user.id,
            reference_type="IMPORT", note="Product import (deprecated Inventory column)",
        )
    sourcing.ensure_offers_for_products(db, company_id, [p.id for p in touched])
    webhooks.emit_import_completed(db, current_user.company_id, "products", created, updated)
    db.commit()

    return BulkResult(created=created, updated=updated)


@router.get("/{product_id}", response_model=ProductOut)
@limiter.limit("60/minute")
def read_product(
    request: Request,
    product_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return get_product(db, current_user.company_id, product_id)


@router.patch("/{product_id}", response_model=ProductOut)
@limiter.limit("60/minute")
def update_product(
    request: Request,
    product_id: int,
    payload: ProductUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    product = get_product(db, current_user.company_id, product_id)
    changes = payload.model_dump(exclude_unset=True)

    if "supplier_id" in changes:
        _check_supplier(db, current_user.company_id, changes["supplier_id"])

    if changes.get("product_code") and _code_taken(
        db, current_user.company_id, changes["product_code"], exclude_id=product.id
    ):
        raise HTTPException(status_code=409, detail="Product code already exists.")

    required = {
        "product_code", "name", "inventory", "daily_demand", "price", "base_uom", "price_currency", "cost_currency",
        "track_lots", "product_type",
    }

    for field, value in changes.items():
        if field in required and value is None:
            raise HTTPException(status_code=422, detail=f"{field} cannot be empty.")

    if "product_type" in changes:
        problem = bom.type_change_error(
            product, changes["product_type"], bool(bom.parents_with_bom(db, current_user.company_id, [product.id]))
        )

        if problem:
            raise HTTPException(status_code=409, detail=problem)

    new_uom = changes.get("base_uom")

    if new_uom and new_uom != product.base_uom and _has_quantities(db, current_user.company_id, product.id):
        # Every stored quantity would silently change meaning.
        raise HTTPException(
            status_code=409,
            detail=f"This product already has stock, demand or orders in {product.base_uom}; "
                   "its base unit cannot change. Create a new product for the new unit.",
        )

    inventory = changes.pop("inventory", None)

    for field, value in changes.items():
        setattr(product, field, value)

    if inventory is not None:
        # Deprecated: raises ConflictError (409) if stocked at other locations,
        # ValueError (422) if more stock would arrive without a lot.
        try:
            stock.set_legacy_total(
                db, current_user.company_id, product, inventory, user_id=current_user.id, reason_code="CORRECTION"
            )
        except ValueError:
            db.rollback()
            raise HTTPException(status_code=422, detail=f"{product.product_code} {LOTS_NEED_RECEIPTS}")

    if "supplier_id" in changes:
        db.flush()
        sourcing.ensure_offers_for_products(db, current_user.company_id, [product.id])

    db.commit()
    db.refresh(product)

    return product


@router.delete("/{product_id}", status_code=204)
@limiter.limit("30/minute")
def delete_product(
    request: Request,
    product_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    product = get_product(db, current_user.company_id, product_id)

    if ledger.has_movements(db, current_user.company_id, product_id=product.id):
        # The stock audit trail must not be erasable.
        raise HTTPException(
            status_code=409,
            detail=f"{product.product_code} has stock movements in the inventory ledger and cannot be deleted.",
        )

    parents = bom.used_as_component(db, current_user.company_id, product.id)

    if parents:
        raise HTTPException(
            status_code=409,
            detail=f"{product.product_code} is a component in {parents} bill(s) of materials; remove it there first.",
        )

    # Its own bill of materials goes with it.
    bom.delete_bom_of(db, current_user.company_id, product.id)

    db.query(DemandHistory).filter(DemandHistory.product_id == product.id).delete()
    db.query(PurchaseOrder).filter(PurchaseOrder.product_id == product.id).delete()
    db.query(InventoryLevel).filter(
        InventoryLevel.company_id == product.company_id, InventoryLevel.product_id == product.id
    ).delete()
    db.query(SupplierProduct).filter(
        SupplierProduct.company_id == product.company_id, SupplierProduct.product_id == product.id
    ).delete()
    db.delete(product)
    db.commit()
