"""
Inventory ledger: stock movements, manual adjustments and transfers.
Business rules live in core.ledger; this module is HTTP only.
"""

import csv
import tempfile
from datetime import date, datetime, time, timedelta
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from api.schemas import AdjustmentCreate, InventoryTransactionOut, TransferCreate, TransferOut
from core import ledger, lots, stock
from core.services import get_product
from database.models import InventoryTransaction, Location, Product, TransferOrder, User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(tags=["inventory ledger"])

TransactionType = Literal["RECEIPT", "SHIPMENT", "ADJUSTMENT", "TRANSFER_OUT", "TRANSFER_IN", "COUNT"]

EXPORT_LIMIT = 1_000_000
SPOOL_IN_MEMORY = 8 * 1024 * 1024  # larger exports go to a temporary file


def _is_admin(user: User) -> bool:
    return user.role in ("OWNER", "ADMIN")


def _names(db: Session, company_id: int, rows, with_emails: bool):
    """Codes for the products and locations on a page, and (admins only) user emails."""

    product_ids = {r.product_id for r in rows}
    location_ids = {r.location_id for r in rows}
    user_ids = {r.created_by for r in rows if r.created_by}

    products = dict(
        db.query(Product.id, Product.product_code).filter(Product.company_id == company_id, Product.id.in_(product_ids))
    ) if product_ids else {}
    locations = dict(
        db.query(Location.id, Location.code).filter(Location.company_id == company_id, Location.id.in_(location_ids))
    ) if location_ids else {}
    # Emails are personal data: users of the same company only, and only for
    # roles that can already see the user list.
    users = dict(
        db.query(User.id, User.email).filter(User.company_id == company_id, User.id.in_(user_ids))
    ) if (user_ids and with_emails) else {}

    return products, locations, users


def _out(row: InventoryTransaction, products, locations, users) -> InventoryTransactionOut:
    return InventoryTransactionOut(
        id=row.id,
        product_id=row.product_id,
        product_code=products.get(row.product_id, ""),
        location_id=row.location_id,
        location_code=locations.get(row.location_id, ""),
        type=row.type,
        quantity=row.quantity,
        balance_after=row.balance_after,
        reason_code=row.reason_code,
        reference_type=row.reference_type,
        reference_id=row.reference_id,
        lot_code=row.lot_code,
        lot_id=row.lot_id,
        occurred_at=row.occurred_at,
        created_at=row.created_at,
        created_by=row.created_by,
        created_by_email=users.get(row.created_by),
        note=row.note,
    )


def _filters(
    db: Session,
    company_id: int,
    product_id: Optional[int],
    location_id: Optional[int],
    types: Optional[List[str]],
    reference_type: Optional[str],
    reference_id: Optional[int],
    created_by: Optional[int],
    lot_code: Optional[str],
    lot_id: Optional[int],
    date_from: Optional[date],
    date_to: Optional[date],
):
    if product_id is not None:
        get_product(db, company_id, product_id)

    if lot_id is not None:
        lots.get_lot(db, company_id, lot_id)

    if location_id is not None:
        stock.get_location(db, company_id, location_id)

    if date_from and date_to and date_to < date_from:
        raise HTTPException(status_code=422, detail="date_to cannot be before date_from.")

    return dict(
        product_id=product_id,
        location_id=location_id,
        types=types,
        reference_type=reference_type,
        reference_id=reference_id,
        created_by=created_by,
        lot_code=lot_code,
        lot_id=lot_id,
        occurred_from=datetime.combine(date_from, time.min) if date_from else None,
        # date_to is inclusive: everything before the next midnight.
        occurred_to=datetime.combine(date_to + timedelta(days=1), time.min) if date_to else None,
    )


FILTER_DOCS = {
    "type": "Repeat to include several types.",
    "date_from": "Inclusive, by occurred_at.",
    "date_to": "Inclusive, by occurred_at.",
}


