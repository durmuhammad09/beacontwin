"""
Landed Cost & Tariffs (3.6): duty rates, landed cost per supplier offer, and the tariff what-if.
"""

import io
import re
from datetime import date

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
    location_id,
    page_header,
    require_admin_notice,
    show_chart,
)


COUNTRY_OPTIONS = sorted(COUNTRIES)


def _country_label(code: str) -> str:
    return f"{code} · {COUNTRIES[code]}"


def _money(value, base: str, decimals: int = 2) -> str:
    return "—" if value is None else f"{format_number(value, decimals)} {base}"


# ============================================================
# SCENARIO
# ============================================================

def _scenario_tab():
    st.markdown(
        "What if the duty on goods from one country changes? Landed costs, margins and annual cost are recomputed "
        "per SKU, and alternative suppliers that become cheaper are suggested. Nothing is saved."
    )

    c1, c2, c3 = st.columns(3)

    with c1:
        origin = st.selectbox(
            "Country of origin", COUNTRY_OPTIONS, index=COUNTRY_OPTIONS.index("CN"), format_func=_country_label, key="tariff_origin"
        )
        hs_prefix = st.text_input("Only HS codes starting with (optional)", key="tariff_hs", placeholder="e.g. 8501")

    with c2:
        kind = st.radio(
            "Change",
            ["Add percentage points", "Multiply the rate"],
            key="tariff_kind",
            help="+25 percentage points turns a 10% duty into 35% (and 0% into 25%). x1.25 turns 10% into 12.5% "
                 "and leaves 0% at 0%.",
        )
        if kind == "Add percentage points":
            value = st.number_input("Percentage points", min_value=-100.0, max_value=1000.0, value=25.0, step=1.0, key="tariff_pp")
        else:
            value = st.number_input("Multiplier", min_value=0.0, max_value=100.0, value=1.25, step=0.05, key="tariff_mult")

    with c3:
        effective = st.date_input("Effective from", value=date.today(), key="tariff_date")
        destination = st.selectbox(
            "Destination country", ["(receiving location / company default)"] + COUNTRY_OPTIONS, key="tariff_dest",
            format_func=lambda c: c if c.startswith("(") else _country_label(c),
        )

    if not st.button("Run scenario", type="primary", width="stretch"):
        return

    body = {
        "origin_country": origin,
        "effective_from": effective.isoformat(),
        "location_id": location_id(),
        "limit": 200,
        ("increase_percent_points" if kind == "Add percentage points" else "rate_multiplier"): float(value),
    }

    if hs_prefix.strip():
        body["hs_code_prefix"] = hs_prefix.strip()

    if not destination.startswith("("):
        body["destination_country"] = destination

    with st.spinner("Recomputing landed costs..."):
        try:
            result = api.post("/tariff-scenarios/simulate", body)
        except api.ApiError as exc:
            api.show_error(exc)
            return

    base, s = result["base_currency"], result["summary"]

    for warning in result["warnings"]:
        st.warning(warning)

    if not result["rows"]:
        st.info(
            f"No SKU is affected: none of the {s['skus_considered']} sourced product(s) is bought from "
            f"{COUNTRIES.get(origin, origin)} with a known cost"
            + (f" ({s['skus_incomplete']} lack a cost or exchange rate)." if s["skus_incomplete"] else ".")
            + " Set the country of origin on products or supplier offers in Data Management."
        )
        return

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("SKUs affected", f"{s['skus_affected']:,}", help=f"of {s['skus_considered']:,} sourced SKUs")
    m2.metric("Annual landed cost", _money(s["annual_cost_after"], base, 0), delta=f"{s['annual_cost_delta']:+,.0f} {base}", delta_color="inverse")
    m3.metric("Annual margin", _money(s["annual_margin_after"], base, 0), delta=f"{s['annual_margin_delta']:+,.0f} {base}")
    m4.metric("Cheaper alternatives", f"{s['skus_with_cheaper_alternative']:,}", help="SKUs with a supplier cheaper than the current one after the change")
    m5.metric("Annual saving if switched", _money(s["annual_saving_if_switched"], base, 0))

    if result["truncated"]:
        st.caption(f"Showing the {len(result['rows'])} SKUs with the largest annual impact; the totals cover all {s['skus_affected']:,}.")

    if s["skus_without_price"]:
        st.caption(f"{s['skus_without_price']} affected SKU(s) have no selling price in a convertible currency and are left out of the margin totals.")

    df = pd.DataFrame(result["rows"])
    top = df.head(15)

    c1, c2 = st.columns(2)

    with c1:
        fig = create_figure("Landed cost per unit: baseline vs scenario", height=380)
        fig.add_bar(x=top["product_code"], y=top["landed_before"], name="Baseline", marker={"color": "#38bdf8"})
        fig.add_bar(x=top["product_code"], y=top["landed_after"], name="Scenario", marker={"color": "#f59e0b"})
        fig.update_layout(barmode="group")
        fig.update_yaxes(title=base)
        show_chart(fig)

    with c2:
        priced = top.dropna(subset=["margin_percent_before"])

        if priced.empty:
            empty_chart("No selling prices to compute margins.", 380)
        else:
            fig = create_figure("Margin: baseline vs scenario", height=380)
            fig.add_bar(x=priced["product_code"], y=priced["margin_percent_before"], name="Baseline", marker={"color": "#22c55e"})
            fig.add_bar(x=priced["product_code"], y=priced["margin_percent_after"], name="Scenario", marker={"color": "#ef4444"})
            fig.update_layout(barmode="group")
            fig.update_yaxes(title="Margin % of price")
            show_chart(fig)

    st.markdown("#### SKU comparison")
    table = df[[
        "product_code", "product_name", "supplier_name", "origin_country", "hs_code", "duty_rate_before", "duty_rate_after",
        "landed_before", "landed_after", "delta_per_unit", "margin_percent_before", "margin_percent_after",
        "annual_cost_delta", "annual_margin_delta",
    ]].rename(columns={
        "product_code": "SKU", "product_name": "Product", "supplier_name": "Current supplier", "origin_country": "Origin",
        "hs_code": "HS code", "duty_rate_before": "Duty % before", "duty_rate_after": "Duty % after",
        "landed_before": f"Landed before ({base})", "landed_after": f"Landed after ({base})", "delta_per_unit": "Change / unit",
        "margin_percent_before": "Margin % before", "margin_percent_after": "Margin % after",
        "annual_cost_delta": f"Annual cost change ({base})", "annual_margin_delta": f"Annual margin change ({base})",
    })
    st.dataframe(table, width="stretch", hide_index=True)

    switches = [
        {
            "SKU": r["product_code"], "Current supplier": r["supplier_name"], "Suggested supplier": r["switch"]["supplier_name"],
            "Origin": r["switch"]["origin_country"], f"Landed now ({base})": r["landed_after"],
            f"Landed suggested ({base})": r["switch"]["landed_after"], "Saving / unit": r["switch"]["saving_per_unit"],
            "Annual saving": r["switch"]["annual_saving"], "Lead time (d)": r["switch"]["lead_time"],
            "Only cheaper because of the change": "yes" if r["switch"]["newly_cheaper"] else "no",
        }
        for r in result["rows"] if r["switch"]
    ]

    st.markdown("#### Suggested supplier switches")

    if switches:
        st.dataframe(pd.DataFrame(switches), width="stretch", hide_index=True)
        st.caption("Check lead time, reliability and order terms before switching: only landed cost is compared here.")
    else:
        st.caption("No alternative supplier is cheaper than the current one after this change.")


