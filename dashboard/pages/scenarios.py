"""
Saved scenarios (3.10): save a what-if, watch it run (large ones run in the background worker), compare up to four
side by side, share with the company and export to PDF / Excel.
"""

import time

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import create_figure, format_number, page_header, show_chart


KINDS = {"Demand / supply what-if": "SIMULATION", "Supplier or location closure": "DISRUPTION"}
WHAT_IFS = {
    "Supplier delay": "supplier_delay", "Transport delay": "transport_delay", "Supplier failure": "supplier_failure",
    "Demand spike": "demand_spike", "Location closed": "location_closed", "Baseline (no disruption)": "baseline",
}
ACTIVE = ("QUEUED", "RUNNING")
PLANNER_ROLES = ("OWNER", "ADMIN", "BUYER")
REFRESH_SECONDS = 3


def _percent(value) -> str:
    return "n/a" if value is None else f"{float(value) * 100:.1f}%"


def _money(value, currency: str = "") -> str:
    return "n/a" if value is None else f"{currency} {format_number(value, 0)}".strip()


def _can_plan() -> bool:
    return api.current_user().get("role") in PLANNER_ROLES


def _options(path: str, label) -> dict:
    try:
        rows = api.get(path)
    except api.ApiError:
        return {}

    return {label(r): r["id"] for r in rows}


def _create_form() -> None:
    with st.expander("New scenario", expanded=False):
        kind_label = st.selectbox("Kind", list(KINDS), key="sc_kind")
        kind = KINDS[kind_label]
        name = st.text_input("Name", max_chars=120, key="sc_name")
        description = st.text_area("Description (optional)", max_chars=2000, key="sc_description")
        scopes = ["Supplier", "Location"] if kind == "DISRUPTION" else ["Whole network", "Product", "Location", "Supplier"]
        scope_label = st.selectbox("Scope", scopes, key="sc_scope")
        body = {"scope": scope_label.upper().replace("WHOLE NETWORK", "NETWORK"), "kind": kind}

        if scope_label == "Product":
            options = _options("/products", lambda p: f"{p['product_code']} - {p['name']}")
            choice = st.selectbox("Product", list(options) or ["(no products)"], key="sc_product")
            body["product_id"] = options.get(choice)
        elif scope_label == "Location":
            options = _options("/locations", lambda loc: f"{loc['code']} - {loc['name']}")
            choice = st.selectbox("Location", list(options) or ["(no locations)"], key="sc_location")
            body["location_id"] = options.get(choice)
        elif scope_label == "Supplier":
            options = _options("/suppliers", lambda s: s["name"])
            choice = st.selectbox("Supplier", list(options) or ["(no suppliers)"], key="sc_supplier")
            body["supplier_id"] = options.get(choice)

        c1, c2, c3 = st.columns(3)

        if kind == "SIMULATION":
            what_if = WHAT_IFS[c1.selectbox("What if", list(WHAT_IFS), key="sc_whatif")]
            params = {
                "scenario": what_if,
                "disruption_days": c2.number_input("Disruption length (days, 0 = whole horizon)", 0, 365, 7, key="sc_days"),
                "demand_multiplier": c3.number_input("Demand multiplier", 0.1, 10.0, 1.5 if what_if == "demand_spike" else 1.0, key="sc_mult"),
                "horizon_days": c1.number_input("Horizon (days)", 7, 365, 30, key="sc_horizon"),
            }
        else:
            params = {
                "days": c1.number_input("Closed for (days)", 1, 365, 14, key="sc_closed"),
                "max_products": c2.number_input("Most exposed products to simulate", 1, 500, 200, key="sc_max"),
            }

        params["monte_carlo_runs"] = c3.number_input("Monte Carlo runs", 0, 200, 50, key="sc_runs")
        shared = st.checkbox("Share with my company (read-only for colleagues)", key="sc_shared")
        run = st.checkbox("Run now (large scopes are queued for the background worker)", value=True, key="sc_run")

        if st.button("Save scenario", type="primary", key="sc_save"):
            try:
                created = api.post("/scenarios", json={
                    **body, "name": name, "description": description or None, "parameters": params,
                    "visibility": "COMPANY" if shared else "PRIVATE", "run": run,
                }, timeout=600)
            except api.ApiError as exc:
                api.show_error(exc)
                return

            api.clear_cache()
            st.session_state.sc_selected = created["id"]
            st.success(f"Saved. Status: {created['status'].title()}.")
            st.rerun()


