"""
Replenishment page: reorder points and order recommendations.

Orders are placed per location: in the network view the table shows
network totals, and purchase orders are created for every
product-location combination at its reorder point, with the supplier
the selection rule chose and a quantity rounded to its MOQ / multiple.
"""

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import format_number, load, location_id, location_params, page_header


ACTION_LABELS = {
    "REORDER_NOW": "🔴 Reorder now",
    "ASSIGN_SUPPLIER": "⚪ Assign supplier",
    "OK": "🟢 OK",
    "NO_DEMAND": "— No demand",
}

RULE_LABELS = {
    None: "Company setting",
    "PREFERRED": "Preferred supplier",
    "CHEAPEST": "Cheapest landed cost",
    "FASTEST": "Fastest delivery",
    "BEST_SCORE": "Best score (reliability 50%, speed 30%, cost 20%)",
}


def _orders_to_place(rows: list) -> list:
    """(product row, location id, location code, plan) for every site to reorder."""

    if location_id() is not None:
        return [
            (r, r["location_id"], r["location_code"], r)
            for r in rows
            if r["action"] == "REORDER_NOW"
        ]

    return [
        (r, site["location_id"], site["location_code"], site)
        for r in rows
        for site in r.get("locations", [])
        if site["action"] == "REORDER_NOW"
    ]


def render_replenishment():
    page_header(
        "Replenishment",
        "Safety stock, reorder point and recommended order quantity "
        "(service level and review period are set in Administration).",
    )

    c_toggle, c_rule = st.columns([1, 2])
    show_all = c_toggle.toggle("Show all products", value=False)
    rule = c_rule.selectbox(
        "Choose supplier by",
        list(RULE_LABELS),
        format_func=RULE_LABELS.get,
        help="Applies to this view only. The company default is set in Administration → Sourcing.",
    )

    params = {"actionable_only": str(not show_all).lower(), **location_params()}

    if rule:
        params["rule"] = rule

    rows = load("/replenishment", params)

    if rows is None:
        return

    if not rows:
        st.success("Nothing needs to be reordered right now.")
        return

    df = pd.DataFrame(rows)
    orders = _orders_to_place(rows)
    base = rows[0].get("base_currency", "")
    estimated = sum(1 for *_, plan in orders if plan.get("order_cost_basis") == "price")

    c1, c2, c3 = st.columns(3)
    c1.metric("Orders to place", len(orders), help="Product-location combinations at their reorder point.")
    c2.metric("Units to order", format_number(sum(plan["recommended_order_qty"] for *_, plan in orders)))
    c3.metric(
        f"Estimated cost ({base})",
        format_number(sum(plan["estimated_order_cost"] for *_, plan in orders)),
        help=(
            "Supplier unit cost in the base currency. "
            + (f"{estimated} order(s) have no supplier cost and use the product price instead." if estimated else "")
        ),
    )

    table = df.assign(action=df["action"].map(ACTION_LABELS))

    for text_column in ("rounding_reason", "selection_reason"):
        if text_column in table:
            table[text_column] = table[text_column].fillna("")

    columns = {
        "product_code": "Code",
        "product_name": "Product",
        "supplier_name": "Supplier",
        "selection_reason": "Why this supplier",
        "available": "Available",
        "on_order": "On Order",
        "daily_demand": "Daily Demand",
        "lead_time": "Lead Time",
        "safety_stock": "Safety Stock",
        "reorder_point": "Reorder Point",
        "base_uom": "Unit",
        "unrounded_order_qty": "Needed",
        "recommended_order_qty": "Order Qty",
        "recommended_purchase_qty": "Purchase Qty",
        "purchase_uom": "Purchase Unit",
        "rounding_reason": "Rounding (MOQ / multiple)",
        "estimated_order_cost": f"Est. Cost ({base})",
        "action": "Action",
    }
    columns = {k: v for k, v in columns.items() if k in table}

    if location_id() is None and "locations_to_reorder" in table:
        columns["locations_to_reorder"] = "Sites to Reorder"

    st.dataframe(
        table[list(columns)].rename(columns=columns),
        width="stretch",
        hide_index=True,
        height=460,
    )

    notes = sorted({note for row in rows for note in row.get("assumptions", [])})

    if notes:
        with st.expander("Assumptions"):
            for note in notes:
                st.markdown(f"- {note}")
            st.markdown(
                "- Upload demand history per location (Data Management → Import) to replace "
                "estimated demand and assumed variability with measured values."
            )

    # ------------------------------------------------------------
    # Create purchase orders (one per product and location)
    # ------------------------------------------------------------

    if not orders or not api.is_admin():
        return

    st.markdown("### Create Purchase Orders")

    def describe(plan) -> str:
        quantity = f"{format_number(plan['recommended_order_qty'])} {plan.get('base_uom') or ''}".strip()

        if plan.get("purchase_uom") and plan.get("purchase_uom") != plan.get("base_uom"):
            quantity += f" = {format_number(plan['recommended_purchase_qty'])} {plan['purchase_uom']}"

        return quantity

    options = {
        f"{r['product_code']} → {code} ({describe(plan)} from {plan.get('supplier_name') or 'no supplier'})": (r, lid, plan)
        for r, lid, code, plan in orders
    }

    chosen = st.multiselect("Orders", list(options.keys()), default=list(options.keys())[:10])

    if st.button("Create purchase orders", type="primary", disabled=not chosen):
        created, failed = 0, []

        for label in chosen:
            row, lid, plan = options[label]

            body = {
                "product_id": int(row["product_id"]),
                "location_id": int(lid),
                "quantity": float(plan["recommended_order_qty"]),
            }

            # Order from the supplier the plan chose (not necessarily the preferred one).
            if plan.get("supplier_id"):
                body["supplier_id"] = int(plan["supplier_id"])

            try:
                api.post("/purchase-orders", body)
                created += 1
            except api.ApiError as exc:
                failed.append(f"{label}: {exc.message}")

        if created:
            st.success(f"Created {created} purchase order(s). They now count as stock on order at their location.")

        for message in failed:
            st.error(message)
