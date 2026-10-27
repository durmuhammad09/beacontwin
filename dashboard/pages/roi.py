"""
Executive / ROI page (3.8): what the product is worth - stockouts avoided, revenue protected, working capital
freed, forecast accuracy gained - per month, against the onboarding baseline. Every tile says whether it is
measured or an estimate, shows its method, and expands into the products, alerts and orders behind it.
"""

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import create_figure, format_number, page_header, show_chart

TILES = [
    ("stockouts_avoided", "Stockouts avoided"),
    ("revenue_protected", "Revenue protected"),
    ("working_capital_freed", "Working capital freed"),
    ("forecast_accuracy_improvement", "Forecast accuracy change"),
]
EXTRA = [("stockouts_predicted", "Stockouts predicted"), ("excess_reduced", "Excess inventory reduced")]
LABELS = {"estimate": "Estimated", "measured": "Measured"}


def _value(metric: dict) -> str:
    value = metric["value"]

    if value is None:
        return "n/a"

    if metric["unit"] == "money":
        return f"{metric['currency']} {format_number(value, 0)}"

    if metric["unit"] == "percentage_points":
        return f"{value:+.1f} pts"

    return format_number(value)


def _numeric(metric: dict):
    return None if metric["value"] is None else float(metric["value"])


def _tile(column, name: str, title: str, metric: dict, previous: dict) -> None:
    delta = None
    now, before = _numeric(metric), _numeric(previous) if previous else None

    if now is not None and before is not None and name in ("stockouts_avoided", "revenue_protected", "stockouts_predicted"):
        delta = f"{now - before:+,.0f} vs previous month"

    column.metric(title, _value(metric), delta=delta, help=metric["method"])
    column.caption(f"{LABELS.get(metric['label'], metric['label'])}" + (f" - {metric['note']}" if metric.get("note") else ""))


def _details(name: str, title: str, month: str) -> None:
    with st.expander(f"{title}: the records behind this number"):
        try:
            details = api.get(f"/roi/metrics/{name}/details", {"month": month, "limit": 500})
        except api.ApiError as exc:
            api.show_error(exc)
            return

        st.caption(f"{LABELS.get(details['label'], details['label'])}. {details['method']}")

        if details.get("baseline"):
            base = details["baseline"]
            st.caption(f"Baseline captured {base['as_of']} ({base['source'].replace('_', ' ').lower()}).")

        if not details["items"]:
            st.write("Nothing to show for this month.")
            return

        df = pd.DataFrame(details["items"])
        st.dataframe(df, hide_index=True, use_container_width=True)
        st.caption(f"{details['total']} record(s); showing {len(details['items'])}.")


def _trend(rows: list, name: str, title: str) -> None:
    points = [(m["month"], m["metrics"][name]["value"]) for m in rows if m["metrics"][name]["value"] is not None]

    if len(points) < 2:
        return

    df = pd.DataFrame(points, columns=["month", "value"])
    df["value"] = df["value"].astype(float)
    fig = create_figure(f"{title} per month", height=260)
    fig.add_bar(x=df["month"], y=df["value"], name=title)
    show_chart(fig)


def render_roi():
    page_header(
        "Executive ROI",
        "The money value of the platform, month by month. Figures marked Estimated rest on stated assumptions and are "
        "not audited results; Measured figures are read straight from stored data.",
        location_aware=False,
    )

    try:
        summary = api.get("/roi/summary")
    except api.ApiError as exc:
        api.show_error(exc)
        return

    rows = summary["months"]
    base = summary["baseline"]

    if base is None:
        st.info(
            "No baseline yet. It is captured automatically after your first stock import (or from the first nightly "
            "snapshot), and improvements are measured against it."
        )
    else:
        st.caption(
            f"Baseline captured {base['as_of']} ({base['source'].replace('_', ' ').lower()}): inventory "
            f"{base['currency']} {format_number(base['inventory_value'], 0)}, excess "
            f"{base['currency']} {format_number(base['excess_value'], 0)}"
            + (f", forecast WMAPE {base['forecast_wmape'] * 100:.1f}%" if base.get("forecast_wmape") is not None else "")
            + "."
        )

    months = [m["month"] for m in rows][::-1]
    month = st.selectbox("Month", months, index=0)
    index = next(i for i, m in enumerate(rows) if m["month"] == month)
    data, previous = rows[index], rows[index - 1] if index else None

    if not data["snapshot_days"]:
        st.warning("No nightly snapshots exist for this month, so there is nothing to measure yet.")

    columns = st.columns(len(TILES))

    for column, (name, title) in zip(columns, TILES, strict=True):
        _tile(column, name, title, data["metrics"][name], previous["metrics"][name] if previous else None)

    columns = st.columns(len(EXTRA))

    for column, (name, title) in zip(columns, EXTRA, strict=True):
        _tile(column, name, title, data["metrics"][name], previous["metrics"][name] if previous else None)

    st.subheader("Trend")
    tabs = st.tabs([title for _, title in TILES])

    for tab, (name, title) in zip(tabs, TILES, strict=True):
        with tab:
            _trend(rows, name, title)

    st.subheader("Where the numbers come from")

    for name, title in TILES + EXTRA:
        _details(name, title, month)

    st.subheader("Report")
    c1, c2 = st.columns(2)

    try:
        pdf = api.get_bytes("/roi/report.pdf", {"month": month})
        c1.download_button("Download the PDF summary", pdf, file_name=f"roi-summary-{month}.pdf", mime="application/pdf")
    except api.ApiError as exc:
        api.show_error(exc)

    if api.is_admin():
        try:
            enabled = api.get("/roi/settings", cached=False)["monthly_email"]
        except api.ApiError:
            enabled = True

        choice = c2.checkbox("Email the monthly summary to owners and admins", value=enabled, key="roi_email")

        if choice != enabled:
            try:
                api.put("/roi/settings", {"monthly_email": choice})
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)

    if api.is_owner():
        with st.expander("Reset the baseline"):
            st.write(
                "Replaces the baseline with your figures as they are today. Use it after loading your full stock and "
                "demand history. Earlier improvements are then measured from the new baseline. This is recorded in the audit log."
            )

            if st.button("Recapture baseline now", key="roi_recapture"):
                try:
                    api.post("/roi/baseline/recapture")
                    st.success("Baseline recaptured.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)
