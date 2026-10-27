"""
Purchase order workflow (3.9): lifecycle, approvals, receipts, supplier updates and the order history.

Lifecycle (STATUS_GRAPH is the only place transitions are defined; ACTIONS says which action may run from
which status; every change goes through _transition, which enforces both):

    DRAFT -> PENDING_APPROVAL (submit, an approval rule applies) | APPROVED (submit, none applies) | CANCELLED
    PENDING_APPROVAL -> APPROVED (approve) | DRAFT (reject, back for edits) | CANCELLED
    APPROVED -> SENT (send to the supplier) | CANCELLED
    SENT -> CONFIRMED (supplier confirms / company accepts a proposal) | PARTIALLY_RECEIVED | RECEIVED | CANCELLED
    CONFIRMED -> PARTIALLY_RECEIVED | RECEIVED | CANCELLED
    PARTIALLY_RECEIVED -> PARTIALLY_RECEIVED (another partial receipt) | RECEIVED (last receipt, or closed short)
    RECEIVED, CANCELLED: final

Rules
    * Every change locks the order row (SELECT ... FOR UPDATE, populate_existing), writes one
      purchase_order_events row (append-only history) and one audit_logs row, in the caller's transaction
      (the routers commit). An illegal transition raises ConflictError (409) naming the status.
    * Approvals (po_approval_rules): the order value is quantity x unit cost in the base currency at the
      order date; the strictest active rule with min_amount <= value decides the role (ADMIN: ADMIN or
      OWNER; OWNER: OWNER only). An order without a cost (or without an exchange rate) needs the strictest
      role among all active rules. With segregation of duties on (default), the creator cannot approve.
      API keys never approve or reject, whatever their scope.
    * Receipts post RECEIPT movements to the ledger for the quantity received (lots as before). Receiving
      more than the open quantity is refused (no over-receipt tolerance). The purchase_order.received
      webhook fires once, when the order becomes RECEIVED (last receipt or closed short); partial receipts
      do not fire it.
    * Supplier on-time performance: an order is on time when its final receipt is on or before the
      promised date (confirmed_date when the supplier confirmed one, else expected_date). After each final
      receipt the supplier's reliability becomes on-time orders / orders received in the app over the last
      RELIABILITY_WINDOW_DAYS, once at least RELIABILITY_MIN_ORDERS were received (before that, the value
      entered by hand stays).
"""

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from math import ceil
from typing import Dict, Iterable, List, Optional, Tuple

from sqlalchemy import and_, exists
from sqlalchemy.orm import Session

from core import fx, ledger, services, sourcing, stock, webhooks
from core.errors import ConflictError, NotFoundError
from core.money import dec, q4
from core.services import at_location, get_product, get_supplier
from database.models import (
    AuditLog,
    CompanySettings,
    PoApprovalRule,
    Product,
    PurchaseOrder,
    PurchaseOrderEvent,
    Supplier,
)
from database.session import utcnow


class WorkflowForbidden(Exception):
    """The actor may not do this to this order (HTTP 403). str() is safe to show."""


# ============================================================
# TRANSITIONS
# ============================================================

STATUS_GRAPH: Dict[str, frozenset] = {
    "DRAFT": frozenset({"PENDING_APPROVAL", "APPROVED", "CANCELLED"}),
    "PENDING_APPROVAL": frozenset({"APPROVED", "DRAFT", "CANCELLED"}),
    "APPROVED": frozenset({"SENT", "CANCELLED"}),
    "SENT": frozenset({"CONFIRMED", "PARTIALLY_RECEIVED", "RECEIVED", "CANCELLED"}),
    "CONFIRMED": frozenset({"PARTIALLY_RECEIVED", "RECEIVED", "CANCELLED"}),
    "PARTIALLY_RECEIVED": frozenset({"PARTIALLY_RECEIVED", "RECEIVED"}),
    "RECEIVED": frozenset(),
    "CANCELLED": frozenset(),
}

