"""
The sync engine of the ERP connector framework. Connectors (integrations/)
only read and normalise; everything that touches the database happens here.

One sync = one SyncRun (sync_runs). Per entity, in this order: locations,
suppliers, products, inventory, demand, purchase orders (only those the
integration is set to sync), the engine asks the connector for pages
(connector.sync_<entity>(since, page)), and for each page:

    validate    our own schemas (LocationCreate, SupplierCreate, ProductCreate):
                the same rules as the bulk imports
    match       by (company, source, external_id); a row with no external id
                but the same code / name is ADOPTED (linked) the first time
    upsert      only fields the connector provided; nothing is written when
                nothing differs (counted "unchanged")
    stock       on_hand goes through the inventory ledger (an ADJUSTMENT with
                reference_type INTEGRATION), never overwritten, and only when
                the ERP's figure differs; lot-tracked products need a lot
                code, else the row is reported as an error
    commit      the page and its cursor together, so a crash resumes cleanly

Partial failure: a record that fails validation (or is refused by the
database) is reported in the run (entity, external id, message) and the
rest continue; the run ends PARTIAL. A page the database rejects is retried
record by record to find the bad one. A connector that cannot reach the
system fails its entity; bad credentials fail the run.

Incremental sync: per entity the integration stores the watermark of the
last complete read ("since"). A complete read with NO failed records moves
it forward; with failures it stays, so the failed records are read again
next time (the upserts are idempotent, so this is safe). A run that hits
its record or time budget stores where to continue and ends PARTIAL; the
next run resumes there.

Idempotency: re-running a sync of unchanged data creates, changes and posts
nothing. Demand is a REPLACE of the day's total (see integrations/base.py),
never an addition. A purchase order that is no longer OPEN here is not
changed by the ERP. Purchase orders the ERP marks RECEIVED are marked so
here WITHOUT a stock posting (the stock arrives with the inventory sync).

One run per integration at a time (partial unique index): a second sync is
refused with 409; a RUNNING run older than the stale limit (its worker
died) is marked FAILED and replaced.
"""

import logging
import os
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from pydantic import ValidationError
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from api.schemas import LocationCreate, ProductCreate, SupplierCreate
from core import billing, bom, currencies, fx, integrations, ledger, roi, sourcing, stock, units, webhooks
from observability import metrics
from core.errors import ConflictError, NotFoundError, PaymentRequiredError
from core.money import ZERO, q4
from core.services import refresh_daily_demand
from database.models import (
    PO_ERP_STATUSES,
    PO_INBOUND_STATUSES,
    Company,
    DemandHistory,
    Integration,
    InventoryLevel,
    Location,
    Product,
    PurchaseOrder,
    Supplier,
    SyncRun,
)
from database.region import deployment_region
from database.session import utcnow
from integrations import registry
from integrations.base import (
    ENTITIES,
    BadRecord,
    ConnectorAuthError,
    ConnectorError,
    Page,
)


logger = logging.getLogger("supply_chain_worker")

JOB = "integrations"
RECONCILE_KEY = "_reconcile"  # in integration.cursors: {"at": ISO time of the last full reconcile}
MAX_ERRORS = 50  # stored per run (errors_total counts them all)
MAX_PAGE_RECORDS = 5000
MAX_MESSAGE = 300
LOOKUP_CHUNK = 5000
DEFAULT_LEAD_TIME = 7.0  # days, for a new supplier whose ERP gives none
DEFAULT_RELIABILITY = 0.90
MAX_NUMBER = Decimal(10) ** 12


def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        raise RuntimeError(f"{name} must be a whole number.") from None

    if not low <= value <= high:
        raise RuntimeError(f"{name} must be between {low} and {high}.")

    return value


def max_records() -> int:
    return _int_env("INTEGRATIONS_MAX_RECORDS_PER_RUN", 100_000, 10, 5_000_000)


def max_seconds() -> int:
    return _int_env("INTEGRATIONS_MAX_RUN_SECONDS", 900, 1, 86_400)


def stale_minutes() -> int:
    return _int_env("INTEGRATIONS_SYNC_STALE_MINUTES", 120, 5, 1440)


def reconcile_hour() -> int:
    """UTC hour from which the daily full reconcile of connectors that want one may start."""

    return _int_env("INTEGRATIONS_RECONCILE_HOUR_UTC", 2, 0, 23)


def validate_env() -> None:
    max_records()
    max_seconds()
    stale_minutes()
    reconcile_hour()


# ============================================================
# CLAIM (one running sync per integration)
# ============================================================

def claim(
    db: Session, integration: Integration, trigger: str, user_id: Optional[int] = None, now: Optional[datetime] = None,
) -> SyncRun:
    """Create the RUNNING run (committed), or ConflictError when one is already running."""

    now = now or utcnow()
    company_id, integration_id = integration.company_id, integration.id

    for _ in range(2):
        run = SyncRun(
            company_id=company_id, integration_id=integration_id, status="RUNNING", trigger=trigger,
            triggered_by=user_id, started_at=now, errors_total=0,
        )
        db.add(run)

        try:
            db.commit()
            return run
        except IntegrityError:
            db.rollback()

        # A run whose worker died is replaced; a live one is respected.
        abandoned = (
            db.query(SyncRun)
            .filter(
                SyncRun.company_id == company_id, SyncRun.integration_id == integration_id,
                SyncRun.status == "RUNNING", SyncRun.started_at < now - timedelta(minutes=stale_minutes()),
            )
            .update(
                {
                    SyncRun.status: "FAILED", SyncRun.finished_at: now, SyncRun.errors_total: 1,
                    SyncRun.errors: [{"entity": None, "external_id": None, "message": "The sync stopped unexpectedly."}],
                },
                synchronize_session=False,
            )
        )
        db.commit()

        if not abandoned:
            break

    raise ConflictError("A sync of this integration is already running. Try again when it has finished.")