def _list(rows: list) -> None:
    if not rows:
        st.info("No scenarios yet. Create one above to save and compare what-ifs.")
        return

    df = pd.DataFrame([
        {
            "ID": r["id"], "Name": r["name"], "Kind": r["kind"].title(), "Scope": r["scope"].title(), "Status": r["status"].title(),
            "Progress": r["progress"], "Shared": "Company" if r["visibility"] == "COMPANY" else "Private",
            "Stockout prob. (avg)": _percent((r["metrics"] or {}).get("stockout_probability_avg")),
            "Finished": (r["finished_at"] or "")[:16].replace("T", " "),
        }
        for r in rows
    ])
    st.dataframe(
        df, hide_index=True, width="stretch",
        column_config={"Progress": st.column_config.ProgressColumn("Progress", min_value=0, max_value=100, format="%d%%")},
    )


def _detail(scenario_id: int, user: dict) -> None:
    scenario = api.get(f"/scenarios/{scenario_id}", cached=False)
    mine = scenario["created_by"] == user.get("id")
    can_change = _can_plan() and (mine or user.get("role") in ("OWNER", "ADMIN"))
    st.subheader(scenario["name"])
    st.caption(
        f"{scenario['kind'].title()} - {scenario['scope'].title()} - {scenario['status'].title()}"
        + (f" - {scenario['processed_items']} of {scenario['total_items']} products" if scenario["status"] in ACTIVE else "")
    )

    if scenario["description"]:
        st.write(scenario["description"])

    if scenario["status"] in ACTIVE:
        st.progress(int(scenario["progress"]) / 100, text=f"{scenario['progress']}%")

    if scenario["error"]:
        st.error(f"The run failed ({scenario['error']}).")

    if can_change:
        c1, c2, c3, c4 = st.columns(4)

        if scenario["status"] in ACTIVE:
            if c1.button("Cancel", key=f"sc_cancel_{scenario_id}"):
                api.post(f"/scenarios/{scenario_id}/cancel")
                st.rerun()
        elif c1.button("Run again", key=f"sc_run_{scenario_id}"):
            api.post(f"/scenarios/{scenario_id}/run", timeout=600)
            api.clear_cache()
            st.rerun()

        shared = c2.toggle("Shared with company", value=scenario["visibility"] == "COMPANY", key=f"sc_share_{scenario_id}")

        if shared != (scenario["visibility"] == "COMPANY"):
            api.patch(f"/scenarios/{scenario_id}", json={"visibility": "COMPANY" if shared else "PRIVATE"})
            api.clear_cache()
            st.rerun()

        if scenario["status"] != "RUNNING" and c3.button("Delete", key=f"sc_delete_{scenario_id}"):
            api.delete(f"/scenarios/{scenario_id}")
            api.clear_cache()
            st.session_state.pop("sc_selected", None)
            st.rerun()

    results = scenario.get("results")

    if not results:
        return

    m = results["metrics"]
    cur = m["base_currency"]
    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("Stockout probability", _percent(m["stockout_probability_avg"]), help="Average over the products; worst: " + _percent(m["stockout_probability_max"]))
    k2.metric("Lost sales", _money(m["lost_value"], cur), help=f"{format_number(m['lost_units'], 0)} units")
    k3.metric("Inventory value (avg)", _money(m["inventory_value_avg"], cur))
    k4.metric("Cost", _money(m["cost_total"], cur), help="Replenishment orders + holding + expired stock")
    k5.metric("Emissions (estimate)", "n/a" if m["emissions_tco2e"] is None else f"{float(m['emissions_tco2e']):,.2f} tCO2e")

    for note in results.get("notes", []):
        st.caption(note)

    if results["products"]:
        df = pd.DataFrame(results["products"])[
            ["product_code", "product_name", "risk", "stockout_probability", "lost_units", "lost_value", "cost_total", "emissions_tco2e"]
        ]
        st.dataframe(df, hide_index=True, width="stretch")

    if scenario["status"] == "SUCCEEDED":
        e1, e2 = st.columns(2)
        e1.download_button("Download PDF", api.get_bytes(f"/scenarios/{scenario_id}/export.pdf"), f"scenario-{scenario_id}.pdf", "application/pdf", key=f"sc_pdf_{scenario_id}")
        e2.download_button(
            "Download Excel", api.get_bytes(f"/scenarios/{scenario_id}/export.xlsx"), f"scenario-{scenario_id}.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key=f"sc_xlsx_{scenario_id}",
        )


