"""
Emission factors and supplier lanes (3.7): the inputs of the Scope 3 estimate in core/emissions.py.

Nothing is built in. A company enters (or imports from CSV) only factors it is licensed to use; `source` is
free text saying where a factor comes from. Two kinds:

    SPEND      kgCO2e per unit of `currency` spent on `category` (optionally only for suppliers in `country`);
               factor_year is the price year of the currency.
    TRANSPORT  kgCO2e per tonne-km for a mode (ROAD, RAIL, SEA, AIR), optionally for suppliers in `country`.

Values are stored in kg. A unit may be given as kgCO2e or gCO2e (grams are converted); anything else is
refused. For one (kind, category or mode, country) validity periods may not overlap, so a date has at most one
factor per level; at lookup the most specific wins (country given beats any country). Writes do not commit;
routers commit. The company's settings row is locked while writing, so two requests cannot both pass the
overlap check.

Lanes say how goods travel from a supplier to a receiving location (mode, optional distance in km).
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from core.errors import ConflictError, NotFoundError
from core.money import dec, q_rate
from database.models import CompanySettings, EmissionFactor, Location, Supplier, SupplierLane


KINDS = ("SPEND", "TRANSPORT")
MODES = ("ROAD", "RAIL", "SEA", "AIR")
TRANSPORT_UNIT = "kgCO2e/tkm"

# Accepted spellings of the transport unit -> multiplier to kg.
_TRANSPORT_UNITS = {
    "kgco2e/tkm": Decimal(1), "kgco2e/t-km": Decimal(1), "kgco2e/tonne-km": Decimal(1),
    "gco2e/tkm": Decimal("0.001"), "gco2e/t-km": Decimal("0.001"), "gco2e/tonne-km": Decimal("0.001"),
}

FACTOR_FIELDS = (
    "kind", "category", "mode", "country", "unit", "currency", "factor_year", "value", "source", "notes",
    "valid_from", "valid_to",
)


# ============================================================
# NORMALISING
# ============================================================

def norm_category(value: Optional[str]) -> Optional[str]:
    """Categories match case-insensitively and ignore repeated spaces."""

    text = " ".join(str(value or "").split()).lower()
    return text or None


def normalise_mode(value: Optional[str]) -> Optional[str]:
    if value is None or not str(value).strip():
        return None

    mode = str(value).strip().upper()

    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}.")

    return mode


def unit_for(kind: str, currency: Optional[str]) -> str:
    return f"kgCO2e/{currency}" if kind == "SPEND" else TRANSPORT_UNIT


def resolve_unit(kind: str, currency: Optional[str], unit: Optional[str]) -> Tuple[str, Decimal]:
    """(stored unit, multiplier that turns the given value into kg). No unit given: the standard one."""

    stored = unit_for(kind, currency)

    if not unit or not str(unit).strip():
        return stored, Decimal(1)

    text = str(unit).strip().replace(" ", "").lower()

    if kind == "TRANSPORT":
        if text in _TRANSPORT_UNITS:
            return stored, _TRANSPORT_UNITS[text]

        raise ValueError("unit must be kgCO2e/tkm or gCO2e/tkm for transport factors.")

    if text == stored.lower():
        return stored, Decimal(1)

    if text == f"gco2e/{(currency or '').lower()}":
        return stored, Decimal("0.001")

    raise ValueError(f"unit must be {stored} (or gCO2e/{currency}) for spend factors in {currency}.")


# ============================================================
# MATCHING (used by the calculation)
# ============================================================

@dataclass(frozen=True)
class Factor:
    id: int
    kind: str
    key: str  # normalised category (SPEND) or mode (TRANSPORT)
    country: Optional[str]
    currency: Optional[str]
    value: Decimal  # kg per currency unit / per tonne-km
    year: Optional[int]
    source: Optional[str]
    valid_from: Optional[date]
    valid_to: Optional[date]

    def active(self, on: date) -> bool:
        return (self.valid_from is None or self.valid_from <= on) and (self.valid_to is None or self.valid_to >= on)


def _factor_key(kind: str, category: Optional[str], mode: Optional[str]) -> Optional[str]:
    return norm_category(category) if kind == "SPEND" else mode


class FactorTable:
    """A company's emission factors, indexed for lookups (one query to load)."""

    def __init__(self, factors=()):
        self._index: Dict[Tuple[str, str], List[Factor]] = defaultdict(list)
        self.count = 0

        for factor in factors:
            self._index[(factor.kind, factor.key)].append(factor)
            self.count += 1

    @classmethod
    def load(cls, db: Session, company_id: int) -> "FactorTable":
        rows = db.query(EmissionFactor).filter(EmissionFactor.company_id == company_id).all()
        return cls(
            Factor(
                r.id, r.kind, _factor_key(r.kind, r.category, r.mode), r.country, r.currency, dec(r.value),
                r.factor_year, r.source, r.valid_from, r.valid_to,
            )
            for r in rows
        )

    def match(self, kind: str, key: Optional[str], country: Optional[str], on: date) -> Optional[Factor]:
        """The factor in force on `on`: one for the country if there is one, else the any-country factor."""

        if not key:
            return None

        active = [f for f in self._index.get((kind, norm_category(key) if kind == "SPEND" else key), ()) if f.active(on)]

        for wanted in ((country, None) if country else (None,)):
            found = next((f for f in active if f.country == wanted), None)

            if found is not None:
                return found

        return None


