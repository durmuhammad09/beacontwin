"""
Executive overview.
"""

import pandas as pd
import streamlit as st

from dashboard.components import (
    format_number,
    load,
    location_params,
    page_header,
    risk_bar_chart,
    risk_label,
    with_risk_labels,
)


def _by_location(bi: dict) -> None:
    sites = pd.DataFrame(bi.get("by_location") or [])

    if sites.empty or len(sites) < 2:
        return

    st.markdown("### By Location")

    sites["location_code"] = sites.apply(
        lambda r: f"{r['location_code']} ★" if r["is_default"] else r["location_code"], axis=1
    )

    st.dataframe(
        sites[
            ["location_code", "location_name", "type", "city", "country", "products", "on_hand_units",
             "stock_value", "stockout_high", "coverage_high", "reorder_now"]
        ].rename(
            columns={
                "location_code": "Code",
                "location_name": "Location",
                "type": "Type",
                "city": "City",
                "country": "Country",
                "products": "Products",
                "on_hand_units": "Units",
                "stock_value": "Stock Value",
                "stockout_high": "Stockout HIGH",
                "coverage_high": "Low Coverage",
                "reorder_now": "Reorder Now",
            }
        ),
        width="stretch",
        hide_index=True,
    )
    st.caption("★ default location. Pick a location in the sidebar to see its own view.")


def render_overview():
    page_header(
        "Executive Overview",
        "Inventory, supplier and replenishment position.",
    )

    bi = load("/business-intelligence", location_params())

    if not bi:
        return

    kpis = bi["kpis"]

    if kpis["products"] == 0:
        st.info("No products yet. Add suppliers and products in **Data Management** to get started.")
        return

    # ------------------------------------------------------------
    # KPIs
    # ------------------------------------------------------------

    base = kpis.get("base_currency", "")
    estimated = kpis.get("products_valued_at_price", 0) + kpis.get("open_orders_cost_estimated", 0)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Overall Risk", risk_label(bi["overall_risk"]))
    c2.metric("Products", format_number(kpis["products"]))
    c3.metric(
        f"Stock Value at Cost ({base})",
        format_number(kpis["total_inventory_value"]),
        help=f"At selling price: {format_number(kpis.get('total_inventory_value_at_price'))} {base}.",
    )
    c4.metric(
        f"Working Capital ({base})",
        format_number(kpis.get("working_capital")),
        help=(
            f"Stock at cost plus open purchase orders ({format_number(kpis.get('open_order_value'))} {base}), "
            "each order at the exchange rate on its order date."
            + (f" {estimated} item(s) have no recorded cost and are estimated." if estimated else "")
        ),
    )

    c5, c6, c7, c8 = st.columns(4)
    coverage = (
        kpis["total_inventory_units"] / kpis["total_daily_demand"]
        if kpis["total_daily_demand"]
        else None
    )
    c5.metric("Suppliers", format_number(kpis["suppliers"]))
    c6.metric("Avg. Coverage", f"{coverage:.1f} days" if coverage is not None else "—")
    c7.metric("Reorder Now", format_number(kpis["reorder_now"]))
    c8.metric("Open Purchase Orders", format_number(kpis["open_purchase_orders"]))

    if bi["scope"] == "network" and kpis.get("locations", 1) > 1:
        c9, c10, _, _ = st.columns(4)
        c9.metric("Locations", format_number(kpis["locations"]))
        c10.metric(
            "Short at a Location",
            format_number(kpis["imbalanced_products"]),
            help="Products with enough stock network-wide but HIGH risk at some location.",
        )

    st.info(bi["summary"])
    _by_location(bi)

    # ------------------------------------------------------------
    # Recommendations
    # ------------------------------------------------------------

    st.markdown("### Recommended Actions")

    for recommendation in bi["recommendations"]:
        st.markdown(f"- {recommendation}")

    st.divider()

    # ------------------------------------------------------------
    # Distributions
    # ------------------------------------------------------------

    d1, d2, d3 = st.columns(3)

    with d1:
        risk_bar_chart(bi["distributions"]["inventory_risk"], "Inventory Coverage Risk")

    with d2:
        risk_bar_chart(bi["distributions"]["stockout_risk"], "Stockout Before Replenishment")

    with d3:
        risk_bar_chart(bi["distributions"]["supplier_risk"], "Supplier Risk")

    # ------------------------------------------------------------
    # Top risks
    # ------------------------------------------------------------

    st.markdown("### Most Urgent Products")

    top = pd.DataFrame(bi["top_risks"])

    if top.empty:
        st.success("No products at risk.")
    else:
        top = with_risk_labels(top, "overall_risk")
        st.dataframe(
            top[
                [
                    "product_code",
                    "product_name",
                    "inventory",
                    "daily_demand",
                    "coverage_days",
                    "supplier_name",
                    "lead_time",
                    "overall_risk",
                    "stockout_reason",
                ]
            ].rename(
                columns={
                    "product_code": "Code",
                    "product_name": "Product",
                    "inventory": "Inventory",
                    "daily_demand": "Daily Demand",
                    "coverage_days": "Coverage (days)",
                    "supplier_name": "Supplier",
                    "lead_time": "Lead Time",
                    "overall_risk": "Risk",
                    "stockout_reason": "Why",
                }
            ),
            width="stretch",
            hide_index=True,
        )

    if bi["high_risk_suppliers"]:
        st.markdown("### High-Risk Suppliers")

        suppliers = pd.DataFrame(bi["high_risk_suppliers"])
        st.dataframe(
            suppliers[["supplier_name", "location", "lead_time", "reliability", "products_supplied", "reason"]].rename(
                columns={
                    "supplier_name": "Supplier",
                    "location": "Location",
                    "lead_time": "Lead Time",
                    "reliability": "Reliability",
                    "products_supplied": "Products",
                    "reason": "Why",
                }
            ),
            width="stretch",
            hide_index=True,
            column_config={"Reliability": st.column_config.ProgressColumn(min_value=0, max_value=1, format="percent")},
        )