# ============================================================
# RESULTS
# ============================================================

COUNT_KEYS = ("created", "updated", "unchanged", "skipped", "failed")
Outcome = Tuple[str, Optional[str]]  # (kind, message)


def _new_counts() -> Dict[str, int]:
    return {key: 0 for key in COUNT_KEYS}


@dataclass
class Progress:
    counts: Dict[str, Dict[str, int]] = field(default_factory=dict)
    errors: List[dict] = field(default_factory=list)
    errors_total: int = 0
    records: int = 0
    truncated: bool = False

    def count(self, entity: str, kind: str, n: int = 1) -> None:
        self.counts.setdefault(entity, _new_counts())[kind] += n

    def error(self, entity: str, external_id: Optional[str], message: str) -> None:
        self.errors_total += 1

        if len(self.errors) < MAX_ERRORS:
            self.errors.append({
                "entity": entity, "external_id": (external_id or None) and str(external_id)[:200],
                "message": message[:MAX_MESSAGE],
            })

    def totals(self) -> Dict[str, int]:
        total = _new_counts()

        for counts in self.counts.values():
            for key in COUNT_KEYS:
                total[key] += counts[key]

        return total


@dataclass
class Context:
    db: Session
    integration: Integration
    company_id: int
    source: str
    include: frozenset
    secrets: Dict[str, str]
    full: bool = False  # a reconcile run: stored cursors are ignored
    _default_location: Optional[int] = None
    _base_currency: Optional[str] = None

    @property
    def default_location_id(self) -> int:
        if self._default_location is None:
            self._default_location = stock.default_location_id(self.db, self.company_id)

        return self._default_location

    @property
    def base_currency(self) -> str:
        if self._base_currency is None:
            self._base_currency = fx.base_currency(self.db, self.company_id)

        return self._base_currency

    def excluded(self, location_external_id: Optional[str]) -> bool:
        return bool(self.include) and location_external_id is not None and location_external_id not in self.include


# ============================================================
# VALIDATION HELPERS
# ============================================================

def _fail(message: str) -> Outcome:
    return "failed", message[:MAX_MESSAGE]


def _validation_message(exc: ValidationError) -> str:
    parts = []

    for error in exc.errors()[:3]:
        where = ".".join(str(p) for p in error.get("loc", ()))
        parts.append(f"{where}: {error.get('msg', 'invalid')}".replace("Value error, ", ""))

    return "; ".join(parts)


def _decimal(value: Any, name: str, positive: bool = False) -> Decimal:
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"{name} is not a number.") from None

    if not number.is_finite():
        raise ValueError(f"{name} is not a number.")

    if number < 0 or (positive and number == 0):
        raise ValueError(f"{name} must be {'greater than' if positive else 'at least'} 0.")

    if number > MAX_NUMBER:
        raise ValueError(f"{name} is too large.")

    return q4(number)


def _date(value: Any, name: str) -> date:
    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, date):
        return value

    raise ValueError(f"{name} is not a date.")


def _ext(value: Any, name: str, required: bool = True) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ValueError(f"{name} is required.")

        return None

    text = str(value).strip()

    if len(text) > 200:
        raise ValueError(f"{name} is longer than 200 characters.")

    return text


def _set(row: Any, values: Dict[str, Any]) -> bool:
    """Assign the values that differ; True when anything changed."""

    changed = False

    for name, value in values.items():
        if getattr(row, name) != value:
            setattr(row, name, value)
            changed = True

    return changed


def _by_external(db: Session, model: Any, company_id: int, source: str, ids: Sequence[str]) -> Dict[str, Any]:
    found: Dict[str, Any] = {}
    ids = sorted(set(ids))

    for start in range(0, len(ids), LOOKUP_CHUNK):
        for row in db.query(model).filter(
            model.company_id == company_id, model.source == source,
            model.external_id.in_(ids[start:start + LOOKUP_CHUNK]),
        ):
            found[row.external_id] = row

    return found


def _by_column(db: Session, model: Any, company_id: int, column: Any, values: Sequence[str], lower: bool = False) -> Dict[str, Any]:
    found: Dict[str, Any] = {}
    values = sorted(set(values))

    for start in range(0, len(values), LOOKUP_CHUNK):
        chunk = values[start:start + LOOKUP_CHUNK]
        expression = func.lower(column) if lower else column

        for row in db.query(model).filter(model.company_id == company_id, expression.in_(chunk)):
            key = getattr(row, column.key)
            found[key.lower() if lower else key] = row

    return found


def _limit_message(ctx: Context, key: str, adding: int) -> Optional[str]:
    """The plan-limit message when `adding` new rows would not fit, else None."""

    if adding <= 0:
        return None

    try:
        billing.check_limit(ctx.db, ctx.company_id, key, adding=adding)
    except PaymentRequiredError as exc:
        return str(exc)

    return None


# ============================================================
# ENTITY HANDLERS (each returns one Outcome per record, in order)
# ============================================================