@router.get("/inventory-transactions", response_model=List[InventoryTransactionOut])
@limiter.limit("60/minute")
def list_transactions(
    request: Request,
    response: Response,
    product_id: Optional[int] = Query(None, ge=1),
    location_id: Optional[int] = Query(None, ge=1),
    type: Optional[List[TransactionType]] = Query(None, description=FILTER_DOCS["type"]),
    reference_type: Optional[str] = Query(None, max_length=30),
    reference_id: Optional[int] = Query(None, ge=1),
    created_by: Optional[int] = Query(None, ge=1),
    lot_code: Optional[str] = Query(None, max_length=100),
    lot_id: Optional[int] = Query(None, ge=1),
    date_from: Optional[date] = Query(None, description=FILTER_DOCS["date_from"]),
    date_to: Optional[date] = Query(None, description=FILTER_DOCS["date_to"]),
    limit: int = Query(200, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Stock movements, newest first. X-Total-Count gives the number of matches."""

    company_id = current_user.company_id
    query = ledger.transactions_query(
        db, company_id,
        **_filters(db, company_id, product_id, location_id, type, reference_type, reference_id, created_by,
                   lot_code, lot_id, date_from, date_to),
    )
    response.headers["X-Total-Count"] = str(query.order_by(None).count())
    rows = query.offset(offset).limit(limit).all()
    names = _names(db, company_id, rows, _is_admin(current_user))
    return [_out(row, *names) for row in rows]


CSV_COLUMNS = [
    "id", "occurred_at", "type", "product_code", "location_code", "quantity", "balance_after", "reason_code",
    "reference_type", "reference_id", "lot_code", "note", "created_by", "created_at",
]


def _cell(value) -> str:
    """CSV cell; text that a spreadsheet would run as a formula is neutralised."""

    if value is None:
        return ""

    text = str(value)

    if isinstance(value, str) and text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text

    return text


@router.get("/inventory-transactions/export.csv")
@limiter.limit("6/minute")
def export_transactions(
    request: Request,
    product_id: Optional[int] = Query(None, ge=1),
    location_id: Optional[int] = Query(None, ge=1),
    type: Optional[List[TransactionType]] = Query(None, description=FILTER_DOCS["type"]),
    reference_type: Optional[str] = Query(None, max_length=30),
    reference_id: Optional[int] = Query(None, ge=1),
    created_by: Optional[int] = Query(None, ge=1),
    lot_code: Optional[str] = Query(None, max_length=100),
    lot_id: Optional[int] = Query(None, ge=1),
    date_from: Optional[date] = Query(None, description=FILTER_DOCS["date_from"]),
    date_to: Optional[date] = Query(None, description=FILTER_DOCS["date_to"]),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The same movements as CSV (up to 1,000,000 rows)."""

    company_id = current_user.company_id
    filters = _filters(db, company_id, product_id, location_id, type, reference_type, reference_id, created_by,
                       lot_code, lot_id, date_from, date_to)

    products = dict(db.query(Product.id, Product.product_code).filter(Product.company_id == company_id))
    locations = dict(db.query(Location.id, Location.code).filter(Location.company_id == company_id))
    users = (
        dict(db.query(User.id, User.email).filter(User.company_id == company_id)) if _is_admin(current_user) else {}
    )

    # The file is written in full first and the database connection released
    # before sending: a slow (or deliberately stalled) download must not hold
    # one of the few pooled connections that every company's requests share.
    spool = tempfile.SpooledTemporaryFile(max_size=SPOOL_IN_MEMORY, mode="w+", encoding="utf-8", newline="")

    try:
        writer = csv.writer(spool)
        writer.writerow(CSV_COLUMNS)

        for row in ledger.transactions_query(db, company_id, **filters).limit(EXPORT_LIMIT).yield_per(5000):
            writer.writerow([
                row.id, row.occurred_at.isoformat(), row.type,
                _cell(products.get(row.product_id)), _cell(locations.get(row.location_id)),
                row.quantity, row.balance_after, row.reason_code, _cell(row.reference_type), row.reference_id,
                _cell(row.lot_code), _cell(row.note),
                _cell(users.get(row.created_by, row.created_by)), row.created_at.isoformat(),
            ])
    except BaseException:
        spool.close()
        raise

    db.close()
    spool.seek(0)

    def chunks():
        try:
            while True:
                chunk = spool.read(64 * 1024)

                if not chunk:
                    break

                yield chunk
        finally:
            spool.close()

    filename = f"inventory-transactions-{date.today().isoformat()}.csv"
    return StreamingResponse(
        chunks(), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/inventory-adjustments", response_model=InventoryTransactionOut, status_code=201)
@limiter.limit("120/minute")
def create_adjustment(
    request: Request,
    response: Response,
    payload: AdjustmentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Manual stock movement (ADJUSTMENT, SHIPMENT or COUNT), recorded in the ledger.

    A SHIPMENT of a lot-tracked product without lot_code is taken from its
    lots earliest-expiring first, as one row per lot. The response is the
    last row written (its balance_after is the new on-hand); X-Transaction-Ids
    lists every row written.
    """

    company_id = current_user.company_id
    product = get_product(db, company_id, payload.product_id)
    location_id = stock.resolve_location_id(db, company_id, payload.location_id)
    extra = dict(
        user_id=current_user.id, reason_code=payload.reason_code, lot_code=payload.lot_code,
        occurred_at=payload.occurred_at, note=payload.note,
        reference_type=payload.reference_type or "MANUAL", reference_id=payload.reference_id,
    )

    try:
        if payload.type == "COUNT":
            if product.track_lots and not payload.lot_code:
                raise ValueError(f"{product.product_code} tracks lots: a COUNT names the lot counted (lot_code).")

            rows = [ledger.set_to(
                db, company_id, product.id, location_id, payload.counted_quantity, type_="COUNT",
                expiry_date=payload.expiry_date, **extra,
            )]
        elif payload.type == "SHIPMENT":
            rows = ledger.remove(db, company_id, product.id, location_id, "SHIPMENT", payload.quantity, **extra)
        else:
            rows = [ledger.post(
                db, company_id, product.id, location_id, payload.type, payload.quantity,
                expiry_date=payload.expiry_date, **extra,
            )]
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))

    db.commit()

    for row in rows:
        db.refresh(row)

    response.headers["X-Transaction-Ids"] = ",".join(str(row.id) for row in rows)
    return _out(rows[-1], *_names(db, company_id, rows, True))


@router.post("/transfers", response_model=TransferOut, status_code=201)
@limiter.limit("60/minute")
def create_transfer(
    request: Request,
    payload: TransferCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Move stock between two of your locations: a paired TRANSFER_OUT / TRANSFER_IN, all or nothing."""

    company_id = current_user.company_id
    product = get_product(db, company_id, payload.product_id)

    try:
        order = ledger.transfer(
            db, company_id, product.id, payload.from_location_id, payload.to_location_id, payload.quantity,
            user_id=current_user.id, lot_code=payload.lot_code, note=payload.note,
            occurred_at=payload.occurred_at,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))

    db.commit()
    db.refresh(order)
    return order


@router.get("/transfers", response_model=List[TransferOut])
@limiter.limit("60/minute")
def list_transfers(
    request: Request,
    response: Response,
    product_id: Optional[int] = Query(None, ge=1),
    location_id: Optional[int] = Query(None, ge=1, description="From or to this location."),
    limit: int = Query(200, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    company_id = current_user.company_id
    query = db.query(TransferOrder).filter(TransferOrder.company_id == company_id)

    if product_id is not None:
        get_product(db, company_id, product_id)
        query = query.filter(TransferOrder.product_id == product_id)

    if location_id is not None:
        stock.get_location(db, company_id, location_id)
        query = query.filter(
            (TransferOrder.from_location_id == location_id) | (TransferOrder.to_location_id == location_id)
        )

    response.headers["X-Total-Count"] = str(query.count())
    return query.order_by(TransferOrder.created_at.desc(), TransferOrder.id.desc()).offset(offset).limit(limit).all()


@router.get("/transfers/{transfer_id}", response_model=TransferOut)
@limiter.limit("60/minute")
def read_transfer(
    request: Request,
    transfer_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ledger.get_transfer(db, current_user.company_id, transfer_id)
