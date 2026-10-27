"""
Purchase order documents (3.9): the PO PDF (core/simple_pdf.py, no third-party library) and the email that
sends it to the supplier's active portal contacts.

The PDF holds what the supplier needs and nothing internal: the buying company, the supplier, the product
(code, name, supplier SKU when there is an offer), quantity and unit, unit cost and total in the order
currency, the dates (order, expected, confirmed, ETA) and the delivery location. Never: history notes,
approvals, stock levels, other suppliers or other products.
"""

import logging
from dataclasses import dataclass
from typing import List, Optional

from sqlalchemy.orm import Session

from core import notify
from core.money import dec, q2
from core.simple_pdf import PAGE_WIDTH, SimplePdf
from database.models import Company, Location, Product, PurchaseOrder, Supplier, SupplierContact, SupplierProduct


logger = logging.getLogger("supply_chain_api")

MARGIN = 48.0


def _fmt_qty(value) -> str:
    value = dec(value)
    return "-" if value is None else f"{value.normalize():f}"


def _fmt_money(value) -> str:
    value = q2(value)
    return "-" if value is None else f"{value:,.2f}"


def _details(db: Session, order: PurchaseOrder) -> dict:
    cid = order.company_id
    company = db.get(Company, cid)
    product = db.query(Product).filter(Product.id == order.product_id, Product.company_id == cid).first()
    supplier = (
        db.query(Supplier).filter(Supplier.id == order.supplier_id, Supplier.company_id == cid).first()
        if order.supplier_id is not None else None
    )
    location = (
        db.query(Location).filter(Location.id == order.location_id, Location.company_id == cid).first()
        if order.location_id is not None else None
    )
    sku = None

    if supplier is not None and product is not None:
        row = (
            db.query(SupplierProduct.supplier_sku)
            .filter(SupplierProduct.company_id == cid, SupplierProduct.product_id == product.id,
                    SupplierProduct.supplier_id == supplier.id, SupplierProduct.supplier_sku.isnot(None))
            .order_by(SupplierProduct.id)
            .first()
        )
        sku = row[0] if row else None

    return {"company": company, "product": product, "supplier": supplier, "location": location, "sku": sku}


def filename(order: PurchaseOrder) -> str:
    return f"purchase-order-{order.id}.pdf"