# Which statuses each action may start from (status-preserving actions such as EDIT or ETA too).
ACTIONS: Dict[str, frozenset] = {
    "EDIT": frozenset({"DRAFT", "PENDING_APPROVAL", "APPROVED", "SENT", "CONFIRMED", "PARTIALLY_RECEIVED"}),
    "SUBMIT": frozenset({"DRAFT"}),
    "APPROVE": frozenset({"PENDING_APPROVAL"}),
    "REJECT": frozenset({"PENDING_APPROVAL"}),
    "SEND": frozenset({"APPROVED"}),
    "CONFIRM": frozenset({"SENT", "CONFIRMED"}),
    "PROPOSE": frozenset({"SENT", "CONFIRMED"}),
    "ACCEPT_PROPOSAL": frozenset({"SENT", "CONFIRMED"}),
    "REJECT_PROPOSAL": frozenset({"SENT", "CONFIRMED"}),
    "ETA": frozenset({"SENT", "CONFIRMED", "PARTIALLY_RECEIVED"}),
    "RECEIVE": frozenset({"SENT", "CONFIRMED", "PARTIALLY_RECEIVED"}),
    "CLOSE": frozenset({"PARTIALLY_RECEIVED"}),
    "CANCEL": frozenset({"DRAFT", "PENDING_APPROVAL", "APPROVED", "SENT", "CONFIRMED"}),
}

VERBS = {
    "EDIT": "edit", "SUBMIT": "submit", "APPROVE": "approve", "REJECT": "reject", "SEND": "send",
    "CONFIRM": "confirm", "PROPOSE": "propose changes to", "ACCEPT_PROPOSAL": "accept a proposal on",
    "REJECT_PROPOSAL": "reject a proposal on", "ETA": "update the ETA of", "RECEIVE": "receive",
    "CLOSE": "close", "CANCEL": "cancel",
}

# What a supplier contact sees (never drafts or orders waiting for approval).
PORTAL_STATUSES = ("SENT", "CONFIRMED", "PARTIALLY_RECEIVED", "RECEIVED", "CANCELLED")
# Open, not yet placed: a replenishment conversion skips products that already have one.
PRE_PLACEMENT_STATUSES = ("DRAFT", "PENDING_APPROVAL", "APPROVED")

ROLE_RANK = {"ADMIN": 1, "OWNER": 2}
RELIABILITY_WINDOW_DAYS = 365
RELIABILITY_MIN_ORDERS = 3
MAX_APPROVAL_RULES = 20


def can_transition(from_status: str, to_status: str) -> bool:
    return to_status in STATUS_GRAPH.get(from_status, frozenset())


def _label(status: str) -> str:
    return status.lower().replace("_", " ")


def _check(order: PurchaseOrder, action: str, to_status: Optional[str] = None) -> None:
    if order.status not in ACTIONS[action]:
        raise ConflictError(
            f"Cannot {VERBS[action]} purchase order #{order.id}: it is {_label(order.status)}."
        )

    if to_status is not None and to_status != order.status and not can_transition(order.status, to_status):
        raise ConflictError(
            f"Purchase order #{order.id} cannot go from {_label(order.status)} to {_label(to_status)}."
        )


# ============================================================
# ACTORS, HISTORY, AUDIT
# ============================================================

@dataclass
class Actor:
    """Who acts: a USER (or an API_KEY on a user's behalf), a SUPPLIER contact, the SYSTEM or an INTEGRATION."""

    type: str
    user_id: Optional[int] = None
    role: Optional[str] = None
    contact_id: Optional[int] = None
    api_key_id: Optional[int] = None
    method: str = "POST"
    path: str = "/purchase-orders"
    ip_address: Optional[str] = None

    @classmethod
    def of(cls, principal, request=None) -> "Actor":
        """A signed-in user or an API key principal (security.dependencies.get_current_user)."""

        is_key = bool(getattr(principal, "is_api_key", False))
        return cls(
            type="API_KEY" if is_key else "USER", user_id=principal.id, role=principal.role,
            api_key_id=getattr(principal, "api_key_id", None) if is_key else None,
            **_request_fields(request),
        )

    @classmethod
    def supplier(cls, contact, request=None) -> "Actor":
        return cls(type="SUPPLIER", contact_id=contact.id, **_request_fields(request))


def _request_fields(request) -> dict:
    if request is None:
        return {}

    from security.middleware import client_ip  # here: core must not need the web layer to import

    return {"method": request.method, "path": request.url.path[:500], "ip_address": client_ip(request)}


