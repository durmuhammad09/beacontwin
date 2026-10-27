"""
Outbound webhook endpoints and their delivery log (OWNER / ADMIN; with an
API key only the admin scope). See core/webhooks.py.
"""

from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from api.schemas import (
    WebhookDeliveryOut,
    WebhookEndpointCreate,
    WebhookEndpointCreated,
    WebhookEndpointOut,
    WebhookEndpointUpdate,
)
from core import billing, webhooks
from database.models import User
from database.session import get_db
from security.dependencies import require_admin
from security.middleware import limiter


router = APIRouter(prefix="/webhook-endpoints", tags=["webhooks"])


def _out(endpoint, **extra) -> dict:
    return {
        "id": endpoint.id, "url": endpoint.url, "description": endpoint.description, "events": endpoint.events,
        "is_active": endpoint.is_active, "consecutive_failures": endpoint.consecutive_failures,
        "disabled_reason": endpoint.disabled_reason, "created_at": endpoint.created_at,
        "updated_at": endpoint.updated_at, "secret_rotated_at": endpoint.secret_rotated_at, **extra,
    }


@router.get("", response_model=List[WebhookEndpointOut])
@limiter.limit("60/minute")
def list_webhook_endpoints(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    return [_out(e) for e in webhooks.list_endpoints(db, current_user.company_id)]


@router.post("", response_model=WebhookEndpointCreated, status_code=201)
@limiter.limit("20/minute")
def create_webhook_endpoint(
    request: Request,
    payload: WebhookEndpointCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """The signing secret is in this response only (rotate it to get a new one)."""

    billing.require_feature(db, current_user.company_id, "integrations_allowed")

    try:
        endpoint, secret = webhooks.create_endpoint(
            db, current_user.company_id, current_user.id, payload.url, payload.events, payload.description
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    return _out(endpoint, secret=secret)


@router.get("/{endpoint_id}", response_model=WebhookEndpointOut)
@limiter.limit("60/minute")
def read_webhook_endpoint(
    request: Request,
    endpoint_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    return _out(webhooks.get_endpoint(db, current_user.company_id, endpoint_id))


@router.patch("/{endpoint_id}", response_model=WebhookEndpointOut)
@limiter.limit("30/minute")
def update_webhook_endpoint(
    request: Request,
    endpoint_id: int,
    payload: WebhookEndpointUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """is_active=true re-enables an endpoint that was switched off after failures (and resets the count)."""

    changes = payload.model_dump(exclude_unset=True)

    if changes.get("is_active"):
        billing.require_feature(db, current_user.company_id, "integrations_allowed")

    try:
        endpoint = webhooks.update_endpoint(db, current_user.company_id, endpoint_id, changes)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))

    return _out(endpoint)


@router.post("/{endpoint_id}/rotate-secret", response_model=WebhookEndpointCreated)
@limiter.limit("10/minute")
def rotate_webhook_secret(
    request: Request,
    endpoint_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """A new signing secret, effective immediately for every later attempt."""

    endpoint, secret = webhooks.rotate_secret(db, current_user.company_id, endpoint_id)
    return _out(endpoint, secret=secret)


@router.delete("/{endpoint_id}", status_code=204)
@limiter.limit("30/minute")
def delete_webhook_endpoint(
    request: Request,
    endpoint_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    webhooks.delete_endpoint(db, current_user.company_id, endpoint_id)


@router.get("/{endpoint_id}/deliveries", response_model=List[WebhookDeliveryOut])
@limiter.limit("60/minute")
def list_webhook_deliveries(
    request: Request,
    endpoint_id: int,
    status: Optional[Literal["PENDING", "SUCCEEDED", "FAILED", "CANCELLED"]] = None,
    limit: int = Query(100, ge=1, le=1000),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    return webhooks.list_deliveries(db, current_user.company_id, endpoint_id, status, limit)
