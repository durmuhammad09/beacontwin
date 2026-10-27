import streamlit as st

from dashboard import api
from dashboard.config import APP_NAME, APP_VERSION


NAVIGATION_ITEMS = [
    "Overview",
    "Executive ROI",  # 3.8: stockouts avoided, revenue protected, working capital freed, monthly PDF
    "Alerts",
    "Inventory Risk",
    "Supplier Risk",
    "Replenishment",
    "Purchasing",  # 3.9: PO workflow, approvals, supplier portal contacts
    "Expiry Risk",
    "Bill of Materials",
    "Demand Forecast",
    "Forecast Accuracy",
    "Scenario Simulator",
    "Scenarios",  # 3.10: saved what-ifs, background runs, compare up to four, share, export
    "Supply Network",  # 3.4: map of suppliers and locations, disruption mode
    "External Signals",  # 3.5: weather, disaster and supplier news events, risk score explanations
    "Landed Cost & Tariffs",  # 3.6: duty rates, landed cost breakdown, tariff what-if
    "ESG & Emissions",  # 3.7: Scope 3 emissions estimate, hotspots, switch-supplier trade-off
    "Alternative Suppliers",
    "AI Analyst",
    "Data Management",
    "Integrations",
    "Administration",
    "Security",  # 3.1: MFA (every user); SSO / SCIM administration (owners)
]

# Shown to owners only (billing is OWNER-only in the API too).
OWNER_NAVIGATION_ITEMS = ["Billing", "Privacy"]  # 3.2: Privacy (export, retention, account deletion)


NETWORK = "All locations (network)"


def _location_filter() -> None:
    """
    Global location filter. Pages read st.session_state.location_id
    (None = whole network) through dashboard.components.location_params().
    """

    try:
        locations = api.get("/locations")
    except api.ApiError:
        locations = []

    options = {NETWORK: None}

    for loc in locations:
        label = f"{loc['code']} — {loc['name']}" + ("" if loc["is_active"] else " (inactive)")
        options[label] = loc["id"]

    current = st.session_state.get("location_id")
    labels = list(options)
    index = next((i for i, label in enumerate(labels) if options[label] == current), 0)

    choice = st.selectbox("Location", labels, index=index, key="location_filter")
    st.session_state.location_id = options[choice]
    st.session_state.location_label = choice if options[choice] is not None else None


def render_sidebar() -> str:
    with st.sidebar:
        st.markdown(
            """
            <div class="sc-brand">
                <div class="sc-brand-title">Supply Chain</div>
                <div class="sc-brand-subtitle">Digital Twin Control Tower</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        st.markdown('<div class="sc-nav-title">NAVIGATION</div>', unsafe_allow_html=True)

        items = NAVIGATION_ITEMS + (OWNER_NAVIGATION_ITEMS if api.is_owner() else [])

        if st.session_state.get("selected_navigation") not in items:
            st.session_state.selected_navigation = "Overview"

        navigation = st.radio(
            "Navigation",
            items,
            key="selected_navigation",
            label_visibility="collapsed",
        )

        st.markdown('<div class="sc-bottom-space"></div>', unsafe_allow_html=True)

        _location_filter()

        if st.button("Refresh Data", width="stretch"):
            api.clear_cache()
            st.rerun()

        user = api.current_user()

        st.caption(f"Signed in as **{user.get('email', '')}** · {user.get('role', '').title()}")

        if st.button("Sign out", width="stretch"):
            api.logout()
            st.rerun()

        st.markdown(
            f"""
            <div class="sc-footer">
                <span>{APP_NAME}</span>
                <span>{APP_VERSION}</span>
            </div>
            """,
            unsafe_allow_html=True,
        )

    return navigation
