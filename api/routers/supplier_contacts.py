"""
Supplier portal contacts (3.9): ADMIN / OWNER invite, list, deactivate, reactivate, re-invite and erase the
people at their suppliers who use the supplier portal (core/supplier_portal.py). An API key needs the admin
scope here (security.dependencies.ADMIN_SCOPE_PREFIXES).
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from api.schemas import SupplierContactInvite, SupplierContactInviteOut, SupplierContactOut, SupplierContactUpdate
from core import supplier_portal
from core.services import get_supplier
from database.models import User
from database.session import get_db
from security.dependencies import require_admin
from security.middleware import limiter


router = APIRouter(prefix="/supplier-contacts", tags=["supplier portal"])


def _invite_out(db: Session, contact, token: str) -> SupplierContactInviteOut:
    db.commit()  # the invitation exists before it is emailed
    db.refresh(contact)
    warning = supplier_portal.email_invitation(db, contact, token)
    return SupplierContactInviteOut(
        contact=SupplierContactOut.model_validate(contact), email_sent=warning is None, warning=warning,
    )


@router.get("", response_model=List[SupplierContactOut])
@limiter.limit("60/minute")
def list_contacts(
    request: Request,
    supplier_id: Optional[int] = Query(None, ge=1),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    if supplier_id is not None:
        get_supplier(db, current_user.company_id, supplier_id)

    return supplier_portal.list_contacts(db, current_user.company_id, supplier_id)


@router.post("", response_model=SupplierContactInviteOut, status_code=201)
@limiter.limit("20/minute")
def invite_contact(
    request: Request, payload: SupplierContactInvite, db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Create the contact and email a single-use invitation link (SUPPLIER_PORTAL_URL)."""

    contact, token = supplier_portal.invite(
        db, current_user.company_id, current_user.id, payload.supplier_id, payload.email, payload.name,
    )
    return _invite_out(db, contact, token)


@router.patch("/{contact_id}", response_model=SupplierContactOut)
@limiter.limit("30/minute")
def update_contact(
    request: Request, contact_id: int, payload: SupplierContactUpdate, db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Rename, deactivate (every session ends at once) or reactivate a contact."""

    contact = supplier_portal.get_contact(db, current_user.company_id, contact_id)
    changes = payload.model_dump(exclude_unset=True)

    if "name" in changes:
        contact.name = (changes["name"] or "").strip() or None

    if changes.get("is_active") is not None:
        supplier_portal.set_active(db, current_user.company_id, contact_id, changes["is_active"])

    db.commit()
    db.refresh(contact)
    return contact


@router.post("/{contact_id}/deactivate", response_model=SupplierContactOut)
@limiter.limit("30/minute")
def deactivate_contact(
    request: Request, contact_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_admin),
):
    contact = supplier_portal.set_active(db, current_user.company_id, contact_id, False)
    db.commit()
    db.refresh(contact)
    return contact


@router.post("/{contact_id}/resend", response_model=SupplierContactInviteOut)
@limiter.limit("10/minute")
def resend_invitation(
    request: Request, contact_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_admin),
):
    """A new invitation link (the old one stops working); also how a contact gets to set a new password."""

    contact, token = supplier_portal.resend(db, current_user.company_id, contact_id, current_user.id)
    return _invite_out(db, contact, token)


@router.delete("/{contact_id}", status_code=204)
@limiter.limit("30/minute")
def delete_contact(
    request: Request, contact_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_admin),
):
    """Erase the contact (personal data); order history keeps the events without the person."""

    supplier_portal.delete_contact(db, current_user.company_id, contact_id)
    db.commit()
