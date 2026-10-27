"""
Supply network map (3.4): suppliers and locations on a map coloured by risk, lanes sized by volume, node
details (products, open purchase orders) and disruption mode ("what if this node is closed for N days").

The map is a pydeck deck on a free MapLibre-compatible basemap (CARTO Positron, built from OpenStreetMap
data; no API key). The future web frontend uses MapLibre GL JS against the same GET /network API.
"""

import math
from typing import List, Optional, Tuple

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import RISK_COLORS, format_number, load, page_header, risk_label


# Free vector basemap (no key). Attribution is required by OpenStreetMap and CARTO.
BASEMAP_STYLE = "https://basemaps.cartocdn.com/gl/positron-gl-style/style.json"
ATTRIBUTION = "Basemap: © OpenStreetMap contributors © CARTO"

EDGE_COLORS = {"lane": [30, 64, 175, 170], "potential": [148, 163, 184, 90], "transfer": [14, 165, 233, 150]}
MIN_WIDTH, MAX_WIDTH = 1.5, 14.0


def hex_to_rgb(color: str) -> List[int]:
    color = color.lstrip("#")
    return [int(color[i:i + 2], 16) for i in (0, 2, 4)]


def node_rows(nodes: List[dict]) -> List[dict]:
    """Nodes with coordinates, as map points: colour from the risk, bigger when more is at stake."""

    rows = []

    for n in nodes:
        if not n["has_coordinates"]:
            continue

        orders = n["metrics"].get("open_orders", 0)
        rows.append(
            {
                "id": n["id"], "name": n["name"], "type": n["type"].title(), "risk": risk_label(n["risk"]),
                "reason": n["risk_reason"], "lon": n["longitude"], "lat": n["latitude"],
                "color": hex_to_rgb(RISK_COLORS.get(n["risk"], RISK_COLORS["UNKNOWN"])) + [220],
                "radius": 9 + min(orders, 20) * 0.6,
            }
        )

    return rows


def edge_rows(edges: List[dict], nodes: List[dict]) -> List[dict]:
    """Edges whose two ends are placed; width grows with the volume (square root, so one huge lane does not hide the rest)."""

    where = {n["id"]: (n["longitude"], n["latitude"]) for n in nodes if n["has_coordinates"]}
    volume = {e["id"]: float(e.get("quantity") or 0) for e in edges}
    peak = {kind: max([volume[e["id"]] for e in edges if e["kind"] == kind] or [0]) for kind in EDGE_COLORS}
    rows = []

    for e in edges:
        if e["source"] not in where or e["target"] not in where:
            continue

        share = math.sqrt(volume[e["id"]] / peak[e["kind"]]) if peak[e["kind"]] > 0 else 0.0
        width = MIN_WIDTH if e["kind"] == "potential" else MIN_WIDTH + (MAX_WIDTH - MIN_WIDTH) * share
        late = e.get("on_time_pct")
        rows.append(
            {
                "id": e["id"], "kind": e["kind"], "source": list(where[e["source"]]), "target": list(where[e["target"]]),
                "width": round(width, 2), "color": EDGE_COLORS[e["kind"]],
                "text": _edge_text(e, late),
            }
        )

    return rows


def _edge_text(e: dict, on_time: Optional[float]) -> str:
    if e["kind"] == "lane":
        lead = e.get("lead_time_actual_days")
        return (
            f"{e['orders']} orders, {format_number(e['quantity'])} units"
            + (f", on time {on_time:.0f}%" if on_time is not None else "")
            + (f", lead time {lead} d (promised {e.get('lead_time_promised_days')} d)" if lead is not None else "")
        )

    if e["kind"] == "transfer":
        return f"{e['orders']} transfers, {format_number(e['quantity'])} units, {e['products']} products"

    return f"Possible lane: {e['products']} products on offer, lead time {e['lead_time_days']} d"


def view_center(points: List[dict]) -> Tuple[float, float, float]:
    """(latitude, longitude, zoom) that roughly fits the points."""

    if not points:
        return 20.0, 0.0, 1.0

    lats, lons = [p["lat"] for p in points], [p["lon"] for p in points]
    span = max(max(lats) - min(lats), (max(lons) - min(lons)) * 0.6, 0.5)
    zoom = max(1.0, min(10.0, math.log2(360.0 / span) - 0.5))
    return (max(lats) + min(lats)) / 2, (max(lons) + min(lons)) / 2, zoom


SEVERITY_COLORS = {"CRITICAL": [220, 38, 38], "WARNING": [245, 158, 11], "INFO": [59, 130, 246]}


def event_rows(events: List[dict]) -> List[dict]:
    """3.5: active matched outside events with a position, as translucent circles of their real radius (metres)."""

    return [
        {
            "id": f"event:{e['id']}", "name": e["title"], "type": e["type"].title(), "risk": e["severity"].title(),
            "reason": f"Source {e['provider'].upper()}, radius {e['effective_radius_km']:.0f} km",
            "text": (e["source_url"] or ""), "lon": e["longitude"], "lat": e["latitude"],
            "color": SEVERITY_COLORS.get(e["severity"], SEVERITY_COLORS["INFO"]) + [70],
            "radius_m": max(e["effective_radius_km"], 1.0) * 1000.0,
        }
        for e in events if e.get("latitude") is not None and e.get("longitude") is not None
    ]


