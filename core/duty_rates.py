"""
Duty rates (3.6): the import duties a company maintains by hand or imports
from CSV. Nothing is built in: an empty table means no duty anywhere.

A rate says: goods of an HS code starting with hs_code_prefix, made in
origin_country and received in destination_country, pay rate_percent of the
customs value from effective_from to effective_to (empty ends are open). For
one (prefix, origin, destination) the periods may not overlap, so a date has
at most one rate per prefix; the longest matching prefix wins (see
core/landed_cost.py). Writes do not commit; routers commit. The company's
settings row is locked while writing, so two requests cannot both pass the
overlap check.
"""

from collections import defaultdict
from datetime import date
from typing import Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from core.errors import ConflictError, NotFoundError
from database.models import CompanySettings, DutyRate


FIELDS = ("hs_code_prefix", "origin_country", "destination_country", "rate_percent", "effective_from", "effective_to", "note")


def _overlaps(a_from, a_to, b_from, b_to) -> bool:
    return (a_from is None or b_to is None or a_from <= b_to) and (b_from is None or a_to is None or b_from <= a_to)


def _check_window(effective_from, effective_to) -> None:
    if effective_from is not None and effective_to is not None and effective_to < effective_from:
        raise ValueError("effective_to cannot be before effective_from.")


def _lock(db: Session, company_id: int) -> None:
    db.query(CompanySettings.company_id).filter(CompanySettings.company_id == company_id).with_for_update().first()


def _key(row) -> Tuple[str, str, str]:
    return row.hs_code_prefix, row.origin_country, row.destination_country


def get_rate(db: Session, company_id: int, rate_id: int) -> DutyRate:
    rate = db.query(DutyRate).filter(DutyRate.id == rate_id, DutyRate.company_id == company_id).first()

    if rate is None:
        raise NotFoundError("Duty rate not found.")

    return rate


def list_rates(
    db: Session,
    company_id: int,
    origin_country: Optional[str] = None,
    destination_country: Optional[str] = None,
    hs_code_prefix: Optional[str] = None,
    active_on: Optional[date] = None,
    limit: int = 500,
    offset: int = 0,
) -> Tuple[List[DutyRate], int]:
    query = db.query(DutyRate).filter(DutyRate.company_id == company_id)

    if origin_country:
        query = query.filter(DutyRate.origin_country == origin_country)

    if destination_country:
        query = query.filter(DutyRate.destination_country == destination_country)

    if hs_code_prefix:
        # Digits only (validated), so no LIKE wildcard can be smuggled in.
        query = query.filter(DutyRate.hs_code_prefix.like(f"{hs_code_prefix}%"))

    if active_on is not None:
        query = query.filter(
            (DutyRate.effective_from.is_(None)) | (DutyRate.effective_from <= active_on),
            (DutyRate.effective_to.is_(None)) | (DutyRate.effective_to >= active_on),
        )

    total = query.count()
    rows = (
        query.order_by(DutyRate.origin_country, DutyRate.destination_country, DutyRate.hs_code_prefix, DutyRate.effective_from)
        .offset(offset)
        .limit(limit)
        .all()
    )
    return rows, total


def _check_no_overlap(db: Session, company_id: int, values: dict, exclude_id: Optional[int] = None) -> None:
    query = db.query(DutyRate).filter(
        DutyRate.company_id == company_id,
        DutyRate.hs_code_prefix == values["hs_code_prefix"],
        DutyRate.origin_country == values["origin_country"],
        DutyRate.destination_country == values["destination_country"],
    )

    if exclude_id is not None:
        query = query.filter(DutyRate.id != exclude_id)

    for other in query:
        if _overlaps(values.get("effective_from"), values.get("effective_to"), other.effective_from, other.effective_to):
            raise ConflictError(
                "A duty rate for the same HS prefix, origin and destination already covers part of this period "
                f"(rate {other.id}). Change its dates or update it instead."
            )


