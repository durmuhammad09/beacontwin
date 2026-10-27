"""
Supply Chain Digital Twin — Streamlit dashboard.

Run:
    streamlit run streamlit_app.py
"""

import streamlit as st

from dashboard import api
from dashboard.auth import render_login
from dashboard.config import APP_VERSION
from dashboard.pages.administration import render_administration
from dashboard.pages.alerts import render_alerts
from dashboard.pages.ai_analyst import render_ai_analyst
from dashboard.pages.alternative_suppliers import render_alternative_suppliers
from dashboard.pages.bill_of_materials import render_bill_of_materials
from dashboard.pages.billing import render_billing
from dashboard.pages.data_management import render_data_management
from dashboard.pages.expiry_risk import render_expiry_risk
from dashboard.pages.forecast import render_forecast
from dashboard.pages.forecast_accuracy import render_forecast_accuracy
from dashboard.pages.integrations import render_integrations
from dashboard.pages.inventory_risk import render_inventory_risk
from dashboard.pages.esg import render_esg
from dashboard.pages.roi import render_roi
from dashboard.pages.landed_cost import render_landed_cost
from dashboard.pages.external_signals import render_external_signals
from dashboard.pages.network_map import render_network_map
from dashboard.pages.overview import render_overview
from dashboard.pages.privacy import render_privacy
from dashboard.pages.purchasing import render_purchasing
from dashboard.pages.replenishment import render_replenishment
from dashboard.pages.scenarios import render_scenarios
from dashboard.pages.security import render_security
from dashboard.pages.simulator import render_simulator
from dashboard.pages.supplier_risk import render_supplier_risk
from dashboard.sidebar import render_sidebar
from dashboard.styles import load_styles


st.set_page_config(
    page_title="Supply Chain Control Tower",
    page_icon="📦",
    layout="wide",
    initial_sidebar_state="expanded",
)

load_styles()


PAGES = {
    "Overview": render_overview,
    "Alerts": render_alerts,
    "Inventory Risk": render_inventory_risk,
    "Supplier Risk": render_supplier_risk,
    "Replenishment": render_replenishment,
    "Purchasing": render_purchasing,  # 3.9: PO workflow, approvals, supplier portal contacts
    "Expiry Risk": render_expiry_risk,
    "Bill of Materials": render_bill_of_materials,
    "Demand Forecast": render_forecast,
    "Forecast Accuracy": render_forecast_accuracy,
    "Scenario Simulator": render_simulator,
    "Scenarios": render_scenarios,  # 3.10: saved what-ifs, background runs, compare, share, export
    "Supply Network": render_network_map,  # 3.4: map, node details, disruption mode
    "External Signals": render_external_signals,  # 3.5: outside events and why scores changed
    "Landed Cost & Tariffs": render_landed_cost,  # 3.6: duty rates, landed cost, tariff what-if
    "Executive ROI": render_roi,  # 3.8: the money value of the platform, per month, traceable
    "ESG & Emissions": render_esg,  # 3.7: Scope 3 emissions estimate, hotspots, switch-supplier trade-off
    "Alternative Suppliers": render_alternative_suppliers,
    "AI Analyst": render_ai_analyst,
    "Data Management": render_data_management,
    "Integrations": render_integrations,
    "Administration": render_administration,
    "Billing": render_billing,
    "Security": render_security,  # 3.1: MFA for everyone, SSO / SCIM for owners
    "Privacy": render_privacy,  # 3.2: owners: export, retention, account deletion
}


if not api.is_logged_in():
    render_login()
    st.stop()

navigation = render_sidebar()

try:
    PAGES[navigation]()
except api.ApiError as exc:
    api.show_error(exc)

    if not api.is_logged_in() and st.button("Sign in again"):
        st.rerun()

st.divider()
st.caption(f"Supply Chain Digital Twin • Control Tower {APP_VERSION} • FastAPI + PostgreSQL")
