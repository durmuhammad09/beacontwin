"""
Alternative suppliers page: other suppliers that actually offer the
product (Supplier offers), ranked by reliability, speed and landed cost.
"""

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import location_params, page_header, product_picker, risk_label


def _cost(value, currency) -> str:
    return f"{value:,.2f} {currency}" if value is not None else "—"


def render_alternative_suppliers():
    page_header(
        "Alternative Suppliers",
        "Other suppliers with an active offer for a product, ranked by reliability, speed and landed cost.",
    )

    product_id = product_picker(key="alt_product")

    if product_id is None:
        return

    c1, c2 = st.columns(2)

    with c1:
        limit_lead = st.checkbox("Limit lead time")
        max_lead = st.number_input("Max lead time (days)", min_value=0.0, value=7.0, disabled=not limit_lead)

    with c2:
        limit_rel = st.checkbox("Require minimum reliability")
        min_rel = st.slider("Min reliability", 0.0, 1.0, 0.9, 0.01, disabled=not limit_rel)

    payload = {"product_id": product_id, **location_params()}

    if limit_lead:
        payload["max_lead_time"] = max_lead

    if limit_rel:
        payload["min_reliability"] = min_rel

    try:
        result = api.post("/find-alternative-suppliers", payload)
    except api.ApiError as exc:
        api.show_error(exc)
        return

    current = result.get("current_supplier")
    coverage = result.get("coverage_days")
    base = result.get("base_currency", "")

    m1, m2, m3 = st.columns(3)
    m1.metric("Current supplier", current["supplier_name"] if current else "None assigned")
    m2.metric(
        f"Current unit cost ({base})",
        _cost(current.get("unit_cost_base"), base) if current else "—",
        help=current.get("cost_note") if current else None,
    )
    m3.metric("Stock coverage", f"{coverage:.1f} days" if coverage is not None else "No demand")

    if current:
        terms = [f"{current['lead_time']:g}-day lead time", f"{current['reliability']:.0%} reliability"]

        if current.get("moq"):
            terms.append(f"MOQ {current['moq']:g}")

        if current.get("order_multiple"):
            terms.append(f"multiple of {current['order_multiple']:g}")

        st.caption("Current: " + " · ".join(terms) + f" · {risk_label(current['risk'])}")

    options = result["alternative_suppliers"]

    if not options:
        st.warning(result.get("message") or "No other supplier matches these criteria.")

        if api.is_admin():
            st.caption("Add offers in Data Management → Supplier offers, or import them in bulk.")
        return

    df = pd.DataFrame(options)
    df["risk"] = df["risk"].map(risk_label)
    df["arrives_before_stockout"] = df["arrives_before_stockout"].map({True: "✅ Yes", False: "❌ No"})
    df["unit_cost_display"] = [_cost(c, cur) for c, cur in zip(df["unit_cost"], df["currency"], strict=True)]

    columns = {
        "supplier_name": "Supplier",
        "supplier_sku": "Supplier SKU",
        "unit_cost_display": "Unit Cost",
        "effective_unit_cost": f"Landed Unit Cost ({base})",
        "unit_cost_vs_current": f"Δ Cost vs Current ({base})",
        "moq": "MOQ",
        "order_multiple": "Multiple",
        "lead_time": "Lead Time",
        "lead_time_vs_current": "Δ Lead Time vs Current",
        "reliability": "Reliability",
        "risk": "Risk",
        "score": "Score",
        "arrives_before_stockout": "Arrives Before Stockout",
    }

    st.dataframe(
        df[list(columns)].rename(columns=columns),
        width="stretch",
        hide_index=True,
        column_config={
            "Reliability": st.column_config.ProgressColumn(min_value=0, max_value=1, format="percent"),
            "Score": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%.0f"),
        },
    )

    st.caption(
        "Score = 50% reliability + 30% speed + 20% landed cost. Landed unit cost is the cost of the order "
        "you would actually place (after MOQ and order-multiple rounding) divided by the quantity needed, "
        "converted to the base currency with the rates in Administration. Offers without a cost or exchange "
        "rate score 0 on cost."
    )
