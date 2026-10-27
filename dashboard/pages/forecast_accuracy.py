"""
Forecast accuracy page: WMAPE, bias and interval coverage of the published forecasts,
the least accurate products, the trend over time and the model chosen per product.
"""

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import create_figure, load, location_params, page_header, show_chart


def _pct(value) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def render_forecast_accuracy():
    page_header(
        "Forecast Accuracy",
        "Forecasts are saved every night and compared with the demand that really happened. "
        "WMAPE is the share of demand the forecasts missed by; bias above 0 means over-forecasting.",
    )

    window = st.select_slider("Look back", options=[7, 30, 90], value=30, format_func=lambda d: f"{d} days")
    report = load("/forecast-accuracy", {**location_params(), "window_days": window, "limit": 20})

    if report is None:
        return

    summary = report["summary"]

    if not summary or not summary["n_points"]:
        st.info("No accuracy figures yet. Forecasts are published by the nightly job and judged once the demand they predicted is recorded.")
        return

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("WMAPE", _pct(summary["wmape"]), help="Sum of absolute errors / total demand. Lower is better.")
    c2.metric("MAPE", _pct(summary["mape"]), help="Average percentage error on days with demand (zero-demand days are left out).")
    c3.metric("Bias", _pct(summary["bias"]), help="Positive: forecasts too high. Negative: too low.")
    c4.metric("95% interval coverage", _pct(summary["coverage"]), help="Share of days the actual demand fell inside the forecast range (about 95% is ideal).")
    st.caption(f"As of {report['as_of']}: {summary['products']} product(s), {summary['n_points']} forecast days.")

    trend = api.get("/forecast-accuracy/trend", {"window_days": window, "days": 180})

    if trend:
        df = pd.DataFrame(trend)
        df["as_of"] = pd.to_datetime(df["as_of"])
        fig = create_figure(f"WMAPE over time ({window}-day window)", height=300)
        fig.add_scatter(x=df["as_of"], y=df["wmape"] * 100, mode="lines+markers", name="WMAPE %",
                        hovertemplate="%{x|%Y-%m-%d}: %{y:.1f}%<extra></extra>")
        fig.update_yaxes(title="WMAPE (%)", rangemode="tozero")
        show_chart(fig)

    st.subheader("Least accurate products")
    worst = report["worst_products"]

    if worst:
        df = pd.DataFrame(worst)
        for col in ("wmape", "mape", "bias", "coverage"):
            df[col] = df[col].map(_pct)
        st.dataframe(
            df[["product_code", "product_name", "total_demand", "wmape", "mape", "bias", "coverage", "n_points"]],
            hide_index=True, use_container_width=True,
        )
    else:
        st.write("No product had demand in this window.")

    st.subheader("By model")
    models = pd.DataFrame(report["by_model"])

    if not models.empty:
        for col in ("wmape", "mape", "bias", "coverage"):
            models[col] = models[col].map(_pct)
        st.dataframe(models, hide_index=True, use_container_width=True)

    st.subheader("Chosen model per product")
    chosen = api.get("/forecast-models", {"limit": 200})

    if chosen:
        st.dataframe(pd.DataFrame(chosen)[["product_id", "model", "reason", "selected_at"]], hide_index=True, use_container_width=True)
    else:
        st.caption("No model has been chosen yet; products use the automatic model until the nightly job backtests them.")