def _compare(rows: list) -> None:
    finished = {f"#{r['id']} {r['name']}": r["id"] for r in rows if r["status"] == "SUCCEEDED"}

    if len(finished) < 2:
        st.caption("Compare needs at least two finished scenarios.")
        return

    chosen = st.multiselect("Scenarios to compare (the first is the baseline, up to 4)", list(finished), max_selections=4, key="sc_compare")

    if len(chosen) < 2:
        return

    try:
        result = api.get("/scenarios/compare", {"ids": ",".join(str(finished[c]) for c in chosen)}, cached=False)
    except api.ApiError as exc:
        api.show_error(exc)
        return

    names = [s["name"] for s in result["scenarios"]]
    cur = result["base_currency"]
    table = []

    for metric in result["metrics"]:
        row = {"Metric": metric["label"]}

        for index, name in enumerate(names):
            value = metric["values"][index]
            shown = _percent(value) if metric["unit"] == "ratio" else (_money(value, cur) if metric["unit"] == "money" else ("n/a" if value is None else f"{float(value):,.2f}"))
            delta = metric["delta_percent"][index]
            row[name] = shown + (f" ({delta:+.1f}%)" if delta is not None else "")

        table.append(row)

    st.dataframe(pd.DataFrame(table), hide_index=True, width="stretch")
    st.caption("Changes are against the first scenario. Emissions are an estimate.")

    c1, c2 = st.columns(2)

    for column, key, title, scale in (
        (c1, "stockout_probability_avg", "Stockout probability (average, %)", 100), (c2, "lost_value", f"Lost sales value ({cur})", 1),
    ):
        metric = next(m for m in result["metrics"] if m["key"] == key)
        values = [None if v is None else float(v) * scale for v in metric["values"]]

        with column:
            fig = create_figure(title, height=280)
            fig.add_bar(x=names, y=values, name=title)
            show_chart(fig)


def render_scenarios():
    page_header(
        "Scenarios",
        "Save what-if scenarios, run them (large ones in the background), compare up to four side by side, share them with your "
        "company and export them.",
        location_aware=False,
    )
    user = api.current_user()

    if _can_plan():
        _create_form()
    else:
        st.caption("Your role can view and compare scenarios shared with the company, but not create or run them.")

    rows = api.get("/scenarios", {"limit": 200}, cached=False)
    _list(rows)

    ids = {f"#{r['id']} {r['name']}": r["id"] for r in rows}

    if ids:
        labels = list(ids)
        current = st.session_state.get("sc_selected")
        index = next((i for i, label in enumerate(labels) if ids[label] == current), 0)
        choice = st.selectbox("Open a scenario", labels, index=index, key="sc_open")
        st.session_state.sc_selected = ids[choice]
        _detail(ids[choice], user)
        st.divider()
        st.subheader("Compare")
        _compare(rows)

    # Live progress while anything is queued or running.
    if any(r["status"] in ACTIVE for r in rows):
        time.sleep(REFRESH_SECONDS)
        st.rerun()
