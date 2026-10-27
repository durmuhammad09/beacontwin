"""
Demand forecast page.
"""

from datetime import date, timedelta

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import create_figure, location_params, page_header, product_picker, show_chart


METHOD_LABELS = {
    "holt_winters": "Holt-Winters (trend + weekly seasonality)",
    "holt": "Holt (damped trend)",
    "mean": "Average of history",
    "baseline_daily_demand": "Flat — product daily demand (no history yet)",
}


def _forecast_chart(history_x, history_y, forecast_x, forecast_rows, title):
    fig = create_figure(title, height=440)

    upper = [r["upper"] for r in forecast_rows]
    lower = [r["lower"] for r in forecast_rows]

    fig.add_scatter(x=forecast_x, y=upper, mode="lines", line={"width": 0}, showlegend=False, hoverinfo="skip")
    fig.add_scatter(
        x=forecast_x,
        y=lower,
        mode="lines",
        line={"width": 0},
        fill="tonexty",
        fillcolor="rgba(167,139,250,0.18)",
        name="95% interval",
        hoverinfo="skip",
    )

    if history_x:
        fig.add_scatter(
            x=history_x,
            y=history_y,
            mode="lines+markers",
            name="Actual demand",
            line={"width": 2, "color": "#38bdf8"},
            marker={"size": 4},
        )

    fig.add_scatter(
        x=forecast_x,
        y=[r["predicted_demand"] for r in forecast_rows],
        mode="lines+markers",
        name="Forecast",
        line={"width": 3, "dash": "dash", "color": "#a78bfa"},
        marker={"size": 5},
    )

    fig.update_yaxes(title="Units per day")
    show_chart(fig)


def _product_tab():
    c1, c2 = st.columns([3, 1])

    with c1:
        product_id = product_picker(key="forecast_product")

    with c2:
        days = st.number_input("Horizon (days)", min_value=1, max_value=180, value=28)

    if product_id is None:
        return

    try:
        result = api.get(f"/products/{product_id}/forecast", {"days": int(days), **location_params()})
    except api.ApiError as exc:
        api.show_error(exc)
        return

    rows = result["forecast"]
    total = sum(r["predicted_demand"] for r in rows)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Method", result["method"].replace("_", " ").title())
    m2.metric("History points", result["history_points"])
    m3.metric(f"Total demand, next {days} d", f"{total:,.0f}")
    m4.metric("In-sample error (MAE)", f"{result['mae']:,.1f}" if result.get("mae") is not None else "—")

    st.caption(METHOD_LABELS.get(result["method"], result["method"]))

    if result.get("note"):
        st.info(result["note"] + " Import demand history in Data Management for a real forecast.")

    history = result.get("history", [])
    history_x = [h["date"] for h in history]
    history_y = [h["quantity"] for h in history]

    start = date.fromisoformat(history_x[-1]) if history_x else date.today()
    forecast_x = [(start + timedelta(days=r["day"])).isoformat() for r in rows]

    _forecast_chart(history_x, history_y, forecast_x, rows, f"{result['product_name']} — demand forecast")

    with st.expander("Forecast table"):
        st.dataframe(
            pd.DataFrame(rows).assign(date=forecast_x)[["date", "predicted_demand", "lower", "upper"]],
            width="stretch",
            hide_index=True,
        )


def _adhoc_tab():
    st.caption("Paste any daily demand series to test the forecasting engine.")

    text = st.text_area(
        "Historical demand (comma or newline separated)",
        value="80, 90, 100, 110, 120, 130, 140",
    )
    days = st.number_input("Forecast days", min_value=1, max_value=365, value=14, key="adhoc_days")

    if not st.button("Generate forecast", type="primary"):
        return

    try:
        values = [float(x) for x in text.replace("\n", ",").split(",") if x.strip()]
    except ValueError:
        st.error("Please enter numbers only.")
        return

    try:
        result = api.post("/forecast", {"historical_demand": values, "forecast_days": int(days)})
    except api.ApiError as exc:
        api.show_error(exc)
        return

    st.caption(f"Method: {METHOD_LABELS.get(result['method'], result['method'])}")

    n = len(values)
    _forecast_chart(
        list(range(1, n + 1)),
        values,
        [n + r["day"] for r in result["forecast"]],
        result["forecast"],
        "Ad-hoc forecast",
    )


def render_forecast():
    page_header(
        "Demand Forecast",
        "Forecasts are fitted to each product's recorded daily demand.",
    )

    product_tab, adhoc_tab = st.tabs(["Product forecast", "Ad-hoc series"])

    with product_tab:
        _product_tab()

    with adhoc_tab:
        _adhoc_tab()
