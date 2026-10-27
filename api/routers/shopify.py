"""
Shopify: the install flow and the inbound webhooks (core/shopify.py; the
connector itself is integrations/shopify.py and is managed through the
ordinary /integrations endpoints).

    POST /integrations/{id}/shopify/install   ADMIN: the authorize URL for the integration's shop
    GET  /shopify/oauth/callback              PUBLIC (Shopify's redirect): verified by the query HMAC and a
                                              single-use state, answers with a redirect to the dashboard
    POST /shopify/webhooks                    PUBLIC (Shopify): verified by the HMAC of the raw body

The two public routes carry no JWT by design; nothing they do trusts the
caller until the signature and the state have been checked, and the company
is always taken from the stored integration, never from the request.
"""

import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from api.schemas import ShopifyInstallOut
from core import billing, shopify
from database.models import User
from database.session import get_db
from security.dependencies import require_admin
from security.middleware import limiter


logger = logging.getLogger("supply_chain_api")

router = APIRouter(tags=["shopify"])


@router.post("/integrations/{integration_id}/shopify/install", response_model=ShopifyInstallOut)
@limiter.limit("10/minute")
def start_shopify_install(
    request: Request,
    integration_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    The URL on which the shop owner approves the app (scopes read_products, read_inventory, read_orders,
    read_locations). Valid 10 minutes, once. 422 when the integration is not a Shopify integration or has
    no shop yet, 409 when the shop is connected to another integration, 503 when the server has no Shopify app.
    """

    billing.require_feature(db, current_user.company_id, "integrations_allowed")

    try:
        return shopify.start_install(db, current_user.company_id, current_user.id, integration_id)
    except shopify.ShopifyNotConfigured:
        raise HTTPException(status_code=503, detail="The Shopify app is not configured on this server.")
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/shopify/oauth/callback", include_in_schema=False)
@limiter.limit("30/minute")
def shopify_oauth_callback(request: Request, db: Session = Depends(get_db)):
    """Shopify's redirect after approval. Always a redirect to the dashboard with ?shopify=<result>; never a token."""

    result = shopify.complete_install(db, request.query_params.multi_items())
    return RedirectResponse(result.location(), status_code=303)


async def _raw_body(request: Request) -> bytes:
    # The signature covers the exact bytes, so the body is never parsed first.
    declared = request.headers.get("content-length", "")

    if declared.isdigit() and int(declared) > shopify.MAX_WEBHOOK_BYTES:
        raise HTTPException(status_code=413, detail="Request body too large.")

    body = await request.body()

    if len(body) > shopify.MAX_WEBHOOK_BYTES:
        raise HTTPException(status_code=413, detail="Request body too large.")

    return body


@router.post("/shopify/webhooks")
@limiter.limit("600/minute")
def shopify_webhook(
    request: Request,
    background: BackgroundTasks,
    body: bytes = Depends(_raw_body),
    db: Session = Depends(get_db),
):
    """
    Shopify webhook. No JWT: the HMAC of the raw body is verified first (constant time), the shop is mapped
    to its one integration (unknown: 404), a repeated webhook id is acknowledged and ignored. Inventory
    updates are applied at once; order and refund events are re-added for their day in the background.
    Bodies are never logged.
    """

    try:
        result = shopify.handle_webhook(db, {k.lower(): v for k, v in request.headers.items()}, body)
    except shopify.ShopifyNotConfigured:
        raise HTTPException(status_code=503, detail="Not configured.")

    if result.status == 401:
        logger.warning("Rejected a Shopify webhook: bad signature")
        raise HTTPException(status_code=401, detail="Invalid signature.")

    if result.status != 200:
        return JSONResponse(status_code=result.status, content={"detail": "Not accepted.", "outcome": result.outcome})

    if result.job is not None:
        background.add_task(result.job)

    return {"received": True, "outcome": result.outcome}
