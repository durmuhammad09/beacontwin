"""
Purchase orders and their workflow (3.9; rules in core/po_workflow.py).

Roles: everyone signed in reads. OWNER / ADMIN / BUYER create, edit drafts, submit, send, record supplier
confirmations, receive, close and cancel (require_purchasing). Approve / reject: ADMIN or OWNER (and the role
the order's approval rule asks for; never the creator with segregation of duties on; never an API key).
Approval rules and the segregation setting: the OWNER.
"""

from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from api.schemas import (
    FromRecommendationsIn,
    FromRecommendationsOut,
    PoApprovalRuleIn,
    PoApprovalRuleOut,
    PoApprovalRuleUpdate,
    PoApprovalSettings,
    PoConfirmIn,
    PoEtaIn,
    PoEventOut,
    PoNoteIn,
    PoReceiveIn,
    PoSendOut,
    PurchaseOrderCreate,
    PurchaseOrderOut,
    PurchaseOrderUpdate,
)
from core import po_documents, po_workflow, stock
from core.po_workflow import Actor, WorkflowForbidden
from core.services import at_location
from database.models import PO_INBOUND_STATUSES, PO_STATUSES, CompanySettings, PoApprovalRule, PurchaseOrder, User
from database.session import get_db
from security.dependencies import get_current_user, require_admin, require_owner, require_purchasing
from security.middleware import limiter


router = APIRouter(prefix="/purchase-orders", tags=["purchase orders"])

# "OPEN" (before 3.9) still works as a filter: every order whose goods are still to arrive.
StatusFilter = Literal[PO_STATUSES + ("OPEN",)]


def _run(db: Session, action):
    """Run a workflow step and commit; ValueError -> 422, WorkflowForbidden -> 403 (rolled back)."""

    try:
        result = action()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except WorkflowForbidden as exc:
        db.rollback()
        raise HTTPException(status_code=403, detail=str(exc)) from None

    db.commit()

    if isinstance(result, PurchaseOrder):
        db.refresh(result)

    return result


# ============================================================
# LIST / CREATE
# ============================================================

@router.get("", response_model=List[PurchaseOrderOut])
@limiter.limit("60/minute")
def list_orders(
    request: Request,
    status: Optional[StatusFilter] = None,
    product_id: Optional[int] = Query(None, ge=1),
    supplier_id: Optional[int] = Query(None, ge=1),
    location_id: Optional[int] = Query(None, ge=1),
    limit: int = Query(500, ge=1, le=5000),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    company_id = current_user.company_id
    query = db.query(PurchaseOrder).filter(PurchaseOrder.company_id == company_id)

    if status == "OPEN":
        query = query.filter(PurchaseOrder.status.in_(PO_INBOUND_STATUSES))
    elif status:
        query = query.filter(PurchaseOrder.status == status)

    if product_id:
        query = query.filter(PurchaseOrder.product_id == product_id)

    if supplier_id:
        query = query.filter(PurchaseOrder.supplier_id == supplier_id)

    if location_id:
        stock.get_location(db, company_id, location_id)
        default_id = stock.default_location_id(db, company_id)
        query = query.filter(at_location(PurchaseOrder.location_id, location_id, default_id))

    return query.order_by(PurchaseOrder.expected_date, PurchaseOrder.id).limit(limit).all()


@router.post("", response_model=PurchaseOrderOut, status_code=201)
@limiter.limit("60/minute")
def create_order(
    request: Request,
    payload: PurchaseOrderCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_purchasing),
):
    """
    draft=true: a DRAFT. Default (as before 3.9): an order already placed with the supplier, submitted at
    once: SENT when no approval rule applies, else PENDING_APPROVAL.
    """

    company_id, actor = current_user.company_id, Actor.of(current_user, request)

    def action():
        order = po_workflow.create_order(
            db, company_id, actor, product_id=payload.product_id, quantity=payload.quantity,
            supplier_id=payload.supplier_id, location_id=payload.location_id, unit_cost=payload.unit_cost,
            currency=payload.currency, order_date=payload.order_date, expected_date=payload.expected_date,
        )
        return order if payload.draft else po_workflow.place(db, company_id, order, actor)

    return _run(db, action)