# ============================================================
# LANDED COST
# ============================================================

def _landed_tab():
    st.markdown(
        "Landed cost per base unit = unit cost + freight + insurance + duty + other fees, in the base currency, "
        "with the exchange rate and duty rate in force on the chosen date."
    )
    c1, c2 = st.columns(2)
    on = c1.date_input("As of", value=date.today(), key="landed_on")
    search = c2.text_input("Filter by SKU or supplier", key="landed_search")

    rows = load_all("/landed-cost", {"on": on.isoformat(), **({"location_id": location_id()} if location_id() else {})})

    if rows is None:
        return

    if not rows:
        st.info("No supplier offers are valid on this date. Add offers under Data Management.")
        return

    df = pd.DataFrame(rows)

    if search.strip():
        needle = search.strip().lower()
        df = df[df["product_code"].str.lower().str.contains(needle) | df["supplier_name"].str.lower().str.contains(needle)]

    base = df["currency"].iloc[0] if not df.empty else ""
    incomplete = df["landed_cost"].isna().sum()

    if incomplete:
        st.warning(f"{incomplete} offer(s) have no landed cost (missing unit cost or exchange rate).")

    priced = df.dropna(subset=["landed_cost"]).head(20)

    if not priced.empty:
        fig = create_figure(f"Landed cost breakdown per unit ({base})", height=420)
        labels = priced["product_code"] + " · " + priced["supplier_name"]

        for column, name, color in (
            ("unit_cost", "Unit cost", "#38bdf8"), ("freight", "Freight", "#22c55e"), ("insurance", "Insurance", "#a78bfa"),
            ("duty", "Duty", "#ef4444"), ("other_fees", "Other fees", "#f59e0b"),
        ):
            fig.add_bar(x=labels, y=priced[column], name=name, marker={"color": color})

        fig.update_layout(barmode="stack")
        show_chart(fig)

    shown = df[[
        "product_code", "product_name", "supplier_name", "origin_country", "destination_country", "hs_code", "unit_cost",
        "freight", "insurance", "duty_rate_percent", "duty", "other_fees", "landed_cost", "flags",
    ]].copy()
    shown["flags"] = shown["flags"].apply(lambda f: ", ".join(x.replace("_", " ") for x in f))
    shown = shown.rename(columns={
        "product_code": "SKU", "product_name": "Product", "supplier_name": "Supplier", "origin_country": "Origin",
        "destination_country": "Destination", "hs_code": "HS code", "unit_cost": "Unit cost", "freight": "Freight",
        "insurance": "Insurance", "duty_rate_percent": "Duty %", "duty": "Duty", "other_fees": "Other fees",
        "landed_cost": "Landed cost", "flags": "Data gaps",
    })
    st.dataframe(shown, width="stretch", hide_index=True)
    st.caption("Supplier selection with the rule \"Cheapest\" (Administration) compares landed cost.")


