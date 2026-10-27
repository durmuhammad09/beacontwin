"""
Foreign exchange: rates by date, conversion to the base currency.

A rate row says 1 from_currency = rate to_currency from effective_date
until the next row for the same pair. To convert on a date the converter
uses the latest row on or before that date, trying in order:

    1. the company's own rate, direct (A->B) then inverse (B->A, 1/rate)
    2. the global rate (operator-loaded, company_id NULL), direct then inverse
    3. a cross rate through EUR (A->EUR x EUR->B), each leg by rules 1-2;
       ECB reference rates are EUR-based, so this covers every ECB currency

No rate -> None: callers flag the value instead of guessing.

Tenant scoping: reads are company_id = <caller> OR company_id IS NULL;
writes only ever touch the caller's own rows (global rows are written by
scripts/load_fx_rates.py, never through the API).
"""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Tuple

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from core import currencies
from core.errors import NotFoundError
from core.money import ONE, MAX_VALUE, dec, q_rate
from database.models import CompanySettings, FxRate


PIVOT = "EUR"

# Rates written by migration 0005 from the old undated currency_rates table:
# effective "since always", so existing reports did not change.
SINCE_ALWAYS = date(1900, 1, 1)


@dataclass(frozen=True)
class Rate:
    value: Decimal
    effective_date: Optional[date]
    source: str  # "same", "company", "global" or "company+global" for mixed cross rates
    path: str  # "same", "direct", "inverse" or "via EUR"

    def as_dict(self) -> dict:
        return {
            "rate": self.value,
            "effective_date": self.effective_date.isoformat() if self.effective_date else None,
            "source": self.source,
            "path": self.path,
        }


def base_currency(db: Session, company_id: int) -> str:
    settings = db.get(CompanySettings, company_id)
    return (settings.base_currency if settings and settings.base_currency else "USD").upper()


class Converter:
    """Per-request rate lookups for one company, cached by currency pair."""

    def __init__(self, db: Session, company_id: int, base: Optional[str] = None):
        self.db = db
        self.company_id = company_id
        self.base = base or base_currency(db, company_id)
        # (from, to, scope) -> ([dates ascending], [rates])
        self._series: Dict[Tuple[str, str, str], Tuple[List[date], List[Decimal]]] = {}
        self._loaded_pairs = set()
        self._cache: Dict[Tuple[str, str, date], Optional[Rate]] = {}

    # ---------- loading ----------

    def _load(self, a: str, b: str) -> None:
        key = tuple(sorted((a, b)))

        if key in self._loaded_pairs:
            return

        self._loaded_pairs.add(key)
        rows = (
            self.db.query(FxRate.company_id, FxRate.from_currency, FxRate.to_currency, FxRate.effective_date, FxRate.rate)
            .filter(
                or_(FxRate.company_id == self.company_id, FxRate.company_id.is_(None)),
                or_(
                    and_(FxRate.from_currency == a, FxRate.to_currency == b),
                    and_(FxRate.from_currency == b, FxRate.to_currency == a),
                ),
            )
            .order_by(FxRate.effective_date)
            .all()
        )

        for company_id, frm, to, day, rate in rows:
            scope = "global" if company_id is None else "company"
            dates, values = self._series.setdefault((frm, to, scope), ([], []))
            dates.append(day)
            values.append(dec(rate))

    def _latest(self, frm: str, to: str, scope: str, on: date) -> Optional[Tuple[date, Decimal]]:
        series = self._series.get((frm, to, scope))

        if not series:
            return None

        dates, values = series
        index = bisect_right(dates, on) - 1
        return (dates[index], values[index]) if index >= 0 else None

    # ---------- lookups ----------

    def _simple(self, frm: str, to: str, on: date) -> Optional[Rate]:
        """Direct or inverse, company before global (no cross rate)."""

        self._load(frm, to)

        for scope in ("company", "global"):
            found = self._latest(frm, to, scope, on)

            if found:
                return Rate(found[1], found[0], scope, "direct")

            found = self._latest(to, frm, scope, on)

            if found:
                return Rate(q_rate(ONE / found[1]), found[0], scope, "inverse")

        return None

    def rate(self, frm: str, to: str, on: Optional[date] = None) -> Optional[Rate]:
        on = on or date.today()

        if frm == to:
            return Rate(ONE, None, "same", "same")

        key = (frm, to, on)

        if key not in self._cache:
            found = self._simple(frm, to, on)

            if found is None and PIVOT not in (frm, to):
                first, second = self._simple(frm, PIVOT, on), self._simple(PIVOT, to, on)

                if first and second:
                    sources = {first.source, second.source}
                    found = Rate(
                        q_rate(first.value * second.value),
                        min(first.effective_date, second.effective_date),
                        sources.pop() if len(sources) == 1 else "company+global",
                        f"via {PIVOT}",
                    )

            self._cache[key] = found

        return self._cache[key]

    def to_base(self, amount, currency: Optional[str], on: Optional[date] = None) -> Optional[Decimal]:
        """Amount in the base currency on `on` (default today); None if no rate or no amount."""

        if amount is None or currency is None:
            return None

        found = self.rate(currency, self.base, on)
        return None if found is None else dec(amount) * found.value


