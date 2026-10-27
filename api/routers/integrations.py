"""
ERP connector integrations (see core/integrations.py and core/integration_sync.py).

Anyone signed in can read integrations and their sync runs (credentials
are never returned: only which fields are set); OWNER / ADMIN manage them.
With an API key, reading works with any scope and writing needs the admin
scope. Creating, configuring, testing and syncing need a plan that includes
integrations (402 otherwise).
"""

from typing import List

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from api.schemas import (
    IntegrationCreate,
    IntegrationCredentialsUpdate,
    IntegrationOut,
    IntegrationPushOut,
    IntegrationTestOut,
    IntegrationTypeOut,
    IntegrationUpdate,
    SyncRunOut,
)
from core import billing, integration_push, integration_sync, integrations
from database.models import Integration, User
from database.session import SessionLocal, get_db
from integrations import registry
from integrations.base import ConnectorError
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(tags=["integrations"])


def _field(spec) -> dict:
    return {
        "name": spec.name, "label": spec.label or spec.name.replace("_", " ").capitalize(),
        "description": spec.description, "required": spec.required, "secret": spec.secret,
    }


def _out(integration: Integration, last_run=None) -> dict:
    settings = dict(integration.settings or {})
    names = settings.pop(integrations.CREDENTIAL_NAMES_KEY, [])
    return {
        "id": integration.id, "type": integration.type, "name": integration.name, "status": integration.status,
        "settings": settings, "credential_fields_set": names,
        "credentials_updated_at": integration.credentials_updated_at, "last_sync_at": integration.last_sync_at,
        "created_at": integration.created_at, "updated_at": integration.updated_at, "last_run": last_run,
    }


def _unprocessable(exc: Exception) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))


def _not_configured() -> HTTPException:
    return HTTPException(
        status_code=503, detail="Storing credentials is not enabled on this server (INTEGRATIONS_ENCRYPTION_KEY)."
    )


@router.get("/integration-types", response_model=List[IntegrationTypeOut])
@limiter.limit("60/minute")
def list_integration_types(request: Request, current_user: User = Depends(get_current_user)):
    """The available connectors with their credential fields, options and mappable fields."""

    return [
        {
            "type": c.type, "label": c.label, "description": c.description, "available": c.available(),
            "unavailable_reason": c.unavailable_reason(),
            "credential_fields": [_field(f) for f in c.credential_fields],
            "option_fields": [_field(f) for f in c.option_fields],
            "entities": {entity: [_field(f) for f in c.entity_fields[entity]] for entity in c.entities()},
            "supports_push": c.supports_push,
        }
        for c in registry.all_types()
    ]


