"""
External signals (3.5): severe weather, natural disasters and news about your suppliers, matched to your suppliers
and locations. Events, why a supplier's risk score changed, and (admins) the weights, radii, minimum alert severity
and news feeds, with an on-demand refresh.
"""

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import load, page_header


SEVERITY_ICONS = {"CRITICAL": "🔴", "WARNING": "🟡", "INFO": "🔵"}


def render_external_signals():
    page_header(
        "External Signals",
        "Weather alerts, natural disasters and supplier news near your suppliers and locations. "
        "They raise alerts and add an external component to the supplier risk score.",
        location_aware=False,
    )

    settings = load("/signals/settings")

    if settings is None:
        return

    if not settings["server_enabled"]:
        st.info("External signals are switched off on this server (the operator sets SIGNALS_ENABLED=true).")

    c1, c2 = st.columns([3, 1])
    active = c1.toggle("Only events in progress", value=True)

    if api.is_admin() and c2.button("Refresh now", disabled=not settings["server_enabled"]):
        try:
            result = api.post("/signals/refresh")
        except api.ApiError as exc:
            api.show_error(exc)
        else:
            api.clear_cache()
            alerts = result.get("alerts", {})
            st.success(f"Updated. New alerts: {alerts.get('created', 0)}, resolved: {alerts.get('resolved', 0)}.")

    events = load("/external-events", {"active": active, "limit": 200})

    if events is None:
        return

    if not events:
        st.info("No outside event is near your suppliers or locations right now.")
    else:
        rows = [
            {
                "": SEVERITY_ICONS.get(e["severity"], ""), "Event": e["title"], "Type": e["type"].title(),
                "Source": e["provider"].upper(), "Since": (e["starts_at"] or "")[:10], "Until": (e["ends_at"] or "")[:10],
                "Touches": ", ".join(
                    f"{m['node_name']}" + (f" ({m['distance_km']:.0f} km)" if m["distance_km"] is not None else "")
                    for m in e["matches"]
                ),
                "Link": e["source_url"],
            }
            for e in events
        ]
        st.dataframe(
            pd.DataFrame(rows), hide_index=True, width="stretch",
            column_config={"Link": st.column_config.LinkColumn("Source link", display_text="open")},
        )

    for line in settings["attribution"]:
        st.caption(line)

    st.caption(
        "Alerts and scores are indications from public feeds, not official warnings; follow your local authorities."
    )
    _explanations()
    _settings(settings)


def _explanations() -> None:
    rows = load("/supplier-risk")

    if not rows:
        return

    changed = [r for r in rows if r.get("explanation")]

    if not changed:
        return

    st.markdown("### Why supplier scores changed")

    for r in sorted(changed, key=lambda r: -r["risk_score"]):
        st.markdown(f"**{r['supplier_name']}** ({r['risk']}): {r['explanation']}")


def _settings(settings: dict) -> None:
    if not api.is_admin():
        return

    with st.expander("Settings (administrators)"):
        weight = st.slider(
            "External risk weight", 0.0, 1.0, float(settings["external_risk_weight"]), 0.05,
            help="How much matched events raise a supplier's risk score. 0 switches the external component off.",
        )
        c1, c2, c3 = st.columns(3)
        weather = c1.number_input("Weather radius (km)", 0.0, 2000.0, float(settings["weather_radius_km"]), 10.0)
        disaster = c2.number_input("Disaster radius (km)", 0.0, 2000.0, float(settings["disaster_radius_km"]), 10.0)
        severities = ["INFO", "WARNING", "CRITICAL"]
        minimum = c3.selectbox("Alert from severity", severities, index=severities.index(settings["alert_min_severity"]))
        feeds = st.text_area(
            f"News feeds (one https RSS / Atom URL per line, up to {settings['max_news_feeds']})",
            "\n".join(settings["news_feeds"]),
            help=f"Supplier names of at least {settings['min_name_length']} characters are matched as whole words.",
        )
        enabled = st.checkbox("Signals enabled for this company", value=settings["enabled"])

        if st.button("Save settings", type="primary"):
            try:
                api.put("/signals/settings", {
                    "external_risk_weight": weight, "weather_radius_km": weather, "disaster_radius_km": disaster,
                    "alert_min_severity": minimum, "enabled": enabled,
                    "news_feeds": [line.strip() for line in feeds.splitlines() if line.strip()],
                })
            except api.ApiError as exc:
                api.show_error(exc)
            else:
                api.clear_cache()
                st.success("Saved.")
