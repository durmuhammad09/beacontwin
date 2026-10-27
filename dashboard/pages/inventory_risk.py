"""
Inventory risk page.
"""

import pandas as pd
import streamlit as st

from dashboard.components import (
    RISK_ORDER,
    create_figure,
    load,
    location_id,
    location_params,
    page_header,
    risk_bar_chart,
    risk_counts,
    show_chart,
    with_risk_labels,
)


def render_inventory_risk():
    page_header(
        "Inventory Risk",
        "Coverage risk (days of stock) and stockout risk (will stock last until a new order arrives?).",
    )

    rows = load("/inventory-risk", location_params())

    if rows is None:
        return

    if not rows:
        st.info("No products are stocked or sold here yet." if location_id() else "No products yet.")
        return

    df = pd.DataFrame(rows)

    # ------------------------------------------------------------
    # Metrics
    # ------------------------------------------------------------

    stockout = risk_counts(rows, "stockout_risk")
    coverage = risk_counts(rows, "risk")

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Stockout Risk HIGH", stockout["HIGH"])
    c2.metric("Stockout Risk MEDIUM", stockout["MEDIUM"])
    c3.metric("Low Coverage (HIGH)", coverage["HIGH"])
    c4.metric("No Supplier Assigned", stockout["UNKNOWN"])

    left, right = st.columns(2)

    with left:
        risk_bar_chart(stockout, "Stockout Before Replenishment")

    with right:
        covered = df["coverage_days"].dropna()

        fig = create_figure("Coverage Distribution (days, capped at 60)", height=300)
        fig.add_histogram(x=covered.clip(upper=60), nbinsx=30, marker={"color": "#38bdf8"})
        fig.update_layout(hovermode="closest", showlegend=False)
        fig.update_xaxes(title="Days of stock")
        fig.update_yaxes(title="Products")
        show_chart(fig)

    st.divider()

    # ------------------------------------------------------------
    # Filters + table
    # ------------------------------------------------------------

    f1, f2 = st.columns([1, 2])

    with f1:
        selected = st.multiselect(
            "Stockout risk",
            RISK_ORDER,
            default=["HIGH", "MEDIUM"] if stockout["HIGH"] + stockout["MEDIUM"] else [],
        )

    with f2:
        search = st.text_input("Search product or supplier")

    view = df

    if selected:
        view = view[view["stockout_risk"].isin(selected)]

    if search:
        needle = search.lower()
        view = view[
            view["product_name"].str.lower().str.contains(needle, regex=False)
            | view["product_code"].str.lower().str.contains(needle, regex=False)
            | view["supplier_name"].fillna("").str.lower().str.contains(needle, regex=False)
        ]

    order = {level: i for i, level in enumerate(RISK_ORDER)}
    view = view.assign(_o=view["stockout_risk"].map(order)).sort_values(["_o", "coverage_days"])

    st.caption(f"{len(view):,} of {len(df):,} products")

    network_view = location_id() is None

    if network_view:
        view = view.assign(
            short_at=view["locations_at_risk"].map(lambda n: f"⚠ {n}" if n else ""),
        )

    view = with_risk_labels(view, "risk", "stockout_risk")

    columns = {
        "product_code": "Code",
        "product_name": "Product",
        "on_hand": "On Hand",
        "reserved": "Reserved",
        "available": "Available",
        "daily_demand": "Daily Demand",
        "coverage_days": "Coverage (days)",
        "supplier_name": "Supplier",
        "lead_time": "Lead Time",
        "risk": "Coverage Risk",
        "stockout_risk": "Stockout Risk",
        "stockout_reason": "Why",
    }

    if network_view:
        columns["short_at"] = "Locations at Risk"
    else:
        columns["demand_estimated"] = "Demand Estimated"

    st.dataframe(
        view[list(columns)].rename(columns=columns),
        width="stretch",
        hide_index=True,
        height=520,
    )

    if network_view:
        _location_detail(view)


def _location_detail(view: pd.DataFrame) -> None:
    """Per-location rows for products that are short somewhere."""

    rows = []

    for product in view.to_dict(orient="records"):
        for loc in product.get("locations") or []:
            if loc["overall_risk"] in ("HIGH", "MEDIUM"):
                rows.append(
                    {
                        "Code": product["product_code"],
                        "Product": product["product_name"],
                        "Location": loc["location_code"],
                        "Available": loc["available"],
                        "Daily Demand": loc["daily_demand"],
                        "Coverage (days)": loc["coverage_days"],
                        "Stockout Risk": loc["stockout_risk"],
                        "Demand Estimated": loc["demand_estimated"],
                        "Why": loc["stockout_reason"],
                    }
                )

    if not rows:
        return

    with st.expander(f"Location detail — {len(rows)} product-location combination(s) at risk", expanded=False):
        detail = with_risk_labels(pd.DataFrame(rows), "Stockout Risk")
        st.dataframe(detail, width="stretch", hide_index=True)
        st.caption(
            "Demand Estimated = no demand history at that location yet; it receives a share of the "
            "product's unattributed demand, split by on-hand stock."
        )
