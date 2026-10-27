"""
Bill of materials page: the multi-level tree of a product, where a component
(or a supplier's components) is used and what is at risk, and the BOM lines.
"""

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import load, load_all, location_params, page_header, risk_label


def _products():
    return load_all("/products") or []


def _label(p: dict) -> str:
    return f"{p['product_code']} — {p['name']} ({p.get('product_type', 'RESALE').title()})"


def _tree_tab(products: list) -> None:
    makes = [p for p in products if p.get("product_type") in ("FINISHED", "COMPONENT")]

    if not makes:
        st.info("No FINISHED or COMPONENT products yet. Set a product's type in Data Management → Products.")
        return

    c1, c2 = st.columns([3, 1])
    options = {_label(p): p["id"] for p in makes}
    choice = c1.selectbox("Product", list(options), key="bom_tree_product")
    quantity = c2.number_input("Units", min_value=1.0, value=1.0, step=1.0, key="bom_tree_qty")
    tree = load(f"/products/{options[choice]}/bom", {**location_params(), "quantity": quantity})

    if tree is None:
        return

    if not tree["has_bom"]:
        st.info("This product has no bill of materials valid today. Add lines in the BOM Lines tab or import them.")
        return

    m1, m2, m3 = st.columns(3)
    m1.metric("Levels", tree["depth"])
    m2.metric("Buildable from stock", f"{float(tree['buildable_units'] or 0):,.0f}",
              help="Units the direct components on hand allow (sub-assemblies count their own stock only).")
    m3.metric("Bottleneck", ", ".join(tree["bottlenecks"]) or "—")

    if tree["truncated"]:
        st.warning("The tree was cut short (too many lines or levels).")

    lines = pd.DataFrame(tree["lines"])
    lines["component"] = [" " * (lvl - 1) + "└ " + code for lvl, code in zip(lines["level"], lines["product_code"], strict=True)]
    st.markdown("#### Structure")
    st.dataframe(
        lines[["component", "product_name", "product_type", "level", "quantity_per", "scrap_rate", "gross_quantity",
               "extended_quantity", "base_uom"]].rename(columns={
            "component": "Component", "product_name": "Name", "product_type": "Type", "level": "Level",
            "quantity_per": "Qty per", "scrap_rate": "Scrap", "gross_quantity": "Gross per parent",
            "extended_quantity": f"For {quantity:g} unit(s)", "base_uom": "Unit",
        }),
        width="stretch", hide_index=True,
    )

    st.markdown("#### Requirements vs stock")
    needs = pd.DataFrame(tree["requirements"])
    st.dataframe(
        needs[["product_code", "product_name", "levels", "total_quantity", "available", "shortage", "buildable_units",
               "is_bottleneck"]].rename(columns={
            "product_code": "Code", "product_name": "Name", "levels": "Levels", "total_quantity": "Needed",
            "available": "Available", "shortage": "Short", "buildable_units": "Buildable", "is_bottleneck": "Bottleneck",
        }),
        width="stretch", hide_index=True,
    )
    st.caption("Gross requirements: stock of sub-assemblies is not netted off their components.")


def _where_used_tab(products: list) -> None:
    mode = st.radio("Where used by", ["Component", "Supplier"], horizontal=True, key="bom_wu_mode")
    finished_only = st.checkbox("Finished products only", key="bom_wu_finished")

    if mode == "Component":
        options = {_label(p): p["id"] for p in products}

        if not options:
            st.info("No products yet.")
            return

        choice = st.selectbox("Component", list(options), key="bom_wu_component")
        report = load("/boms/where-used", {"component_id": options[choice], "finished_only": finished_only})
    else:
        suppliers = load_all("/suppliers") or []

        if not suppliers:
            st.info("No suppliers yet.")
            return

        options = {s["name"]: s["id"] for s in suppliers}
        choice = st.selectbox("Supplier", list(options), key="bom_wu_supplier")
        report = load("/boms/where-used", {"supplier_id": options[choice], "finished_only": finished_only})

    if report is None:
        return

    st.info(report["summary"])

    if report["mode"] == "component":
        c = report["component"]
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Component risk", risk_label(c["overall_risk"]))
        k2.metric("Available", f"{float(c['available']):,.0f}")
        k3.metric("Daily demand", f"{float(c['daily_demand']):,.1f}",
                  help=f"Own {float(c['independent_demand']):,.1f} + from BOMs {float(c['dependent_demand']):,.1f}")
        k4.metric("Coverage", f"{c['coverage_days']:.1f} days" if c["coverage_days"] is not None else "—")
        rows = report["used_in"]
    else:
        rows = report["products"]

        if report["components"]:
            st.markdown("#### Components from this supplier")
            st.dataframe(
                pd.DataFrame(report["components"])[[
                    "product_code", "product_name", "single_source", "exposure_risk", "available", "daily_demand",
                    "coverage_days",
                ]].rename(columns={
                    "product_code": "Code", "product_name": "Name", "single_source": "Single source",
                    "exposure_risk": "Exposure", "available": "Available", "daily_demand": "Daily demand",
                    "coverage_days": "Coverage (days)",
                }),
                width="stretch", hide_index=True,
            )

    if not rows:
        return

    st.markdown("#### Affected products")
    df = pd.DataFrame(rows)

    if "paths" in df:
        df["paths"] = [" | ".join(" → ".join(path) for path in paths) for paths in df["paths"]]
    if "via" in df:
        df["via"] = [", ".join(v) for v in df["via"]]

    df["risk"] = df["risk"].map(risk_label)
    columns = [c for c in ("at_risk", "product_code", "product_name", "product_type", "level", "quantity_per_unit",
                           "component_buildable_units", "via", "paths", "risk", "coverage_days") if c in df]
    st.dataframe(
        df[columns].rename(columns={
            "at_risk": "At risk", "product_code": "Code", "product_name": "Name", "product_type": "Type",
            "level": "Level", "quantity_per_unit": "Qty per unit", "component_buildable_units": "Covered by stock",
            "via": "Via", "paths": "Paths", "risk": "Own risk", "coverage_days": "Coverage (days)",
        }),
        width="stretch", hide_index=True,
    )