def _record(
    db: Session, order: PurchaseOrder, action: str, from_status: Optional[str], actor: Actor,
    note: Optional[str] = None, data: Optional[dict] = None,
) -> PurchaseOrderEvent:
    data = dict(data or {})

    if actor.api_key_id is not None:
        data["api_key_id"] = actor.api_key_id

    event = PurchaseOrderEvent(
        company_id=order.company_id, purchase_order_id=order.id, action=action, from_status=from_status,
        to_status=order.status, actor_type=actor.type,
        actor_user_id=actor.user_id if actor.type in ("USER", "API_KEY") else None,
        actor_contact_id=actor.contact_id if actor.type == "SUPPLIER" else None,
        note=(note or "").strip()[:1000] or None, data=data or None, created_at=utcnow(),
    )
    db.add(event)

    details = {"purchase_order_id": order.id, "from": from_status, "to": order.status, "actor_type": actor.type}

    if actor.contact_id is not None:
        details["supplier_contact_id"] = actor.contact_id

    if actor.api_key_id is not None:
        details["api_key_id"] = actor.api_key_id

    db.add(AuditLog(
        company_id=order.company_id, user_id=actor.user_id if actor.type in ("USER", "API_KEY") else None,
        action=f"PO_{action}", method=actor.method[:10], path=actor.path[:500], ip_address=actor.ip_address,
        details=json.dumps(details), created_at=utcnow(),
    ))
    return event


def _transition(
    db: Session, order: PurchaseOrder, action: str, to_status: str, actor: Actor,
    note: Optional[str] = None, data: Optional[dict] = None,
) -> PurchaseOrderEvent:
    _check(order, action, to_status)
    from_status = order.status
    order.status = to_status
    return _record(db, order, action, from_status, actor, note, data)


def lock_order(
    db: Session, company_id: int, order_id: int, supplier_id: Optional[int] = None,
) -> PurchaseOrder:
    """
    The company's order, row-locked for the rest of the transaction and re-read (populate_existing), so a
    concurrent change is seen. supplier_id: the supplier portal's scope (that supplier's placed orders only).
    """

    db.flush()  # the session does not autoflush; populate_existing must not discard this transaction's changes
    query = db.query(PurchaseOrder).filter(PurchaseOrder.id == order_id, PurchaseOrder.company_id == company_id)

    if supplier_id is not None:
        query = query.filter(PurchaseOrder.supplier_id == supplier_id, PurchaseOrder.status.in_(PORTAL_STATUSES))

    order = query.with_for_update().populate_existing().first()

    if order is None:
        raise NotFoundError("Purchase order not found.")

    return order


def get_order(db: Session, company_id: int, order_id: int, supplier_id: Optional[int] = None) -> PurchaseOrder:
    query = db.query(PurchaseOrder).filter(PurchaseOrder.id == order_id, PurchaseOrder.company_id == company_id)

    if supplier_id is not None:
        query = query.filter(PurchaseOrder.supplier_id == supplier_id, PurchaseOrder.status.in_(PORTAL_STATUSES))

    order = query.first()

    if order is None:
        raise NotFoundError("Purchase order not found.")

    return order


def history(db: Session, company_id: int, order_id: int) -> List[PurchaseOrderEvent]:
    get_order(db, company_id, order_id)
    return (
        db.query(PurchaseOrderEvent)
        .filter(PurchaseOrderEvent.company_id == company_id, PurchaseOrderEvent.purchase_order_id == order_id)
        .order_by(PurchaseOrderEvent.id)
        .all()
    )


def _today() -> date:
    return utcnow().date()


# ============================================================
# APPROVAL RULES
# ============================================================

def order_amount(db: Session, company_id: int, order: PurchaseOrder, quantity=None) -> Optional[Decimal]:
    """quantity x unit cost in the base currency (rate of the order date); None without a cost or a rate."""

    if order.unit_cost is None:
        return None

    total = dec(quantity if quantity is not None else order.quantity) * dec(order.unit_cost)
    amount = fx.Converter(db, company_id).to_base(total, order.currency, order.order_date)
    return q4(amount) if amount is not None else None


def active_rules(db: Session, company_id: int) -> List[PoApprovalRule]:
    return (
        db.query(PoApprovalRule)
        .filter(PoApprovalRule.company_id == company_id, PoApprovalRule.is_active.is_(True))
        .order_by(PoApprovalRule.min_amount, PoApprovalRule.id)
        .all()
    )


def required_role(db: Session, company_id: int, order: PurchaseOrder, quantity=None) -> Optional[str]:
    """ADMIN / OWNER when an active rule applies to the order's value, else None (no approval needed)."""

    rules = active_rules(db, company_id)

    if not rules:
        return None

    amount = order_amount(db, company_id, order, quantity)
    applicable = rules if amount is None else [r for r in rules if dec(r.min_amount) <= amount]

    if not applicable:
        return None

    return max((r.required_role for r in applicable), key=ROLE_RANK.get)