def _locations(ctx: Context, records: list) -> List[Outcome]:
    db, cid = ctx.db, ctx.company_id
    existing = _by_external(db, Location, cid, ctx.source, [r.external_id for r in records if r.external_id])
    by_code = _by_column(db, Location, cid, Location.code, [str(r.code).strip().upper().replace(" ", "-") for r in records if r.code])
    default_id = ctx.default_location_id
    message = _limit_message(ctx, "max_locations", sum(1 for r in records if r.external_id not in existing))
    outcomes = []

    for rec in records:
        try:
            ext = _ext(rec.external_id, "external_id")

            if ctx.excluded(ext):
                outcomes.append(("skipped", None))
                continue

            provided = {k: getattr(rec, k) for k in ("type", "country", "city", "timezone", "is_active") if getattr(rec, k) is not None}
            model = LocationCreate(code=rec.code, name=rec.name, **provided)
        except ValidationError as exc:
            outcomes.append(_fail(_validation_message(exc)))
            continue
        except ValueError as exc:
            outcomes.append(_fail(str(exc)))
            continue

        values = {"code": model.code, "name": model.name, **{k: getattr(model, k) for k in provided}}
        row = existing.get(ext)
        clash = by_code.get(model.code)

        if row is None:
            if clash is not None and clash.source is None and clash.external_id is None:
                row = clash  # adopt
            elif clash is not None:
                outcomes.append(_fail(f"Location code {model.code} is already used by another record."))
                continue
        elif clash is not None and clash is not row:
            outcomes.append(_fail(f"Location code {model.code} is already used by another record."))
            continue

        if row is None:
            if message:
                outcomes.append(_fail(message))
                continue

            row = Location(company_id=cid, source=ctx.source, external_id=ext, **model.model_dump())
            db.add(row)
            existing[ext], by_code[model.code] = row, row
            outcomes.append(("created", None))
            continue

        if row.id == default_id and values.get("is_active") is False:
            outcomes.append(_fail("The default location cannot be deactivated."))
            continue

        changed = row.source != ctx.source or row.external_id != ext
        row.source, row.external_id = ctx.source, ext
        changed = _set(row, values) or changed
        existing[ext], by_code[model.code] = row, row
        outcomes.append(("updated" if changed else "unchanged", None))

    return outcomes


def _suppliers(ctx: Context, records: list) -> List[Outcome]:
    db, cid = ctx.db, ctx.company_id
    existing = _by_external(db, Supplier, cid, ctx.source, [r.external_id for r in records if r.external_id])
    by_name = _by_column(db, Supplier, cid, Supplier.name, [" ".join(str(r.name).split()).lower() for r in records if r.name], lower=True)
    outcomes = []

    for rec in records:
        try:
            ext = _ext(rec.external_id, "external_id")
            row = existing.get(ext)
            model = SupplierCreate(
                name=rec.name, location=rec.location,
                lead_time=rec.lead_time if rec.lead_time is not None else (row.lead_time if row else DEFAULT_LEAD_TIME),
                reliability=rec.reliability if rec.reliability is not None else (row.reliability if row else DEFAULT_RELIABILITY),
            )
        except ValidationError as exc:
            outcomes.append(_fail(_validation_message(exc)))
            continue
        except ValueError as exc:
            outcomes.append(_fail(str(exc)))
            continue

        clash = by_name.get(model.name.lower())

        if row is None and clash is not None and clash.source is None and clash.external_id is None:
            row = clash  # adopt
        elif clash is not None and clash is not row:
            outcomes.append(_fail(f"A supplier named '{model.name}' already exists."))
            continue

        if row is None:
            row = Supplier(company_id=cid, source=ctx.source, external_id=ext, **model.model_dump())
            db.add(row)
            existing[ext], by_name[model.name.lower()] = row, row
            outcomes.append(("created", None))
            continue

        values = {"name": model.name, "lead_time": model.lead_time, "reliability": model.reliability}

        if rec.location is not None:
            values["location"] = model.location

        changed = row.source != ctx.source or row.external_id != ext
        row.source, row.external_id = ctx.source, ext
        changed = _set(row, values) or changed
        existing[ext], by_name[model.name.lower()] = row, row
        outcomes.append(("updated" if changed else "unchanged", None))

    return outcomes


PRODUCT_OPTIONAL = ("base_uom", "price", "price_currency", "unit_cost", "cost_currency", "product_type")


def _has_quantities(db: Session, company_id: int, product_id: int) -> bool:
    if bom.has_lines(db, company_id, product_id):
        return True

    for model in (InventoryLevel, DemandHistory, PurchaseOrder):
        query = db.query(model.id).filter(model.company_id == company_id, model.product_id == product_id)

        if model is InventoryLevel:
            query = query.filter((InventoryLevel.on_hand != 0) | (InventoryLevel.reserved != 0))

        if query.first() is not None:
            return True

    return False


