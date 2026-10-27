"""
Locations and stock positions (tenant-scoped).

inventory_levels is the source of truth for stock. products.inventory is a
DEPRECATED network total kept equal to SUM(on_hand) by sync_product_totals,
which every stock write calls in the same transaction.

Rows written by pre-0003 code may have location_id NULL on demand_history
and purchase_orders; they belong to the company's default location.
"""

from decimal import Decimal
from typing import Dict, Iterable, List, Optional

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from core.errors import ConflictError, NotFoundError
from core.money import ZERO, dec, q4
from database.models import CompanySettings, InventoryLevel, Location, Product
from database.session import utcnow


DEFAULT_CODE = "MAIN"

UNSET = object()


# ============================================================
# LOCATIONS
# ============================================================

def ensure_default_location(db: Session, company_id: int) -> Location:
    """
    Return the company's default location, creating MAIN (and the settings
    row that points at it) if needed. Does not commit.
    """

    settings = db.get(CompanySettings, company_id)

    if settings is None:
        settings = CompanySettings(company_id=company_id)
        db.add(settings)
        db.flush()

    if settings.default_location_id is not None:
        location = db.get(Location, settings.default_location_id)

        if location is not None and location.company_id == company_id:
            return location

    location = (
        db.query(Location)
        .filter(Location.company_id == company_id, Location.code == DEFAULT_CODE)
        .first()
    )

    if location is None:
        location = Location(
            company_id=company_id,
            code=DEFAULT_CODE,
            name="Main location",
            type="WAREHOUSE",
            is_active=True,
        )
        db.add(location)
        db.flush()

    settings.default_location_id = location.id
    db.flush()

    return location


def default_location_id(db: Session, company_id: int) -> int:
    settings = db.get(CompanySettings, company_id)

    if settings is not None and settings.default_location_id is not None:
        return settings.default_location_id

    # Only reached for a company that somehow has no default yet; every
    # registered or migrated company does. The caller's commit persists it.
    return ensure_default_location(db, company_id).id


def get_location(db: Session, company_id: int, location_id: int) -> Location:
    location = (
        db.query(Location)
        .filter(Location.id == location_id, Location.company_id == company_id)
        .first()
    )

    if location is None:
        raise NotFoundError("Location not found.")

    return location


def list_locations(db: Session, company_id: int, active_only: bool = False) -> List[Location]:
    query = db.query(Location).filter(Location.company_id == company_id)

    if active_only:
        query = query.filter(Location.is_active.is_(True))

    return query.order_by(Location.code).all()


def location_map(db: Session, company_id: int) -> Dict[int, Location]:
    return {loc.id: loc for loc in list_locations(db, company_id)}


def resolve_location_id(db: Session, company_id: int, location_id: Optional[int]) -> int:
    """
    The location a write should go to: the one given (validated to belong
    to the company) or the company's default.
    """

    if location_id is None:
        return default_location_id(db, company_id)

    return get_location(db, company_id, location_id).id


# ============================================================
# STOCK READS
# ============================================================

def available(on_hand, reserved):
    """
    Stock that can be sold or shipped: on hand minus reservations.
    Exact (Decimal) for stored values; float when planning passes floats.
    """

    if isinstance(on_hand, Decimal) or isinstance(reserved, Decimal):
        return max((dec(on_hand) or ZERO) - (dec(reserved) or ZERO), ZERO)

    return max(float(on_hand or 0) - float(reserved or 0), 0.0)


def level_rows(db: Session, company_id: int, product_id: Optional[int] = None):
    """
    Lightweight (product_id, location_id, on_hand, reserved, safety_stock_override)
    tuples — no ORM objects, so 500k rows stay cheap.
    """

    query = db.query(
        InventoryLevel.product_id,
        InventoryLevel.location_id,
        InventoryLevel.on_hand,
        InventoryLevel.reserved,
        InventoryLevel.safety_stock_override,
    ).filter(InventoryLevel.company_id == company_id)

    if product_id is not None:
        query = query.filter(InventoryLevel.product_id == product_id)

    return query.all()


# ============================================================
# STOCK WRITES
# ============================================================

def _get_level(db: Session, company_id: int, product_id: int, location_id: int, lock: bool) -> Optional[InventoryLevel]:
    query = db.query(InventoryLevel).filter(
        InventoryLevel.company_id == company_id,
        InventoryLevel.product_id == product_id,
        InventoryLevel.location_id == location_id,
    )

    if lock:
        # populate_existing: a row this session read earlier is re-read with
        # the lock, so its on_hand is the committed value, not a stale copy.
        query = query.with_for_update().populate_existing()

    return query.first()


def _check_product(db: Session, company_id: int, product_id: int) -> None:
    exists = (
        db.query(Product.id)
        .filter(Product.id == product_id, Product.company_id == company_id)
        .first()
    )

    if not exists:
        raise NotFoundError("Product not found.")


def lock_level(db: Session, company_id: int, product_id: int, location_id: int) -> InventoryLevel:
    """
    The stock row for this product and location, locked FOR UPDATE until the
    transaction ends, created (at zero) if it does not exist yet.

    Creating uses INSERT ... ON CONFLICT DO NOTHING: when two requests post
    the first movement for a product and location at the same time, one
    inserts, the other waits for it and then locks the same row, instead of
    failing on the unique constraint. The caller has checked that the
    product and location belong to the company.
    """

    level = _get_level(db, company_id, product_id, location_id, lock=True)

    if level is not None:
        return level

    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    db.execute(
        insert(InventoryLevel)
        .values(
            company_id=company_id, product_id=product_id, location_id=location_id,
            on_hand=ZERO, reserved=ZERO, updated_at=utcnow(),
        )
        .on_conflict_do_nothing(index_elements=["company_id", "product_id", "location_id"])
    )
    return _get_level(db, company_id, product_id, location_id, lock=True)