def _stricter(a: Optional[str], b: Optional[str]) -> Optional[str]:
    if a is None or b is None:
        return a or b

    return max(a, b, key=ROLE_RANK.get)


def _segregation(db: Session, company_id: int) -> bool:
    settings = db.get(CompanySettings, company_id)
    return True if settings is None else bool(settings.po_approval_segregation)


def _assert_can_approve(db: Session, order: PurchaseOrder, actor: Actor, role: str, segregation: bool) -> None:
    if actor.type != "USER":
        raise WorkflowForbidden("Purchase orders are approved by a signed-in user, never with an API key.")

    if ROLE_RANK.get(actor.role or "", 0) < ROLE_RANK[role]:
        raise WorkflowForbidden(
            f"This order needs approval by {'the account owner' if role == 'OWNER' else 'an admin or the owner'}."
        )

    if segregation and _segregation(db, order.company_id) and order.created_by == actor.user_id:
        raise WorkflowForbidden("You created this order, so someone else must approve it (segregation of duties).")


def create_rule(db: Session, company_id: int, user_id: int, min_amount, role: str, is_active: bool = True) -> PoApprovalRule:
    if role not in ROLE_RANK:
        raise ValueError("required_role must be ADMIN or OWNER.")

    if db.query(PoApprovalRule.id).filter(PoApprovalRule.company_id == company_id).count() >= MAX_APPROVAL_RULES:
        raise ConflictError(f"A company can have at most {MAX_APPROVAL_RULES} approval rules.")

    rule = PoApprovalRule(
        company_id=company_id, min_amount=q4(min_amount), required_role=role, is_active=is_active, created_by=user_id,
    )
    db.add(rule)
    return rule


def get_rule(db: Session, company_id: int, rule_id: int) -> PoApprovalRule:
    rule = db.query(PoApprovalRule).filter(PoApprovalRule.id == rule_id, PoApprovalRule.company_id == company_id).first()

    if rule is None:
        raise NotFoundError("Approval rule not found.")

    return rule


# ============================================================
# CREATE / EDIT
# ============================================================

def create_order(
    db: Session, company_id: int, actor: Actor, *, product_id: int, quantity, supplier_id: Optional[int] = None,
    location_id: Optional[int] = None, unit_cost=None, currency: Optional[str] = None,
    order_date: Optional[date] = None, expected_date: Optional[date] = None, note: Optional[str] = None,
    data: Optional[dict] = None,
) -> PurchaseOrder:
    """A DRAFT order (flushed, not committed). Cost and expected date default from the supplier's offer."""

    product = get_product(db, company_id, product_id)
    supplier_id = supplier_id or product.supplier_id
    supplier = get_supplier(db, company_id, supplier_id) if supplier_id else None
    location_id = stock.resolve_location_id(db, company_id, location_id)

    if not stock.get_location(db, company_id, location_id).is_active:
        raise ConflictError("This location is inactive; new orders cannot be sent to it.")

    order_date = order_date or _today()

    if expected_date is None:
        if supplier is None:
            raise ValueError("expected_date is required when the product has no supplier.")

        lead_time = sourcing.effective_lead_time(db, company_id, product.id, supplier)
        expected_date = order_date + timedelta(days=ceil(lead_time))

    if expected_date < order_date:
        raise ValueError("expected_date cannot be before order_date.")

    # Cost per base unit: as given, else from the supplier's active offer (in the offer currency).
    if unit_cost is None and supplier is not None:
        unit_cost, currency = sourcing.offer_cost_per_base_unit(db, company_id, product.id, supplier.id)

    order = PurchaseOrder(
        company_id=company_id, product_id=product.id, supplier_id=supplier.id if supplier else None,
        location_id=location_id, quantity=q4(quantity), unit_cost=q4(unit_cost) if unit_cost is not None else None,
        currency=currency if unit_cost is not None else None, order_date=order_date, expected_date=expected_date,
        status="DRAFT", quantity_received=Decimal(0),
        created_by=actor.user_id if actor.type in ("USER", "API_KEY") else None, created_at=utcnow(),
    )
    db.add(order)
    db.flush()
    _record(db, order, "CREATE", None, actor, note, data)
    return order