def _products(ctx: Context, records: list) -> List[Outcome]:
    db, cid = ctx.db, ctx.company_id
    existing = _by_external(db, Product, cid, ctx.source, [r.external_id for r in records if r.external_id])
    by_code = _by_column(db, Product, cid, Product.product_code, [" ".join(str(r.product_code).split()) for r in records if r.product_code])
    suppliers = _by_external(db, Supplier, cid, ctx.source, [r.supplier_external_id for r in records if r.supplier_external_id])
    message = _limit_message(ctx, "max_products", sum(1 for r in records if r.external_id not in existing))
    touched, outcomes = [], []

    for rec in records:
        try:
            ext = _ext(rec.external_id, "external_id")
            provided = {k: getattr(rec, k) for k in PRODUCT_OPTIONAL if getattr(rec, k) is not None}
            model = ProductCreate(
                product_code=rec.product_code, name=rec.name, daily_demand=0, price=provided.pop("price", 0),
                **provided,
            )
            provided_fields = set(provided) | ({"price"} if rec.price is not None else set())
        except ValidationError as exc:
            outcomes.append(_fail(_validation_message(exc)))
            continue
        except ValueError as exc:
            outcomes.append(_fail(str(exc)))
            continue

        supplier_id = None

        if rec.supplier_external_id:
            supplier = suppliers.get(rec.supplier_external_id.strip())

            if supplier is None:
                outcomes.append(_fail(f"Supplier {rec.supplier_external_id} has not been synced."))
                continue

            supplier_id = supplier.id

        values = {"product_code": model.product_code, "name": model.name}
        values.update({k: getattr(model, k) for k in provided_fields})

        if supplier_id is not None:
            values["supplier_id"] = supplier_id

        row = existing.get(ext)
        clash = by_code.get(model.product_code)

        if row is None and clash is not None and clash.source is None and clash.external_id is None:
            row = clash  # adopt
        elif clash is not None and clash is not row:
            outcomes.append(_fail(f"Product code {model.product_code} is already used by another record."))
            continue

        if row is None:
            if message:
                outcomes.append(_fail(message))
                continue

            defaults = {
                "base_uom": units.DEFAULT_UNIT, "price_currency": ctx.base_currency, "cost_currency": ctx.base_currency,
                "price": ZERO,
            }
            row = Product(company_id=cid, source=ctx.source, external_id=ext, inventory=0, daily_demand=0, **{**defaults, **values})
            db.add(row)
            existing[ext], by_code[model.product_code] = row, row
            touched.append(row)
            outcomes.append(("created", None))
            continue

        new_uom = values.get("base_uom")

        if new_uom and new_uom != row.base_uom and _has_quantities(db, cid, row.id):
            outcomes.append(_fail(
                f"{row.product_code} already has stock, demand or orders in {row.base_uom}; its base unit cannot change."
            ))
            continue

        if "product_type" in values and values["product_type"] != row.product_type:
            problem = bom.type_change_error(row, values["product_type"], bool(bom.parents_with_bom(db, cid, [row.id])))

            if problem:
                outcomes.append(_fail(problem))
                continue

        changed = row.source != ctx.source or row.external_id != ext
        row.source, row.external_id = ctx.source, ext
        changed = _set(row, values) or changed
        existing[ext], by_code[model.product_code] = row, row

        if changed:
            touched.append(row)

        outcomes.append(("updated" if changed else "unchanged", None))

    db.flush()
    # A preferred supplier gets its supplier offer, as in the bulk import.
    sourcing.ensure_offers_for_products(db, cid, [p.id for p in touched if p.supplier_id is not None])
    return outcomes


def _resolve(ctx: Context, model: Any, ids: Sequence[Optional[str]]) -> Dict[str, Any]:
    return _by_external(ctx.db, model, ctx.company_id, ctx.source, [i.strip() for i in ids if i])


def _inventory(ctx: Context, records: list) -> List[Outcome]:
    db, cid = ctx.db, ctx.company_id
    products = _resolve(ctx, Product, [r.product_external_id for r in records])
    locations = _resolve(ctx, Location, [r.location_external_id for r in records])
    outcomes: List[Optional[Outcome]] = [None] * len(records)
    batch: Dict[Tuple[int, int], Tuple[int, Decimal]] = {}  # (product, location) -> (record index, target)

    for index, rec in enumerate(records):
        try:
            product_ext = _ext(rec.product_external_id, "product_external_id")
            location_ext = _ext(rec.location_external_id, "location_external_id")

            if ctx.excluded(location_ext):
                outcomes[index] = ("skipped", None)
                continue

            target = _decimal(rec.on_hand, "on_hand")
            product, location = products.get(product_ext), locations.get(location_ext)

            if product is None:
                raise ValueError(f"Product {product_ext} has not been synced.")

            if location is None:
                raise ValueError(f"Location {location_ext} has not been synced.")

            lot_code = (rec.lot_code or "").strip() or None

            if product.track_lots:
                if lot_code is None:
                    raise ValueError(f"{product.product_code} tracks lots: the ERP figure needs a lot code, so it is skipped.")

                row = ledger.set_to(
                    db, cid, product.id, location.id, target, user_id=None, reason_code="CORRECTION",
                    reference_type="INTEGRATION", reference_id=ctx.integration.id, lot_code=lot_code,
                    note=f"Synced from {ctx.integration.type}",
                )
                outcomes[index] = ("updated" if row is not None else "unchanged", None)
                continue
        except (ValueError, ConflictError, NotFoundError) as exc:
            outcomes[index] = _fail(str(exc))
            continue

        key = (product.id, location.id)

        if key in batch:
            outcomes[batch[key][0]] = ("skipped", None)  # the later figure wins

        batch[key] = (index, target)

    if batch:
        current = {
            (p, loc): on_hand for p, loc, on_hand in db.query(
                InventoryLevel.product_id, InventoryLevel.location_id, InventoryLevel.on_hand
            ).filter(
                InventoryLevel.company_id == cid, InventoryLevel.product_id.in_({p for p, _ in batch}),
                InventoryLevel.location_id.in_({loc for _, loc in batch}),
            )
        }
        ledger.set_many(
            db, cid, [(p, loc, target) for (p, loc), (_, target) in batch.items()],
            type_="ADJUSTMENT", reason_code="CORRECTION", user_id=None, reference_type="INTEGRATION",
            note=f"Synced from {ctx.integration.type}",
        )

        for (p, loc), (index, target) in batch.items():
            before = q4(current.get((p, loc), ZERO))
            outcomes[index] = ("updated" if before != target else "unchanged", None)

    return [o or ("unchanged", None) for o in outcomes]