def render_pdf(db: Session, order: PurchaseOrder) -> bytes:
    d = _details(db, order)
    product, supplier, location = d["product"], d["supplier"], d["location"]
    pdf = SimplePdf(title=f"Purchase order {order.id}")
    width = PAGE_WIDTH - 2 * MARGIN

    pdf.text(MARGIN, 48, f"PURCHASE ORDER #{order.id}", size=18, bold=True)
    pdf.text(MARGIN, 74, d["company"].name if d["company"] else "", size=11, gray=0.3)
    pdf.text(PAGE_WIDTH - MARGIN - 150, 52, f"Status: {order.status.replace('_', ' ').title()}", size=9, gray=0.3)
    pdf.rule(MARGIN, 96, PAGE_WIDTH - MARGIN)

    y = 110
    pdf.text(MARGIN, y, "Supplier", size=9, bold=True)
    pdf.text(MARGIN + width / 2, y, "Deliver to", size=9, bold=True)
    y += 14
    supplier_lines = [supplier.name] if supplier else ["(no supplier)"]

    if supplier is not None:
        supplier_lines += [part for part in (supplier.address, " ".join(p for p in (supplier.postal_code, supplier.city) if p), supplier.country) if part]

    location_lines = [f"{location.code} - {location.name}"] if location else ["Default location"]

    if location is not None:
        location_lines += [part for part in (getattr(location, "address", None), location.city, location.country) if part]

    for i in range(max(len(supplier_lines), len(location_lines))):
        if i < len(supplier_lines):
            pdf.text(MARGIN, y, supplier_lines[i][:60], size=10)

        if i < len(location_lines):
            pdf.text(MARGIN + width / 2, y, location_lines[i][:60], size=10)

        y += 13

    y += 10
    dates = [("Order date", order.order_date), ("Expected", order.expected_date),
             ("Confirmed", order.confirmed_date), ("Supplier ETA", order.supplier_eta)]
    x = MARGIN

    for label, value in dates:
        pdf.text(x, y, label, size=8, gray=0.4)
        pdf.text(x, y + 11, value.isoformat() if value else "-", size=10)
        x += width / 4

    y += 40
    pdf.box(MARGIN, y, width, 18)
    columns = [("Product", 0), ("Supplier SKU", 200), ("Quantity", 300), ("Unit cost", 370), ("Total", 440)]

    for label, offset in columns:
        pdf.text(MARGIN + 6 + offset, y + 5, label, size=9, bold=True)

    y += 24
    unit = product.base_uom if product is not None else ""
    total = dec(order.quantity) * dec(order.unit_cost) if order.unit_cost is not None else None
    name = f"{product.product_code} {product.name}" if product else f"Product {order.product_id}"
    pdf.text(MARGIN + 6, y, name[:38], size=10)
    pdf.text(MARGIN + 206, y, (d["sku"] or "-")[:18], size=10)
    pdf.text(MARGIN + 306, y, f"{_fmt_qty(order.quantity)} {unit}"[:14], size=10)
    pdf.text(MARGIN + 376, y, _fmt_money(order.unit_cost), size=10)
    pdf.text(MARGIN + 446, y, _fmt_money(total), size=10)
    y += 18
    pdf.rule(MARGIN, y, PAGE_WIDTH - MARGIN)
    y += 8
    pdf.text(MARGIN + 376, y, f"Total ({order.currency or '-'})", size=10, bold=True)
    pdf.text(MARGIN + 446, y, _fmt_money(total), size=10, bold=True)

    if dec(order.quantity_received):
        y += 24
        pdf.text(MARGIN, y, f"Received so far: {_fmt_qty(order.quantity_received)} {unit}", size=9, gray=0.3)

    pdf.paragraph(
        MARGIN, 760,
        "Please confirm the delivery date and quantity in the supplier portal, or reply to the buyer. "
        "Quote the purchase order number on all documents.",
        width, size=8, gray=0.4,
    )
    return pdf.render()


@dataclass
class SendResult:
    emailed: int
    warning: Optional[str] = None


def active_contact_emails(db: Session, company_id: int, supplier_id: Optional[int]) -> List[str]:
    if supplier_id is None:
        return []

    return [
        email for (email,) in db.query(SupplierContact.email)
        .filter(SupplierContact.company_id == company_id, SupplierContact.supplier_id == supplier_id,
                SupplierContact.is_active.is_(True))
        .order_by(SupplierContact.id)
    ]


def email_order(db: Session, order: PurchaseOrder) -> SendResult:
    """
    Email the PO PDF to the supplier's active contacts. Never raises: without SMTP, without contacts or when
    delivery fails the order is still sent (recorded) and the caller gets a warning to pass on.
    """

    recipients = active_contact_emails(db, order.company_id, order.supplier_id)

    if not recipients:
        return SendResult(0, "The supplier has no active portal contact, so no email was sent; send the PDF yourself.")

    company = db.get(Company, order.company_id)
    message = notify.Message(
        subject=f"Purchase order #{order.id} from {company.name if company else 'your customer'}",
        lines=[
            f"Purchase order #{order.id}: {_fmt_qty(order.quantity)} expected on {order.expected_date.isoformat()}.",
            "The order is attached as a PDF. Please confirm it in the supplier portal.",
        ],
    )

    try:
        notify.send_email(recipients, message, attachments=[(filename(order), render_pdf(db, order), "application/pdf")])
    except notify.NotConfigured:
        return SendResult(0, "Email is not configured on this server (SMTP), so no email was sent; send the PDF yourself.")
    except notify.DeliveryError as exc:
        logger.warning("Purchase order %s: email failed (%s)", order.id, exc)
        return SendResult(0, f"The email could not be delivered ({exc}); send the PDF yourself.")

    return SendResult(len(recipients))