def edit(db: Session, company_id: int, order_id: int, actor: Actor, changes: dict) -> PurchaseOrder:
    """
    quantity / unit_cost + currency: drafts only (a change after submission would bypass approval).
    expected_date: any open order (it must not be before the order date).
    """

    order = lock_order(db, company_id, order_id)
    _check(order, "EDIT")
    before = {}

    if {"quantity", "unit_cost", "currency"} & set(changes) and order.status != "DRAFT":
        raise ConflictError(
            f"Quantity and cost of purchase order #{order.id} can only change while it is a draft "
            f"(it is {_label(order.status)})."
        )

    if "quantity" in changes and changes["quantity"] is not None:
        before["quantity"] = str(order.quantity)
        order.quantity = q4(changes["quantity"])

    if "unit_cost" in changes:
        if (changes.get("unit_cost") is None) != (changes.get("currency") is None):
            raise ValueError("unit_cost and currency must be given together.")

        before["unit_cost"] = str(order.unit_cost) if order.unit_cost is not None else None
        order.unit_cost = q4(changes["unit_cost"]) if changes["unit_cost"] is not None else None
        order.currency = changes.get("currency")

    if changes.get("expected_date") is not None:
        if changes["expected_date"] < order.order_date:
            raise ValueError("expected_date cannot be before order_date.")

        before["expected_date"] = order.expected_date.isoformat()
        order.expected_date = changes["expected_date"]

    if before:
        _record(db, order, "EDIT", order.status, actor, data={"before": before})

    return order


# ============================================================
# SUBMIT / APPROVE / REJECT / SEND / CANCEL
# ============================================================

def submit(db: Session, company_id: int, order_id: int, actor: Actor, note: Optional[str] = None) -> PurchaseOrder:
    order = lock_order(db, company_id, order_id)
    _check(order, "SUBMIT")
    role = required_role(db, company_id, order)
    now = utcnow()
    order.submitted_at = now
    amount = order_amount(db, company_id, order)
    data = {"amount_base": str(amount) if amount is not None else None, "required_role": role}

    if role is None:
        order.approved_at, order.approved_by, order.approval_required_role = now, None, None
        _transition(db, order, "SUBMIT", "APPROVED", actor, note or "No approval rule applies.", data)
    else:
        order.approval_required_role = role
        _transition(db, order, "SUBMIT", "PENDING_APPROVAL", actor, note, data)

    return order


def approve(db: Session, company_id: int, order_id: int, actor: Actor, note: Optional[str] = None) -> PurchaseOrder:
    order = lock_order(db, company_id, order_id)
    _check(order, "APPROVE", "APPROVED")
    # The role asked for at submission, or a stricter one if the rules changed since.
    role = _stricter(order.approval_required_role, required_role(db, company_id, order)) or "ADMIN"
    _assert_can_approve(db, order, actor, role, segregation=True)
    order.approved_by, order.approved_at = actor.user_id, utcnow()
    _transition(db, order, "APPROVE", "APPROVED", actor, note, {"required_role": role})
    return order


def reject(db: Session, company_id: int, order_id: int, actor: Actor, note: Optional[str] = None) -> PurchaseOrder:
    order = lock_order(db, company_id, order_id)
    _check(order, "REJECT", "DRAFT")
    role = order.approval_required_role or "ADMIN"
    _assert_can_approve(db, order, actor, role, segregation=False)
    order.approval_required_role, order.submitted_at = None, None
    _transition(db, order, "REJECT", "DRAFT", actor, note)
    return order


def send(
    db: Session, company_id: int, order_id: int, actor: Actor, note: Optional[str] = None,
    record_only: bool = False, data: Optional[dict] = None, deliver=None,
) -> PurchaseOrder:
    """
    APPROVED -> SENT. A draft placed today keeps its lead time: when the order date is in the past it moves to
    today and the expected date by as much (never earlier than it was). record_only: the order was already
    placed outside the app (the pre-3.9 POST /purchase-orders), dates stay as given. deliver(order) -> dict:
    called once the order is SENT (e.g. the email to the supplier); its result goes into the event data.
    """

    order = lock_order(db, company_id, order_id)
    _check(order, "SEND", "SENT")
    today = _today()

    if not record_only and order.order_date < today:
        lead = order.expected_date - order.order_date
        order.order_date = today
        order.expected_date = max(order.expected_date, today + lead)

    order.sent_at = utcnow()
    event = _transition(db, order, "SEND", "SENT", actor, note, data)

    if deliver is not None:
        event.data = {**(event.data or {}), **deliver(order)}

    return order


def cancel(db: Session, company_id: int, order_id: int, actor: Actor, note: Optional[str] = None) -> PurchaseOrder:
    order = lock_order(db, company_id, order_id)
    _check(order, "CANCEL", "CANCELLED")
    order.cancelled_at = utcnow()
    order.proposed_date = order.proposed_quantity = order.proposal_note = order.proposed_at = None
    _transition(db, order, "CANCEL", "CANCELLED", actor, note)
    return order


