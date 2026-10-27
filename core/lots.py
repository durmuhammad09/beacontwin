"""
Lots (batches) and expiry, for products with track_lots.

Stock of a lot-tracked product at a location is split into:

    lots          lot_levels rows, each with the lot's expiry date
    without lot   on_hand minus the lots: stock from before lot tracking
                  was switched on (it has no expiry)

Rules (enforced by core.ledger, which calls this module):
    - stock coming in (receipt, transfer in, positive adjustment or count)
      names its lot; a new lot gets its expiry from the request or, if
      none is given, from the product's shelf_life_days
    - stock going out names its lot, or is taken FEFO (first expiring,
      first out): unexpired lots by expiry date, then stock without a lot
    - expired lots are never shipped FEFO; they are written off with an
      ADJUSTMENT naming the lot (reason EXPIRY)
    - a lot's stock can never go below zero

expiry_date is the last day a lot may be used or sold.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from core.errors import ConflictError, NotFoundError
from core.money import ZERO, dec, q4
from database.models import Lot, LotLevel, Product, Supplier
from database.session import utcnow


def clean_code(value: Optional[str]) -> Optional[str]:
    value = " ".join(str(value).split()) if value is not None else ""
    return value or None


def get_product(db: Session, company_id: int, product_id: int) -> Product:
    product = db.query(Product).filter(Product.id == product_id, Product.company_id == company_id).first()

    if product is None:
        raise NotFoundError("Product not found.")

    return product


def get_lot(db: Session, company_id: int, lot_id: int) -> Lot:
    lot = db.query(Lot).filter(Lot.id == lot_id, Lot.company_id == company_id).first()

    if lot is None:
        raise NotFoundError("Lot not found.")

    return lot


def find_lot(db: Session, company_id: int, product_id: int, lot_code: str) -> Optional[Lot]:
    return (
        db.query(Lot)
        .filter(Lot.company_id == company_id, Lot.product_id == product_id, Lot.lot_code == lot_code)
        .first()
    )


def default_expiry(product: Product, received: date) -> Optional[date]:
    return received + timedelta(days=product.shelf_life_days) if product.shelf_life_days else None


def _check_supplier(db: Session, company_id: int, supplier_id: Optional[int]) -> None:
    if supplier_id is not None and not (
        db.query(Supplier.id).filter(Supplier.id == supplier_id, Supplier.company_id == company_id).first()
    ):
        raise NotFoundError("Supplier not found.")


def create_lot(
    db: Session,
    company_id: int,
    product: Product,
    lot_code: str,
    expiry_date: Optional[date] = None,
    supplier_id: Optional[int] = None,
    received_at: Optional[datetime] = None,
) -> Lot:
    """A new lot; its code must be new for the product (409 otherwise). Does not commit."""

    lot_code = clean_code(lot_code)

    if not lot_code:
        raise ValueError("lot_code is required.")

    if find_lot(db, company_id, product.id, lot_code) is not None:
        raise ConflictError(f"Lot {lot_code} already exists for {product.product_code}.")

    _check_supplier(db, company_id, supplier_id)

    # Business dates (expiry, planning) use the server's calendar day, like
    # every report; a receipt dated in the past counts from its own day.
    received_on = received_at.date() if received_at is not None else date.today()
    lot = Lot(
        company_id=company_id, product_id=product.id, lot_code=lot_code, supplier_id=supplier_id,
        expiry_date=expiry_date if expiry_date is not None else default_expiry(product, received_on),
        received_at=received_at, created_at=utcnow(),
    )
    db.add(lot)
    db.flush()
    return lot


def lot_for_movement(
    db: Session,
    company_id: int,
    product: Product,
    lot_code: str,
    delta: Decimal,
    expiry_date: Optional[date],
    supplier_id: Optional[int],
    occurred_at: Optional[datetime],
) -> Lot:
    """
    The lot a movement names. Stock coming in may create it (expiry from the
    request or the shelf life); stock going out needs an existing lot. An
    expiry date that contradicts the lot's recorded one is refused: the lot
    must be corrected on purpose (PATCH /lots/{id}), not by a receipt.
    """

    lot = find_lot(db, company_id, product.id, lot_code)

    if lot is None:
        if delta <= ZERO:
            raise ConflictError(f"Lot {lot_code} of {product.product_code} does not exist.")

        lot = create_lot(db, company_id, product, lot_code, expiry_date, supplier_id, received_at=occurred_at)
        lot.received_at = occurred_at or utcnow()
        return lot

    if expiry_date is not None and lot.expiry_date is not None and expiry_date != lot.expiry_date:
        raise ConflictError(
            f"Lot {lot_code} expires on {lot.expiry_date.isoformat()}, not {expiry_date.isoformat()}. "
            "Correct the lot first if its expiry date was wrong."
        )

    if expiry_date is not None and lot.expiry_date is None:
        lot.expiry_date = expiry_date

    if lot.received_at is None and delta > ZERO:
        lot.received_at = occurred_at or utcnow()

    return lot


def lock_lot_level(db: Session, company_id: int, lot: Lot, location_id: int) -> LotLevel:
    """
    The lot's stock row at a location, locked FOR UPDATE (created at zero if
    missing). Callers hold the product's stock-row lock first, so lot rows
    of one product and location are only ever changed one transaction at a time.
    """

    def select():
        return (
            db.query(LotLevel)
            .filter(LotLevel.company_id == company_id, LotLevel.lot_id == lot.id, LotLevel.location_id == location_id)
            .with_for_update()
            .populate_existing()
            .first()
        )

    level = select()

    if level is not None:
        return level

    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    db.execute(
        insert(LotLevel)
        .values(company_id=company_id, lot_id=lot.id, product_id=lot.product_id, location_id=location_id,
                on_hand=ZERO, updated_at=utcnow())
        .on_conflict_do_nothing(index_elements=["company_id", "lot_id", "location_id"])
    )
    return select()


def lots_total(db: Session, company_id: int, product_id: int, location_id: int) -> Decimal:
    """Stock held in lots for a product at a location (fresh read)."""

    total = (
        db.query(func.sum(LotLevel.on_hand))
        .filter(LotLevel.company_id == company_id, LotLevel.product_id == product_id,
                LotLevel.location_id == location_id)
        .scalar()
    )
    return q4(dec(total) or ZERO)


@dataclass
class Balance:
    lot_id: int
    lot_code: str
    expiry_date: Optional[date]
    on_hand: Decimal


def balances(db: Session, company_id: int, product_id: int, location_id: Optional[int] = None) -> List[Balance]:
    """Lots with stock, earliest expiry first (no expiry last); one location or summed over all."""

    query = (
        db.query(Lot.id, Lot.lot_code, Lot.expiry_date, func.sum(LotLevel.on_hand))
        .join(LotLevel, (LotLevel.lot_id == Lot.id) & (LotLevel.company_id == Lot.company_id))
        .filter(Lot.company_id == company_id, Lot.product_id == product_id)
        .group_by(Lot.id, Lot.lot_code, Lot.expiry_date)
    )

    if location_id is not None:
        query = query.filter(LotLevel.location_id == location_id)

    rows = [Balance(i, code, expiry, q4(dec(total))) for i, code, expiry, total in query if dec(total) > ZERO]
    return sorted(rows, key=lambda b: (b.expiry_date is None, b.expiry_date or date.max, b.lot_id))


def is_expired(expiry_date: Optional[date], today: date) -> bool:
    return expiry_date is not None and expiry_date < today


def allocate_fefo(
    db: Session, company_id: int, product: Product, location_id: int, on_hand: Decimal, quantity: Decimal,
    today: Optional[date] = None,
) -> List[Tuple[Optional[Balance], Decimal]]:
    """
    Split `quantity` over unexpired lots, earliest expiry first, then stock
    without a lot. Call with the product's stock row locked. 409 when there
    is not enough usable stock (expired lots do not count).
    """

    today = today or date.today()
    lots = balances(db, company_id, product.id, location_id)
    without_lot = q4(on_hand - sum((b.on_hand for b in lots), ZERO))
    usable = [b for b in lots if not is_expired(b.expiry_date, today)]
    expired = sum((b.on_hand for b in lots if is_expired(b.expiry_date, today)), ZERO)
    plan, left = [], quantity

    for source in [*usable, None]:
        available = source.on_hand if source is not None else max(without_lot, ZERO)
        take = min(available, left)

        if take > ZERO:
            plan.append((source, q4(take)))
            left = q4(left - take)

        if left <= ZERO:
            return plan

    usable_total = q4(quantity - left)
    raise ConflictError(
        f"Not enough usable stock of {product.product_code}: {usable_total.normalize():f} available"
        + (f" ({expired.normalize():f} more is expired)" if expired > ZERO else "")
        + f", {quantity.normalize():f} requested."
    )


def expired_by_level(
    db: Session, company_id: int, product_id: Optional[int] = None, today: Optional[date] = None,
) -> Dict[Tuple[int, int], Decimal]:
    """(product_id, location_id) -> expired stock, for lot-tracked products."""

    today = today or date.today()
    query = (
        db.query(LotLevel.product_id, LotLevel.location_id, func.sum(LotLevel.on_hand))
        .join(Lot, (Lot.id == LotLevel.lot_id) & (Lot.company_id == LotLevel.company_id))
        .join(Product, (Product.id == LotLevel.product_id) & (Product.company_id == LotLevel.company_id))
        .filter(LotLevel.company_id == company_id, Product.track_lots.is_(True),
                Lot.expiry_date < today, LotLevel.on_hand > 0)
        .group_by(LotLevel.product_id, LotLevel.location_id)
    )

    if product_id is not None:
        query = query.filter(LotLevel.product_id == product_id)

    return {(p, loc): q4(dec(total)) for p, loc, total in query}


def lot_levels_for(
    db: Session, company_id: int, product_ids: Optional[Iterable[int]] = None, location_id: Optional[int] = None,
) -> List[tuple]:
    """(product_id, location_id, lot_id, lot_code, expiry_date, on_hand) with stock, for lot-tracked products."""

    query = (
        db.query(LotLevel.product_id, LotLevel.location_id, Lot.id, Lot.lot_code, Lot.expiry_date, LotLevel.on_hand)
        .join(Lot, (Lot.id == LotLevel.lot_id) & (Lot.company_id == LotLevel.company_id))
        .join(Product, (Product.id == LotLevel.product_id) & (Product.company_id == LotLevel.company_id))
        .filter(LotLevel.company_id == company_id, Product.track_lots.is_(True), LotLevel.on_hand > 0)
    )

    if product_ids is not None:
        query = query.filter(LotLevel.product_id.in_(list(product_ids)))

    if location_id is not None:
        query = query.filter(LotLevel.location_id == location_id)

    return query.all()


# ============================================================
# FEFO PROJECTION (pure)
# ============================================================

def fefo_projection(lots: Sequence[Tuple[object, Optional[date], float]], daily_demand: float, today: date) -> List[dict]:
    """
    How much of each lot is used before it expires, if demand takes the
    earliest-expiring lot first. `lots` are (key, expiry_date, quantity).

    A lot's stock left on its expiry date is waste; it is not consumed, so
    demand moves on to the next lot sooner. Stock without an expiry is never
    at risk and does not need to be listed. Already expired lots are all at risk.
    Returns, per lot: key, quantity, consumed, at_risk, days_to_expiry.
    """

    ordered = sorted(lots, key=lambda lot: (lot[1] is None, lot[1] or date.max))
    used_days = 0.0  # days of demand already served by earlier lots
    rows = []

    for key, expiry, quantity in ordered:
        quantity = float(quantity)

        if expiry is None:
            consumed = quantity
            days_left = None
        else:
            days_left = (expiry - today).days + 1  # usable through the expiry day

            if days_left <= 0:
                consumed = 0.0
            elif daily_demand <= 0:
                consumed = 0.0
            else:
                consumed = min(quantity, daily_demand * max(days_left - used_days, 0.0))

        if daily_demand > 0:
            used_days += consumed / daily_demand

        rows.append({
            "key": key,
            "quantity": quantity,
            "consumed": round(consumed, 4),
            "at_risk": round(quantity - consumed, 4),
            "days_to_expiry": (expiry - today).days if expiry is not None else None,
        })

    return rows