LOCK_BATCH = 5000


def lock_levels(db: Session, company_id: int, pairs: Iterable[tuple]) -> Dict[tuple, InventoryLevel]:
    """
    The stock rows for these (product_id, location_id) pairs, created at zero
    where missing and locked FOR UPDATE in ascending id order, as a dict
    keyed by the pair. Every code path that locks more than one stock row in
    a transaction uses this order (transfers, imports, reconcile), so two
    transactions touching the same rows wait for each other instead of
    deadlocking. The caller has checked the products and locations.
    """

    pairs = sorted(set(pairs))

    if not pairs:
        return {}

    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    now = utcnow()

    for start in range(0, len(pairs), LOCK_BATCH):
        db.execute(
            insert(InventoryLevel)
            .values([
                {"company_id": company_id, "product_id": p, "location_id": loc, "on_hand": ZERO,
                 "reserved": ZERO, "updated_at": now}
                for p, loc in pairs[start:start + LOCK_BATCH]
            ])
            .on_conflict_do_nothing(index_elements=["company_id", "product_id", "location_id"])
        )

    wanted = set(pairs)
    product_ids = sorted({p for p, _ in pairs})
    ids = []

    for start in range(0, len(product_ids), LOCK_BATCH):
        ids.extend(
            level_id
            for level_id, p, loc in db.query(InventoryLevel.id, InventoryLevel.product_id, InventoryLevel.location_id)
            .filter(InventoryLevel.company_id == company_id,
                    InventoryLevel.product_id.in_(product_ids[start:start + LOCK_BATCH]))
            if (p, loc) in wanted
        )

    ids.sort()
    levels = {}

    for start in range(0, len(ids), LOCK_BATCH):
        for level in (
            db.query(InventoryLevel)
            .filter(InventoryLevel.company_id == company_id, InventoryLevel.id.in_(ids[start:start + LOCK_BATCH]))
            .order_by(InventoryLevel.id)
            .with_for_update()
            .populate_existing()
        ):
            levels[(level.product_id, level.location_id)] = level

    return levels


def set_level(
    db: Session,
    company_id: int,
    product_id: int,
    location_id: int,
    reserved=UNSET,
    safety_stock_override=UNSET,
) -> InventoryLevel:
    """
    Set a stock level's settings (reservations, safety-stock override). The
    product and location must belong to the company. Does not commit.

    on_hand is NOT set here: stock changes only through core.ledger, which
    records every movement.
    """

    _check_product(db, company_id, product_id)
    get_location(db, company_id, location_id)

    level = lock_level(db, company_id, product_id, location_id)

    if reserved is not UNSET:
        level.reserved = q4(reserved)

    if safety_stock_override is not UNSET:
        level.safety_stock_override = q4(safety_stock_override)

    db.flush()
    return level


def sync_product_totals(db: Session, company_id: int, product_ids: Iterable[int]) -> None:
    """
    Keep the deprecated products.inventory equal to the network on-hand
    total. One grouped query per call, whatever the number of products.
    """

    ids = sorted(set(product_ids))

    if not ids:
        return

    totals = {}

    for start in range(0, len(ids), 5000):
        batch = ids[start:start + 5000]
        totals.update(
            db.query(InventoryLevel.product_id, func.sum(InventoryLevel.on_hand))
            .filter(InventoryLevel.company_id == company_id, InventoryLevel.product_id.in_(batch))
            .group_by(InventoryLevel.product_id)
            .all()
        )

    for start in range(0, len(ids), 5000):
        batch = ids[start:start + 5000]

        for product in db.query(Product).filter(Product.company_id == company_id, Product.id.in_(batch)):
            product.inventory = q4(totals.get(product.id) or 0)


def set_legacy_total(
    db: Session, company_id: int, product: Product, total, user_id: Optional[int], reason_code: str,
) -> None:
    """
    DEPRECATED write path: setting products.inventory directly.

    Accepted only while the product is stocked at no location other than the
    default one; the value becomes the default location's on-hand stock,
    posted as a ledger ADJUSTMENT with `reason_code`. Otherwise the caller
    must use /inventory-levels.
    """

    from core import ledger  # ledger builds on this module

    default_id = default_location_id(db, company_id)

    elsewhere = (
        db.query(func.count(InventoryLevel.id))
        .filter(
            InventoryLevel.company_id == company_id,
            InventoryLevel.product_id == product.id,
            InventoryLevel.location_id != default_id,
            (InventoryLevel.on_hand > 0) | (InventoryLevel.reserved > 0),
        )
        .scalar()
    )

    if elsewhere:
        raise ConflictError(
            f"{product.product_code} is stocked at several locations; set stock per location "
            "with /inventory-levels instead of products.inventory (deprecated)."
        )

    ledger.set_to(
        db, company_id, product.id, default_id, total,
        user_id=user_id, reason_code=reason_code, reference_type="MANUAL",
        note="Set through products.inventory (deprecated)",
    )
