"""
Billing endpoints. Everything is OWNER-only except the provider webhook,
which has no user: it is authenticated by its signature instead.
"""

import logging
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from api.schemas import BillingOverviewOut, CheckoutOut, CheckoutRequest, PortalOut
from billing import config as billing_config
from billing import get_provider
from billing.base import MAX_WEBHOOK_BYTES, ProviderRequestError, WebhookPayloadError, WebhookVerificationError
from core import billing
from database.models import User
from database.session import get_db
from security.dependencies import require_owner
from security.middleware import limiter


logger = logging.getLogger("supply_chain_api")

router = APIRouter(prefix="/billing", tags=["billing"])


@router.get("", response_model=BillingOverviewOut)
@limiter.limit("60/minute")
def billing_overview(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    """Plan, status, trial end, limits and this month's usage of the caller's company."""

    return billing.overview(db, current_user.company_id)


@router.post("/checkout", response_model=CheckoutOut)
@limiter.limit("10/minute")
def billing_checkout(
    request: Request,
    payload: CheckoutRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    """
    A hosted checkout link for the chosen plan, or, with a running
    subscription, a plan change at the provider (applied when its webhook
    arrives). The company always comes from the token.
    """

    try:
        return billing.begin_checkout(db, current_user.company_id, payload.plan_code, payload.seats)
    except ProviderRequestError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/portal", response_model=PortalOut)
@limiter.limit("10/minute")
def billing_portal(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    """A customer-portal link (payment method, invoices, cancellation)."""

    try:
        return {"url": billing.portal_url(db, current_user.company_id)}
    except ProviderRequestError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


async def _raw_body(request: Request) -> bytes:
    # The signature covers the exact bytes, so the body is never parsed first.
    body = await request.body()

    if len(body) > MAX_WEBHOOK_BYTES:
        raise HTTPException(status_code=413, detail="Request body too large.")

    return body


@router.post("/webhooks/{provider}")
@limiter.limit("300/minute")
def billing_webhook(
    request: Request,
    provider: Literal["paddle", "stripe"],
    body: bytes = Depends(_raw_body),
    db: Session = Depends(get_db),
):
    """
    Provider webhook. No JWT: the signature is verified on the raw body,
    old timestamps are refused, every event is applied once, and events
    are matched to a company only through ids we stored (never through
    a company id in the payload alone). Bodies are never logged.
    """

    config = billing_config.load()

    if not config.enabled or provider != config.provider:
        raise HTTPException(status_code=404, detail="Not found.")

    try:
        event = get_provider(config).parse_webhook(request.headers, body, now=time.time())
    except WebhookVerificationError as exc:
        logger.warning("Rejected %s webhook: %s", provider, exc.reason)
        raise HTTPException(status_code=400, detail="Invalid webhook signature.")
    except WebhookPayloadError:
        logger.warning("Rejected %s webhook: unreadable payload", provider)
        raise HTTPException(status_code=400, detail="Invalid webhook payload.")

    outcome = billing.apply_provider_event(db, provider, event)
    return {"received": True, "outcome": outcome}
