"""
Saved scenarios (3.10): create / run / queue what-if scenarios, list, compare up to four, share with the company,
cancel, delete and export (PDF, Excel). See core/scenarios.py for the rules (visibility, inline vs queued runs).
Never available to supplier-portal tokens (a different principal); API keys act with their scope's role.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from api.scenario_schemas import ScenarioCreate, ScenarioUpdate
from core import scenario_export, scenarios
from database.models import Company, User
from database.session import get_db
from security.dependencies import get_current_user, require_planning
from security.middleware import limiter


router = APIRouter(prefix="/scenarios", tags=["scenarios"])

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _invalid(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))


def _forbidden(exc: PermissionError) -> HTTPException:
    return HTTPException(status_code=403, detail=str(exc))


@router.post("", status_code=201)
@limiter.limit("20/minute")
def create_scenario(
    request: Request,
    payload: ScenarioCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_planning),
):
    """
    Save a scenario and run it: inline when its scope is small (the response carries the results), otherwise
    QUEUED for the worker (poll GET /scenarios/{id} for progress). run=false saves a draft.
    """

    try:
        scenario = scenarios.create(
            db, current_user.company_id, scenarios.viewer_of(current_user), name=payload.name, scope=payload.scope,
            kind=payload.kind, parameters=payload.parameters, description=payload.description, product_id=payload.product_id,
            location_id=payload.location_id, supplier_id=payload.supplier_id, visibility=payload.visibility, run=payload.run,
        )
    except ValueError as exc:
        raise _invalid(exc) from None

    return scenarios.to_dict(scenario, detail=True)


@router.get("")
@limiter.limit("60/minute")
def list_scenarios(
    request: Request,
    status: Optional[str] = Query(default=None, pattern="^(DRAFT|QUEUED|RUNNING|SUCCEEDED|FAILED|CANCELLED)$"),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The scenarios the caller may see: their own, those shared with the company and (OWNER / ADMIN) all."""

    rows = scenarios.list_visible(db, current_user.company_id, scenarios.viewer_of(current_user), status, limit)
    return [scenarios.to_dict(s) for s in rows]


@router.get("/compare")
@limiter.limit("30/minute")
def compare_scenarios(
    request: Request,
    ids: str = Query(..., description="2 to 4 scenario ids, comma separated; the first is the baseline."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Finished scenarios side by side (stockout probability, lost sales, inventory value, cost, emissions) with changes against the first."""

    try:
        wanted = [int(part) for part in ids.split(",") if part.strip()]
    except ValueError:
        raise HTTPException(status_code=422, detail="ids must be whole numbers separated by commas.") from None

    try:
        return scenarios.compare(db, current_user.company_id, scenarios.viewer_of(current_user), wanted)
    except ValueError as exc:
        raise _invalid(exc) from None


@router.get("/{scenario_id}")
@limiter.limit("120/minute")
def get_scenario(
    request: Request,
    scenario_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """One scenario with parameters, progress and (once finished) its results."""

    scenario = scenarios.get_visible(db, current_user.company_id, scenarios.viewer_of(current_user), scenario_id)
    return scenarios.to_dict(scenario, detail=True)


@router.patch("/{scenario_id}")
@limiter.limit("30/minute")
def update_scenario(
    request: Request,
    scenario_id: int,
    payload: ScenarioUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_planning),
):
    """Rename, describe or share (visibility COMPANY) a scenario; only its creator or an OWNER / ADMIN."""

    try:
        scenario = scenarios.get_editable(db, current_user.company_id, scenarios.viewer_of(current_user), scenario_id)
        scenarios.update_details(scenario, payload.name, payload.description, payload.visibility)
    except PermissionError as exc:
        raise _forbidden(exc) from None
    except ValueError as exc:
        raise _invalid(exc) from None

    db.commit()
    db.refresh(scenario)
    return scenarios.to_dict(scenario)


@router.delete("/{scenario_id}", status_code=204)
@limiter.limit("30/minute")
def delete_scenario(
    request: Request,
    scenario_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_planning),
):
    try:
        scenario = scenarios.get_editable(db, current_user.company_id, scenarios.viewer_of(current_user), scenario_id)
    except PermissionError as exc:
        raise _forbidden(exc) from None

    scenarios.delete(db, scenario)
    return Response(status_code=204)


@router.post("/{scenario_id}/run")
@limiter.limit("20/minute")
def run_scenario(
    request: Request,
    scenario_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_planning),
):
    """(Re-)run with the saved parameters: new results replace the old ones. Small scopes run now, large ones are queued."""

    try:
        scenario = scenarios.get_editable(db, current_user.company_id, scenarios.viewer_of(current_user), scenario_id)
    except PermissionError as exc:
        raise _forbidden(exc) from None

    return scenarios.to_dict(scenarios.start(db, scenario), detail=True)


@router.post("/{scenario_id}/cancel")
@limiter.limit("30/minute")
def cancel_scenario(
    request: Request,
    scenario_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_planning),
):
    """Cancel a queued scenario now, or ask a running one to stop at its next progress step."""

    try:
        scenario = scenarios.get_editable(db, current_user.company_id, scenarios.viewer_of(current_user), scenario_id)
    except PermissionError as exc:
        raise _forbidden(exc) from None

    return scenarios.to_dict(scenarios.cancel(db, scenario))


def _finished(db: Session, current_user: User, scenario_id: int):
    scenario = scenarios.get_visible(db, current_user.company_id, scenarios.viewer_of(current_user), scenario_id)

    if scenario.status != "SUCCEEDED":
        raise HTTPException(status_code=409, detail="Only a finished scenario can be exported.")

    return scenario, db.get(Company, current_user.company_id).name


def _download(content: bytes, media_type: str, scenario_id: int, extension: str) -> Response:
    return Response(
        content=content, media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="scenario-{scenario_id}.{extension}"', "Cache-Control": "no-store"},
    )


@router.get("/{scenario_id}/export.pdf")
@limiter.limit("20/minute")
def export_pdf(
    request: Request,
    scenario_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    scenario, company = _finished(db, current_user, scenario_id)
    return _download(scenario_export.pdf_bytes(scenario, company), "application/pdf", scenario.id, "pdf")


@router.get("/{scenario_id}/export.xlsx")
@limiter.limit("20/minute")
def export_xlsx(
    request: Request,
    scenario_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    scenario, company = _finished(db, current_user, scenario_id)
    return _download(scenario_export.xlsx_bytes(scenario, company), XLSX, scenario.id, "xlsx")
