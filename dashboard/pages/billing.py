"""
Billing (owners only): plan, status, trial end, usage against the plan's
limits, and Upgrade / Manage buttons that open the payment provider's
hosted pages in a new tab. Card details never pass through this app.
"""

from datetime import datetime

import streamlit as st

from dashboard import api
from dashboard.components import format_number, load, page_header


STATUS_LABELS = {
    "trialing": "🟢 Trial",
    "active": "🟢 Active",
    "past_due": "🟡 Payment due",
    "paused": "🔴 Paused",
    "canceled": "🟡 Canceled",
    "expired": "🔴 Expired",
}

USAGE_ROWS = [
    ("Products", "products", "max_products"),
    ("Locations", "locations", "max_locations"),
    ("Active users", "users", "max_users"),
    ("AI analyst questions this month", "ai_queries", "ai_queries_per_month"),
]


def _date(value) -> str:
    if not value:
        return "—"

    try:
        return datetime.fromisoformat(str(value)).strftime("%d %b %Y")
    except ValueError:
        return str(value)


def _usage(overview: dict) -> None:
    st.markdown("#### Usage")
    limits = overview["plan"]["limits"]
    usage = overview["usage"]

    for label, used_key, limit_key in USAGE_ROWS:
        used = usage.get(used_key, 0)
        limit = limits.get(limit_key)

        if limit is None:
            st.caption(f"{label}: **{format_number(used)}** (unlimited)")
            continue

        st.caption(f"{label}: **{format_number(used)} of {format_number(limit)}**")
        st.progress(min(used / limit, 1.0) if limit else 1.0)

    st.caption(f"API calls this month ({usage.get('period')}): {format_number(usage.get('api_calls', 0))}")


def _upgrade(overview: dict) -> None:
    plans = [p for p in overview["plans"] if p.get("purchasable")]

    if not plans:
        st.info("No plan can be bought online yet. Please contact us.")
        return

    st.markdown("#### Change plan")
    columns = st.columns(len(plans))

    for column, plan in zip(columns, plans, strict=True):
        with column:
            limits = plan["limits"]
            st.markdown(f"**{plan['name']}**")

            for label, _, key in USAGE_ROWS:
                value = limits.get(key)
                st.caption(f"{label}: {'unlimited' if value is None else format_number(value)}")

            current = plan["code"] == overview["plan"]["code"] and overview["status"] in ("active", "past_due")

            if st.button("Current plan" if current else f"Choose {plan['name']}", key=f"plan_{plan['code']}",
                         disabled=current, width="stretch"):
                try:
                    result = api.post("/billing/checkout", {"plan_code": plan["code"]})
                except api.ApiError as exc:
                    api.show_error(exc)
                    continue

                if result.get("url"):
                    st.session_state["billing_link"] = result["url"]
                else:
                    st.success("Plan change requested. It shows here once the provider confirms it.")


def render_billing():
    page_header("Billing", "Your plan, usage and payment details.", location_aware=False)

    if not api.is_owner():
        st.info("Only the account owner can see and change billing.")
        return

    overview = load("/billing")

    if overview is None:
        return

    if not overview["enabled"]:
        st.info("Billing is not enabled on this installation: there are no plan limits.")
        return

    if overview["read_only"]:
        st.error(
            "Your subscription has ended, so this workspace is read-only. Your data is safe. "
            "Choose a plan below to make changes again."
        )

    c1, c2, c3 = st.columns(3)
    c1.metric("Plan", overview["plan"]["name"])
    c2.metric("Status", STATUS_LABELS.get(overview["status"], overview["status"]))

    if overview["status"] == "trialing" and overview.get("trial_ends_at"):
        c3.metric("Trial ends", _date(overview["trial_ends_at"]))
    else:
        c3.metric("Current period ends", _date(overview.get("current_period_end")))

    _usage(overview)
    _upgrade(overview)

    link = st.session_state.pop("billing_link", None)

    if link:
        st.link_button("Open secure checkout", link, type="primary")

    if overview.get("has_billing_account"):
        st.markdown("#### Payment details and invoices")

        if st.button("Manage billing"):
            try:
                portal = api.get("/billing/portal", cached=False)
                st.link_button("Open billing portal", portal["url"], type="primary")
            except api.ApiError as exc:
                api.show_error(exc)