def create_rate(db: Session, company_id: int, data: dict) -> DutyRate:
    values = {k: data.get(k) for k in FIELDS}
    _check_window(values["effective_from"], values["effective_to"])
    _lock(db, company_id)
    _check_no_overlap(db, company_id, values)

    rate = DutyRate(company_id=company_id, **values)
    db.add(rate)
    db.flush()
    return rate


def update_rate(db: Session, company_id: int, rate_id: int, changes: dict) -> DutyRate:
    rate = get_rate(db, company_id, rate_id)
    values = {k: changes[k] if k in changes else getattr(rate, k) for k in FIELDS}

    for required in ("hs_code_prefix", "origin_country", "destination_country", "rate_percent"):
        if values[required] is None:
            raise ValueError(f"{required} cannot be empty.")

    if values["origin_country"] == values["destination_country"]:
        raise ValueError("origin_country and destination_country must differ.")

    _check_window(values["effective_from"], values["effective_to"])
    _lock(db, company_id)
    _check_no_overlap(db, company_id, values, exclude_id=rate.id)

    for field in changes:
        if field in FIELDS:
            setattr(rate, field, changes[field])

    db.flush()
    return rate


def delete_rate(db: Session, company_id: int, rate_id: int) -> None:
    db.delete(get_rate(db, company_id, rate_id))
    db.flush()


def bulk_upsert(db: Session, company_id: int, items: List[dict], update_existing: bool) -> Tuple[int, int, List[str]]:
    """
    Create or update rates by (hs_code_prefix, origin_country,
    destination_country, effective_from). Validates everything first (row
    errors, duplicates, and period overlaps as the table will be after the
    import) and writes nothing if any row is invalid. Returns (created, updated, errors).
    """

    _lock(db, company_id)
    existing: Dict[tuple, List[DutyRate]] = defaultdict(list)

    for row in db.query(DutyRate).filter(DutyRate.company_id == company_id):
        existing[_key(row)].append(row)

    errors: List[str] = []
    plan = []
    incoming: Dict[tuple, list] = defaultdict(list)
    seen = set()

    for index, item in enumerate(items, start=1):
        key = (item["hs_code_prefix"], item["origin_country"], item["destination_country"])

        if key[1] == key[2]:
            errors.append(f"Row {index}: origin_country and destination_country must differ.")
            continue

        start, end = item.get("effective_from"), item.get("effective_to")

        if start is not None and end is not None and end < start:
            errors.append(f"Row {index}: effective_to is before effective_from.")
            continue

        if (key, start) in seen:
            errors.append(f"Row {index}: duplicate row for {key[0]} {key[1]}->{key[2]} from {start or 'always'}.")
            continue

        seen.add((key, start))
        match = next((r for r in existing[key] if r.effective_from == start), None)

        if match is not None and not update_existing:
            errors.append(f"Row {index}: a rate for {key[0]} {key[1]}->{key[2]} from {start or 'always'} already exists.")

        plan.append((index, key, item, match))
        incoming[key].append((index, start, item.get("effective_to") if "effective_to" in item else (match.effective_to if match else None), match))

    for key, rows in incoming.items():
        replaced = {m.id for _, _, _, m in rows if m is not None}
        windows = [(f"rate {r.id}", r.effective_from, r.effective_to) for r in existing[key] if r.id not in replaced]
        windows += [(f"row {i}", f, t) for i, f, t, _ in rows]

        for a in range(len(windows)):
            for b in range(a + 1, len(windows)):
                if _overlaps(windows[a][1], windows[a][2], windows[b][1], windows[b][2]):
                    errors.append(f"{windows[b][0].capitalize()}: period overlaps {windows[a][0]} for the same HS prefix, origin and destination.")

    if errors:
        return 0, 0, errors

    created = updated = 0

    for *_, item, match in plan:
        values = {k: item[k] for k in FIELDS if k in item}

        if match is None:
            db.add(DutyRate(company_id=company_id, **{"effective_from": None, "effective_to": None, "note": None, **values}))
            created += 1
        else:
            for field, value in values.items():
                setattr(match, field, value)

            updated += 1

    db.flush()
    return created, updated, []
