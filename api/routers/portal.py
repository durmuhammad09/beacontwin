"""
Supplier portal API (3.9): /portal/*, for supplier contacts only (core/supplier_portal.py).

Every endpoint except sign-in, invitation acceptance and refresh needs a supplier access token
(get_portal_contact): a company user's token or an API key gets 401. A contact sees the placed orders
(SENT and later; never drafts or orders waiting for approval) of ITS supplier in ITS company; any other id is
404. Responses carry only what the supplier needs (PortalOrderOut).
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from api.schemas import (
    PoConfirmIn,
    PoEtaIn,
    PoProposeIn,
    PortalAcceptIn,
    PortalContactOut,
    PortalLoginIn,
    PortalOrderOut,
    PortalRefreshIn,
    PortalTokenOut,
)
from core import po_documents, po_workflow, supplier_portal
from core.po_workflow import Actor
from database.models import Company, Location, Product, PurchaseOrder, Supplier, SupplierContact, SupplierProduct
from database.session import get_db
from security.audit import create_audit_log
from security.dependencies import get_portal_contact
from security.jwt import TokenError
from security.middleware import client_ip, limiter


router = APIRouter(prefix="/portal", tags=["supplier portal"])

SIGN_IN_FAILED = "Invalid email or password."


def _contact_out(db: Session, contact: SupplierContact) -> PortalContactOut:
    company = db.get(Company, contact.company_id)
    supplier = db.query(Supplier).filter(Supplier.id == contact.supplier_id, Supplier.company_id == contact.company_id).first()
    return PortalContactOut(
        id=contact.id, email=contact.email, name=contact.name, supplier_id=contact.supplier_id,
        supplier_name=supplier.name if supplier else "", company_name=company.name if company else "",
    )


def _token_out(db: Session, tokens: dict) -> PortalTokenOut:
    return PortalTokenOut(**{**tokens, "contact": _contact_out(db, tokens["contact"])})


def _orders_out(db: Session, contact: SupplierContact, orders: List[PurchaseOrder]) -> List[PortalOrderOut]:
    """One query per related table (no N+1), all scoped to the contact's company and supplier."""

    cid = contact.company_id
    product_ids = {o.product_id for o in orders}
    location_ids = {o.location_id for o in orders if o.location_id is not None}
    products = {p.id: p for p in db.query(Product).filter(Product.company_id == cid, Product.id.in_(product_ids))} if product_ids else {}
    locations = (
        {loc.id: loc for loc in db.query(Location).filter(Location.company_id == cid, Location.id.in_(location_ids))}
        if location_ids else {}
    )
    skus = {}

    if product_ids:
        for pid, sku in (
            db.query(SupplierProduct.product_id, SupplierProduct.supplier_sku)
            .filter(SupplierProduct.company_id == cid, SupplierProduct.supplier_id == contact.supplier_id,
                    SupplierProduct.product_id.in_(product_ids), SupplierProduct.supplier_sku.isnot(None))
            .order_by(SupplierProduct.id)
        ):
            skus.setdefault(pid, sku)

    result = []

    for o in orders:
        product, location = products.get(o.product_id), locations.get(o.location_id)
        result.append(PortalOrderOut(
            id=o.id, status=o.status, product_code=product.product_code if product else "",
            product_name=product.name if product else "", supplier_sku=skus.get(o.product_id),
            unit=product.base_uom if product else "", quantity=o.quantity, quantity_received=o.quantity_received,
            unit_cost=o.unit_cost, currency=o.currency, order_date=o.order_date, expected_date=o.expected_date,
            sent_at=o.sent_at, confirmed_date=o.confirmed_date, confirmed_quantity=o.confirmed_quantity,
            supplier_eta=o.supplier_eta, proposed_date=o.proposed_date, proposed_quantity=o.proposed_quantity,
            proposal_note=o.proposal_note, received_at=o.received_at,
            delivery_location=f"{location.code} - {location.name}" if location else None,
            delivery_city=location.city if location else None, delivery_country=location.country if location else None,
        ))

    return result


def _run(db: Session, contact: SupplierContact, action) -> PortalOrderOut:
    try:
        order = action()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from None

    db.commit()
    db.refresh(order)
    return _orders_out(db, contact, [order])[0]


# ============================================================
# SIGN-IN (public)
# ============================================================

@router.post("/auth/login", response_model=PortalTokenOut)
@limiter.limit("5/minute")
def login(request: Request, payload: PortalLoginIn, db: Session = Depends(get_db)):
    """
    Tokens for a supplier contact. 409 with the accounts to choose from when the same email and password
    open accounts at several customers (send account_id). Locked after repeated failures (still 401).
    """

    try:
        contact = supplier_portal.authenticate(db, payload.email, payload.password, payload.account_id)
    except supplier_portal.PortalAuthError:
        create_audit_log(
            action="PORTAL_LOGIN_FAILED", method="POST", path="/portal/auth/login", status_code=401,
            ip_address=client_ip(request), details={"email": payload.email.lower()},
        )
        raise HTTPException(status_code=401, detail=SIGN_IN_FAILED) from None
    except supplier_portal.AccountChoice as choice:
        accounts = [
            {"account_id": c.id, "customer": _contact_out(db, c).company_name, "supplier": _contact_out(db, c).supplier_name}
            for c in choice.contacts
        ]
        return JSONResponse(status_code=409, content={"detail": str(choice), "accounts": accounts})

    request.state.company_id = contact.company_id
    request.state.supplier_contact_id = contact.id
    return _token_out(db, supplier_portal.issue_tokens(db, contact))