# ============================================================
# DUTY RATES
# ============================================================

RATE_COLUMNS = {
    "hs_code_prefix": {"hs code prefix", "hs code", "hs", "hs prefix", "tariff code", "commodity code"},
    "origin_country": {"origin country", "origin", "country of origin", "from"},
    "destination_country": {"destination country", "destination", "import country", "to"},
    "rate_percent": {"rate percent", "rate", "duty rate", "duty", "rate %", "duty %"},
    "effective_from": {"effective from", "valid from", "start date", "from date"},
    "effective_to": {"effective to", "valid to", "end date", "to date"},
    "note": {"note", "notes", "comment", "description"},
}


def _normalise(name) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[_\-/]+", " ", str(name).strip().lower()))


def _import_rates():
    st.markdown("#### Import from CSV or Excel")
    st.caption(
        "Columns: `HS Code Prefix`, `Origin Country`, `Destination Country` (2-letter ISO), `Rate Percent`, and optionally "
        "`Effective From`, `Effective To`, `Note`. Rows with the same prefix, origin, destination and start date are "
        "updated. Periods for the same prefix, origin and destination must not overlap. Nothing is saved unless every row is valid."
    )
    uploaded = st.file_uploader("File", type=["csv", "xlsx", "xls"], key="duty_upload")

    if uploaded is None:
        return

    try:
        data = uploaded.getvalue()
        raw = pd.read_csv(io.BytesIO(data), dtype=str) if uploaded.name.lower().endswith(".csv") else pd.read_excel(io.BytesIO(data), dtype=str)
    except Exception as exc:
        st.error(f"Could not read the file: {exc}")
        return

    raw = raw.dropna(how="all")
    mapping = {}

    for field, aliases in RATE_COLUMNS.items():
        mapping[field] = next((c for c in raw.columns if _normalise(c) in aliases), None)

    missing = [f for f in ("hs_code_prefix", "origin_country", "destination_country", "rate_percent") if mapping[f] is None]

    if missing:
        st.error("Columns not found: " + ", ".join(missing))
        return

    items, problems = [], []

    for index, record in raw.iterrows():
        item = {}

        for field, column in mapping.items():
            value = record[column] if column is not None else None

            if value is None or (isinstance(value, float) and pd.isna(value)) or str(value).strip() == "":
                continue

            value = str(value).strip()

            if field in ("effective_from", "effective_to"):
                parsed = pd.to_datetime(value, errors="coerce")

                if pd.isna(parsed):
                    problems.append(f"Row {index + 2}: '{field}' is not a date.")
                    continue

                value = parsed.date().isoformat()
            elif field == "rate_percent":
                value = value.replace("%", "").replace(",", "")
            elif field in ("origin_country", "destination_country"):
                value = value.upper()

            item[field] = value

        items.append(item)

    st.caption(f"{len(items):,} row(s) read")

    if problems:
        st.error(f"{len(problems)} problem(s). Fix the file and upload it again.")

        for problem in problems[:20]:
            st.caption(f"• {problem}")

        return

    if st.button("Import duty rates", type="primary"):
        try:
            result = api.post("/duty-rates/bulk", {"items": items}, timeout=300)
            st.success(f"Imported: {result['created']:,} created, {result['updated']:,} updated.")
        except api.ApiError as exc:
            api.show_error(exc)


