"""
Pushing one of our purchase orders to an ERP as a draft (optional connector
capability, feature 2.10). Never automatic: an ADMIN asks for ONE order at a
time (POST /integrations/{id}/push-purchase-order/{po_id}).

Rules
    * The order must belong to the caller's company and be approved and not
      yet receiving (3.9: APPROVED, SENT or CONFIRMED; before 3.9: OPEN, which
      migration 0024 turned into SENT; drafts and orders waiting for approval
      are refused), and must not be linked to an ERP yet (external_id empty). A
      second push is refused (409), also when two requests race: the order
      row is locked while the ERP is called.
    * The supplier and the product must come from THIS integration (they
      carry its source and external id), because the ERP needs its own ids.
      The receiving location is sent when it also comes from the integration.
    * On success the order is linked: source = "<type>:<integration id>",
      external_id = the ERP's id of the line, so the next sync of purchase
      orders updates this row instead of creating a duplicate.
    * If the ERP accepted the order but saving the link fails, the failure
      is logged with the ids (no secrets); the order then exists in the ERP
      and in our app unlinked, and a second push would create another one
      (NetSuite is protected by its external key).
"""

import logging
from typing import Dict

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import integrations
from core.errors import ConflictError, NotFoundError
from database.models import Location, Product, PurchaseOrder, Supplier
from integrations.base import ConnectorError, OutboundPurchaseOrder


logger = logging.getLogger("supply_chain_worker")

PUSHABLE_STATUSES = ("APPROVED", "SENT", "CONFIRMED")


def _linked(row, source: str):
    return row is not None and row.source == source and row.external_id


def push(db: Session, company_id: int, integration_id: int, purchase_order_id: int) -> Dict[str, object]:
    """
    Create the order in the ERP and link it. Raises NotFoundError (404),
    ConflictError (409: already pushed / not open / integration inactive),
    ValueError (422: connector without push, missing credentials, supplier or
    product not from this integration) and ConnectorError (the ERP failed;
    502 at the router).
    """

    integration = integrations.get_integration(db, company_id, integration_id)
    connector_class = integrations.connector_class(integration)

    if not connector_class.supports_push:
        raise ValueError(f"The {connector_class.label} connector cannot create purchase orders.")

    if integration.status != "ACTIVE":
        raise ConflictError("The integration is not active.")

    missing = integrations.missing_credentials(integration)

    if missing:
        raise ValueError(f"Credentials are not set: {', '.join(missing)}.")

    # Locked: a concurrent push of the same order waits here and then finds it linked.
    order = (
        db.query(PurchaseOrder)
        .filter(PurchaseOrder.id == purchase_order_id, PurchaseOrder.company_id == company_id)
        .with_for_update()
        .first()
    )

    if order is None:
        raise NotFoundError("Purchase order not found.")

    if order.external_id is not None or order.source is not None:
        raise ConflictError("This purchase order is already linked to an ERP record; it was not sent again.")

    if order.status not in PUSHABLE_STATUSES:
        raise ConflictError("Only approved purchase orders not yet received can be sent to the ERP.")

    source = integrations.source_of(integration)
    product = db.query(Product).filter(Product.id == order.product_id, Product.company_id == company_id).first()
    supplier = (
        db.query(Supplier).filter(Supplier.id == order.supplier_id, Supplier.company_id == company_id).first()
        if order.supplier_id is not None else None
    )
    location = (
        db.query(Location).filter(Location.id == order.location_id, Location.company_id == company_id).first()
        if order.location_id is not None else None
    )

    if not _linked(product, source):
        raise ValueError("The product does not come from this integration; sync products from it first.")

    if not _linked(supplier, source):
        raise ValueError("The purchase order needs a supplier that comes from this integration; sync suppliers first.")

    outbound = OutboundPurchaseOrder(
        id=order.id, company_id=company_id, product_code=product.product_code, quantity=order.quantity,
        order_date=order.order_date, expected_date=order.expected_date, supplier_external_id=supplier.external_id,
        location_code=location.code if location is not None else None, unit_cost=order.unit_cost, currency=order.currency,
        product_external_id=product.external_id,
        location_external_id=location.external_id if _linked(location, source) else None,
    )

    try:
        connector = integrations.build_connector(integration)
    except integrations.CredentialsUnreadable as exc:
        raise ValueError(str(exc)) from None

    try:
        external_id = connector.push_purchase_order(outbound)
    except ConnectorError as exc:
        db.rollback()
        raise ConnectorError(integrations.redact(str(exc) or "The ERP refused the purchase order.", connector.credentials)[:300]) from None

    order.source, order.external_id = source, str(external_id)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.error("Integration %s: purchase order %s was created in the ERP but could not be linked", integration.id, order.id)
        raise ConflictError("The ERP record already belongs to another purchase order.") from None

    logger.info("Integration %s: purchase order %s sent to the ERP", integration.id, purchase_order_id)
    return {"integration_id": integration.id, "purchase_order_id": purchase_order_id, "external_id": str(external_id)}
