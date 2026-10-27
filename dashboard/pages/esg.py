"""
ESG & Emissions (3.7): ESTIMATED Scope 3 emissions of purchased goods and inbound transport per supplier, product
and period, data gaps, the cost-versus-emissions comparison of alternative suppliers, and the emission factors and
supplier lanes the estimate uses. Everything on this page is an estimate from the company's own factors.
"""

from datetime import date, timedelta

import pandas as pd
import streamlit as st

from core.countries import COUNTRIES
from dashboard import api
from dashboard.components import (
    create_figure,
    empty_chart,
    format_number,
    load,
    load_all,
    page_header,
    product_picker,
    require_admin_notice,
    show_chart,
)


MODES = ["ROAD", "RAIL", "SEA", "AIR"]
COUNTRY_OPTIONS = sorted(COUNTRIES)
METHOD_LINE = (
    "**Estimate, not an audited figure.** Method: purchased goods are spend-based (EEIO-style: spend x the emission factor "
    "of the product category, using the factors you entered); inbound transport is distance-based (tonnes x km x the "
    "factor of the lane's mode; distance = the lane's distance, else great-circle distance x a detour factor). "
    "Orders without the needed data are left out and listed under data gaps."
)


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _frame(rows: list) -> pd.DataFrame:
    df = pd.DataFrame(rows)

    for column in df.columns:
        if column.endswith("tco2e") or column.endswith("percent") or column in ("spend", "quantity"):
            df[column] = df[column].map(_num)

    return df


def _method_banner() -> None:
    st.info(METHOD_LINE)


# ============================================================
# EMISSIONS
# ============================================================