def place(db: Session, company_id: int, order: PurchaseOrder, actor: Actor) -> PurchaseOrder:
    """
    The pre-3.9 behaviour of POST /purchase-orders (an order already placed with the supplier): submit, and
    when no approval is needed record it as SENT at once. When a rule applies it stays PENDING_APPROVAL.
    """

    order = submit(db, company_id, order.id, actor)

    if order.status == "APPROVED":
        order = send(db, company_id, order.id, actor, "Recorded as placed with the supplier.", record_only=True)

    return order


# ============================================================
# SUPPLIER UPDATES (portal or company on the supplier's behalf)
# ============================================================

def confirm(
    db: Session, company_id: int, order_id: int, actor: Actor, confirmed_date: date,
    confirmed_quantity=None, note: Optional[str] = None, supplier_id: Optional[int] = None,
) -> PurchaseOrder:
    order = lock_order(db, company_id, order_id, supplier_id)
    _check(order, "CONFIRM", "CONFIRMED")

    if confirmed_quantity is not None and q4(confirmed_quantity) != q4(order.quantity):
        raise ValueError("A different quantity is a proposal: propose it instead of confirming.")

    if confirmed_date < order.order_date:
        raise ValueError("confirmed_date cannot be before the order date.")

    order.confirmed_date, order.confirmed_quantity, order.confirmed_at = confirmed_date, q4(order.quantity), utcnow()
    order.proposed_date = order.proposed_quantity = order.proposal_note = order.proposed_at = None
    _transition(db, order, "CONFIRM", "CONFIRMED", actor, note, {"confirmed_date": confirmed_date.isoformat()})
    return order


def propose(
    db: Session, company_id: int, order_id: int, actor: Actor, proposed_date: Optional[date] = None,
    proposed_quantity=None, note: Optional[str] = None, supplier_id: Optional[int] = None,
) -> PurchaseOrder:
    order = lock_order(db, company_id, order_id, supplier_id)
    _check(order, "PROPOSE")

    if proposed_date is None and proposed_quantity is None:
        raise ValueError("Propose a date, a quantity or both.")

    if proposed_date is not None and proposed_date < order.order_date:
        raise ValueError("The proposed date cannot be before the order date.")

    order.proposed_date = proposed_date
    order.proposed_quantity = q4(proposed_quantity) if proposed_quantity is not None else None
    order.proposal_note = (note or "").strip()[:500] or None
    order.proposed_at = utcnow()
    _record(db, order, "PROPOSE", order.status, actor, note, {
        "proposed_date": proposed_date.isoformat() if proposed_date else None,
        "proposed_quantity": str(order.proposed_quantity) if order.proposed_quantity is not None else None,
    })
    return order


def accept_proposal(db: Session, company_id: int, order_id: int, actor: Actor, note: Optional[str] = None) -> PurchaseOrder:
    """
    The order takes the proposed date (as the confirmed date) and quantity, and is CONFIRMED. A higher
    quantity that needs approval (by the rules) needs a user who could approve it.
    """

    order = lock_order(db, company_id, order_id)
    _check(order, "ACCEPT_PROPOSAL", "CONFIRMED")

    if order.proposed_at is None:
        raise ConflictError(f"Purchase order #{order.id} has no proposal to accept.")

    quantity = order.proposed_quantity if order.proposed_quantity is not None else order.quantity

    if dec(quantity) > dec(order.quantity):
        role = required_role(db, company_id, order, quantity)

        if role is not None:
            _assert_can_approve(db, order, actor, role, segregation=False)

    data = {"before": {"quantity": str(order.quantity), "confirmed_date": order.confirmed_date.isoformat() if order.confirmed_date else None}}
    order.quantity = q4(quantity)
    order.confirmed_date = order.proposed_date or order.confirmed_date or order.expected_date
    order.confirmed_quantity, order.confirmed_at = order.quantity, utcnow()
    order.proposed_date = order.proposed_quantity = order.proposal_note = order.proposed_at = None
    _transition(db, order, "ACCEPT_PROPOSAL", "CONFIRMED", actor, note, data)
    return order


