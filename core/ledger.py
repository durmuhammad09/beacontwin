"""
Inventory ledger: the only code that changes stock on hand.

Every change of inventory_levels.on_hand is an inventory_transactions row,
written in the SAME database transaction as the new on_hand, with the stock
row locked FOR UPDATE meanwhile. So, at every commit:

    on_hand = SUM(quantity) of the ledger rows for that product and location

and two movements for the same stock (two receipts at once, opposite
transfers) are applied one after the other, never lost.

Types and signs (quantities in the product's base unit):
    RECEIPT        +   goods in (e.g. a received purchase order)
    SHIPMENT       -   goods out
    ADJUSTMENT     +/- manual correction; reason required
    COUNT          +/- physical count: the difference to the counted quantity; reason required
    TRANSFER_OUT   -   } a transfer order: always posted together,
    TRANSFER_IN    +   } same quantity, same reference

Stock never goes below zero: such a movement is refused (409).
Rows are never edited or deleted; a mistake is fixed with a new row.
Functions here do not commit: the caller commits once, so a multi-row
change (transfer, import) is all or nothing.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Iterable, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from core import lots, stock
from core.errors import ConflictError, NotFoundError
from core.money import ZERO, dec, q4
from database.models import (
    ADJUSTMENT_REASONS,
    TRANSACTION_TYPES,
    InventoryLevel,
    InventoryTransaction,
    Lot,
    LotLevel,
    Product,
    TransferOrder,
)
from database.session import utcnow


REASONS = ADJUSTMENT_REASONS
TYPES = TRANSACTION_TYPES

# Movements may be dated in the past (a receipt booked the next morning),
# never in the future; a little clock skew is tolerated.
CLOCK_SKEW = timedelta(minutes=5)


def _validate(type_: str, delta: Decimal, reason_code: Optional[str], note: Optional[str], occurred_at) -> None:
    if type_ not in TYPES:
        raise ValueError(f"type must be one of {', '.join(TYPES)}.")

    if type_ in ("RECEIPT", "TRANSFER_IN") and delta <= ZERO:
        raise ValueError(f"A {type_} must add stock (positive quantity).")

    if type_ in ("SHIPMENT", "TRANSFER_OUT") and delta >= ZERO:
        raise ValueError(f"A {type_} must remove stock (negative quantity).")

    if type_ == "ADJUSTMENT" and delta == ZERO:
        raise ValueError("An adjustment must change the quantity.")

    if type_ in ("ADJUSTMENT", "COUNT"):
        if reason_code not in REASONS:
            raise ValueError(f"reason_code is required: one of {', '.join(REASONS)}.")

        if reason_code == "OTHER" and not (note or "").strip():
            raise ValueError("A note is required when the reason is OTHER.")

    if occurred_at is not None and occurred_at > utcnow() + CLOCK_SKEW:
        raise ValueError("occurred_at cannot be in the future.")


def post(
    db: Session,
    company_id: int,
    product_id: int,
    location_id: int,
    type_: str,
    delta,
    *,
    user_id: Optional[int],
    reason_code: Optional[str] = None,
    reference_type: Optional[str] = None,
    reference_id: Optional[int] = None,
    lot_code: Optional[str] = None,
    expiry_date: Optional[date] = None,
    lot_supplier_id: Optional[int] = None,
    occurred_at: Optional[datetime] = None,
    note: Optional[str] = None,
    sync_totals: bool = True,
    allow_unlotted: bool = False,
) -> InventoryTransaction:
    """
    Post one movement: lock the stock row, write the ledger row, move on_hand.
    The product and location must belong to the company (checked here).
    Does not commit.

    Lot-tracked products (core.lots): stock coming in must name its lot
    (lot_code; a new lot takes expiry_date, or the product's shelf life),
    and the lot's own balance moves with on_hand. Stock going out without a
    lot may only come from the stock that has none. allow_unlotted lets a
    transfer move such stock in to another location.
    """

    delta = q4(delta)
    _validate(type_, delta, reason_code, note, occurred_at)
    product = lots.get_product(db, company_id, product_id)
    stock.get_location(db, company_id, location_id)
    lot_code = lots.clean_code(lot_code)

    level = stock.lock_level(db, company_id, product_id, location_id)
    current = dec(level.on_hand) or ZERO
    new = q4(current + delta)

    if new < ZERO:
        raise ConflictError(
            f"Not enough stock: {current.normalize():f} on hand at this location, "
            f"so {(-delta).normalize():f} cannot be removed."
        )

    lot = _move_lot(
        db, company_id, product, location_id, current, delta, lot_code, expiry_date, lot_supplier_id,
        occurred_at, allow_unlotted,
    )

    now = utcnow()
    level.on_hand = new
    level.updated_at = now
    row = InventoryTransaction(
        company_id=company_id,
        product_id=product_id,
        location_id=location_id,
        type=type_,
        quantity=delta,
        balance_after=new,
        reason_code=reason_code,
        reference_type=reference_type,
        reference_id=reference_id,
        lot_code=lot.lot_code if lot is not None else lot_code,
        lot_id=lot.id if lot is not None else None,
        occurred_at=occurred_at or now,
        created_at=now,
        created_by=user_id,
        note=(note or "").strip() or None,
    )
    db.add(row)
    db.flush()

    if sync_totals:
        stock.sync_product_totals(db, company_id, [product_id])

    return row


def _move_lot(
    db: Session, company_id: int, product: Product, location_id: int, on_hand: Decimal, delta: Decimal,
    lot_code: Optional[str], expiry_date: Optional[date], supplier_id: Optional[int], occurred_at,
    allow_unlotted: bool,
) -> Optional[Lot]:
    """Apply a movement to its lot (lot-tracked products); the stock row is already locked."""

    if not product.track_lots:
        if expiry_date is not None:
            raise ValueError(f"{product.product_code} does not track lots, so a movement cannot set an expiry date.")

        return None  # lot_code stays a free-text tag

    if lot_code is None:
        if delta > ZERO and not allow_unlotted:
            raise ValueError(f"{product.product_code} tracks lots: lot_code is required for stock coming in.")

        if delta < ZERO:
            without_lot = q4(on_hand - lots.lots_total(db, company_id, product.id, location_id))

            if -delta > without_lot:
                raise ConflictError(
                    f"{product.product_code} tracks lots and only {max(without_lot, ZERO).normalize():f} of its "
                    "stock here has no lot: name the lot (lot_code), or ship it FEFO."
                )

        return None

    lot = lots.lot_for_movement(db, company_id, product, lot_code, delta, expiry_date, supplier_id, occurred_at)
    lot_level = lots.lock_lot_level(db, company_id, lot, location_id)
    lot_new = q4((dec(lot_level.on_hand) or ZERO) + delta)

    if lot_new < ZERO:
        raise ConflictError(
            f"Not enough stock in lot {lot.lot_code}: {q4(lot_level.on_hand).normalize():f} at this location."
        )

    lot_level.on_hand = lot_new
    lot_level.updated_at = utcnow()
    return lot


def remove(
    db: Session, company_id: int, product_id: int, location_id: int, type_: str, quantity, **kwargs,
) -> List[InventoryTransaction]:
    """
    Take `quantity` (positive) out of stock as `type_` (SHIPMENT or a negative
    ADJUSTMENT). A lot-tracked product without a lot_code is taken FEFO:
    one row per lot used, earliest expiry first, never from expired lots.
    """

    quantity = q4(quantity)
    product = lots.get_product(db, company_id, product_id)

    if not product.track_lots or kwargs.get("lot_code"):
        return [post(db, company_id, product_id, location_id, type_, -quantity, **kwargs)]

    stock.get_location(db, company_id, location_id)
    level = stock.lock_level(db, company_id, product_id, location_id)
    plan = lots.allocate_fefo(db, company_id, product, location_id, dec(level.on_hand) or ZERO, quantity)
    return [
        post(db, company_id, product_id, location_id, type_, -take,
             **{**kwargs, "lot_code": source.lot_code if source is not None else None})
        for source, take in plan
    ]


def set_to(
    db: Session, company_id: int, product_id: int, location_id: int, target, *,
    user_id: Optional[int], reason_code: str, type_: str = "ADJUSTMENT", **kwargs,
) -> Optional[InventoryTransaction]:
    """
    Bring on_hand to `target` with one ADJUSTMENT (or COUNT) for the
    difference. A COUNT is recorded even when nothing changes (the count
    itself is the audit fact); an unchanged ADJUSTMENT writes nothing.

    With a lot_code on a lot-tracked product, `target` is that lot's
    quantity at the location (a count of one lot).
    """

    product = lots.get_product(db, company_id, product_id)
    stock.get_location(db, company_id, location_id)
    level = stock.lock_level(db, company_id, product_id, location_id)
    lot_code = lots.clean_code(kwargs.get("lot_code"))

    if product.track_lots and lot_code:
        lot = lots.find_lot(db, company_id, product_id, lot_code)
        current = (
            dec(lots.lock_lot_level(db, company_id, lot, location_id).on_hand) or ZERO if lot is not None else ZERO
        )
    else:
        current = dec(level.on_hand) or ZERO

    delta = q4(dec(target) - current)

    if delta == ZERO and type_ == "ADJUSTMENT":
        return None

    return post(
        db, company_id, product_id, location_id, type_, delta,
        user_id=user_id, reason_code=reason_code, **kwargs,
    )


def set_many(
    db: Session,
    company_id: int,
    targets: List[tuple],
    *,
    type_: str,
    reason_code: str,
    user_id: Optional[int],
    reference_type: Optional[str] = None,
    note: Optional[str] = None,
) -> int:
    """
    Bulk version of set_to for imports: targets are (product_id, location_id,
    target_on_hand), already resolved from the caller's own codes. A fixed
    number of queries per 5,000 rows: missing stock rows are created in bulk,
    the rows are locked in id order (stock.lock_levels), and one ledger row is written per
    product and location whose quantity actually changes. Returns that count.
    """

    _validate(type_, Decimal(1), reason_code, note, None)

    if not targets:
        return 0

    tracked = sorted(
        code for (code,) in db.query(Product.product_code).filter(
            Product.company_id == company_id, Product.track_lots.is_(True),
            Product.id.in_(sorted({p for p, _, _ in targets})),
        )
    )

    if tracked:
        # Their stock is per lot: callers import those rows with a lot code (set_to).
        raise ValueError(f"Lot-tracked products need a lot code per row: {', '.join(tracked[:20])}.")

    now = utcnow()
    levels = stock.lock_levels(db, company_id, ((p, loc) for p, loc, _ in targets))
    rows, changed_products = [], set()

    for product_id, location_id, target in targets:
        level = levels[(product_id, location_id)]
        target = q4(target)

        if target < ZERO:
            raise ConflictError("Stock cannot be negative.")

        delta = q4(target - (dec(level.on_hand) or ZERO))

        if delta == ZERO:
            continue

        level.on_hand = target
        level.updated_at = now
        changed_products.add(product_id)
        rows.append(InventoryTransaction(
            company_id=company_id, product_id=product_id, location_id=location_id, type=type_,
            quantity=delta, balance_after=target, reason_code=reason_code, reference_type=reference_type,
            occurred_at=now, created_at=now, created_by=user_id, note=note,
        ))

    db.add_all(rows)
    db.flush()
    stock.sync_product_totals(db, company_id, changed_products)
    return len(rows)


def transfer(
    db: Session,
    company_id: int,
    product_id: int,
    from_location_id: int,
    to_location_id: int,
    quantity,
    *,
    user_id: Optional[int],
    lot_code: Optional[str] = None,
    note: Optional[str] = None,
    occurred_at: Optional[datetime] = None,
) -> TransferOrder:
    """
    Move stock between two locations: a transfer order plus its paired
    TRANSFER_OUT / TRANSFER_IN rows, all or nothing. Both stock rows are
    locked in stock-row id order, the order every multi-row lock uses, so
    opposite transfers (or a transfer and an import) cannot deadlock.

    A lot-tracked product moves the named lot, or, without a lot_code, its
    unexpired lots FEFO (one pair of rows per lot), and the lot arrives at
    the destination with its expiry date.
    """

    quantity = q4(quantity)

    if quantity is None or quantity <= ZERO:
        raise ValueError("quantity must be greater than 0.")

    if from_location_id == to_location_id:
        raise ValueError("A transfer needs two different locations.")

    product = lots.get_product(db, company_id, product_id)
    source = stock.get_location(db, company_id, from_location_id)
    target = stock.get_location(db, company_id, to_location_id)
    lot_code = lots.clean_code(lot_code)

    if not target.is_active:
        raise ConflictError(f"{target.code} is inactive; stock cannot be transferred to it.")

    levels = stock.lock_levels(db, company_id, [(product_id, source.id), (product_id, target.id)])

    if product.track_lots and lot_code is None:
        plan = [
            (balance.lot_code if balance is not None else None, take)
            for balance, take in lots.allocate_fefo(
                db, company_id, product, source.id, dec(levels[(product_id, source.id)].on_hand) or ZERO, quantity
            )
        ]
    else:
        plan = [(lot_code, quantity)]

    order = TransferOrder(
        company_id=company_id, product_id=product_id, from_location_id=source.id, to_location_id=target.id,
        quantity=quantity, status="COMPLETED", lot_code=plan[0][0] if len(plan) == 1 else None,
        note=(note or "").strip() or None, created_by=user_id, created_at=utcnow(),
    )
    db.add(order)
    db.flush()

    common = dict(
        user_id=user_id, reference_type="TRANSFER_ORDER", reference_id=order.id,
        occurred_at=occurred_at, note=note, sync_totals=False,
    )

    for code, take in plan:
        post(db, company_id, product_id, source.id, "TRANSFER_OUT", -take, lot_code=code, **common)
        post(db, company_id, product_id, target.id, "TRANSFER_IN", take, lot_code=code, allow_unlotted=True, **common)

    # The network total is unchanged by a transfer, so no product sync is needed.
    return order


def get_transfer(db: Session, company_id: int, transfer_id: int) -> TransferOrder:
    order = (
        db.query(TransferOrder)
        .filter(TransferOrder.id == transfer_id, TransferOrder.company_id == company_id)
        .first()
    )

    if order is None:
        raise NotFoundError("Transfer not found.")

    return order


# ============================================================
# READS
# ============================================================

def transactions_query(
    db: Session,
    company_id: int,
    product_id: Optional[int] = None,
    location_id: Optional[int] = None,
    types: Optional[Iterable[str]] = None,
    reference_type: Optional[str] = None,
    reference_id: Optional[int] = None,
    created_by: Optional[int] = None,
    lot_code: Optional[str] = None,
    lot_id: Optional[int] = None,
    occurred_from: Optional[datetime] = None,
    occurred_to: Optional[datetime] = None,
):
    """The company's movements matching the filters, newest first."""

    query = db.query(InventoryTransaction).filter(InventoryTransaction.company_id == company_id)

    if product_id is not None:
        query = query.filter(InventoryTransaction.product_id == product_id)

    if location_id is not None:
        query = query.filter(InventoryTransaction.location_id == location_id)

    if types:
        query = query.filter(InventoryTransaction.type.in_(list(types)))

    if reference_type:
        query = query.filter(InventoryTransaction.reference_type == reference_type)

    if reference_id is not None:
        query = query.filter(InventoryTransaction.reference_id == reference_id)

    if created_by is not None:
        query = query.filter(InventoryTransaction.created_by == created_by)

    if lot_code:
        query = query.filter(InventoryTransaction.lot_code == lot_code)

    if lot_id is not None:
        query = query.filter(InventoryTransaction.lot_id == lot_id)

    if occurred_from is not None:
        query = query.filter(InventoryTransaction.occurred_at >= occurred_from)

    if occurred_to is not None:
        query = query.filter(InventoryTransaction.occurred_at < occurred_to)

    return query.order_by(InventoryTransaction.occurred_at.desc(), InventoryTransaction.id.desc())


# ============================================================
# RECONCILE
# ============================================================

def reconcile(db: Session, company_id: Optional[int] = None, fix: bool = False) -> List[dict]:
    """
    Compare every stock row's on_hand with the sum of its ledger rows.
    Returns the differences; with fix=True, sets on_hand to the ledger sum
    (the ledger is the source of truth) and re-syncs product totals.
    company_id None checks every company (operator use).

    Safe while the API is running: the differences come from ONE statement
    (one consistent snapshot, so a movement committing meanwhile cannot show
    up as a false difference), and a fix locks each stock row and re-reads
    its ledger sum under the lock before writing, so a movement posted
    between the check and the fix is never overwritten.
    """

    T = InventoryTransaction
    sums = db.query(
        T.company_id, T.product_id, T.location_id, func.sum(T.quantity).label("total")
    ).group_by(T.company_id, T.product_id, T.location_id)

    if company_id is not None:
        sums = sums.filter(T.company_id == company_id)

    sums = sums.subquery()
    total = func.coalesce(sums.c.total, 0)
    on_key = (
        (sums.c.company_id == InventoryLevel.company_id)
        & (sums.c.product_id == InventoryLevel.product_id)
        & (sums.c.location_id == InventoryLevel.location_id)
    )
    mismatched = (
        db.query(InventoryLevel.company_id, InventoryLevel.product_id, InventoryLevel.location_id,
                 InventoryLevel.on_hand, total)
        .outerjoin(sums, on_key)
        .filter(InventoryLevel.on_hand != total)
    )

    if company_id is not None:
        mismatched = mismatched.filter(InventoryLevel.company_id == company_id)

    differences = [
        {
            "company_id": c, "product_id": p, "location_id": loc,
            "on_hand": q4(on_hand), "ledger": q4(expected), "difference": q4(dec(on_hand) - dec(expected)),
        }
        for c, p, loc, on_hand, expected in mismatched.order_by(
            InventoryLevel.company_id, InventoryLevel.product_id, InventoryLevel.location_id
        )
    ]

    # Ledger rows whose stock row is missing (cannot normally happen).
    orphans = db.query(sums.c.company_id, sums.c.product_id, sums.c.location_id, sums.c.total).filter(
        sums.c.total != 0, ~db.query(InventoryLevel.id).filter(on_key).exists()
    )
    differences += [
        {"company_id": c, "product_id": p, "location_id": loc, "on_hand": None, "ledger": q4(t), "difference": None}
        for c, p, loc, t in orphans.order_by(sums.c.company_id, sums.c.product_id, sums.c.location_id)
    ]

    if fix:
        _fix(db, [d for d in differences if d["on_hand"] is not None])

    return differences


def _fix(db: Session, differences: List[dict]) -> None:
    """Set each listed stock row to its ledger sum, re-read under the row lock."""

    by_company = {}

    for d in differences:
        by_company.setdefault(d["company_id"], []).append((d["product_id"], d["location_id"]))

    for company, pairs in sorted(by_company.items()):
        levels = stock.lock_levels(db, company, pairs)
        product_ids = sorted({p for p, _ in pairs})
        sums = {}

        for start in range(0, len(product_ids), stock.LOCK_BATCH):
            sums.update(
                ((p, loc), dec(t))
                for p, loc, t in db.query(
                    InventoryTransaction.product_id, InventoryTransaction.location_id,
                    func.sum(InventoryTransaction.quantity),
                )
                .filter(InventoryTransaction.company_id == company,
                        InventoryTransaction.product_id.in_(product_ids[start:start + stock.LOCK_BATCH]))
                .group_by(InventoryTransaction.product_id, InventoryTransaction.location_id)
            )

        for key, level in levels.items():
            level.on_hand = q4(sums.get(key) or ZERO)

        db.flush()
        stock.sync_product_totals(db, company, product_ids)


def reconcile_lots(db: Session, company_id: Optional[int] = None, fix: bool = False) -> List[dict]:
    """
    Compare every lot's stock at each location with the sum of its ledger
    rows, and check that no product's lots add up to more than its on_hand.
    With fix=True, lot balances are set to the ledger sum, each re-read
    under the product's stock-row lock (the order every writer uses).
    """

    T = InventoryTransaction
    sums = db.query(
        T.company_id, T.lot_id, T.location_id, func.sum(T.quantity).label("total")
    ).filter(T.lot_id.isnot(None)).group_by(T.company_id, T.lot_id, T.location_id)

    if company_id is not None:
        sums = sums.filter(T.company_id == company_id)

    sums = sums.subquery()
    total = func.coalesce(sums.c.total, 0)
    mismatched = (
        db.query(LotLevel.company_id, LotLevel.product_id, LotLevel.location_id, LotLevel.lot_id,
                 LotLevel.on_hand, total)
        .outerjoin(sums, (sums.c.company_id == LotLevel.company_id) & (sums.c.lot_id == LotLevel.lot_id)
                   & (sums.c.location_id == LotLevel.location_id))
        .filter(LotLevel.on_hand != total)
    )
    over = (
        db.query(LotLevel.company_id, LotLevel.product_id, LotLevel.location_id, func.sum(LotLevel.on_hand),
                 InventoryLevel.on_hand)
        .join(InventoryLevel, (InventoryLevel.company_id == LotLevel.company_id)
              & (InventoryLevel.product_id == LotLevel.product_id)
              & (InventoryLevel.location_id == LotLevel.location_id))
        .group_by(LotLevel.company_id, LotLevel.product_id, LotLevel.location_id, InventoryLevel.on_hand)
        .having(func.sum(LotLevel.on_hand) > InventoryLevel.on_hand)
    )

    if company_id is not None:
        mismatched = mismatched.filter(LotLevel.company_id == company_id)
        over = over.filter(LotLevel.company_id == company_id)

    differences = [
        {"company_id": c, "product_id": p, "location_id": loc, "lot_id": lot, "kind": "LOT_BALANCE",
         "lot_on_hand": q4(on_hand), "ledger": q4(expected)}
        for c, p, loc, lot, on_hand, expected in mismatched.order_by(LotLevel.company_id, LotLevel.lot_id)
    ]
    differences += [
        {"company_id": c, "product_id": p, "location_id": loc, "lot_id": None, "kind": "LOTS_EXCEED_ON_HAND",
         "lot_on_hand": q4(in_lots), "ledger": q4(on_hand)}
        for c, p, loc, in_lots, on_hand in over
    ]

    to_fix = sorted((d for d in differences if d["kind"] == "LOT_BALANCE"), key=lambda d: (d["company_id"], d["lot_id"]))

    if fix:
        for company in sorted({d["company_id"] for d in to_fix}):
            stock.lock_levels(db, company, [(d["product_id"], d["location_id"]) for d in to_fix if d["company_id"] == company])

        for d in to_fix:
            lot = lots.get_lot(db, d["company_id"], d["lot_id"])
            lot_level = lots.lock_lot_level(db, d["company_id"], lot, d["location_id"])
            fresh = (
                db.query(func.sum(T.quantity))
                .filter(T.company_id == d["company_id"], T.lot_id == d["lot_id"], T.location_id == d["location_id"])
                .scalar()
            )
            lot_level.on_hand = q4(dec(fresh) or ZERO)

        db.flush()

    return differences


def has_movements(db: Session, company_id: int, product_id: Optional[int] = None, location_id: Optional[int] = None) -> bool:
    """True if any ledger row exists for this product and/or location."""

    query = db.query(InventoryTransaction.id).filter(InventoryTransaction.company_id == company_id)

    if product_id is not None:
        query = query.filter(InventoryTransaction.product_id == product_id)

    if location_id is not None:
        query = query.filter(InventoryTransaction.location_id == location_id)

    return query.first() is not None


def product_codes(db: Session, company_id: int, ids: Iterable[int]) -> dict:
    ids = list(set(ids))
    return dict(
        db.query(Product.id, Product.product_code).filter(Product.company_id == company_id, Product.id.in_(ids)).all()
    ) if ids else {}
