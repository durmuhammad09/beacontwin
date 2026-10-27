"""
Reusable dashboard components and helpers.
"""

from typing import Any, Optional

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from dashboard import api


RISK_COLORS = {
    "CRITICAL": "#dc2626",
    "HIGH": "#ef4444",
    "MEDIUM": "#f59e0b",
    "LOW": "#22c55e",
    "UNKNOWN": "#64748b",
}

RISK_ICONS = {
    "CRITICAL": "⛔",
    "HIGH": "🔴",
    "MEDIUM": "🟡",
    "LOW": "🟢",
    "UNKNOWN": "⚪",
}

RISK_ORDER = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"]

PLOTLY_CONFIG = {"displayModeBar": False, "responsive": True}


# ============================================================
# TEXT
# ============================================================

def page_header(title: str, subtitle: str, location_aware: bool = True) -> None:
    st.title(title)
    st.caption(subtitle)

    if location_aware:
        label = st.session_state.get("location_label")
        st.markdown(
            f"**Viewing:** {label}" if label else "**Viewing:** all locations (network totals)"
        )


# ============================================================
# LOCATION FILTER
# ============================================================

def location_id() -> Optional[int]:
    """The location chosen in the sidebar, or None for the whole network."""

    return st.session_state.get("location_id")


def location_params() -> dict:
    """Query parameters for the current location filter."""

    lid = location_id()
    return {"location_id": lid} if lid is not None else {}


def risk_label(risk: Optional[str]) -> str:
    risk = (risk or "UNKNOWN").upper()
    return f"{RISK_ICONS.get(risk, '⚪')} {risk}"


def format_number(value: Any, decimals: int = 0) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"

    if decimals == 0 or number.is_integer():
        return f"{number:,.0f}"

    return f"{number:,.{decimals}f}"


def require_admin_notice() -> bool:
    """
    Returns True if the user can edit; otherwise shows a notice.
    """

    if api.is_admin():
        return True

    st.info("You have read-only access. Ask an owner or admin to make changes.")
    return False


# ============================================================
# DATA
# ============================================================

def load(path: str, params: Optional[dict] = None) -> Any:
    """
    GET with error display. Returns None on failure.
    """

    try:
        return api.get(path, params=params)
    except api.ApiError as exc:
        api.show_error(exc)
        return None


PAGE_SIZE = 5000  # the API's maximum page size


def load_all(path: str, params: Optional[dict] = None) -> Optional[list]:
    """
    GET every page of a paginated list endpoint. Returns None on failure.
    """

    rows = []
    offset = 0

    while True:
        page = load(path, {**(params or {}), "limit": PAGE_SIZE, "offset": offset})

        if page is None:
            return None

        rows.extend(page)

        if len(page) < PAGE_SIZE:
            return rows

        offset += PAGE_SIZE


def product_options() -> dict:
    """
    {"CODE — Name": product_id} for every product in the company.
    """

    products = load_all("/products") or []

    return {f"{p['product_code']} — {p['name']}": p["id"] for p in products}


def product_picker(label: str = "Product", key: str = "product_picker") -> Optional[int]:
    options = product_options()

    if not options:
        st.warning("No products yet. Add products in Data Management first.")
        return None

    choice = st.selectbox(label, list(options.keys()), key=key)
    return options.get(choice)


def with_risk_labels(df: pd.DataFrame, *columns: str) -> pd.DataFrame:
    df = df.copy()

    for column in columns:
        if column in df.columns:
            df[column] = df[column].map(risk_label)

    return df


def risk_counts(rows: list, key: str = "risk") -> dict:
    counts = {level: 0 for level in RISK_ORDER}

    for row in rows:
        level = (row.get(key) or "UNKNOWN").upper()
        counts[level] = counts.get(level, 0) + 1

    return counts


# ============================================================
# CHARTS
# ============================================================

def create_figure(title: str = "", height: int = 350) -> go.Figure:
    fig = go.Figure()

    fig.update_layout(
        title={"text": title, "font": {"size": 16, "color": "#f8fafc"}},
        height=height,
        paper_bgcolor="#0d131d",
        plot_bgcolor="#0d131d",
        font={"color": "#cbd5e1", "family": "Inter, Segoe UI, Arial"},
        margin={"l": 55, "r": 25, "t": 55 if title else 20, "b": 50},
        xaxis={"showgrid": False, "zeroline": False, "color": "#94a3b8"},
        yaxis={"showgrid": True, "gridcolor": "#1e293b", "zeroline": False, "color": "#94a3b8"},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "xanchor": "right", "x": 1},
        hovermode="x unified",
    )

    return fig


def show_chart(fig: go.Figure) -> None:
    st.plotly_chart(fig, width="stretch", config=PLOTLY_CONFIG)


def risk_bar_chart(counts: dict, title: str) -> None:
    levels = [level for level in RISK_ORDER if counts.get(level)]

    if not levels:
        empty_chart("No data")
        return

    fig = create_figure(title, height=300)
    fig.add_bar(
        x=levels,
        y=[counts[level] for level in levels],
        text=[counts[level] for level in levels],
        textposition="outside",
        marker={"color": [RISK_COLORS[level] for level in levels]},
        hovertemplate="%{x}: %{y}<extra></extra>",
    )
    fig.update_layout(hovermode="closest", showlegend=False)
    show_chart(fig)


def empty_chart(message: str, height: int = 300) -> None:
    fig = create_figure(height=height)
    fig.update_layout(
        xaxis={"visible": False},
        yaxis={"visible": False},
        annotations=[
            {
                "text": message,
                "xref": "paper",
                "yref": "paper",
                "x": 0.5,
                "y": 0.5,
                "showarrow": False,
                "font": {"size": 14, "color": "#94a3b8"},
            }
        ],
    )
    show_chart(fig)