def _emissions_tab():
    c1, c2, c3, c4 = st.columns(4)
    start = c1.date_input("From (order date)", value=date.today() - timedelta(days=364), key="esg_from")
    end = c2.date_input("To", value=date.today(), key="esg_to")
    period = c3.selectbox("Trend by", ["month", "quarter", "year"], key="esg_period")
    detour = c4.number_input(
        "Detour factor", min_value=1.0, max_value=3.0, value=1.25, step=0.05, key="esg_detour",
        help="Road/sea/rail distance is longer than the straight line. Used where a lane has no distance of its own.",
    )

    if start > end:
        st.error("The start date is after the end date.")
        return

    params = {"from": start.isoformat(), "to": end.isoformat(), "period": period, "detour_factor": detour}
    by_supplier = load("/emissions", {**params, "group_by": "supplier", "limit": 5000})
    by_product = load("/emissions", {**params, "group_by": "product", "limit": 50})

    if by_supplier is None or by_product is None:
        return

    totals = by_supplier["totals"]

    if not by_supplier["factors_defined"]:
        st.warning("No emission factors are entered yet, so nothing can be estimated. Add factors under Factors & lanes (or Data Management).")

    if by_supplier["truncated"]:
        st.warning("There are more purchase orders in this period than can be processed at once; narrow the period.")

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Estimated total (tCO2e)", format_number(_num(totals["total_tco2e"]), 2), help="Estimate - see method below.")
    m2.metric("Purchased goods (tCO2e)", format_number(_num(totals["spend_based_tco2e"]), 2))
    m3.metric("Transport (tCO2e)", format_number(_num(totals["transport_tco2e"]), 2))
    coverage = _num(totals["coverage_spend_percent"])
    m4.metric("Spend with a factor", "-" if coverage is None else f"{coverage:.0f}%", help="Share of purchase spend for which the goods part could be computed.")
    st.caption(f"Estimate · spend in the period: {format_number(_num(totals['spend']), 0)} {by_supplier['base_currency']}")
    _method_banner()

    gaps = by_supplier["data_gaps"]

    if gaps:
        with st.expander(f"Data gaps ({len(gaps)}): the estimate is lower than reality by what is missing", expanded=True):
            st.dataframe(
                pd.DataFrame(gaps).rename(columns={"flag": "Gap", "description": "What is missing", "order_groups": "Order groups", "spend": "Spend affected"}),
                width="stretch", hide_index=True,
            )

    if not by_supplier["rows"]:
        st.info("No purchase orders in this period.")
        return

    suppliers = _frame(by_supplier["rows"])
    c1, c2 = st.columns(2)

    with c1:
        top = suppliers.head(15)
        fig = create_figure("Estimated emissions by supplier (tCO2e)", height=380)
        fig.add_bar(x=top["name"], y=top["spend_based_tco2e"], name="Purchased goods", marker={"color": "#38bdf8"})
        fig.add_bar(x=top["name"], y=top["transport_tco2e"], name="Transport", marker={"color": "#f59e0b"})
        fig.update_layout(barmode="stack")
        fig.update_yaxes(title="tCO2e (estimate)")
        show_chart(fig)

    with c2:
        trend = _frame(by_supplier["trend"])

        if trend.empty:
            empty_chart("No trend", 380)
        else:
            fig = create_figure(f"Estimated emissions by {period} (tCO2e)", height=380)
            fig.add_bar(x=trend["key"], y=trend["spend_based_tco2e"], name="Purchased goods", marker={"color": "#38bdf8"})
            fig.add_bar(x=trend["key"], y=trend["transport_tco2e"], name="Transport", marker={"color": "#f59e0b"})
            fig.update_layout(barmode="stack")
            fig.update_yaxes(title="tCO2e (estimate)")
            show_chart(fig)

    st.markdown("#### Hotspot products (estimate)")
    products = _frame(by_product["rows"])
    st.dataframe(
        products[["code", "name", "total_tco2e", "spend_based_tco2e", "transport_tco2e", "share_percent", "spend", "coverage_spend_percent", "flags"]]
        .assign(flags=lambda d: d["flags"].map(lambda f: ", ".join(x.replace("_", " ") for x in f)))
        .rename(columns={
            "code": "SKU", "name": "Product", "total_tco2e": "Total tCO2e", "spend_based_tco2e": "Goods tCO2e",
            "transport_tco2e": "Transport tCO2e", "share_percent": "Share %", "spend": "Spend",
            "coverage_spend_percent": "Goods coverage %", "flags": "Data gaps",
        }),
        width="stretch", hide_index=True,
    )

    st.markdown("#### Suppliers (estimate)")
    st.dataframe(
        suppliers[["name", "total_tco2e", "spend_based_tco2e", "transport_tco2e", "share_percent", "spend", "coverage_spend_percent", "coverage_transport_percent"]]
        .rename(columns={
            "name": "Supplier", "total_tco2e": "Total tCO2e", "spend_based_tco2e": "Goods tCO2e", "transport_tco2e": "Transport tCO2e",
            "share_percent": "Share %", "spend": "Spend", "coverage_spend_percent": "Goods coverage %",
            "coverage_transport_percent": "Transport coverage %",
        }),
        width="stretch", hide_index=True,
    )

    st.markdown("#### Download for reporting")
    c1, c2, c3 = st.columns(3)

    for column, group, label in ((c1, "supplier", "by supplier"), (c2, "product", "by product"), (c3, "month", f"by {period}")):
        try:
            data = api.get_text("/emissions/export.csv", {**params, "group_by": group})
        except api.ApiError as exc:
            api.show_error(exc)
            return

        column.download_button(
            f"⬇️ CSV {label}", data, file_name=f"emissions-estimate-{group}-{start}-{end}.csv", mime="text/csv", key=f"esg_csv_{group}",
        )

    st.caption("Every line of the file is labelled as an estimate with its method.")


# ============================================================
# SWITCH SUPPLIER
# ============================================================