# ============================================================
# FACTORS: CRUD
# ============================================================

def _overlaps(a_from, a_to, b_from, b_to) -> bool:
    return (a_from is None or b_to is None or a_from <= b_to) and (b_from is None or a_to is None or b_from <= a_to)


def _lock(db: Session, company_id: int) -> None:
    db.query(CompanySettings.company_id).filter(CompanySettings.company_id == company_id).with_for_update().first()


def _check_shape(values: dict) -> None:
    kind = values["kind"]

    if kind not in KINDS:
        raise ValueError("kind must be SPEND or TRANSPORT.")

    if kind == "SPEND":
        if not norm_category(values.get("category")):
            raise ValueError("category is required for a SPEND factor.")

        if not values.get("currency"):
            raise ValueError("currency is required for a SPEND factor.")

        if values.get("mode"):
            raise ValueError("mode is only for TRANSPORT factors.")
    else:
        if not values.get("mode"):
            raise ValueError("mode is required for a TRANSPORT factor.")

        if values.get("category") or values.get("currency"):
            raise ValueError("category and currency are only for SPEND factors.")

    if values.get("value") is None or dec(values["value"]) < 0:
        raise ValueError("value must be zero or more.")

    start, end = values.get("valid_from"), values.get("valid_to")

    if start is not None and end is not None and end < start:
        raise ValueError("valid_to cannot be before valid_from.")


def _slot(values: dict) -> tuple:
    return values["kind"], _factor_key(values["kind"], values.get("category"), values.get("mode")), values.get("country")


def _row_slot(row) -> tuple:
    return row.kind, _factor_key(row.kind, row.category, row.mode), row.country


def get_factor(db: Session, company_id: int, factor_id: int) -> EmissionFactor:
    factor = db.query(EmissionFactor).filter(EmissionFactor.id == factor_id, EmissionFactor.company_id == company_id).first()

    if factor is None:
        raise NotFoundError("Emission factor not found.")

    return factor


def list_factors(
    db: Session,
    company_id: int,
    kind: Optional[str] = None,
    mode: Optional[str] = None,
    country: Optional[str] = None,
    active_on: Optional[date] = None,
    limit: int = 500,
    offset: int = 0,
) -> Tuple[List[EmissionFactor], int]:
    query = db.query(EmissionFactor).filter(EmissionFactor.company_id == company_id)

    if kind:
        query = query.filter(EmissionFactor.kind == kind)

    if mode:
        query = query.filter(EmissionFactor.mode == mode)

    if country:
        query = query.filter(EmissionFactor.country == country)

    if active_on is not None:
        query = query.filter(
            (EmissionFactor.valid_from.is_(None)) | (EmissionFactor.valid_from <= active_on),
            (EmissionFactor.valid_to.is_(None)) | (EmissionFactor.valid_to >= active_on),
        )

    total = query.count()
    rows = (
        query.order_by(EmissionFactor.kind, EmissionFactor.category, EmissionFactor.mode, EmissionFactor.country, EmissionFactor.valid_from, EmissionFactor.id)
        .offset(offset)
        .limit(limit)
        .all()
    )
    return rows, total


def _prepare(data: dict) -> dict:
    """Complete values with the stored unit, converting grams to kg. ValueError on a bad combination."""

    values = {k: data.get(k) for k in FACTOR_FIELDS}
    values["category"] = " ".join(str(values["category"]).split()) if values.get("category") else None
    _check_shape(values)
    values["unit"], multiplier = resolve_unit(values["kind"], values.get("currency"), data.get("unit"))
    values["value"] = q_rate(dec(values["value"]) * multiplier)
    return values


def _check_no_overlap(db: Session, company_id: int, values: dict, exclude_id: Optional[int] = None) -> None:
    kind = values["kind"]
    query = db.query(EmissionFactor).filter(EmissionFactor.company_id == company_id, EmissionFactor.kind == kind)

    if values.get("country") is None:
        query = query.filter(EmissionFactor.country.is_(None))
    else:
        query = query.filter(EmissionFactor.country == values["country"])

    if exclude_id is not None:
        query = query.filter(EmissionFactor.id != exclude_id)

    slot = _slot(values)

    for other in query:
        if _row_slot(other) == slot and _overlaps(values.get("valid_from"), values.get("valid_to"), other.valid_from, other.valid_to):
            raise ConflictError(
                "An emission factor for the same category or mode and country already covers part of this period "
                f"(factor {other.id}). Change its dates or update it instead."
            )