def reject_proposal(db: Session, company_id: int, order_id: int, actor: Actor, note: Optional[str] = None) -> PurchaseOrder:
    order = lock_order(db, company_id, order_id)
    _check(order, "REJECT_PROPOSAL")

    if order.proposed_at is None:
        raise ConflictError(f"Purchase order #{order.id} has no proposal to reject.")

    order.proposed_date = order.proposed_quantity = order.proposal_note = order.proposed_at = None
    _record(db, order, "REJECT_PROPOSAL", order.status, actor, note)
    return order


def set_eta(
    db: Session, company_id: int, order_id: int, actor: Actor, eta: date, note: Optional[str] = None,
    supplier_id: Optional[int] = None,
) -> PurchaseOrder:
    order = lock_order(db, company_id, order_id, supplier_id)
    _check(order, "ETA")

    if eta < order.order_date:
        raise ValueError("The ETA cannot be before the order date.")

    before = order.supplier_eta.isoformat() if order.supplier_eta else None
    order.supplier_eta = eta
    _record(db, order, "ETA", order.status, actor, note, {"eta": eta.isoformat(), "before": before})
    return order


# ============================================================
# RECEIPTS
# ============================================================

def receive(
    db: Session, company_id: int, order_id: int, actor: Actor, quantity=None, lot_code: Optional[str] = None,
    expiry_date: Optional[date] = None, note: Optional[str] = None,
) -> PurchaseOrder:
    """
    Receive `quantity` (default: all that is still open) into the order's location through the ledger.
    The order row stays locked until the caller commits, so a receipt is never posted twice.
    """

    order = lock_order(db, company_id, order_id)
    _check(order, "RECEIVE")
    open_quantity = dec(order.quantity) - dec(order.quantity_received)
    quantity = q4(open_quantity if quantity is None else quantity)

    if quantity <= 0:
        raise ValueError("The quantity received must be greater than 0.")

    if quantity > open_quantity:
        raise ValueError(
            f"Only {open_quantity.normalize():f} of purchase order #{order.id} is still open; "
            "more cannot be received against it."
        )

    # Orders created before locations existed belong to the default location.
    location_id = order.location_id or stock.default_location_id(db, company_id)
    ledger.post(
        db, company_id, order.product_id, location_id, "RECEIPT", quantity,
        user_id=actor.user_id if actor.type in ("USER", "API_KEY") else None,
        reference_type="PURCHASE_ORDER", reference_id=order.id,
        lot_code=lot_code, expiry_date=expiry_date, lot_supplier_id=order.supplier_id,
    )
    order.location_id = location_id
    order.quantity_received = q4(dec(order.quantity_received) + quantity)
    full = order.quantity_received >= dec(order.quantity)
    data = {"quantity": str(quantity), "quantity_received": str(order.quantity_received)}

    if lot_code:
        data["lot_code"] = lot_code

    _transition(db, order, "RECEIVE", "RECEIVED" if full else "PARTIALLY_RECEIVED", actor, note, data)

    if full:
        _finish(db, order)

    return order


def close(db: Session, company_id: int, order_id: int, actor: Actor, note: Optional[str] = None) -> PurchaseOrder:
    """A partially received order whose remainder will not come: RECEIVED with what arrived."""

    order = lock_order(db, company_id, order_id)
    _check(order, "CLOSE", "RECEIVED")
    data = {"quantity_received": str(order.quantity_received), "short": str(q4(dec(order.quantity) - dec(order.quantity_received)))}
    _transition(db, order, "CLOSE", "RECEIVED", actor, note, data)
    _finish(db, order)
    return order


def _finish(db: Session, order: PurchaseOrder) -> None:
    order.received_at = utcnow()
    # Webhook event, committed with the receipt (outbox; sent after the response).
    webhooks.emit_purchase_order_received(db, order)

    if order.supplier_id is not None:
        db.flush()
        update_supplier_reliability(db, order.company_id, order.supplier_id, order.received_at)