def _switch_tab():
    st.markdown(
        "For one product: the landed cost of each supplier with a valid offer against its estimated emissions per unit "
        "delivered to a location, and what the extra cost per tonne of CO2e avoided would be. **Estimate.**"
    )
    product_id = product_picker("Product", key="esg_product")

    if product_id is None:
        return

    locations = load("/locations") or []
    options = {"(default location)": None, **{f"{loc['code']} · {loc['name']}": loc["id"] for loc in locations}}
    c1, c2 = st.columns(2)
    location = options[c1.selectbox("Receiving location", list(options), key="esg_switch_location")]
    on = c2.date_input("As of", value=date.today(), key="esg_switch_on")

    params = {"on": on.isoformat(), **({"location_id": location} if location else {})}
    result = load(f"/emissions/products/{product_id}/switch-options", params)

    if result is None:
        return

    if not result["options"]:
        st.info("No supplier has a valid offer for this product on this date.")
        return

    base = result["base_currency"]
    df = pd.DataFrame(result["options"])

    for column in ("landed_cost", "total_kgco2e_per_unit", "delta_landed_cost", "delta_kgco2e_per_unit", "cost_per_tco2e_avoided", "distance_km"):
        df[column] = df[column].map(_num)

    plotted = df.dropna(subset=["landed_cost", "total_kgco2e_per_unit"])

    if plotted.empty:
        empty_chart("No option has both a cost and an emissions estimate yet.", 380)
    else:
        fig = create_figure(f"Cost vs estimated emissions per {result['product_code']} unit", height=420)
        fig.update_layout(hovermode="closest")

        for current, name, color in ((True, "Current supplier", "#38bdf8"), (False, "Alternatives", "#f59e0b")):
            part = plotted[plotted["is_current"] == current]

            if not part.empty:
                fig.add_scatter(
                    x=part["landed_cost"], y=part["total_kgco2e_per_unit"], mode="markers+text", text=part["supplier_name"],
                    textposition="top center", name=name, marker={"size": 14, "color": color},
                )

        fig.update_xaxes(title=f"Landed cost per unit ({base})")
        fig.update_yaxes(title="Estimated kgCO2e per unit")
        show_chart(fig)

    table = df[[
        "supplier_name", "supplier_country", "is_current", "landed_cost", "total_kgco2e_per_unit", "transport_mode", "distance_km",
        "delta_landed_cost", "delta_kgco2e_per_unit", "cost_per_tco2e_avoided", "verdict_text", "flags",
    ]].copy()
    table["flags"] = table["flags"].map(lambda f: ", ".join(x.replace("_", " ") for x in f))
    st.dataframe(
        table.rename(columns={
            "supplier_name": "Supplier", "supplier_country": "Country", "is_current": "Current", "landed_cost": f"Landed cost ({base})",
            "total_kgco2e_per_unit": "kgCO2e / unit (est.)", "transport_mode": "Mode", "distance_km": "Distance km",
            "delta_landed_cost": "Cost vs current", "delta_kgco2e_per_unit": "kgCO2e vs current",
            "cost_per_tco2e_avoided": f"Extra cost per tCO2e avoided ({base})", "verdict_text": "Trade-off", "flags": "Data gaps",
        }),
        width="stretch", hide_index=True,
    )
    st.caption("Only landed cost and estimated emissions are compared. Check lead time, reliability and order terms before switching.")
    _method_banner()


# ============================================================
# FACTORS AND LANES
# ============================================================

def _factors_section(can_edit: bool):
    st.markdown(
        "Emission factors you are **licensed to use**. None are built in. Spend factors are kgCO2e per unit of a currency "
        "for a product category; transport factors are kgCO2e per tonne-km for a mode. The most specific factor (country given) "
        "wins; a factor applies only for its dates. Import many at once under Data Management."
    )
    factors = load_all("/emission-factors")

    if factors is None:
        return

    if factors:
        df = pd.DataFrame(factors).drop(columns=["updated_at"])
        df["value"] = df["value"].map(_num)
        st.dataframe(df, width="stretch", hide_index=True)
    else:
        st.info("No emission factors yet.")

    if not can_edit:
        return

    with st.expander("Add an emission factor"):
        kind = st.radio("Kind", ["SPEND", "TRANSPORT"], horizontal=True, key="ef_kind")
        c1, c2, c3 = st.columns(3)

        if kind == "SPEND":
            category = c1.text_input("Product category", key="ef_category")
            currency = c2.text_input("Currency of the factor", value="USD", max_chars=3, key="ef_currency")
            year = c3.number_input("Factor year (optional)", min_value=0, max_value=2100, value=0, key="ef_year")
        else:
            category, currency, year = None, None, 0
            mode = c1.selectbox("Mode", MODES, key="ef_mode")

        c4, c5 = st.columns(2)
        value = c4.number_input("Value (kgCO2e per currency unit / per tonne-km)", min_value=0.0, value=0.0, format="%.6f", key="ef_value")
        country = c5.selectbox("Supplier country (optional)", ["(any)"] + COUNTRY_OPTIONS, key="ef_country")
        c6, c7, c8 = st.columns(3)
        source = c6.text_input("Source", placeholder="Customer licensed: <name>", key="ef_source")
        start = c7.date_input("Valid from (optional)", value=None, key="ef_from")
        end = c8.date_input("Valid to (optional)", value=None, key="ef_to")

        if st.button("Add factor", type="primary"):
            body = {"kind": kind, "value": value}

            if kind == "SPEND":
                body.update({"category": category, "currency": currency.upper()})

                if year:
                    body["factor_year"] = int(year)
            else:
                body["mode"] = mode

            for key, item in (("source", source.strip()), ("valid_from", start.isoformat() if start else ""), ("valid_to", end.isoformat() if end else "")):
                if item:
                    body[key] = item

            if country != "(any)":
                body["country"] = country

            try:
                api.post("/emission-factors", body)
                st.success("Added.")
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)

    if factors:
        with st.expander("Delete an emission factor"):
            labels = {f"{f['id']}: {f['kind']} {f['category'] or f['mode']} {f['country'] or ''} {f['value']}".replace("  ", " "): f["id"] for f in factors}
            picked = st.selectbox("Factor", list(labels), key="ef_delete")

            if st.button("Delete", key="ef_delete_button"):
                try:
                    api.delete(f"/emission-factors/{labels[picked]}")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)