# ============================================================
# WRITES (company rows only; do not commit)
# ============================================================

def _validate(item: dict, index: int) -> Tuple[Optional[tuple], List[str]]:
    errors = []

    try:
        frm = currencies.normalise(item.get("from_currency"))
        to = currencies.normalise(item.get("to_currency"))
    except ValueError as exc:
        return None, [f"Row {index}: {exc}"]

    if not frm or not to:
        errors.append(f"Row {index}: from_currency and to_currency are required.")
    elif frm == to:
        errors.append(f"Row {index}: from_currency and to_currency must differ.")

    try:
        rate = dec(item.get("rate"))
    except ValueError as exc:
        rate, errors = None, errors + [f"Row {index}: {exc}"]

    if rate is not None and not (Decimal(0) < rate <= MAX_VALUE):
        errors.append(f"Row {index}: rate must be greater than 0.")

    day = item.get("effective_date")

    if not isinstance(day, date):
        errors.append(f"Row {index}: effective_date is required.")

    return (None if errors else (frm, to, q_rate(rate), day)), errors


def upsert_rates(
    db: Session, company_id: Optional[int], items: Iterable[dict], allow_global: bool = False
) -> Tuple[int, int, List[str]]:
    """
    Create or replace rates by (from, to, effective_date). Validates every
    row first; writes nothing if any row is invalid.

    company_id None writes GLOBAL rows, read by every company. That needs
    allow_global=True, which only scripts/load_fx_rates.py passes: a missing
    company id in an API path fails loudly instead of writing shared rates.
    """

    if company_id is None and not allow_global:
        raise PermissionError("Global FX rates can only be written by the operator script.")

    errors, rows, seen = [], [], set()

    for index, item in enumerate(items, start=1):
        row, problems = _validate(item, index)
        errors += problems

        if row:
            key = (row[0], row[1], row[3])

            if key in seen:
                errors.append(f"Row {index}: duplicate rate for {row[0]}->{row[1]} on {row[3]}.")

            seen.add(key)
            rows.append(row)

    if errors:
        return 0, 0, errors

    scope = FxRate.company_id.is_(None) if company_id is None else FxRate.company_id == company_id
    pairs = {(frm, to) for frm, to, _, _ in rows}
    existing = {}

    for frm, to in pairs:
        for found in db.query(FxRate).filter(scope, FxRate.from_currency == frm, FxRate.to_currency == to):
            existing[(found.from_currency, found.to_currency, found.effective_date)] = found

    created = updated = 0

    for frm, to, rate, day in rows:
        found = existing.get((frm, to, day))

        if found is None:
            db.add(FxRate(company_id=company_id, from_currency=frm, to_currency=to, rate=rate, effective_date=day))
            created += 1
        else:
            found.rate = rate
            updated += 1

    db.flush()
    return created, updated, []


def delete_company_rate(db: Session, company_id: int, rate_id: int) -> None:
    """Global rows are not the caller's, so they are 'not found' like any other company's."""

    row = db.query(FxRate).filter(FxRate.id == rate_id, FxRate.company_id == company_id).first()

    if row is None:
        raise NotFoundError("FX rate not found.")

    db.delete(row)
    db.flush()


def list_rates(
    db: Session,
    company_id: int,
    currency: Optional[str] = None,
    scope: str = "all",
    limit: int = 500,
    offset: int = 0,
):
    """(rows, total). scope: all | company | global."""

    query = db.query(FxRate)

    if scope == "company":
        query = query.filter(FxRate.company_id == company_id)
    elif scope == "global":
        query = query.filter(FxRate.company_id.is_(None))
    else:
        query = query.filter(or_(FxRate.company_id == company_id, FxRate.company_id.is_(None)))

    if currency:
        query = query.filter(or_(FxRate.from_currency == currency, FxRate.to_currency == currency))

    total = query.count()
    rows = (
        query.order_by(FxRate.from_currency, FxRate.to_currency, FxRate.effective_date.desc(), FxRate.company_id)
        .offset(offset)
        .limit(limit)
        .all()
    )
    return rows, total


def latest_company_rates_to_base(db: Session, company_id: int) -> List[dict]:
    """For the deprecated /settings/currency-rates view: today's rate of each currency to base."""

    base = base_currency(db, company_id)
    converter = Converter(db, company_id, base)
    froms = {
        frm for (frm,) in db.query(FxRate.from_currency)
        .filter(FxRate.company_id == company_id, FxRate.to_currency == base)
        .distinct()
    }
    result = []

    for frm in sorted(froms):
        found = converter.rate(frm, base)

        if found is not None:
            result.append({"currency": frm, "rate_to_base": found.value})

    return result