def build_deck(nodes: List[dict], edges: List[dict], events: Optional[List[dict]] = None):
    import pydeck as pdk

    points, lines = node_rows(nodes), edge_rows(edges, nodes)
    zones = event_rows(events or [])
    lat, lon, zoom = view_center(points)
    layers = []

    if zones:
        layers.append(
            pdk.Layer(
                "ScatterplotLayer", data=pd.DataFrame(zones), get_position="[lon, lat]", get_fill_color="color",
                get_radius="radius_m", radius_units="meters", stroked=False, pickable=True,
            )
        )

    if lines:
        layers.append(
            pdk.Layer(
                "LineLayer", data=pd.DataFrame(lines), get_source_position="source", get_target_position="target",
                get_width="width", get_color="color", width_units="pixels", pickable=True,
            )
        )

    if points:
        layers.append(
            pdk.Layer(
                "ScatterplotLayer", data=pd.DataFrame(points), get_position="[lon, lat]", get_fill_color="color",
                get_radius="radius", radius_units="pixels", get_line_color=[255, 255, 255], line_width_min_pixels=2,
                stroked=True, pickable=True,
            )
        )

    return pdk.Deck(
        layers=layers, initial_view_state=pdk.ViewState(latitude=lat, longitude=lon, zoom=zoom),
        map_provider="carto", map_style=BASEMAP_STYLE,
        tooltip={"text": "{name} ({type})\nRisk: {risk}\n{reason}\n{text}"},
    )


def render_network_map():
    page_header(
        "Supply Network",
        "Suppliers and locations on a map, coloured by risk. Line width shows order or transfer volume. "
        "Select a node to see its products and open purchase orders, or close it for a few days to see what breaks.",
        location_aware=False,
    )

    days = st.select_slider("Volume window (days)", options=[30, 60, 90, 180, 365], value=90)
    network = load("/network", {"days": days})

    if network is None:
        return

    nodes, edges = network["nodes"], network["edges"]
    summary = network["summary"]

    if not any(n["type"] == "supplier" for n in nodes) and len(nodes) <= 1:
        st.info("Add suppliers and locations (with latitude and longitude, or an address to geocode) to see the network.")
        return

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Suppliers", summary["suppliers"])
    c2.metric("Locations", summary["locations"])
    c3.metric("Lanes with orders", summary["lanes"])
    c4.metric("Not on the map", summary["nodes_without_coordinates"])

    if summary["purchase_orders_truncated"]:
        st.warning("Very many purchase orders in this window: lane volumes cover the most recent ones only.")

    events = network.get("events", [])
    _map(nodes, edges, events)
    _events(events)
    _unplaced(nodes)
    selected = _inspector(nodes)

    if selected is not None:
        _details(selected)
        _disruption(selected, network["base_currency"])


def _map(nodes: List[dict], edges: List[dict], events: Optional[List[dict]] = None) -> None:
    if not any(n["has_coordinates"] for n in nodes):
        st.info("No node has coordinates yet. Enter latitude and longitude on suppliers and locations, or geocode their addresses below.")
        return

    st.pydeck_chart(build_deck(nodes, edges, events), width="stretch")
    st.caption(
        f"{ATTRIBUTION}. Circles: nodes by risk (red high, amber medium, green low, grey unknown). "
        "Dark blue lines: purchase-order lanes; light blue: location transfers; thin grey: possible lanes from supplier offers. "
        "Large translucent discs: outside events (weather, disasters) matched to your network, red critical, amber warning, blue info."
    )


def _events(events: List[dict]) -> None:
    if not events:
        return

    with st.expander(f"Outside events touching your network ({len(events)})", expanded=False):
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Event": e["title"], "Severity": e["severity"].title(), "Source": e["provider"].upper(),
                        "Nodes": len(e["node_ids"]), "Radius (km)": e["effective_radius_km"], "Link": e["source_url"],
                    }
                    for e in events
                ]
            ),
            hide_index=True, width="stretch",
            column_config={"Link": st.column_config.LinkColumn("Source link", display_text="open")},
        )
        st.caption("Details and settings: External Signals. Sources: NWS (weather.gov), GDACS (gdacs.org).")