def _rates_tab(can_edit: bool):
    st.markdown(
        "Import duty you pay, in percent of the customs value. The longest matching HS code prefix wins; a rate applies "
        "for its dates. **No rates are built in: enter the rates that apply to you.**"
    )
    settings = load("/settings") or {}

    if can_edit:
        with st.expander("Destination country and customs value"):
            c1, c2 = st.columns(2)
            current = settings.get("default_destination_country")
            options = ["(none)"] + COUNTRY_OPTIONS
            choice = c1.selectbox(
                "Default destination country", options, index=options.index(current) if current in COUNTRY_OPTIONS else 0,
                format_func=lambda c: c if c.startswith("(") else _country_label(c),
                help="Used when the receiving location has no country.",
            )
            basis = c2.selectbox(
                "Duty is charged on", ["CIF", "FOB"], index=["CIF", "FOB"].index(settings.get("duty_basis", "CIF")),
                help="CIF: unit cost + freight + insurance. FOB: unit cost only.",
            )

            if st.button("Save"):
                try:
                    api.put("/settings", {"default_destination_country": "" if choice.startswith("(") else choice, "duty_basis": basis})
                    st.success("Saved.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)
    else:
        st.caption(f"Destination country: {settings.get('default_destination_country') or 'not set'} · duty basis: {settings.get('duty_basis', 'CIF')}")

    rates = load_all("/duty-rates")

    if rates is None:
        return

    if rates:
        df = pd.DataFrame(rates)
        st.dataframe(
            df.drop(columns=["updated_at"]).rename(columns={
                "id": "ID", "hs_code_prefix": "HS prefix", "origin_country": "Origin", "destination_country": "Destination",
                "rate_percent": "Duty %", "effective_from": "From", "effective_to": "To", "note": "Note",
            }),
            width="stretch", hide_index=True,
        )
    else:
        st.info("No duty rates yet. Add one below or import a file.")

    if not can_edit:
        return

    with st.expander("Add a duty rate"):
        c1, c2, c3 = st.columns(3)
        prefix = c1.text_input("HS code prefix", placeholder="8501", key="rate_prefix")
        origin = c2.selectbox("Origin", COUNTRY_OPTIONS, index=COUNTRY_OPTIONS.index("CN"), format_func=_country_label, key="rate_origin")
        destination = c3.selectbox("Destination", COUNTRY_OPTIONS, index=COUNTRY_OPTIONS.index("US"), format_func=_country_label, key="rate_dest")
        c4, c5, c6 = st.columns(3)
        rate = c4.number_input("Duty %", min_value=0.0, max_value=1000.0, value=0.0, step=0.5, key="rate_value")
        start = c5.date_input("Effective from (optional)", value=None, key="rate_from")
        end = c6.date_input("Effective to (optional)", value=None, key="rate_to")
        note = st.text_input("Note (optional)", key="rate_note")

        if st.button("Add duty rate", type="primary"):
            body = {"hs_code_prefix": prefix, "origin_country": origin, "destination_country": destination, "rate_percent": rate}

            if start:
                body["effective_from"] = start.isoformat()

            if end:
                body["effective_to"] = end.isoformat()

            if note.strip():
                body["note"] = note.strip()

            try:
                api.post("/duty-rates", body)
                st.success("Added.")
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)

    if rates:
        with st.expander("Delete a duty rate"):
            labels = {
                f"{r['id']}: {r['hs_code_prefix']} {r['origin_country']}->{r['destination_country']} {r['rate_percent']}%": r["id"]
                for r in rates
            }
            picked = st.selectbox("Rate", list(labels), key="rate_delete")

            if st.button("Delete"):
                try:
                    api.delete(f"/duty-rates/{labels[picked]}")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)

    _import_rates()


# ============================================================
# PAGE
# ============================================================

def render_landed_cost():
    page_header(
        "Landed Cost & Tariffs",
        "What goods really cost once freight, insurance, duty and fees are added, and what a change in tariffs would do.",
    )

    can_edit = require_admin_notice()
    tabs = st.tabs(["🧮 Tariff scenario", "📦 Landed cost", "🛃 Duty rates"])

    with tabs[0]:
        _scenario_tab()

    with tabs[1]:
        _landed_tab()

    with tabs[2]:
        _rates_tab(can_edit)