def _lines_tab(products: list) -> None:
    lines = load_all("/boms")

    if lines is None:
        return

    if lines:
        st.dataframe(
            pd.DataFrame(lines)[[
                "id", "parent_code", "component_code", "quantity_per", "scrap_rate", "gross_quantity", "component_uom",
                "valid_from", "valid_to", "is_active",
            ]].rename(columns={
                "parent_code": "Parent", "component_code": "Component", "quantity_per": "Qty per", "scrap_rate": "Scrap",
                "gross_quantity": "Gross", "component_uom": "Unit", "valid_from": "Valid from", "valid_to": "Valid to",
                "is_active": "Active",
            }),
            width="stretch", hide_index=True,
        )
    else:
        st.info("No bill-of-materials lines yet. Add one below or import a file (Data Management → Import → BOMs).")

    if not api.is_admin():
        return

    makes = {_label(p): p["id"] for p in products if p.get("product_type") in ("FINISHED", "COMPONENT")}
    every = {_label(p): p["id"] for p in products}

    with st.expander("➕ Add a component"):
        if not makes:
            st.caption("Set a product's type to FINISHED or COMPONENT first.")
        else:
            with st.form("add_bom_line", clear_on_submit=True):
                c1, c2 = st.columns(2)
                parent = c1.selectbox("Parent (made product)", list(makes))
                component = c2.selectbox("Component", list(every))
                c3, c4, c5, c6 = st.columns(4)
                quantity = c3.text_input("Quantity per parent unit", value="1")
                scrap = c4.text_input("Scrap rate (0–0.99)", value="0")
                valid_from = c5.date_input("Valid from", value=None)
                valid_to = c6.date_input("Valid to", value=None)

                if st.form_submit_button("Add line", type="primary"):
                    try:
                        api.post("/boms", {
                            "parent_product_id": makes[parent], "component_product_id": every[component],
                            "quantity_per": quantity.strip(), "scrap_rate": scrap.strip() or "0",
                            "valid_from": valid_from.isoformat() if valid_from else None,
                            "valid_to": valid_to.isoformat() if valid_to else None,
                        })
                        st.success("Line added.")
                        st.rerun()
                    except api.ApiError as exc:
                        api.show_error(exc)

    if lines:
        with st.expander("🗑️ Delete a line"):
            options = {f"#{r['id']} {r['parent_code']} → {r['component_code']} ({r['quantity_per']:g})": r["id"] for r in lines}
            choice = st.selectbox("Line", list(options))

            if st.button("Delete line"):
                try:
                    api.delete(f"/boms/{options[choice]}")
                    st.success("Deleted.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)


def render_bill_of_materials():
    page_header(
        "Bill of Materials",
        "What finished goods are made of, what each component is needed for, and which products are at risk when "
        "a component or supplier is short. Component demand from production is added to their own demand in every "
        "report.",
    )

    products = _products()
    tabs = st.tabs(["🌳 Tree", "🔎 Where used", "📋 BOM lines"])

    with tabs[0]:
        _tree_tab(products)

    with tabs[1]:
        _where_used_tab(products)

    with tabs[2]:
        _lines_tab(products)
