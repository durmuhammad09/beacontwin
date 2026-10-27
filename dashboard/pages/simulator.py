"""
Scenario simulator (digital twin what-if).
"""

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import (
    location_id,
    create_figure,
    format_number,
    page_header,
    product_picker,
    risk_label,
    show_chart,
)


SCENARIOS = {
    "Supplier delay": ("supplier_delay", "Orders placed during the disruption take longer to arrive."),
    "Transport delay": ("transport_delay", "Every shipment due during the disruption arrives late, including open orders."),
    "Supplier failure": ("supplier_failure", "No new orders can be placed, and open orders due in the window are lost."),
    "Demand spike": ("demand_spike", "Demand is multiplied during the disruption window."),
    "Baseline (no disruption)": ("baseline", "Normal operation, for comparison."),
}


def render_simulator():
    page_header(
        "Scenario Simulator",
        "Day-by-day inventory projection with your reorder policy, open purchase orders, "
        "and Monte Carlo uncertainty from demand variability and supplier reliability.",
    )

    product_id = product_picker(key="sim_product")

    if product_id is None:
        return

    c1, c2, c3 = st.columns(3)

    with c1:
        label = st.selectbox("Scenario", list(SCENARIOS.keys()))
        scenario, description = SCENARIOS[label]
        st.caption(description)

    with c2:
        disruption_days = st.number_input(
            "Disruption length (days, 0 = whole horizon)",
            min_value=0,
            max_value=365,
            value=7,
            disabled=scenario == "baseline",
        )
        horizon = st.number_input("Horizon (days)", min_value=7, max_value=365, value=45)

    with c3:
        multiplier = st.number_input(
            "Demand multiplier",
            min_value=0.1,
            max_value=10.0,
            value=1.5,
            step=0.1,
            disabled=scenario != "demand_spike",
        )
        runs = st.select_slider("Monte Carlo runs", options=[0, 100, 200, 500, 1000], value=200)

    replenish = st.checkbox("Apply reorder policy during the simulation", value=True)

    if not st.button("Run simulation", type="primary", width="stretch"):
        return

    with st.spinner("Simulating..."):
        try:
            result = api.post(
                "/simulate-scenario",
                {
                    "product_id": product_id,
                    "scenario_type": scenario,
                    "disruption_days": int(disruption_days),
                    "demand_multiplier": float(multiplier) if scenario == "demand_spike" else 1.0,
                    "horizon_days": int(horizon),
                    "monte_carlo_runs": int(runs),
                    "replenish": replenish, "location_id": location_id(),
                },
            )
        except api.ApiError as exc:
            api.show_error(exc)
            return

    # ------------------------------------------------------------
    # Headline
    # ------------------------------------------------------------

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Risk", risk_label(result["risk"]))
    m2.metric("First stockout", f"Day {result['stockout_day']}" if result["stockout_day"] else "None")
    m3.metric(
        "Fill rate",
        f"{result['fill_rate']:.1%}",
        delta=f"{result['impact']['fill_rate_change']:+.1%} vs baseline",
        delta_color="normal",
    )
    m4.metric(
        "Stockout probability",
        f"{result['stockout_probability']:.0%}" if result["stockout_probability"] is not None else "—",
    )
    m5.metric("Lost revenue vs baseline", format_number(result["impact"]["lost_revenue"]))

    st.caption(
        f"{result['product_name']} · supplier {result['supplier_name'] or 'none'} · "
        f"lead time {result['lead_time'] if result['lead_time'] is not None else '—'} d · "
        f"reliability {result['reliability']:.0%} · demand from {result['demand_source'].replace('_', ' ')} · "
        f"reorder point {format_number(result['reorder_point'])}"
    )

    if not result["replenishment_enabled"]:
        st.warning("No reorder policy applied (disabled, or the product has no supplier).")

    # ------------------------------------------------------------
    # Chart
    # ------------------------------------------------------------

    daily = pd.DataFrame(result["daily"])
    fig = create_figure("Projected inventory", height=460)

    if result.get("bands"):
        bands = pd.DataFrame(result["bands"])
        fig.add_scatter(x=bands["day"], y=bands["p90"], mode="lines", line={"width": 0}, showlegend=False, hoverinfo="skip")
        fig.add_scatter(
            x=bands["day"],
            y=bands["p10"],
            mode="lines",
            line={"width": 0},
            fill="tonexty",
            fillcolor="rgba(56,189,248,0.15)",
            name="P10–P90 range",
        )

    fig.add_scatter(
        x=daily["day"],
        y=daily["inventory"],
        mode="lines+markers",
        name="Expected inventory",
        line={"width": 3, "color": "#38bdf8"},
        marker={"size": 4},
    )

    received = daily[daily["received"] > 0]

    if not received.empty:
        fig.add_bar(x=received["day"], y=received["received"], name="Deliveries", marker={"color": "#22c55e"}, opacity=0.5)

    lost = daily[daily["lost_sales"] > 0]

    if not lost.empty:
        fig.add_bar(x=lost["day"], y=lost["lost_sales"], name="Lost sales", marker={"color": "#ef4444"}, opacity=0.7)

    if result.get("reorder_point"):
        fig.add_hline(
            y=result["reorder_point"],
            line_dash="dot",
            line_color="#f59e0b",
            annotation_text="Reorder point",
            annotation_position="top left",
        )

    if scenario != "baseline":
        end = disruption_days if disruption_days > 0 else horizon
        fig.add_vrect(x0=0.5, x1=end + 0.5, fillcolor="rgba(239,68,68,0.06)", line_width=0, annotation_text="Disruption")

    fig.update_xaxes(title="Day")
    fig.update_yaxes(title="Units")
    show_chart(fig)

    b = result["baseline_comparison"]
    st.caption(
        f"Baseline (no disruption): first stockout {'day ' + str(b['stockout_day']) if b['stockout_day'] else 'none'}, "
        f"fill rate {b['fill_rate']:.1%}, lost units {format_number(b['lost_sales'])}. "
        f"This scenario: lost units {format_number(result['lost_sales'])}."
    )

    with st.expander("Daily detail"):
        st.dataframe(
            daily.rename(
                columns={
                    "day": "Day",
                    "demand": "Demand",
                    "received": "Received",
                    "ordered": "Ordered",
                    "inventory": "End Inventory",
                    "lost_sales": "Lost Sales",
                }
            ),
            width="stretch",
            hide_index=True,
        )