def create_factor(db: Session, company_id: int, data: dict) -> EmissionFactor:
    values = _prepare(data)
    _lock(db, company_id)
    _check_no_overlap(db, company_id, values)

    factor = EmissionFactor(company_id=company_id, **values)
    db.add(factor)
    db.flush()
    return factor


def update_factor(db: Session, company_id: int, factor_id: int, changes: dict) -> EmissionFactor:
    factor = get_factor(db, company_id, factor_id)
    merged = {k: changes[k] if k in changes else getattr(factor, k) for k in FACTOR_FIELDS}

    # The stored value is already in kg: a unit in the request only applies to a value in the same request.
    if "value" not in changes:
        merged["unit"] = None

    values = _prepare(merged)
    _lock(db, company_id)
    _check_no_overlap(db, company_id, values, exclude_id=factor.id)

    for field, value in values.items():
        setattr(factor, field, value)

    db.flush()
    return factor


def delete_factor(db: Session, company_id: int, factor_id: int) -> None:
    db.delete(get_factor(db, company_id, factor_id))
    db.flush()


def bulk_upsert_factors(db: Session, company_id: int, items: List[dict], update_existing: bool) -> Tuple[int, int, List[str]]:
    """
    Create or update factors by (kind, category or mode, country, valid_from). Validates everything first (row
    errors, duplicates, and period overlaps as the table will be after the import) and writes nothing if any row
    is invalid. Returns (created, updated, errors).
    """

    _lock(db, company_id)
    existing: Dict[tuple, List[EmissionFactor]] = defaultdict(list)

    for row in db.query(EmissionFactor).filter(EmissionFactor.company_id == company_id):
        existing[_row_slot(row)].append(row)

    errors: List[str] = []
    plan = []
    incoming: Dict[tuple, list] = defaultdict(list)
    seen = set()

    for index, item in enumerate(items, start=1):
        try:
            values = _prepare(item)
        except ValueError as exc:
            errors.append(f"Row {index}: {exc}")
            continue

        slot, start = _slot(values), values.get("valid_from")
        label = f"{slot[0]} {slot[1]}" + (f" ({slot[2]})" if slot[2] else "")

        if (slot, start) in seen:
            errors.append(f"Row {index}: duplicate row for {label} from {start or 'always'}.")
            continue

        seen.add((slot, start))
        match = next((r for r in existing[slot] if r.valid_from == start), None)

        if match is not None and not update_existing:
            errors.append(f"Row {index}: a factor for {label} from {start or 'always'} already exists.")

        plan.append((index, slot, values, match))
        incoming[slot].append((index, start, values.get("valid_to"), match))

    for slot, rows in incoming.items():
        replaced = {m.id for _, _, _, m in rows if m is not None}
        windows = [(f"factor {r.id}", r.valid_from, r.valid_to) for r in existing[slot] if r.id not in replaced]
        windows += [(f"row {i}", f, t) for i, f, t, _ in rows]

        for a in range(len(windows)):
            for b in range(a + 1, len(windows)):
                if _overlaps(windows[a][1], windows[a][2], windows[b][1], windows[b][2]):
                    errors.append(f"{windows[b][0].capitalize()}: period overlaps {windows[a][0]} for the same category or mode and country.")

    if errors:
        return 0, 0, errors

    created = updated = 0

    for _, _, values, match in plan:
        if match is None:
            db.add(EmissionFactor(company_id=company_id, **values))
            created += 1
        else:
            for field, value in values.items():
                setattr(match, field, value)

            updated += 1

    db.flush()
    return created, updated, []


# ============================================================
# LANES: CRUD
# ============================================================

LANE_FIELDS = ("mode", "distance_km", "notes")


def get_lane(db: Session, company_id: int, lane_id: int) -> SupplierLane:
    lane = db.query(SupplierLane).filter(SupplierLane.id == lane_id, SupplierLane.company_id == company_id).first()

    if lane is None:
        raise NotFoundError("Supplier lane not found.")

    return lane


def list_lanes(
    db: Session,
    company_id: int,
    supplier_id: Optional[int] = None,
    location_id: Optional[int] = None,
    limit: int = 500,
    offset: int = 0,
) -> Tuple[List[SupplierLane], int]:
    query = db.query(SupplierLane).filter(SupplierLane.company_id == company_id)

    if supplier_id is not None:
        query = query.filter(SupplierLane.supplier_id == supplier_id)

    if location_id is not None:
        query = query.filter(SupplierLane.location_id == location_id)

    total = query.count()
    rows = query.order_by(SupplierLane.supplier_id, SupplierLane.location_id).offset(offset).limit(limit).all()
    return rows, total