def update_supplier_reliability(db: Session, company_id: int, supplier_id: int, now: Optional[datetime] = None) -> Optional[float]:
    """
    reliability = on-time orders / orders received in the app (a RECEIVE or CLOSE event made them RECEIVED)
    in the last RELIABILITY_WINDOW_DAYS; on time = final receipt on or before the confirmed date, else the
    expected date. Unchanged (None returned) below RELIABILITY_MIN_ORDERS orders.
    """

    now = now or utcnow()
    received_here = exists().where(and_(
        PurchaseOrderEvent.company_id == PurchaseOrder.company_id,
        PurchaseOrderEvent.purchase_order_id == PurchaseOrder.id,
        PurchaseOrderEvent.action.in_(("RECEIVE", "CLOSE")),
        PurchaseOrderEvent.to_status == "RECEIVED",
    ))
    rows = (
        db.query(PurchaseOrder.received_at, PurchaseOrder.confirmed_date, PurchaseOrder.expected_date)
        .filter(
            PurchaseOrder.company_id == company_id, PurchaseOrder.supplier_id == supplier_id,
            PurchaseOrder.status == "RECEIVED", PurchaseOrder.received_at.isnot(None),
            PurchaseOrder.received_at >= now - timedelta(days=RELIABILITY_WINDOW_DAYS), received_here,
        )
        .all()
    )

    if len(rows) < RELIABILITY_MIN_ORDERS:
        return None

    on_time = sum(1 for received_at, confirmed, expected in rows if received_at.date() <= (confirmed or expected))
    supplier = db.query(Supplier).filter(Supplier.id == supplier_id, Supplier.company_id == company_id).first()

    if supplier is None:
        return None

    supplier.reliability = round(on_time / len(rows), 4)
    supplier.reliability_updated_at = now
    supplier.reliability_basis_orders = len(rows)
    return supplier.reliability


# ============================================================
# REPLENISHMENT RECOMMENDATIONS -> DRAFT ORDERS
# ============================================================

def _wanted(rows: List[dict], location_id: Optional[int], default_id: int) -> Iterable[Tuple[dict, int]]:
    """(plan, location id) for every recommendation that says REORDER_NOW with a supplier and a quantity."""

    for row in rows:
        if location_id is not None:
            yield row, location_id
            continue

        sites = row.get("locations") or []

        if sites:
            for site in sites:
                yield {**site, "product_id": row["product_id"]}, site["location_id"]
        else:
            yield row, default_id


def from_recommendations(
    db: Session, company_id: int, actor: Actor, product_ids: Optional[List[int]] = None,
    location_id: Optional[int] = None,
) -> dict:
    """
    One DRAFT per product, location and recommended supplier, with the recommended quantity (base unit) and
    the supplier's cost. Idempotent: a product that already has a DRAFT / PENDING_APPROVAL / APPROVED order
    for the same supplier and location is skipped (reported), so a double click creates nothing twice.
    """

    if location_id is not None:
        stock.get_location(db, company_id, location_id)

    ids = sorted(set(product_ids or []))

    for pid in ids:
        get_product(db, company_id, pid)

    # Serialise concurrent conversions of the same products (the second waits, then sees the drafts).
    lock = db.query(Product.id).filter(Product.company_id == company_id)

    if ids:
        lock = lock.filter(Product.id.in_(ids))

    lock.order_by(Product.id).with_for_update().all()

    default_id = stock.default_location_id(db, company_id)
    rows = []

    if ids:
        for pid in ids:
            rows += services.replenishment_report(db, company_id, location_id=location_id, product_id=pid)
    else:
        rows = services.replenishment_report(db, company_id, actionable_only=True, location_id=location_id)

    created, skipped = [], []

    for plan, lid in _wanted(rows, location_id, default_id):
        pid = plan["product_id"]
        quantity = dec(plan.get("recommended_order_qty")) or Decimal(0)

        if plan.get("action") != "REORDER_NOW" or quantity <= 0:
            skipped.append({"product_id": pid, "location_id": lid, "reason": "NOTHING_TO_ORDER"})
            continue

        if plan.get("supplier_id") is None:
            skipped.append({"product_id": pid, "location_id": lid, "reason": "NO_SUPPLIER"})
            continue

        duplicate = (
            db.query(PurchaseOrder.id)
            .filter(
                PurchaseOrder.company_id == company_id, PurchaseOrder.product_id == pid,
                PurchaseOrder.supplier_id == plan["supplier_id"],
                PurchaseOrder.status.in_(PRE_PLACEMENT_STATUSES),
                at_location(PurchaseOrder.location_id, lid, default_id),
            )
            .first()
        )

        if duplicate is not None:
            skipped.append({"product_id": pid, "location_id": lid, "reason": "OPEN_DRAFT_EXISTS", "purchase_order_id": duplicate[0]})
            continue

        order = create_order(
            db, company_id, actor, product_id=pid, quantity=quantity, supplier_id=plan["supplier_id"], location_id=lid,
            note="Created from a replenishment recommendation.",
            data={"source": "replenishment", "selection_rule": plan.get("selection_rule")},
        )
        created.append(order)

    return {"created": created, "skipped": skipped}