def _demand(ctx: Context, records: list) -> List[Outcome]:
    db, cid = ctx.db, ctx.company_id
    products = _resolve(ctx, Product, [r.product_external_id for r in records])
    locations = _resolve(ctx, Location, [r.location_external_id for r in records])
    default_id = ctx.default_location_id
    today = utcnow().date()
    outcomes: List[Optional[Outcome]] = [None] * len(records)
    latest: Dict[Tuple[int, int, date], Tuple[int, Decimal]] = {}

    for index, rec in enumerate(records):
        try:
            product_ext = _ext(rec.product_external_id, "product_external_id")
            location_ext = _ext(rec.location_external_id, "location_external_id", required=False)

            if ctx.excluded(location_ext):
                outcomes[index] = ("skipped", None)
                continue

            day, quantity = _date(rec.date, "date"), _decimal(rec.quantity, "quantity")
            product = products.get(product_ext)

            if product is None:
                raise ValueError(f"Product {product_ext} has not been synced.")

            if location_ext is not None and location_ext not in locations:
                raise ValueError(f"Location {location_ext} has not been synced.")

            if day > today:
                raise ValueError("date is in the future.")

            if day < date(2000, 1, 1):
                raise ValueError("date is before 2000.")
        except ValueError as exc:
            outcomes[index] = _fail(str(exc))
            continue

        key = (product.id, locations[location_ext].id if location_ext is not None else default_id, day)

        if key in latest:
            outcomes[latest[key][0]] = ("skipped", None)

        latest[key] = (index, quantity)

    if latest:
        days = [d for _, _, d in latest]
        stored: Dict[Tuple[int, int, date], DemandHistory] = {}
        product_ids = sorted({p for p, _, _ in latest})

        for start in range(0, len(product_ids), LOOKUP_CHUNK):
            for row in db.query(DemandHistory).filter(
                DemandHistory.company_id == cid, DemandHistory.product_id.in_(product_ids[start:start + LOOKUP_CHUNK]),
                DemandHistory.date >= min(days), DemandHistory.date <= max(days),
            ):
                stored[(row.product_id, row.location_id or default_id, row.date)] = row

        for key, (index, quantity) in latest.items():
            row = stored.get(key)

            if row is None:
                db.add(DemandHistory(company_id=cid, product_id=key[0], location_id=key[1], date=key[2], quantity=quantity))
                outcomes[index] = ("created", None)
            elif q4(row.quantity) != quantity or row.location_id != key[1]:
                row.quantity, row.location_id = quantity, key[1]
                outcomes[index] = ("updated", None)
            else:
                outcomes[index] = ("unchanged", None)

        db.flush()
        changed = sorted({key[0] for key, (i, _) in latest.items() if outcomes[i][0] in ("created", "updated")})

        if changed:
            refresh_daily_demand(db, cid, changed)

    return [o or ("unchanged", None) for o in outcomes]


SYNC_UPDATABLE = PO_INBOUND_STATUSES  # 3.9: APPROVED, SENT, CONFIRMED, PARTIALLY_RECEIVED