def _owned(db: Session, company_id: int, model, row_id: int, label: str) -> None:
    if db.query(model.id).filter(model.id == row_id, model.company_id == company_id).first() is None:
        raise NotFoundError(f"{label} not found.")


def create_lane(db: Session, company_id: int, data: dict) -> SupplierLane:
    _owned(db, company_id, Supplier, data["supplier_id"], "Supplier")
    _owned(db, company_id, Location, data["location_id"], "Location")

    exists = (
        db.query(SupplierLane.id)
        .filter(
            SupplierLane.company_id == company_id, SupplierLane.supplier_id == data["supplier_id"],
            SupplierLane.location_id == data["location_id"],
        )
        .first()
    )

    if exists is not None:
        raise ConflictError("This supplier already has a lane to this location; update it instead.")

    lane = SupplierLane(
        company_id=company_id, supplier_id=data["supplier_id"], location_id=data["location_id"],
        **{k: data.get(k) for k in LANE_FIELDS},
    )
    db.add(lane)
    db.flush()
    return lane


def update_lane(db: Session, company_id: int, lane_id: int, changes: dict) -> SupplierLane:
    lane = get_lane(db, company_id, lane_id)

    if "mode" in changes and changes["mode"] is None:
        raise ValueError("mode cannot be empty.")

    for field in LANE_FIELDS:
        if field in changes:
            setattr(lane, field, changes[field])

    db.flush()
    return lane


def delete_lane(db: Session, company_id: int, lane_id: int) -> None:
    db.delete(get_lane(db, company_id, lane_id))
    db.flush()


def bulk_upsert_lanes(db: Session, company_id: int, items: List[dict], update_existing: bool) -> Tuple[int, int, List[str]]:
    """
    Create or update lanes by (supplier, location). Suppliers are given by id or name, locations by id or code
    (all of the caller's company). Nothing is written if any row is invalid. Returns (created, updated, errors).
    """

    suppliers = db.query(Supplier.id, Supplier.name).filter(Supplier.company_id == company_id).all()
    locations = db.query(Location.id, Location.code).filter(Location.company_id == company_id).all()
    supplier_ids, supplier_by_name = {i for i, _ in suppliers}, {n.lower(): i for i, n in suppliers}
    location_ids, location_by_code = {i for i, _ in locations}, {c.upper(): i for i, c in locations}
    existing = {(r.supplier_id, r.location_id): r for r in db.query(SupplierLane).filter(SupplierLane.company_id == company_id)}

    errors: List[str] = []
    plan = []
    seen = set()

    for index, item in enumerate(items, start=1):
        supplier_id, location_id = item.get("supplier_id"), item.get("location_id")

        if supplier_id is not None and supplier_id not in supplier_ids:
            errors.append(f"Row {index}: supplier id {supplier_id} does not exist.")
            continue

        if supplier_id is None:
            supplier_id = supplier_by_name.get(str(item.get("supplier_name") or "").lower())

            if supplier_id is None:
                errors.append(f"Row {index}: supplier '{item.get('supplier_name') or ''}' does not exist.")
                continue

        if location_id is not None and location_id not in location_ids:
            errors.append(f"Row {index}: location id {location_id} does not exist.")
            continue

        if location_id is None:
            location_id = location_by_code.get(str(item.get("location_code") or "").upper())

            if location_id is None:
                errors.append(f"Row {index}: location '{item.get('location_code') or ''}' does not exist.")
                continue

        if (supplier_id, location_id) in seen:
            errors.append(f"Row {index}: duplicate lane for the same supplier and location in the file.")
            continue

        seen.add((supplier_id, location_id))

        if not item.get("mode"):
            errors.append(f"Row {index}: mode is required.")
            continue

        match = existing.get((supplier_id, location_id))

        if match is not None and not update_existing:
            errors.append(f"Row {index}: this supplier already has a lane to this location.")

        plan.append((supplier_id, location_id, item, match))

    if errors:
        return 0, 0, errors

    created = updated = 0

    for supplier_id, location_id, item, match in plan:
        values = {k: item[k] for k in LANE_FIELDS if k in item}

        if match is None:
            db.add(SupplierLane(
                company_id=company_id, supplier_id=supplier_id, location_id=location_id,
                **{"distance_km": None, "notes": None, **values},
            ))
            created += 1
        else:
            for field, value in values.items():
                setattr(match, field, value)

            updated += 1

    db.flush()
    return created, updated, []
