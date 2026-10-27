"""
Purchasing page (3.9): purchase orders through their workflow (draft, approval, send, supplier confirmation,
receipts), the approval queue, drafts from replenishment recommendations, the PO PDF, the order history,
approval rules (owner) and supplier portal contacts (admin). The API enforces every rule; buttons are only
shown to the roles that may use them.
"""

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import page_header


STATUSES = ["ALL", "DRAFT", "PENDING_APPROVAL", "APPROVED", "SENT", "CONFIRMED", "PARTIALLY_RECEIVED", "RECEIVED", "CANCELLED"]
COLUMNS = ["id", "product", "supplier", "status", "quantity", "quantity_received", "unit_cost", "currency",
           "order_date", "expected_date", "confirmed_date", "supplier_eta", "arrival_date"]


def _role() -> str:
    return api.current_user().get("role", "VIEWER")


def _act(path: str, body: dict = None, success: str = "Done.") -> None:
    try:
        result = api.post(path, body or {})
        warnings = result.get("warnings") if isinstance(result, dict) else None

        for warning in warnings or []:
            st.warning(warning)

        st.success(success)
        api.clear_cache()
        st.rerun()
    except api.ApiError as exc:
        api.show_error(exc)


def _names() -> tuple:
    products = {p["id"]: f"{p['product_code']} {p['name']}" for p in api.get("/products") or []}
    suppliers = {s["id"]: s["name"] for s in api.get("/suppliers") or []}
    return products, suppliers


def _orders_tab(purchaser: bool, approver: bool) -> None:
    products, suppliers = _names()
    status = st.selectbox("Status", STATUSES, index=0)
    orders = api.get("/purchase-orders", {"status": status} if status != "ALL" else None) or []

    if purchaser and st.button("Create drafts from replenishment recommendations"):
        try:
            result = api.post("/purchase-orders/from-recommendations", {})
            st.success(f"{len(result['created'])} draft(s) created, {len(result['skipped'])} skipped.")
            api.clear_cache()
        except api.ApiError as exc:
            api.show_error(exc)

    if not orders:
        st.info("No purchase orders.")
        return

    df = pd.DataFrame(orders)
    df["product"] = df["product_id"].map(products)
    df["supplier"] = df["supplier_id"].map(suppliers)
    st.dataframe(df[[c for c in COLUMNS if c in df.columns]], width="stretch", hide_index=True)

    choices = {f"PO #{o['id']} - {products.get(o['product_id'], o['product_id'])} ({o['status']})": o for o in orders}
    order = choices[st.selectbox("Order", list(choices))]
    oid, state = order["id"], order["status"]
    note = st.text_input("Note (optional)", key="po_note")
    body = {"note": note} if note else {}
    cols = st.columns(4)

    if purchaser and state == "DRAFT" and cols[0].button("Submit for approval"):
        _act(f"/purchase-orders/{oid}/submit", body, "Submitted.")

    if approver and state == "PENDING_APPROVAL":
        if cols[0].button("Approve", type="primary"):
            _act(f"/purchase-orders/{oid}/approve", body, "Approved.")

        if cols[1].button("Reject (back to draft)"):
            _act(f"/purchase-orders/{oid}/reject", body, "Rejected.")

    if purchaser and state == "APPROVED" and cols[0].button("Send to supplier (PDF by email)", type="primary"):
        _act(f"/purchase-orders/{oid}/send", body, "Sent.")

    if purchaser and order.get("proposed_at"):
        st.info(f"Supplier proposal: date {order.get('proposed_date') or '-'}, quantity {order.get('proposed_quantity') or '-'}"
                f" - {order.get('proposal_note') or ''}")

        if cols[1].button("Accept proposal"):
            _act(f"/purchase-orders/{oid}/proposal/accept", body, "Proposal accepted.")

        if cols[2].button("Reject proposal"):
            _act(f"/purchase-orders/{oid}/proposal/reject", body, "Proposal rejected.")

    if purchaser and state in ("SENT", "CONFIRMED", "PARTIALLY_RECEIVED"):
        with st.form(f"receive_{oid}"):
            open_qty = float(order["quantity"]) - float(order.get("quantity_received") or 0)
            quantity = st.number_input("Quantity received", min_value=0.0001, max_value=max(open_qty, 0.0001), value=max(open_qty, 0.0001))
            lot = st.text_input("Lot (lot-tracked products)")

            if st.form_submit_button("Receive"):
                _act(f"/purchase-orders/{oid}/receive", {"quantity": quantity, **({"lot_code": lot} if lot.strip() else {}), **body}, "Received.")

    if purchaser and state == "PARTIALLY_RECEIVED" and cols[3].button("Close short"):
        _act(f"/purchase-orders/{oid}/close", body, "Closed.")

    if purchaser and state in ("DRAFT", "PENDING_APPROVAL", "APPROVED", "SENT", "CONFIRMED") and cols[3].button("Cancel order"):
        _act(f"/purchase-orders/{oid}/cancel", body, "Cancelled.")

    try:
        st.download_button("Download PDF", api.get_bytes(f"/purchase-orders/{oid}/pdf"), file_name=f"purchase-order-{oid}.pdf",
                           mime="application/pdf")
    except api.ApiError as exc:
        api.show_error(exc)

    with st.expander("History"):
        events = api.get(f"/purchase-orders/{oid}/events", cached=False) or []

        for e in events:
            who = "supplier" if e["actor_type"] == "SUPPLIER" else e["actor_type"].lower()
            st.markdown(f"**{e['created_at'][:16]}** - {e['action']}: {e['from_status'] or 'new'} -> {e['to_status']} ({who})"
                        + (f" - {e['note']}" if e.get("note") else ""))