def _purchase_orders(ctx: Context, records: list) -> List[Outcome]:
    db, cid = ctx.db, ctx.company_id
    products = _resolve(ctx, Product, [r.product_external_id for r in records])
    suppliers = _resolve(ctx, Supplier, [r.supplier_external_id for r in records])
    locations = _resolve(ctx, Location, [r.location_external_id for r in records])
    existing = _by_external(db, PurchaseOrder, cid, ctx.source, [r.external_id for r in records if r.external_id])
    outcomes = []

    for rec in records:
        try:
            ext = _ext(rec.external_id, "external_id")
            location_ext = _ext(rec.location_external_id, "location_external_id", required=False)

            if ctx.excluded(location_ext):
                outcomes.append(("skipped", None))
                continue

            product_ext = _ext(rec.product_external_id, "product_external_id")
            supplier_ext = _ext(rec.supplier_external_id, "supplier_external_id", required=False)
            quantity = _decimal(rec.quantity, "quantity", positive=True)
            order_date, expected_date = _date(rec.order_date, "order_date"), _date(rec.expected_date, "expected_date")
            status = str(rec.status or "OPEN").strip().upper()

            # Connectors speak OPEN / RECEIVED / CANCELLED; an open ERP order is placed: SENT (3.9).
            if status not in PO_ERP_STATUSES:
                raise ValueError(f"status must be one of {', '.join(PO_ERP_STATUSES)}.")

            status = "SENT" if status == "OPEN" else status

            if expected_date < order_date:
                raise ValueError("expected_date is before order_date.")

            unit_cost = _decimal(rec.unit_cost, "unit_cost") if rec.unit_cost is not None else None
            currency = currencies.normalise(rec.currency) if rec.currency else None

            if unit_cost is not None and currency is None:
                currency = ctx.base_currency

            if unit_cost is None:
                currency = None

            product = products.get(product_ext)

            if product is None:
                raise ValueError(f"Product {product_ext} has not been synced.")

            if supplier_ext is not None and supplier_ext not in suppliers:
                raise ValueError(f"Supplier {supplier_ext} has not been synced.")

            if location_ext is not None and location_ext not in locations:
                raise ValueError(f"Location {location_ext} has not been synced.")
        except ValueError as exc:
            outcomes.append(_fail(str(exc)))
            continue

        values = {
            "quantity": quantity, "unit_cost": unit_cost, "currency": currency, "order_date": order_date,
            "expected_date": expected_date,
            "supplier_id": suppliers[supplier_ext].id if supplier_ext is not None else None,
            "location_id": locations[location_ext].id if location_ext is not None else ctx.default_location_id,
        }
        row = existing.get(ext)

        if row is None:
            row = PurchaseOrder(
                company_id=cid, source=ctx.source, external_id=ext, product_id=product.id, status=status,
                received_at=utcnow() if status == "RECEIVED" else None,
                quantity_received=quantity if status == "RECEIVED" else 0,
                cancelled_at=utcnow() if status == "CANCELLED" else None, **values,
            )
            db.add(row)
            existing[ext] = row
            outcomes.append(("created", None))
            continue

        if row.product_id != product.id:
            outcomes.append(_fail("The product of an existing purchase order cannot change."))
            continue

        # 3.9: only orders still on their way are updated; received / cancelled here are not reopened by the
        # ERP, and drafts / orders waiting for approval are the app's own (never linked by a sync).
        if row.status not in SYNC_UPDATABLE:
            outcomes.append(("unchanged", None))
            continue

        if quantity < (row.quantity_received or 0):
            outcomes.append(_fail("The ERP quantity is below what was already received here."))
            continue

        changed = _set(row, values)

        if status != "SENT":
            row.status = status
            row.received_at = utcnow() if status == "RECEIVED" else None
            row.cancelled_at = utcnow() if status == "CANCELLED" else None
            row.quantity_received = row.quantity if status == "RECEIVED" else row.quantity_received
            changed = True

        outcomes.append(("updated" if changed else "unchanged", None))

    return outcomes


HANDLERS: Dict[str, Callable[[Context, list], List[Outcome]]] = {
    "locations": _locations, "suppliers": _suppliers, "products": _products,
    "inventory": _inventory, "demand": _demand, "purchase_orders": _purchase_orders,
}


def _record_id(record: Any) -> Optional[str]:
    for name in ("external_id", "product_external_id"):
        value = getattr(record, name, None)

        if value:
            return str(value)

    return None


def _apply_page(ctx: Context, entity: str, records: list) -> List[Outcome]:
    """
    The handler's outcomes for the records. If the database rejects the
    page it is rolled back and retried record by record, so one bad record
    cannot take the others down.
    """

    handler, db = HANDLERS[entity], ctx.db

    try:
        outcomes = handler(ctx, records)
        db.flush()
        return outcomes
    except (IntegrityError, SQLAlchemyError) as exc:
        db.rollback()
        logger.warning("Integration %s: page rejected by the database (%s); retrying record by record",
                       ctx.integration.id, type(exc).__name__)

    outcomes = []

    for record in records:
        try:
            outcomes.append(handler(ctx, [record])[0])
            db.commit()
        except (IntegrityError, SQLAlchemyError):
            db.rollback()
            outcomes.append(_fail("The database rejected this record."))

    return outcomes


# ============================================================
# ONE ENTITY
# ============================================================

class _Stop(Exception):
    """Abort the whole run (bad credentials)."""


def _sync_entity(ctx: Context, connector: Any, entity: str, progress: Progress, deadline: float) -> None:
    db, integration = ctx.db, ctx.integration
    state = {} if ctx.full else dict((integration.cursors or {}).get(entity) or {})
    since, page, next_since, failed = state.get("since"), state.get("page"), state.get("next_since"), bool(state.get("failed"))
    read = getattr(connector, f"sync_{entity}")
    seen = set()
    budget = max_records()

    while True:
        if progress.records >= budget or time.monotonic() >= deadline:
            progress.truncated = True
            _save_cursor(db, integration, entity, {"since": since, "page": page, "next_since": next_since, "failed": failed})
            progress.error(entity, None, "The run limit was reached; the next sync continues from here.")
            db.commit()
            return

        result = read(since, page)

        if not isinstance(result, Page) or not isinstance(result.records, list):
            raise ConnectorError("The connector returned something other than a page.")

        if len(result.records) > MAX_PAGE_RECORDS:
            raise ConnectorError(f"The connector returned more than {MAX_PAGE_RECORDS} records in one page.")

        good = [r for r in result.records if not isinstance(r, BadRecord)]

        for bad in (r for r in result.records if isinstance(r, BadRecord)):
            progress.count(entity, "failed")
            progress.error(entity, bad.external_id, integrations.redact(str(bad.message), ctx.secrets))
            failed = True

        if good:
            outcomes = _apply_page(ctx, entity, good)

            for record, (kind, message) in zip(good, outcomes, strict=True):
                progress.count(entity, kind)

                if kind == "failed":
                    failed = True
                    progress.error(entity, _record_id(record), integrations.redact(message or "Failed.", ctx.secrets))

        progress.records += len(result.records)

        if result.watermark is not None:
            next_since = str(result.watermark)

        page = result.next_page

        if page is None:
            # Read completely: a clean read moves the watermark; failures keep it, so they are retried.
            _save_cursor(db, integration, entity, {"since": since if failed else (next_since or since)})
        else:
            if page in seen:
                raise ConnectorError("The connector returned the same page twice.")

            seen.add(page)
            _save_cursor(db, integration, entity, {"since": since, "page": page, "next_since": next_since, "failed": failed})

        db.commit()

        if page is None:
            return