def _unplaced(nodes: List[dict]) -> None:
    missing = [n for n in nodes if not n["has_coordinates"]]

    if not missing and not api.is_admin():
        return

    with st.expander(f"Nodes without coordinates ({len(missing)})", expanded=False):
        if missing:
            st.dataframe(
                pd.DataFrame(
                    [{"Type": n["type"].title(), "Name": n["name"], "Risk": risk_label(n["risk"]), "Place": n["city"] or ""} for n in missing]
                ),
                hide_index=True, width="stretch",
            )
            st.caption("Set latitude and longitude under Administration, or geocode their addresses.")

        if api.is_admin() and st.button("Geocode addresses (up to 10 lookups)"):
            try:
                result = api.post("/network/geocode", {"limit": 10})
            except api.ApiError as exc:
                api.show_error(exc)
                return

            st.success(
                f"Found {result['geocoded']} new, {result['from_cache']} from cache, {result['not_found']} not found; "
                f"{result['remaining']} left."
            )

            if result["error"]:
                st.warning(result["error"])


def _inspector(nodes: List[dict]) -> Optional[dict]:
    labels = {f"{n['type'].title()}: {n['name']}": n for n in sorted(nodes, key=lambda n: (n["type"], n["name"]))}
    choice = st.selectbox("Inspect a node", ["(none)"] + list(labels), key="network_node")
    return labels.get(choice)


def _details(node: dict) -> None:
    st.subheader(f"{node['name']} · {risk_label(node['risk'])}")
    st.caption(node["risk_reason"])

    external = node.get("external_risk")

    if external and external["explanation"]:
        st.info(external["explanation"])
    details = load(f"/network/nodes/{node['type']}/{node['ref_id']}")

    if details is None:
        return

    left, right = st.columns(2)

    with left:
        st.markdown(f"**Products** ({details['products_total']})")

        if details["products"]:
            st.dataframe(pd.DataFrame(details["products"]), hide_index=True, width="stretch")
        else:
            st.caption("None.")

    with right:
        st.markdown(f"**Open purchase orders** ({details['open_orders_total']})")

        if details["open_orders"]:
            st.dataframe(
                pd.DataFrame(details["open_orders"])[["id", "product_code", "quantity", "expected_date", "location_code", "overdue"]],
                hide_index=True, width="stretch",
            )
        else:
            st.caption("None.")

    if details["products_total"] > len(details["products"]) or details["open_orders_total"] > len(details["open_orders"]):
        st.caption("Lists show the first 200 rows.")


def _disruption(node: dict, currency: str) -> None:
    st.subheader("Disruption mode")
    st.caption(
        "Close this node and run the scenario simulation for every product it affects. A supplier cannot ship "
        "(no orders, shipments due are lost); a location is closed (serves nothing, shipments wait). "
        "Nothing is saved."
    )
    c1, c2, c3 = st.columns(3)
    days = c1.number_input("Closed for (days)", min_value=1, max_value=365, value=14)
    products = c2.number_input("Max products simulated", min_value=1, max_value=500, value=200)
    runs = c3.select_slider("Monte Carlo runs", options=[0, 25, 50, 100, 200], value=50)

    if not st.button(f"Close {node['name']} for {days} days", type="primary", width="stretch"):
        return

    with st.spinner("Simulating every affected product..."):
        try:
            result = api.post(
                "/network/disruption",
                {
                    "node_type": node["type"], "node_id": node["ref_id"], "days": int(days),
                    "max_products": int(products), "monte_carlo_runs": int(runs),
                },
            )
        except api.ApiError as exc:
            api.show_error(exc)
            return

    s = result["summary"]
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Revenue at risk", f"{format_number(s['revenue_at_risk'])} {currency}")
    m2.metric("Products impacted", f"{s['impacted_products']} of {s['affected_products']}")
    m3.metric("Lost units", format_number(s["lost_units"]))
    m4.metric("Locations affected", s["impacted_locations"])
    st.caption(result["scenario"]["assumptions"])

    if s["truncated"]:
        st.warning(f"Only the {s['simulated_products']} most exposed of {s['affected_products']} products were simulated.")

    if s["revenue_unknown_products"]:
        st.warning(f"{s['revenue_unknown_products']} impacted products have no exchange rate to {currency}: their revenue is not counted.")

    if s["blocked_open_orders"]:
        st.caption(f"{s['blocked_open_orders']} open purchase orders ({format_number(s['blocked_open_quantity'])} units) are affected.")

    rows = [r for r in result["products"] if r["impacted"]]

    if rows:
        df = pd.DataFrame(rows)
        df["risk"] = df["risk"].map(risk_label)
        st.dataframe(
            df[["product_code", "product_name", "risk", "stockout_day", "stockout_probability", "additional_lost_units", "revenue_at_risk", "has_alternative"]]
            .rename(columns={
                "product_code": "Product", "product_name": "Name", "risk": "Risk", "stockout_day": "Stockout day",
                "stockout_probability": "Stockout probability", "additional_lost_units": "Lost units",
                "revenue_at_risk": f"Revenue at risk ({currency})", "has_alternative": "Has other supplier",
            }),
            hide_index=True, width="stretch",
        )
    else:
        st.success("No product loses sales in this scenario.")

    if result["locations"]:
        with st.expander("Locations affected"):
            st.dataframe(pd.DataFrame(result["locations"]), hide_index=True, width="stretch")
