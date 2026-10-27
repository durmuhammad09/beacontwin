"""
Expiry risk page: lots that will expire before they are used, and the lots on hand.
"""

import pandas as pd
import streamlit as st

from dashboard.components import create_figure, load, location_params, page_header, show_chart


def render_expiry_risk():
    page_header(
        "Expiry Risk",
        "Stock of lot-tracked products that will expire before it is used, if demand takes the "
        "earliest-expiring lot first (FEFO), plus lots already expired.",
    )

    days = st.select_slider("Look ahead", options=[7, 14, 30, 60, 90, 180, 365], value=30, format_func=lambda d: f"{d} days")
    report = load("/expiry-risk", {**location_params(), "days": days})

    if report is None:
        return

    s, base = report["summary"], report["base_currency"] or ""

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Lots at risk", s["lots_at_risk"])
    c2.metric("Units at risk", f"{s['quantity_at_risk']:,.0f}")
    c3.metric(
        f"Value at risk ({base})", f"{s['value_at_risk']:,.0f}",
        help="At unit cost." + ("" if s["value_complete"] else " Some products have no cost recorded."),
    )
    c4.metric("Already expired", f"{s['expired_lots']} lot(s)", help=f"{s['expired_quantity']:,.0f} units to write off.")

    rows = report["lots"]

    if not rows:
        st.success(f"No lot is expected to expire unused in the next {days} days.")
    else:
        df = pd.DataFrame(rows)
        df["expiry_date"] = pd.to_datetime(df["expiry_date"])

        fig = create_figure("Units at risk by expiry date", height=320)
        for status, color in (("EXPIRED", "#e5484d"), ("AT_RISK", "#f5a524")):
            part = df[df["status"] == status]

            if not part.empty:
                fig.add_bar(
                    x=part["expiry_date"], y=part["at_risk_quantity"], name=status.replace("_", " ").title(),
                    marker={"color": color}, customdata=part[["product_code", "lot_code", "location_code"]],
                    hovertemplate="%{customdata[0]} lot %{customdata[1]} at %{customdata[2]}<br>%{y:,.0f} units<extra></extra>",
                )
        fig.update_layout(barmode="stack")
        show_chart(fig)

        st.dataframe(
            df[[
                "status", "expiry_date", "days_to_expiry", "product_code", "product_name", "location_code", "lot_code",
                "on_hand", "expected_use", "at_risk_quantity", "at_risk_value", "daily_demand",
            ]].rename(columns={
                "status": "Status", "expiry_date": "Expires", "days_to_expiry": "Days", "product_code": "Code",
                "product_name": "Product", "location_code": "Location", "lot_code": "Lot", "on_hand": "On Hand",
                "expected_use": "Used Before Expiry", "at_risk_quantity": "At Risk", "at_risk_value": f"Value ({base})",
                "daily_demand": "Daily Demand",
            }),
            width="stretch", hide_index=True,
            column_config={"Expires": st.column_config.DateColumn(format="YYYY-MM-DD")},
        )
        st.caption(
            "Write off expired lots with an ADJUSTMENT, reason EXPIRY and the lot code (Data Management → "
            "Stock Movements). Move or promote lots at risk before they expire."
        )

    st.markdown("### Lots on hand")
    lots = load("/lots", {**location_params(), "limit": 1000})

    if not lots:
        st.info("No lot-tracked stock yet. Switch on lot tracking for a product in Data Management → Products.")
        return

    table = pd.DataFrame([
        {**{k: lot[k] for k in ("product_code", "lot_code", "expiry_date", "status", "days_to_expiry", "on_hand")},
         "locations": ", ".join(f"{b['location_code']} {float(b['on_hand']):,.0f}" for b in lot["balances"])}
        for lot in lots
    ])
    st.dataframe(
        table.rename(columns={
            "product_code": "Code", "lot_code": "Lot", "expiry_date": "Expires", "status": "Status",
            "days_to_expiry": "Days", "on_hand": "On Hand", "locations": "By Location",
        }),
        width="stretch", hide_index=True,
    )