def _lanes_section(can_edit: bool):
    st.markdown(
        "A lane says how goods travel from a supplier to a receiving location. Without a distance, the straight-line distance "
        "between the two coordinates times the detour factor is used (suppliers and locations need coordinates; see Supply Network)."
    )
    lanes = load_all("/supplier-lanes")
    suppliers = {s["id"]: s["name"] for s in (load_all("/suppliers") or [])}
    locations = {loc["id"]: f"{loc['code']} · {loc['name']}" for loc in (load("/locations") or [])}

    if lanes is None:
        return

    if lanes:
        df = pd.DataFrame(lanes)
        df["supplier"] = df["supplier_id"].map(suppliers)
        df["location"] = df["location_id"].map(locations)
        df["distance_km"] = df["distance_km"].map(_num)
        st.dataframe(df[["id", "supplier", "location", "mode", "distance_km", "notes"]], width="stretch", hide_index=True)
    else:
        st.info("No supplier lanes yet.")

    if not can_edit or not suppliers or not locations:
        return

    with st.expander("Add a supplier lane"):
        c1, c2, c3, c4 = st.columns(4)
        supplier = c1.selectbox("Supplier", list(suppliers), format_func=suppliers.get, key="lane_supplier")
        location = c2.selectbox("Receiving location", list(locations), format_func=locations.get, key="lane_location")
        mode = c3.selectbox("Mode", MODES, key="lane_mode")
        distance = c4.number_input("Distance km (0 = compute)", min_value=0.0, value=0.0, key="lane_distance")

        if st.button("Add lane", type="primary"):
            body = {"supplier_id": supplier, "location_id": location, "mode": mode}

            if distance > 0:
                body["distance_km"] = distance

            try:
                api.post("/supplier-lanes", body)
                st.success("Added.")
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)

    if lanes:
        with st.expander("Delete a supplier lane"):
            labels = {f"{ln['id']}: {suppliers.get(ln['supplier_id'])} -> {locations.get(ln['location_id'])} ({ln['mode']})": ln["id"] for ln in lanes}
            picked = st.selectbox("Lane", list(labels), key="lane_delete")

            if st.button("Delete", key="lane_delete_button"):
                try:
                    api.delete(f"/supplier-lanes/{labels[picked]}")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)


def _inputs_tab(can_edit: bool):
    st.markdown("#### Emission factors")
    _factors_section(can_edit)
    st.markdown("#### Supplier lanes")
    _lanes_section(can_edit)
    st.caption("Product categories and weights are set on products (Data Management, Products).")


# ============================================================
# PAGE
# ============================================================

def render_esg():
    page_header(
        "ESG & Emissions",
        "Estimated Scope 3 emissions of purchased goods and inbound transport, hotspots, and the cost-versus-emissions trade-off of switching supplier.",
        location_aware=False,
    )

    can_edit = require_admin_notice()
    tabs = st.tabs(["🌍 Emissions", "🔀 Switch supplier", "⚙️ Factors & lanes"])

    with tabs[0]:
        _emissions_tab()

    with tabs[1]:
        _switch_tab()

    with tabs[2]:
        _inputs_tab(can_edit)
