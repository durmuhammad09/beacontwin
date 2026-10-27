"""
FX rates: the company's own dated rates, plus read-only global rates
(company_id NULL, loaded by the operator with scripts/load_fx_rates.py).
Business rules live in core.fx; this module is HTTP only.
"""

from datetime import date
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from api.schemas import BulkResult, FxRateBulk, FxRateOut
from core import currencies, fx, webhooks
from database.models import User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(prefix="/fx-rates", tags=["fx rates"])


def _currency_param(value: Optional[str]) -> Optional[str]:
    try:
        return currencies.normalise(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def _out(row) -> FxRateOut:
    return FxRateOut(
        id=row.id,
        scope="global" if row.company_id is None else "company",
        from_currency=row.from_currency,
        to_currency=row.to_currency,
        rate=row.rate,
        effective_date=row.effective_date,
    )


@router.get("", response_model=List[FxRateOut])
@limiter.limit("60/minute")
def list_rates(
    request: Request,
    response: Response,
    currency: Optional[str] = Query(None, max_length=3, description="Rates involving this currency."),
    scope: Literal["all", "company", "global"] = "all",
    limit: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rows, total = fx.list_rates(
        db, current_user.company_id, currency=_currency_param(currency), scope=scope, limit=limit, offset=offset
    )
    response.headers["X-Total-Count"] = str(total)
    return [_out(row) for row in rows]


@router.get("/lookup")
@limiter.limit("60/minute")
def lookup_rate(
    request: Request,
    from_currency: str = Query(..., min_length=3, max_length=3),
    to_currency: Optional[str] = Query(None, max_length=3, description="Default: the base currency."),
    on: Optional[date] = Query(None, description="Default: today."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The rate reports would use for this pair on this date, and where it came from."""

    converter = fx.Converter(db, current_user.company_id)
    frm = _currency_param(from_currency)
    to = _currency_param(to_currency) or converter.base
    found = converter.rate(frm, to, on)

    if found is None:
        raise HTTPException(status_code=404, detail=f"No rate from {frm} to {to} on or before {on or date.today()}.")

    return {"from_currency": frm, "to_currency": to, "on": (on or date.today()).isoformat(), **found.as_dict()}


@router.post("/bulk", response_model=BulkResult)
@limiter.limit("10/minute")
def bulk_upsert_rates(
    request: Request,
    payload: FxRateBulk,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Create or replace the company's rates by (from, to, effective_date) in
    one transaction. Nothing is written if any row is invalid.
    """

    created, updated, errors = fx.upsert_rates(
        db, current_user.company_id, [item.model_dump() for item in payload.items]
    )

    if errors:
        db.rollback()
        raise HTTPException(status_code=422, detail={"errors": errors[:200]})

    webhooks.emit_import_completed(db, current_user.company_id, "fx_rates", created, updated)
    db.commit()
    return BulkResult(created=created, updated=updated)


@router.delete("/{rate_id}", status_code=204)
@limiter.limit("30/minute")
def delete_rate(
    request: Request,
    rate_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Only the company's own rates can be deleted; global rates are 404."""

    fx.delete_company_rate(db, current_user.company_id, rate_id)
    db.commit()