# ============================================================
# APPROVAL RULES (OWNER) - before /{order_id}
# ============================================================

@router.get("/approval-rules", response_model=List[PoApprovalRuleOut])
@limiter.limit("60/minute")
def list_rules(request: Request, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return (
        db.query(PoApprovalRule)
        .filter(PoApprovalRule.company_id == current_user.company_id)
        .order_by(PoApprovalRule.min_amount, PoApprovalRule.id)
        .all()
    )


@router.post("/approval-rules", response_model=PoApprovalRuleOut, status_code=201)
@limiter.limit("30/minute")
def create_rule(
    request: Request, payload: PoApprovalRuleIn, db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    return _run(db, lambda: _flushed(db, po_workflow.create_rule(
        db, current_user.company_id, current_user.id, payload.min_amount, payload.required_role, payload.is_active,
    )))


def _flushed(db: Session, row):
    db.flush()
    return row


@router.patch("/approval-rules/{rule_id}", response_model=PoApprovalRuleOut)
@limiter.limit("30/minute")
def update_rule(
    request: Request, rule_id: int, payload: PoApprovalRuleUpdate, db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    rule = po_workflow.get_rule(db, current_user.company_id, rule_id)

    for field, value in payload.model_dump(exclude_unset=True).items():
        if value is not None:
            setattr(rule, field, value)

    db.commit()
    db.refresh(rule)
    return rule


@router.delete("/approval-rules/{rule_id}", status_code=204)
@limiter.limit("30/minute")
def delete_rule(
    request: Request, rule_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_owner),
):
    db.delete(po_workflow.get_rule(db, current_user.company_id, rule_id))
    db.commit()


@router.get("/approval-settings", response_model=PoApprovalSettings)
@limiter.limit("60/minute")
def read_approval_settings(request: Request, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    settings = db.get(CompanySettings, current_user.company_id)
    return PoApprovalSettings(segregation_of_duties=True if settings is None else settings.po_approval_segregation)


@router.put("/approval-settings", response_model=PoApprovalSettings)
@limiter.limit("30/minute")
def update_approval_settings(
    request: Request, payload: PoApprovalSettings, db: Session = Depends(get_db),
    current_user: User = Depends(require_owner),
):
    settings = db.get(CompanySettings, current_user.company_id)

    if settings is None:
        settings = CompanySettings(company_id=current_user.company_id)
        db.add(settings)

    settings.po_approval_segregation = payload.segregation_of_duties
    db.commit()
    return payload


# ============================================================
# REPLENISHMENT -> DRAFTS
# ============================================================

@router.post("/from-recommendations", response_model=FromRecommendationsOut, status_code=201)
@limiter.limit("10/minute")
def from_recommendations(
    request: Request, payload: FromRecommendationsIn, db: Session = Depends(get_db),
    current_user: User = Depends(require_purchasing),
):
    """One DRAFT per recommended product / location / supplier; products that already have one are skipped."""

    result = _run(db, lambda: po_workflow.from_recommendations(
        db, current_user.company_id, Actor.of(current_user, request), payload.product_ids, payload.location_id,
    ))

    for order in result["created"]:
        db.refresh(order)

    return result


# ============================================================
# ONE ORDER
# ============================================================

@router.get("/{order_id}", response_model=PurchaseOrderOut)
@limiter.limit("60/minute")
def read_order(request: Request, order_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return po_workflow.get_order(db, current_user.company_id, order_id)


@router.get("/{order_id}/events", response_model=List[PoEventOut])
@limiter.limit("60/minute")
def order_events(request: Request, order_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return po_workflow.history(db, current_user.company_id, order_id)


@router.get("/{order_id}/pdf")
@limiter.limit("30/minute")
def order_pdf(request: Request, order_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    order = po_workflow.get_order(db, current_user.company_id, order_id)
    return Response(
        content=po_documents.render_pdf(db, order), media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{po_documents.filename(order)}"'},
    )


@router.patch("/{order_id}", response_model=PurchaseOrderOut)
@limiter.limit("60/minute")
def update_order(
    request: Request,
    order_id: int,
    payload: PurchaseOrderUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_purchasing),
):
    """
    Edit a draft (quantity, cost) or the expected date; status RECEIVED (receive everything still open) and
    CANCELLED keep working as before 3.9, through the workflow.
    """

    if (payload.lot_code or payload.expiry_date) and payload.status != "RECEIVED":
        raise HTTPException(status_code=422, detail="lot_code and expiry_date are only used when receiving.")

    company_id, actor = current_user.company_id, Actor.of(current_user, request)
    changes = payload.model_dump(exclude_unset=True, include={"quantity", "unit_cost", "currency", "expected_date"})

    def action():
        order = po_workflow.edit(db, company_id, order_id, actor, changes) if changes else None

        if payload.status == "RECEIVED":
            order = po_workflow.receive(db, company_id, order_id, actor, lot_code=payload.lot_code, expiry_date=payload.expiry_date)
        elif payload.status == "CANCELLED":
            order = po_workflow.cancel(db, company_id, order_id, actor)

        return order or po_workflow.get_order(db, company_id, order_id)

    return _run(db, action)


@router.post("/{order_id}/submit", response_model=PurchaseOrderOut)
@limiter.limit("60/minute")
def submit_order(request: Request, order_id: int, payload: Optional[PoNoteIn] = None, db: Session = Depends(get_db),
                 current_user: User = Depends(require_purchasing)):
    """DRAFT -> PENDING_APPROVAL when an approval rule applies, else APPROVED."""

    note = payload.note if payload else None
    return _run(db, lambda: po_workflow.submit(db, current_user.company_id, order_id, Actor.of(current_user, request), note))


@router.post("/{order_id}/approve", response_model=PurchaseOrderOut)
@limiter.limit("60/minute")
def approve_order(request: Request, order_id: int, payload: Optional[PoNoteIn] = None, db: Session = Depends(get_db),
                  current_user: User = Depends(require_admin)):
    note = payload.note if payload else None
    return _run(db, lambda: po_workflow.approve(db, current_user.company_id, order_id, Actor.of(current_user, request), note))


@router.post("/{order_id}/reject", response_model=PurchaseOrderOut)
@limiter.limit("60/minute")
def reject_order(request: Request, order_id: int, payload: Optional[PoNoteIn] = None, db: Session = Depends(get_db),
                 current_user: User = Depends(require_admin)):
    """PENDING_APPROVAL -> DRAFT (back to the buyer for changes)."""

    note = payload.note if payload else None
    return _run(db, lambda: po_workflow.reject(db, current_user.company_id, order_id, Actor.of(current_user, request), note))


@router.post("/{order_id}/send", response_model=PoSendOut)
@limiter.limit("30/minute")
def send_order(request: Request, order_id: int, payload: Optional[PoNoteIn] = None, db: Session = Depends(get_db),
               current_user: User = Depends(require_purchasing)):
    """
    APPROVED -> SENT, and email the PO PDF to the supplier's active portal contacts. Without SMTP or contacts
    the order is still SENT and a warning says so.
    """

    outcome = {}

    def deliver(order):
        result = po_documents.email_order(db, order)
        outcome.update(emailed=result.emailed, warning=result.warning)
        return {"emailed": result.emailed, "email_warning": result.warning}

    order = _run(db, lambda: po_workflow.send(
        db, current_user.company_id, order_id, Actor.of(current_user, request), payload.note if payload else None,
        deliver=deliver,
    ))
    warnings = [outcome["warning"]] if outcome.get("warning") else []
    return PoSendOut(order=PurchaseOrderOut.model_validate(order), emailed=outcome.get("emailed", 0), warnings=warnings)


@router.post("/{order_id}/confirm", response_model=PurchaseOrderOut)
@limiter.limit("60/minute")
def confirm_order(request: Request, order_id: int, payload: PoConfirmIn, db: Session = Depends(get_db),
                  current_user: User = Depends(require_purchasing)):
    """Record the supplier's confirmation received outside the portal (SENT / CONFIRMED -> CONFIRMED)."""

    return _run(db, lambda: po_workflow.confirm(
        db, current_user.company_id, order_id, Actor.of(current_user, request), payload.confirmed_date,
        payload.confirmed_quantity, payload.note,
    ))


@router.post("/{order_id}/eta", response_model=PurchaseOrderOut)
@limiter.limit("60/minute")
def order_eta(request: Request, order_id: int, payload: PoEtaIn, db: Session = Depends(get_db),
              current_user: User = Depends(require_purchasing)):
    return _run(db, lambda: po_workflow.set_eta(
        db, current_user.company_id, order_id, Actor.of(current_user, request), payload.eta, payload.note,
    ))


@router.post("/{order_id}/proposal/accept", response_model=PurchaseOrderOut)
@limiter.limit("60/minute")
def accept_proposal(request: Request, order_id: int, payload: Optional[PoNoteIn] = None, db: Session = Depends(get_db),
                    current_user: User = Depends(require_purchasing)):
    """The supplier's proposed date / quantity become the order's confirmed ones (CONFIRMED)."""

    note = payload.note if payload else None
    return _run(db, lambda: po_workflow.accept_proposal(db, current_user.company_id, order_id, Actor.of(current_user, request), note))


@router.post("/{order_id}/proposal/reject", response_model=PurchaseOrderOut)
@limiter.limit("60/minute")
def reject_proposal(request: Request, order_id: int, payload: Optional[PoNoteIn] = None, db: Session = Depends(get_db),
                    current_user: User = Depends(require_purchasing)):
    note = payload.note if payload else None
    return _run(db, lambda: po_workflow.reject_proposal(db, current_user.company_id, order_id, Actor.of(current_user, request), note))


@router.post("/{order_id}/receive", response_model=PurchaseOrderOut)
@limiter.limit("60/minute")
def receive_order(request: Request, order_id: int, payload: PoReceiveIn, db: Session = Depends(get_db),
                  current_user: User = Depends(require_purchasing)):
    """Receive some (PARTIALLY_RECEIVED) or the rest (RECEIVED) through the ledger; never more than is open."""

    return _run(db, lambda: po_workflow.receive(
        db, current_user.company_id, order_id, Actor.of(current_user, request), payload.quantity,
        payload.lot_code, payload.expiry_date, payload.note,
    ))


@router.post("/{order_id}/close", response_model=PurchaseOrderOut)
@limiter.limit("60/minute")
def close_order(request: Request, order_id: int, payload: Optional[PoNoteIn] = None, db: Session = Depends(get_db),
                current_user: User = Depends(require_purchasing)):
    """A partially received order whose remainder will not come: RECEIVED with what arrived."""

    note = payload.note if payload else None
    return _run(db, lambda: po_workflow.close(db, current_user.company_id, order_id, Actor.of(current_user, request), note))


@router.post("/{order_id}/cancel", response_model=PurchaseOrderOut)
@limiter.limit("60/minute")
def cancel_order(request: Request, order_id: int, payload: Optional[PoNoteIn] = None, db: Session = Depends(get_db),
                 current_user: User = Depends(require_purchasing)):
    note = payload.note if payload else None
    return _run(db, lambda: po_workflow.cancel(db, current_user.company_id, order_id, Actor.of(current_user, request), note))