def _save_cursor(db: Session, integration: Integration, entity: str, state: dict) -> None:
    cursors = dict(integration.cursors or {})
    state = {k: v for k, v in state.items() if v not in (None, False)}

    if state:
        cursors[entity] = state
    else:
        cursors.pop(entity, None)

    integration.cursors = cursors


# ============================================================
# THE RUN
# ============================================================

def execute(session_factory: Callable[[], Session], run_id: int, full_reconcile: bool = False) -> None:
    """Run a claimed sync to the end and record the result. Never raises. full_reconcile: ignore the cursors."""

    started = time.monotonic()

    with session_factory() as db:
        run = db.get(SyncRun, run_id)

        if run is None or run.status != "RUNNING":
            return

        integration = (
            db.query(Integration)
            .filter(Integration.id == run.integration_id, Integration.company_id == run.company_id)
            .first()
        )
        progress = Progress()
        fatal: Optional[str] = None

        try:
            if integration is None:
                raise ConnectorError("The integration no longer exists.")

            fatal = _run_entities(db, run, integration, progress, started, full_reconcile)
        except Exception as exc:  # recorded on the run; class name only (messages could carry data)
            db.rollback()
            logger.error("Sync run %s failed: %s", run_id, type(exc).__name__)
            fatal = fatal or f"The sync stopped with an unexpected error ({type(exc).__name__})."

        try:
            _finish(db, run_id, integration, progress, fatal, started, full_reconcile)
        except Exception as exc:
            db.rollback()
            logger.error("Sync run %s could not be recorded: %s", run_id, type(exc).__name__)


def _run_entities(
    db: Session, run: SyncRun, integration: Integration, progress: Progress, started: float, full: bool = False,
) -> Optional[str]:
    """Sync the integration's entities into `progress`; a message when the whole run failed, else None."""

    connector_cls = integrations.connector_class(integration)

    missing = integrations.missing_credentials(integration)

    if missing:
        return f"Credentials are not set: {', '.join(missing)}."

    try:
        connector = integrations.build_connector(integration)
    except integrations.CredentialsUnreadable as exc:
        return str(exc)

    secrets = dict(connector.credentials)
    connector.full_reconcile = full
    ctx = Context(
        db=db, integration=integration, company_id=integration.company_id, source=integrations.source_of(integration),
        include=frozenset(integration.settings.get("locations") or []), secrets=secrets, full=full,
    )
    deadline = started + max_seconds()
    wanted = set(integration.settings.get("entities") or connector_cls.entities())

    for entity in (e for e in ENTITIES if e in wanted and e in connector_cls.entities()):
        try:
            _sync_entity(ctx, connector, entity, progress, deadline)
        except ConnectorAuthError as exc:
            db.rollback()
            progress.error(entity, None, integrations.redact(str(exc), secrets))
            return "The system refused the credentials."
        except ConnectorError as exc:
            db.rollback()
            progress.error(entity, None, integrations.redact(str(exc) or "The connector failed.", secrets))
            progress.count(entity, "failed")
        except Exception as exc:  # one entity failing must not stop the others
            db.rollback()
            logger.error("Sync run %s: %s failed: %s", run.id, entity, type(exc).__name__)
            progress.error(entity, None, f"Unexpected error ({type(exc).__name__}).")
            progress.count(entity, "failed")

        run_row = db.get(SyncRun, run.id)
        run_row.counts, run_row.errors, run_row.errors_total = progress.counts, progress.errors, progress.errors_total
        db.commit()

    return None


def _finish(
    db: Session, run_id: int, integration: Optional[Integration], progress: Progress, fatal: Optional[str], started: float,
    full: bool = False,
) -> None:
    run = db.get(SyncRun, run_id)
    totals = progress.totals()
    ok = totals["created"] + totals["updated"] + totals["unchanged"] + totals["skipped"]

    if fatal:
        progress.error("run", None, fatal)

    if fatal and not ok:
        status = "FAILED"
    elif progress.errors_total or progress.truncated or fatal:
        status = "FAILED" if not ok and totals["failed"] else "PARTIAL"
    else:
        status = "SUCCEEDED"

    now = utcnow()
    run.status, run.finished_at = status, now
    run.duration_ms = int((time.monotonic() - started) * 1000)
    run.counts, run.errors, run.errors_total = progress.counts, progress.errors, progress.errors_total

    if integration is not None and status != "FAILED":
        integration.last_sync_at = run.started_at

        if full:
            # When the last full reconcile ran (read by reconcile_due); cursors are reset by credential changes.
            integration.cursors = {**(integration.cursors or {}), RECONCILE_KEY: {"at": now.isoformat()}}

    if integration is not None and totals["created"] + totals["updated"]:
        roi.on_import(db, run.company_id)  # 3.8: the onboarding baseline after the first synced data
        # Told to the company's webhook endpoints, like a bulk import (outbox, same commit).
        webhooks.emit_import_completed(
            db, run.company_id, f"integration:{integration.type}", totals["created"], totals["updated"]
        )

    db.commit()
    metrics.record_sync(integration.type if integration is not None else "unknown", status)  # 3.3 (FAILED / PARTIAL only)


