"""
Supplier portal (3.9): a minimal Streamlit app for supplier contacts, separate from the company dashboard.

Run:
    streamlit run supplier_portal_app.py --server.port 8502
and set SUPPLIER_PORTAL_URL (API side) to its public address, so invitation links open it (?invite=<token>).
It only talks to /portal/* with a supplier token; it never sees a company user's session.
"""

import os
from datetime import date

import requests
import streamlit as st

API_URL = os.getenv("API_URL", "http://127.0.0.1:8000").rstrip("/")
TIMEOUT = 30


def _call(method: str, path: str, **kwargs):
    headers = {"Authorization": f"Bearer {st.session_state.portal_token}"} if st.session_state.get("portal_token") else {}
    response = requests.request(method, f"{API_URL}{path}", headers=headers, timeout=TIMEOUT, **kwargs)

    if response.status_code == 401 and "portal_token" in st.session_state:
        st.session_state.pop("portal_token")
        st.error("Your session ended. Please sign in again.")
        st.stop()

    if response.status_code >= 400:
        detail = response.json().get("detail") if response.headers.get("content-type", "").startswith("application/json") else None
        raise RuntimeError(detail if isinstance(detail, str) else f"Request failed (HTTP {response.status_code}).")

    return response


def _sign_in(tokens: dict) -> None:
    st.session_state.portal_token = tokens["access_token"]
    st.session_state.portal_contact = tokens["contact"]
    st.rerun()


def _login_page() -> None:
    invite = st.query_params.get("invite")

    if invite:
        st.subheader("Set your password")

        with st.form("accept"):
            password = st.text_input("Password (10+ characters, a letter and a number)", type="password")

            if st.form_submit_button("Set password and sign in"):
                try:
                    _sign_in(_call("POST", "/portal/auth/accept-invite", json={"token": invite, "password": password}).json())
                except RuntimeError as exc:
                    st.error(str(exc))
        return

    with st.form("login"):
        email = st.text_input("Email")
        password = st.text_input("Password", type="password")
        account = st.number_input("Account number (only if asked)", min_value=0, value=0)

        if st.form_submit_button("Sign in"):
            body = {"email": email, "password": password, **({"account_id": int(account)} if account else {})}
            response = requests.post(f"{API_URL}/portal/auth/login", json=body, timeout=TIMEOUT)

            if response.status_code == 409:
                st.info("Your email works for several customers; enter the account number of the one to open:")
                st.table(response.json().get("accounts", []))
            elif response.status_code != 200:
                st.error("Invalid email or password.")
            else:
                _sign_in(response.json())


def _orders_page() -> None:
    contact = st.session_state.portal_contact
    st.caption(f"{contact['supplier_name']} - orders from {contact['company_name']}")

    if st.sidebar.button("Sign out"):
        _call("POST", "/portal/auth/logout")
        st.session_state.clear()
        st.rerun()

    orders = _call("GET", "/portal/purchase-orders").json()

    if not orders:
        st.info("No purchase orders yet.")
        return

    st.dataframe(orders, hide_index=True)
    choices = {f"PO #{o['id']} - {o['product_code']} ({o['status']})": o for o in orders}
    order = choices[st.selectbox("Order", list(choices))]
    oid = order["id"]
    st.download_button("Download PDF", _call("GET", f"/portal/purchase-orders/{oid}/pdf").content,
                       file_name=f"purchase-order-{oid}.pdf", mime="application/pdf")

    if order["status"] not in ("SENT", "CONFIRMED", "PARTIALLY_RECEIVED"):
        return

    confirm, propose, eta = st.tabs(["Confirm", "Propose a change", "Shipment ETA"])

    with confirm:
        day = st.date_input("Delivery date", value=date.fromisoformat(order["confirmed_date"] or order["expected_date"]))

        if order["status"] != "PARTIALLY_RECEIVED" and st.button("Confirm order"):
            _submit(f"/portal/purchase-orders/{oid}/confirm", {"confirmed_date": day.isoformat()})

    with propose:
        new_day = st.date_input("Proposed date", value=date.fromisoformat(order["expected_date"]), key="pd")
        quantity = st.number_input("Proposed quantity", min_value=0.0001, value=float(order["quantity"]))
        note = st.text_input("Reason")

        if order["status"] != "PARTIALLY_RECEIVED" and st.button("Send proposal"):
            _submit(f"/portal/purchase-orders/{oid}/propose",
                    {"proposed_date": new_day.isoformat(), "proposed_quantity": quantity, "note": note})

    with eta:
        when = st.date_input("Estimated arrival", value=date.fromisoformat(order["supplier_eta"] or order["expected_date"]), key="eta")

        if st.button("Update ETA"):
            _submit(f"/portal/purchase-orders/{oid}/eta", {"eta": when.isoformat()})


def _submit(path: str, body: dict) -> None:
    try:
        _call("POST", path, json=body)
        st.success("Saved.")
        st.rerun()
    except RuntimeError as exc:
        st.error(str(exc))


st.set_page_config(page_title="Supplier portal", page_icon=":package:")
st.title("Supplier portal")

if st.session_state.get("portal_token"):
    _orders_page()
else:
    _login_page()
