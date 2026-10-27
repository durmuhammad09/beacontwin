"""
Supplier risk page.
"""

import pandas as pd
import streamlit as st

from dashboard.components import (
    RISK_COLORS,
    create_figure,
    load,
    page_header,
    risk_counts,
    risk_label,
    show_chart,
    with_risk_labels,
)


def render_supplier_risk():
    page_header(
        "Supplier Risk",
        "Reliability, lead time, and how much of your spend and product range depends on each supplier.",
        location_aware=False,
    )

    if st.session_state.get("location_id") is not None:
        st.caption("Supplier risk is company-wide; the location filter does not apply to this page.")

    rows = load("/supplier-risk")

    if rows is None:
        return

    if not rows:
        st.info("No suppliers yet.")
        return

    df = pd.DataFrame(rows)
    counts = risk_counts(rows)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("High", counts["HIGH"])
    c2.metric("Medium", counts["MEDIUM"])
    c3.metric("Low", counts["LOW"])
    c4.metric(
        "Products on HIGH-risk suppliers",
        int(df.loc[df["risk"] == "HIGH", "products_supplied"].sum()),
    )

    # ------------------------------------------------------------
    # Lead time vs reliability
    # ------------------------------------------------------------

    fig = create_figure("Lead Time vs Reliability (bubble size = products supplied)", height=420)

    for level in ("HIGH", "MEDIUM", "LOW"):
        subset = df[df["risk"] == level]

        if subset.empty:
            continue

        fig.add_scatter(
            x=subset["lead_time"],
            y=subset["reliability"] * 100,
            mode="markers+text",
            name=level,
            text=subset["supplier_name"],
            textposition="top center",
            marker={
                "color": RISK_COLORS[level],
                "size": 10 + (subset["products_supplied"] ** 0.5) * 3,
                "line": {"width": 1, "color": "#0d131d"},
            },
            customdata=subset[["products_supplied"]],
            hovertemplate="%{text}<br>Lead time %{x} d<br>Reliability %{y:.1f}%<br>Products %{customdata[0]}<extra></extra>",
        )

    fig.update_layout(hovermode="closest")
    fig.update_xaxes(title="Lead time (days)")
    fig.update_yaxes(title="Reliability (%)")
    show_chart(fig)

    # ------------------------------------------------------------
    # Table
    # ------------------------------------------------------------

    st.markdown("### Supplier Details")

    order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    view = df.assign(_o=df["risk"].map(order)).sort_values(["_o", "reliability"])
    view = with_risk_labels(view, "risk")

    st.dataframe(
        view[[
            "supplier_name", "location", "lead_time", "reliability", "products_supplied", "products_offered",
            "risk_score", "external_risk_score", "risk", "reason",
        ]].rename(
            columns={
                "supplier_name": "Supplier",
                "location": "Location",
                "lead_time": "Lead Time (days)",
                "reliability": "Reliability",
                "products_supplied": "Preferred For",
                "products_offered": "Offers",
                "risk": "Risk",
                "risk_score": "Score (0-100)",
                "external_risk_score": "External risk",
                "reason": "Why",
            }
        ),
        width="stretch",
        hide_index=True,
        column_config={"Reliability": st.column_config.ProgressColumn(min_value=0, max_value=1, format="percent")},
    )

    explained = view[view["explanation"].notna()]

    if not explained.empty:
        st.markdown("#### Why a score changed")

        for _, row in explained.iterrows():
            st.markdown(f"**{row['supplier_name']}**: {row['explanation']}")

        st.caption("External events (weather, disasters, news) add to the score by the external risk weight. See External Signals.")

    _render_concentration()


def _render_concentration():
    st.markdown("### Concentration")

    data = load("/supplier-concentration")

    if data is None:
        return

    s = data["summary"]
    base = data["base_currency"]

    if not s["sourced_products"]:
        st.info("No product has a supplier yet.")
        return

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Concentration risk", risk_label(s["concentration_risk"]))
    c2.metric(
        "Top supplier share of spend",
        f"{s['top_supplier_spend_share']:.0%}",
        help=f"{s['top_supplier_name']}. HIGH at {data['thresholds']['high_share']:.0%}, "
             f"MEDIUM at {data['thresholds']['medium_share']:.0%} (Administration → Sourcing).",
    )
    c3.metric("Single-sourced products", s["single_source_skus"], help="Products with only one active supplier offer.")
    c4.metric(
        "Spend on single-sourced products",
        f"{s['single_source_spend_share']:.0%}",
        help=f"Concentration index (HHI) {s['hhi']:,.0f} of 10,000; above 2,500 is usually considered concentrated.",
    )

    st.caption(
        f"Estimated annual spend: {s['total_estimated_annual_spend']:,.0f} {base} "
        "(daily demand × 365 × unit cost of the supplier each product is bought from)."
        + (
            f" {s['products_with_estimated_cost']} product(s) have no supplier cost recorded; their spend uses "
            "the product price."
            if s["products_with_estimated_cost"]
            else ""
        )
    )

    shares = pd.DataFrame(data["suppliers"])

    if not shares.empty:
        fig = create_figure("Share of estimated spend and SKUs by supplier", height=max(260, 46 * len(shares)))
        top = shares.sort_values("spend_share")

        fig.add_bar(
            y=top["supplier_name"], x=top["spend_share"] * 100, orientation="h", name="Spend %",
            marker={"color": [RISK_COLORS[r] for r in top["concentration_risk"]]},
            hovertemplate="%{y}<br>%{x:.1f}% of spend<extra></extra>",
        )
        fig.add_bar(
            y=top["supplier_name"], x=top["sku_share"] * 100, orientation="h", name="SKU %",
            marker={"color": "#5b6b82"},
            hovertemplate="%{y}<br>%{x:.1f}% of SKUs<extra></extra>",
        )
        fig.update_layout(barmode="group")
        fig.update_xaxes(title="% of total")
        show_chart(fig)

    single = data["single_source_products"]

    if single:
        st.markdown("#### Single-sourced products (largest spend first)")
        table = pd.DataFrame(single)
        table["cost_estimated"] = table["cost_estimated"].map({True: "price", False: "supplier cost"})
        st.dataframe(
            table[["product_code", "product_name", "supplier_name", "estimated_annual_spend", "cost_estimated"]].rename(
                columns={
                    "product_code": "Code",
                    "product_name": "Product",
                    "supplier_name": "Only Supplier",
                    "estimated_annual_spend": f"Est. Annual Spend ({base})",
                    "cost_estimated": "Spend Based On",
                }
            ),
            width="stretch",
            hide_index=True,
        )
        st.caption("Qualify a second supplier for these in Data Management → Supplier offers.")