# ============================================================
# RECORDS FROM OUTSIDE A RUN (webhooks)
# ============================================================

def apply_records(db: Session, integration: Integration, entity: str, records: list) -> List[Outcome]:
    """
    Apply already normalised records of one entity through the same handlers a
    sync uses (validation, the inventory ledger, replace-the-day demand) and
    commit. One outcome per record, in order. The caller has checked that the
    integration is ACTIVE; no run is recorded.
    """

    ctx = Context(
        db=db, integration=integration, company_id=integration.company_id, source=integrations.source_of(integration),
        include=frozenset(integration.settings.get("locations") or []), secrets={},
    )
    outcomes = _apply_page(ctx, entity, records)
    db.commit()
    return outcomes


# ============================================================
# ENTRY POINTS
# ============================================================

def run_sync(
    session_factory: Callable[[], Session], company_id: int, integration_id: int, trigger: str = "MANUAL",
    user_id: Optional[int] = None, full_reconcile: bool = False,
) -> SyncRun:
    """Claim and run a sync now (ConflictError when one is running); the finished run."""

    with session_factory() as db:
        run = claim(db, integrations.get_integration(db, company_id, integration_id), trigger, user_id)
        run_id = run.id

    execute(session_factory, run_id, full_reconcile)

    with session_factory() as db:
        return db.get(SyncRun, run_id)


def _serviceable():
    """3.2: scheduled syncs only for this region's companies, none pending deletion."""

    return Company.region == deployment_region(), Company.deletion_scheduled_for.is_(None)


def due_integrations(db: Session, now: datetime, company_id: Optional[int] = None, force: bool = False) -> List[Tuple[int, int]]:
    """(company id, integration id) of the ACTIVE integrations whose interval has passed."""

    newest = (
        db.query(SyncRun.integration_id, func.max(SyncRun.started_at).label("last"))
        .group_by(SyncRun.integration_id)
        .subquery()
    )
    query = (
        db.query(Integration, newest.c.last)
        .join(Company, Company.id == Integration.company_id)
        .outerjoin(newest, newest.c.integration_id == Integration.id)
        .filter(Integration.status == "ACTIVE", Company.is_active.is_(True), *_serviceable())
        .order_by(Integration.company_id, Integration.id)
    )

    if company_id is not None:
        query = query.filter(Integration.company_id == company_id)

    due = []

    for integration, last in query:
        interval = int((integration.settings or {}).get("sync_interval_minutes", 0) or 0)

        if not force and (interval <= 0 or (last is not None and last > now - timedelta(minutes=interval))):
            continue

        due.append((integration.company_id, integration.id))

    return due


def reconcile_due(db: Session, now: datetime, company_id: Optional[int] = None) -> List[Tuple[int, int]]:
    """
    ACTIVE integrations of connectors with nightly_reconcile that have not had a full
    reconcile today (UTC) and whose time (reconcile_hour) has come. At most one a day.
    """

    types = [c.type for c in registry.all_types() if c.nightly_reconcile]

    if not types or now.hour < reconcile_hour():
        return []

    query = (
        db.query(Integration)
        .join(Company, Company.id == Integration.company_id)
        .filter(Integration.status == "ACTIVE", Company.is_active.is_(True), *_serviceable(), Integration.type.in_(types))
        .order_by(Integration.company_id, Integration.id)
    )

    if company_id is not None:
        query = query.filter(Integration.company_id == company_id)

    today = now.date().isoformat()
    return [
        (row.company_id, row.id) for row in query
        if row.last_sync_at is not None  # the first sync is the normal one (full history)
        and str(((row.cursors or {}).get(RECONCILE_KEY) or {}).get("at") or "")[:10] < today
    ]


def run_due(
    session_factory: Callable[[], Session], now: Optional[datetime] = None, company_id: Optional[int] = None,
    force: bool = False,
) -> dict:
    """
    The worker's step: sync every ACTIVE integration whose interval has
    passed (force: all of them, interval or not). Each in its own session;
    one failing never stops the others. A company whose plan does not
    include integrations, or whose subscription ended, is skipped.
    """

    now = now or utcnow()
    result = {"due": 0, "SUCCEEDED": 0, "PARTIAL": 0, "FAILED": 0, "skipped": 0}

    with session_factory() as db:
        due = due_integrations(db, now, company_id, force)
        reconcile = set() if force else set(reconcile_due(db, now, company_id))

    # A reconcile also does what the interval sync would: one run, not two.
    due = due + sorted(reconcile - set(due))
    result["due"] = len(due)

    for cid, integration_id in due:
        try:
            with session_factory() as db:
                billing.require_feature(db, cid, "integrations_allowed")

            run = run_sync(session_factory, cid, integration_id, "SCHEDULED", full_reconcile=(cid, integration_id) in reconcile)
        except (PaymentRequiredError, ConflictError, NotFoundError):
            result["skipped"] += 1
            continue
        except Exception as exc:
            logger.error("Scheduled sync of integration %s could not start: %s", integration_id, type(exc).__name__)
            result["FAILED"] += 1
            continue

        result[run.status] = result.get(run.status, 0) + 1

    return result