def _rules_tab() -> None:
    rules = api.get("/purchase-orders/approval-rules") or []
    settings = api.get("/purchase-orders/approval-settings") or {}
    st.dataframe(pd.DataFrame(rules) if rules else pd.DataFrame(columns=["min_amount", "required_role", "is_active"]),
                 width="stretch", hide_index=True)
    st.caption(f"Segregation of duties (the creator cannot approve): {'on' if settings.get('segregation_of_duties', True) else 'off'}")

    if not api.is_owner():
        st.info("Only the account owner changes approval rules.")
        return

    with st.form("new_rule", clear_on_submit=True):
        amount = st.number_input("Orders from this value (base currency)", min_value=0.0, value=10000.0)
        role = st.selectbox("Need approval by", ["ADMIN", "OWNER"])

        if st.form_submit_button("Add rule"):
            _act("/purchase-orders/approval-rules", {"min_amount": amount, "required_role": role}, "Rule added.")

    toggle = st.toggle("Segregation of duties", value=settings.get("segregation_of_duties", True))

    if toggle != settings.get("segregation_of_duties", True):
        api.put("/purchase-orders/approval-settings", {"segregation_of_duties": toggle})
        api.clear_cache()
        st.rerun()


def _contacts_tab() -> None:
    if not api.is_admin():
        st.info("Supplier portal contacts are managed by admins.")
        return

    contacts = api.get("/supplier-contacts", cached=False) or []
    suppliers = {s["name"]: s["id"] for s in api.get("/suppliers") or []}

    if contacts:
        st.dataframe(pd.DataFrame(contacts)[["id", "supplier_id", "email", "name", "is_active", "accepted_at", "last_login_at"]],
                     width="stretch", hide_index=True)

    with st.form("invite_contact", clear_on_submit=True):
        supplier = st.selectbox("Supplier", list(suppliers)) if suppliers else None
        email = st.text_input("Email")
        name = st.text_input("Name (optional)")

        if st.form_submit_button("Invite to the supplier portal") and supplier:
            try:
                result = api.post("/supplier-contacts", {"supplier_id": suppliers[supplier], "email": email, "name": name or None})
                (st.success("Invitation sent.") if result["email_sent"] else st.warning(result["warning"]))
                api.clear_cache()
            except api.ApiError as exc:
                api.show_error(exc)

    if contacts:
        choices = {f"{c['email']} (#{c['id']})": c for c in contacts}
        contact = choices[st.selectbox("Contact", list(choices))]
        c1, c2, c3 = st.columns(3)

        if c1.button("Resend invitation"):
            _act(f"/supplier-contacts/{contact['id']}/resend", {}, "Invitation sent again.")

        if contact["is_active"] and c2.button("Deactivate (ends sessions now)"):
            _act(f"/supplier-contacts/{contact['id']}/deactivate", {}, "Deactivated.")

        if c3.button("Erase contact"):
            try:
                api.delete(f"/supplier-contacts/{contact['id']}")
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)


def render_purchasing() -> None:
    page_header("Purchasing", "Purchase order workflow, approvals and supplier collaboration.", location_aware=False)
    role = _role()
    purchaser, approver = role in ("OWNER", "ADMIN", "BUYER"), role in ("OWNER", "ADMIN")
    orders, queue, rules, contacts = st.tabs(["Purchase orders", "Approval queue", "Approval rules", "Supplier contacts"])

    with orders:
        _orders_tab(purchaser, approver)

    with queue:
        pending = api.get("/purchase-orders", {"status": "PENDING_APPROVAL"}) or []
        st.dataframe(pd.DataFrame(pending), width="stretch", hide_index=True) if pending else st.info("Nothing waits for approval.")

    with rules:
        _rules_tab()

    with contacts:
        _contacts_tab()