@router.post("/auth/accept-invite", response_model=PortalTokenOut)
@limiter.limit("5/minute")
def accept_invite(request: Request, payload: PortalAcceptIn, db: Session = Depends(get_db)):
    """Set the password with the invitation link's token (single use), and sign in."""

    try:
        contact = supplier_portal.accept_invitation(db, payload.token, payload.password)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except supplier_portal.PortalAuthError as exc:
        db.rollback()
        raise HTTPException(status_code=401, detail=str(exc)) from None

    db.commit()
    request.state.company_id = contact.company_id
    request.state.supplier_contact_id = contact.id
    return _token_out(db, supplier_portal.issue_tokens(db, contact))


@router.post("/auth/refresh", response_model=PortalTokenOut)
@limiter.limit("20/minute")
def refresh(request: Request, payload: PortalRefreshIn, db: Session = Depends(get_db)):
    try:
        tokens = supplier_portal.rotate(db, payload.refresh_token)
    except TokenError:
        raise HTTPException(status_code=401, detail="Session expired. Please sign in again.") from None

    return _token_out(db, tokens)


@router.post("/auth/logout", status_code=204)
@limiter.limit("30/minute")
def logout(request: Request, db: Session = Depends(get_db), contact: SupplierContact = Depends(get_portal_contact)):
    """Ends every session of the signed-in contact."""

    supplier_portal.logout(db, contact)


@router.get("/me", response_model=PortalContactOut)
@limiter.limit("60/minute")
def me(request: Request, db: Session = Depends(get_db), contact: SupplierContact = Depends(get_portal_contact)):
    return _contact_out(db, contact)


# ============================================================
# ORDERS (the contact's supplier, in the contact's company)
# ============================================================

@router.get("/purchase-orders", response_model=List[PortalOrderOut])
@limiter.limit("60/minute")
def list_orders(
    request: Request,
    status: Optional[str] = Query(None, max_length=20),
    limit: int = Query(200, ge=1, le=1000),
    db: Session = Depends(get_db),
    contact: SupplierContact = Depends(get_portal_contact),
):
    statuses = po_workflow.PORTAL_STATUSES

    if status is not None:
        if status not in statuses:
            raise HTTPException(status_code=422, detail=f"status must be one of {', '.join(statuses)}.")

        statuses = (status,)

    orders = (
        db.query(PurchaseOrder)
        .filter(
            PurchaseOrder.company_id == contact.company_id, PurchaseOrder.supplier_id == contact.supplier_id,
            PurchaseOrder.status.in_(statuses),
        )
        .order_by(PurchaseOrder.expected_date.desc(), PurchaseOrder.id.desc())
        .limit(limit)
        .all()
    )
    return _orders_out(db, contact, orders)


@router.get("/purchase-orders/{order_id}", response_model=PortalOrderOut)
@limiter.limit("60/minute")
def read_order(request: Request, order_id: int, db: Session = Depends(get_db), contact: SupplierContact = Depends(get_portal_contact)):
    order = po_workflow.get_order(db, contact.company_id, order_id, supplier_id=contact.supplier_id)
    return _orders_out(db, contact, [order])[0]


@router.get("/purchase-orders/{order_id}/pdf")
@limiter.limit("30/minute")
def order_pdf(request: Request, order_id: int, db: Session = Depends(get_db), contact: SupplierContact = Depends(get_portal_contact)):
    order = po_workflow.get_order(db, contact.company_id, order_id, supplier_id=contact.supplier_id)
    return Response(
        content=po_documents.render_pdf(db, order), media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{po_documents.filename(order)}"'},
    )


@router.post("/purchase-orders/{order_id}/confirm", response_model=PortalOrderOut)
@limiter.limit("30/minute")
def confirm(request: Request, order_id: int, payload: PoConfirmIn, db: Session = Depends(get_db),
            contact: SupplierContact = Depends(get_portal_contact)):
    """Confirm the order with a delivery date (SENT / CONFIRMED -> CONFIRMED). Another quantity: propose it."""

    return _run(db, contact, lambda: po_workflow.confirm(
        db, contact.company_id, order_id, Actor.supplier(contact, request), payload.confirmed_date,
        payload.confirmed_quantity, payload.note, supplier_id=contact.supplier_id,
    ))


@router.post("/purchase-orders/{order_id}/propose", response_model=PortalOrderOut)
@limiter.limit("30/minute")
def propose(request: Request, order_id: int, payload: PoProposeIn, db: Session = Depends(get_db),
            contact: SupplierContact = Depends(get_portal_contact)):
    """Propose another date and / or quantity; the customer accepts or rejects it."""

    return _run(db, contact, lambda: po_workflow.propose(
        db, contact.company_id, order_id, Actor.supplier(contact, request), payload.proposed_date,
        payload.proposed_quantity, payload.note, supplier_id=contact.supplier_id,
    ))


@router.post("/purchase-orders/{order_id}/eta", response_model=PortalOrderOut)
@limiter.limit("30/minute")
def eta(request: Request, order_id: int, payload: PoEtaIn, db: Session = Depends(get_db),
        contact: SupplierContact = Depends(get_portal_contact)):
    """The shipment's current estimated arrival (used by the customer's simulation)."""

    return _run(db, contact, lambda: po_workflow.set_eta(
        db, contact.company_id, order_id, Actor.supplier(contact, request), payload.eta, payload.note,
        supplier_id=contact.supplier_id,
    ))