@router.get("/integrations", response_model=List[IntegrationOut])
@limiter.limit("60/minute")
def list_integrations(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rows = integrations.list_integrations(db, current_user.company_id)
    runs = integrations.last_runs(db, current_user.company_id, [r.id for r in rows])
    return [_out(row, runs.get(row.id)) for row in rows]


@router.post("/integrations", response_model=IntegrationOut, status_code=201)
@limiter.limit("20/minute")
def create_integration(
    request: Request,
    payload: IntegrationCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    billing.require_feature(db, current_user.company_id, "integrations_allowed")

    try:
        row = integrations.create(
            db, current_user.company_id, current_user.id, payload.type, payload.name, payload.settings,
            payload.credentials,
        )
    except integrations.IntegrationsNotConfigured:
        db.rollback()
        raise _not_configured()
    except ValueError as exc:
        db.rollback()
        raise _unprocessable(exc)

    return _out(row)


@router.get("/integrations/{integration_id}", response_model=IntegrationOut)
@limiter.limit("60/minute")
def read_integration(
    request: Request,
    integration_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    row = integrations.get_integration(db, current_user.company_id, integration_id)
    return _out(row, integrations.last_runs(db, current_user.company_id, [row.id]).get(row.id))


@router.patch("/integrations/{integration_id}", response_model=IntegrationOut)
@limiter.limit("30/minute")
def update_integration(
    request: Request,
    integration_id: int,
    payload: IntegrationUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    changes = payload.model_dump(exclude_unset=True)

    if changes.get("status") == "ACTIVE":
        billing.require_feature(db, current_user.company_id, "integrations_allowed")

    try:
        row = integrations.update(db, current_user.company_id, integration_id, changes)
    except ValueError as exc:
        db.rollback()
        raise _unprocessable(exc)

    return _out(row, integrations.last_runs(db, current_user.company_id, [row.id]).get(row.id))


@router.put("/integrations/{integration_id}/credentials", response_model=IntegrationOut)
@limiter.limit("20/minute")
def set_integration_credentials(
    request: Request,
    integration_id: int,
    payload: IntegrationCredentialsUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Write-only: the response says which fields are set, never their values."""

    billing.require_feature(db, current_user.company_id, "integrations_allowed")

    try:
        row = integrations.set_credentials(db, current_user.company_id, integration_id, payload.credentials)
    except integrations.IntegrationsNotConfigured:
        raise _not_configured()
    except ValueError as exc:
        raise _unprocessable(exc)

    return _out(row)


@router.delete("/integrations/{integration_id}", status_code=204)
@limiter.limit("20/minute")
def delete_integration(
    request: Request,
    integration_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Deletes the integration and its runs; the records it synced stay (unlinked from the ERP)."""

    integrations.delete(db, current_user.company_id, integration_id)


@router.post("/integrations/{integration_id}/test", response_model=IntegrationTestOut)
@limiter.limit("10/minute")
def test_integration(
    request: Request,
    integration_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    billing.require_feature(db, current_user.company_id, "integrations_allowed")
    result = integrations.run_test(integrations.get_integration(db, current_user.company_id, integration_id))
    return {"ok": result.ok, "message": result.message, "details": result.details}


@router.post("/integrations/{integration_id}/sync", response_model=SyncRunOut, status_code=202)
@limiter.limit("6/minute")
def sync_integration_now(
    request: Request,
    integration_id: int,
    background: BackgroundTasks,
    full: bool = Query(False, description="Ignore the stored cursors and read everything again (a full reconcile)."),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Start a sync now. Returns the RUNNING run (202); read it under
    GET /integrations/{id}/runs for the result. 409 while another sync of
    this integration is running.
    """

    billing.require_feature(db, current_user.company_id, "integrations_allowed")
    integration = integrations.get_integration(db, current_user.company_id, integration_id)
    run = integration_sync.claim(db, integration, "MANUAL", current_user.id)
    background.add_task(integration_sync.execute, SessionLocal, run.id, full)
    return run


@router.get("/integrations/{integration_id}/runs", response_model=List[SyncRunOut])
@limiter.limit("60/minute")
def list_sync_runs(
    request: Request,
    integration_id: int,
    limit: int = Query(30, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return integrations.list_runs(db, current_user.company_id, integration_id, limit)


@router.post("/integrations/{integration_id}/push-purchase-order/{purchase_order_id}", response_model=IntegrationPushOut)
@limiter.limit("20/minute")
def push_purchase_order(
    request: Request,
    integration_id: int,
    purchase_order_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Send ONE open purchase order to the ERP as a draft (Business Central,
    NetSuite). Never automatic. The order is linked to the ERP record, so a
    second push is refused (409) and the next sync updates it. 422 when the
    connector cannot create orders or the supplier / product do not come
    from this integration; 502 when the ERP refuses it.
    """

    billing.require_feature(db, current_user.company_id, "integrations_allowed")

    try:
        return integration_push.push(db, current_user.company_id, integration_id, purchase_order_id)
    except ValueError as exc:
        db.rollback()
        raise _unprocessable(exc)
    except ConnectorError as exc:
        raise HTTPException(status_code=502, detail=str(exc) or "The ERP refused the purchase order.")
