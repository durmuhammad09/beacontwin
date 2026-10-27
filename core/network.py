"""
Supply network map (3.4): the company's suppliers and locations as nodes with coordinates and current
risk, the lanes between them as edges, node details, and "disruption mode" (what if this node is shut
for N days).

Nodes
    supplier:<id>   risk = the supplier risk rule (reliability, lead time) on the company's thresholds.
    location:<id>   risk = how many of its stocked products are at HIGH risk (coverage and stockout):
                    HIGH when at least 20% are, MEDIUM when any is HIGH or 25% are MEDIUM, else LOW
                    (UNKNOWN when nothing is stocked there).
    Nodes without coordinates are returned with latitude / longitude null (the UI lists them aside).
    Customers and regions are not modelled yet (see README, limitations).

Edges
    lane       supplier -> location, from purchase orders placed in the last `days` days (cancelled
               ones excluded): orders, quantity, value (base currency), actual vs promised lead time and
               on-time share of the received orders.
    potential  supplier -> location where the supplier has an active offer (or is the preferred supplier)
               for a product stocked at the location but no order was placed in the window (drawn dashed).
    transfer   location -> location, from transfer orders in the window: orders, quantity, products.

Efficiency: a fixed number of grouped queries plus one pass over the window's purchase orders (columns
only, capped at MAX_PO_ROWS), one risk context (the same one the inventory risk report uses), no query
per node or edge.

Disruption: services.simulate_product is run for every affected product and the results are aggregated:
    supplier   scenario "supplier_failure" (no orders can be placed, shipments due in the window are lost)
               for every product whose current source (the offer inventory risk assumes: preferred, else
               fastest) is the supplier. Worst case: other suppliers with an offer are reported
               (has_alternative) but not assumed to cover.
    location   scenario "location_closed" (nothing is served, no orders placed, shipments wait and arrive
               on reopening) at that location, for every product stocked or with demand there.
Products are simulated in order of exposure (daily demand x price) up to max_products; the rest are
counted (truncated). Revenue at risk is the sum of each product's additional lost sales x selling price in
the base currency, versus the undisrupted baseline (exact Decimal).
"""

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from core import risk as risk_rules
from core import external_signals, services, stock
from core.errors import NotFoundError
from core.money import ZERO, dec, q4
from core.money import total as exact_sum
from database.models import (
    PO_INBOUND_STATUSES,
    PO_PLACED_STATUSES,
    Location,
    Product,
    PurchaseOrder,
    Supplier,
    SupplierProduct,
    TransferOrder,
)
from database.session import utcnow


NODE_TYPES = ("supplier", "location")
DEFAULT_WINDOW_DAYS = 90
MAX_PO_ROWS = 200_000
MAX_POTENTIAL_EDGES = 5_000
DETAIL_LIMIT = 200
HIGH_SHARE = 0.20  # location is HIGH when this share of its products is
MEDIUM_SHARE = 0.25

DISRUPTION_DEFAULT_PRODUCTS = 200
DISRUPTION_MAX_PRODUCTS = 500
DISRUPTION_RUNS = 50

# 3.9: what is still to arrive on an open order, and the date the supplier promised.
_OPEN_QUANTITY = PurchaseOrder.quantity - PurchaseOrder.quantity_received
_PROMISED = func.coalesce(PurchaseOrder.confirmed_date, PurchaseOrder.expected_date)


def _node_id(kind: str, ref: int) -> str:
    return f"{kind}:{ref}"


def _score(risk: str) -> int:
    return risk_rules.RISK_SCORES.get(risk, 0)


# ============================================================
# NODES
# ============================================================

def _location_risk(high: int, medium: int, total: int):
    if total == 0:
        return "UNKNOWN", "No stock or demand recorded here"

    if high / total >= HIGH_SHARE:
        return "HIGH", f"{high} of {total} products are at high risk"

    if high > 0 or medium / total >= MEDIUM_SHARE:
        return "MEDIUM", f"{high} high and {medium} medium risk products out of {total}"

    return "LOW", f"{total} products, none at high risk"


def _location_stats(ctx) -> Dict[int, dict]:
    stats = defaultdict(lambda: {"products": 0, "high": 0, "medium": 0})

    for product in ctx.products:
        for location_id in ctx.levels[product.id]:
            overall = services._location_row(ctx, product, location_id)["overall_risk"]
            row = stats[location_id]
            row["products"] += 1
            row["high"] += overall == "HIGH"
            row["medium"] += overall == "MEDIUM"

    return stats


def _location_node(location: Location, stats: dict, open_pos: dict) -> dict:
    risk, reason = _location_risk(stats["high"], stats["medium"], stats["products"])
    pos = open_pos.get(location.id, (0, ZERO))

    return {
        "id": _node_id("location", location.id),
        "type": "location",
        "ref_id": location.id,
        "name": location.name,
        "code": location.code,
        "kind": location.type,
        "latitude": location.latitude,
        "longitude": location.longitude,
        "has_coordinates": location.latitude is not None and location.longitude is not None,
        "geocode_source": location.geocode_source,
        "city": location.city,
        "country": location.country,
        "is_active": location.is_active,
        "risk": risk,
        "risk_score": _score(risk),
        "risk_reason": reason,
        "metrics": {
            "products": stats["products"], "products_high_risk": stats["high"], "products_medium_risk": stats["medium"],
            "open_orders": pos[0], "open_order_quantity": pos[1],
        },
    }


def _supplier_node(supplier: Supplier, t, products: int, open_pos: tuple, external: Optional[dict] = None) -> dict:
    assessment = risk_rules.supplier_risk(supplier.reliability, supplier.lead_time, t)
    blended = external_signals.apply_to_assessment(assessment, external, supplier.id) if external is not None else None

    return {
        "id": _node_id("supplier", supplier.id),
        "type": "supplier",
        "ref_id": supplier.id,
        "name": supplier.name,
        "code": None,
        "kind": "SUPPLIER",
        "latitude": supplier.latitude,
        "longitude": supplier.longitude,
        "has_coordinates": supplier.latitude is not None and supplier.longitude is not None,
        "geocode_source": supplier.geocode_source,
        "city": supplier.city or supplier.location,
        "country": supplier.country,
        "is_active": True,
        "risk": blended["risk"] if blended else assessment["risk"],
        "risk_score": assessment["score"],
        "risk_reason": assessment["reason"] + (f"; {blended['explanation']}" if blended and blended["explanation"] else ""),
        # 3.5: 0-100 score including the external component, its parts and the events behind it.
        "external_risk": (
            {
                "score": blended["score"], "internal_score": blended["internal_score"],
                "external_score": blended["external_score"], "weight": blended["external_weight"],
                "events": blended["external_events"], "explanation": blended["explanation"],
            } if blended else None
        ),
        "metrics": {
            "products": products, "reliability": float(supplier.reliability), "lead_time": float(supplier.lead_time),
            "open_orders": open_pos[0], "open_order_quantity": open_pos[1],
        },
    }


def _open_po_totals(db: Session, company_id: int, column, default_id: Optional[int] = None) -> dict:
    """{id: (open orders, open quantity)} grouped by supplier_id or location_id (NULL location = default)."""

    totals = defaultdict(lambda: [0, ZERO])
    rows = (
        db.query(column, func.count(PurchaseOrder.id), func.sum(_OPEN_QUANTITY))
        .filter(PurchaseOrder.company_id == company_id, PurchaseOrder.status.in_(PO_INBOUND_STATUSES))
        .group_by(column)
        .all()
    )

    for key, count, quantity in rows:
        key = key if key is not None else default_id

        if key is not None:
            totals[key][0] += int(count)
            totals[key][1] += dec(quantity) or ZERO

    return {k: (v[0], q4(v[1])) for k, v in totals.items()}


# ============================================================
# EDGES
# ============================================================

def _po_lanes(db: Session, ctx, since: date, default_id: int):
    """({(supplier_id, location_id): lane}, truncated) from the window's purchase orders."""

    rows = (
        db.query(
            PurchaseOrder.supplier_id, PurchaseOrder.location_id, PurchaseOrder.quantity, PurchaseOrder.unit_cost,
            PurchaseOrder.currency, PurchaseOrder.order_date, _PROMISED,
            PurchaseOrder.received_at, PurchaseOrder.status,
        )
        .filter(
            PurchaseOrder.company_id == ctx.company_id, PurchaseOrder.supplier_id.isnot(None),
            PurchaseOrder.status.in_(PO_PLACED_STATUSES), PurchaseOrder.order_date >= since,
        )
        .order_by(PurchaseOrder.order_date.desc(), PurchaseOrder.id.desc())
        .limit(MAX_PO_ROWS + 1)
        .all()
    )
    truncated = len(rows) > MAX_PO_ROWS
    lanes = {}
    today = date.today()

    for supplier_id, location_id, quantity, unit_cost, currency, order_date, expected, received_at, status in rows[:MAX_PO_ROWS]:
        lane = lanes.setdefault(
            (supplier_id, location_id or default_id),
            {
                "orders": 0, "quantity": ZERO, "value": ZERO, "value_unknown_orders": 0, "received": 0, "on_time": 0,
                "open": 0, "overdue_open": 0, "actual_days": 0, "promised_days": 0,
            },
        )
        lane["orders"] += 1
        lane["quantity"] += dec(quantity) or ZERO
        value = ctx.currencies.to_base(unit_cost, currency)

        if value is None:
            lane["value_unknown_orders"] += 1
        else:
            lane["value"] += (dec(quantity) or ZERO) * value

        if status == "RECEIVED" and received_at is not None:
            lane["received"] += 1
            lane["on_time"] += received_at.date() <= expected
            lane["actual_days"] += (received_at.date() - order_date).days
            lane["promised_days"] += (expected - order_date).days
        elif status in PO_INBOUND_STATUSES:
            lane["open"] += 1
            lane["overdue_open"] += expected < today

    return lanes, truncated


def _lane_edge(key, lane: dict, base: str) -> dict:
    supplier_id, location_id = key
    received = lane["received"]

    return {
        "id": f"lane:{supplier_id}:{location_id}",
        "kind": "lane",
        "source": _node_id("supplier", supplier_id),
        "target": _node_id("location", location_id),
        "orders": lane["orders"],
        "quantity": q4(lane["quantity"]),
        "value": q4(lane["value"]) if lane["value_unknown_orders"] < lane["orders"] else None,
        "value_unknown_orders": lane["value_unknown_orders"],
        "currency": base,
        "received_orders": received,
        "open_orders": lane["open"],
        "overdue_open_orders": lane["overdue_open"],
        "on_time_pct": round(100.0 * lane["on_time"] / received, 1) if received else None,
        "lead_time_actual_days": round(lane["actual_days"] / received, 1) if received else None,
        "lead_time_promised_days": round(lane["promised_days"] / received, 1) if received else None,
    }


def _potential_edges(ctx, lanes: dict):
    """supplier -> location links implied by offers, where no order was placed in the window."""

    found = {}

    for product in ctx.products:
        locations = list(ctx.levels[product.id]) or [ctx.default_id]

        for offer in ctx.candidates(product):
            for location_id in locations:
                key = (offer.supplier_id, location_id)

                if key in lanes:
                    continue

                edge = found.setdefault(key, {"products": set(), "lead_times": []})
                edge["products"].add(product.id)
                edge["lead_times"].append(offer.lead_time)

    edges = []

    for (supplier_id, location_id), edge in sorted(found.items())[:MAX_POTENTIAL_EDGES]:
        edges.append(
            {
                "id": f"potential:{supplier_id}:{location_id}",
                "kind": "potential",
                "source": _node_id("supplier", supplier_id),
                "target": _node_id("location", location_id),
                "products": len(edge["products"]),
                "lead_time_days": round(sum(edge["lead_times"]) / len(edge["lead_times"]), 1),
            }
        )

    return edges, len(found) > MAX_POTENTIAL_EDGES


def _transfer_edges(db: Session, company_id: int, since: date) -> List[dict]:
    rows = (
        db.query(
            TransferOrder.from_location_id, TransferOrder.to_location_id, func.count(TransferOrder.id),
            func.sum(TransferOrder.quantity), func.count(func.distinct(TransferOrder.product_id)),
        )
        .filter(TransferOrder.company_id == company_id, TransferOrder.created_at >= datetime.combine(since, time.min))
        .group_by(TransferOrder.from_location_id, TransferOrder.to_location_id)
        .order_by(TransferOrder.from_location_id, TransferOrder.to_location_id)
        .all()
    )

    return [
        {
            "id": f"transfer:{src}:{dst}",
            "kind": "transfer",
            "source": _node_id("location", src),
            "target": _node_id("location", dst),
            "orders": int(orders),
            "quantity": q4(quantity),
            "products": int(products),
        }
        for src, dst, orders, quantity, products in rows
    ]


# ============================================================
# BUILDER
# ============================================================

def build_network(db: Session, company_id: int, days: int = DEFAULT_WINDOW_DAYS) -> dict:
    ctx = services._Context(db, company_id)
    since = date.today() - timedelta(days=days)

    external = external_signals.supplier_adjustments(db, company_id)
    stats = _location_stats(ctx)
    location_pos = _open_po_totals(db, company_id, PurchaseOrder.location_id, ctx.default_id)
    supplier_pos = _open_po_totals(db, company_id, PurchaseOrder.supplier_id)

    # Products each supplier can supply: an active offer, or the preferred supplier of the product.
    supplied = defaultdict(set)

    for product in ctx.products:
        for offer in ctx.candidates(product):
            supplied[offer.supplier_id].add(product.id)

    nodes = [
        _supplier_node(s, ctx.t, len(supplied.get(s.id, ())), supplier_pos.get(s.id, (0, ZERO)), external)
        for s in ctx.suppliers.values()
    ]
    nodes += [
        _location_node(loc, stats.get(loc.id, {"products": 0, "high": 0, "medium": 0}), location_pos)
        for loc in ctx.locations.values()
    ]

    lanes, po_truncated = _po_lanes(db, ctx, since, ctx.default_id)
    known = {n["id"] for n in nodes}
    edges = [_lane_edge(k, v, ctx.currencies.base) for k, v in sorted(lanes.items())]
    potential, potential_truncated = _potential_edges(ctx, lanes)
    edges += potential
    edges += _transfer_edges(db, company_id, since)
    edges = [e for e in edges if e["source"] in known and e["target"] in known]

    unplaced = [n["id"] for n in nodes if not n["has_coordinates"]]
    by_risk = defaultdict(int)

    for n in nodes:
        by_risk[n["risk"]] += 1

    return {
        "generated_at": utcnow().isoformat(),
        "window_days": days,
        "base_currency": ctx.currencies.base,
        "nodes": nodes,
        "edges": edges,
        "unplaced_node_ids": unplaced,
        "events": external_signals.overlay(db, company_id),  # 3.5: active matched outside events (point + radius)
        "summary": {
            "suppliers": len(ctx.suppliers), "locations": len(ctx.locations),
            "lanes": sum(e["kind"] == "lane" for e in edges),
            "potential_lanes": len(potential), "transfer_lanes": sum(e["kind"] == "transfer" for e in edges),
            "nodes_without_coordinates": len(unplaced), "nodes_by_risk": dict(by_risk),
            "purchase_orders_truncated": po_truncated, "potential_lanes_truncated": potential_truncated,
        },
    }


# ============================================================
# NODE DETAILS
# ============================================================

def _po_row(po, code, location_code, name, today: date) -> dict:
    return {
        "id": po.id,
        "product_id": po.product_id,
        "product_code": code,
        "product_name": name,
        "supplier_id": po.supplier_id,
        "location_id": po.location_id,
        "location_code": location_code,
        "quantity": q4(po.open_quantity),
        "order_date": po.order_date.isoformat(),
        "expected_date": po.arrival_date.isoformat(),
        "overdue": po.promised_date < today,
    }


def _open_pos(db: Session, company_id: int, supplier_id: Optional[int] = None, location_id: Optional[int] = None):
    query = (
        db.query(PurchaseOrder, Product.product_code, Product.name, Location.code)
        .join(Product, (Product.id == PurchaseOrder.product_id) & (Product.company_id == PurchaseOrder.company_id))
        .outerjoin(
            Location, (Location.id == PurchaseOrder.location_id) & (Location.company_id == PurchaseOrder.company_id)
        )
        .filter(PurchaseOrder.company_id == company_id, PurchaseOrder.status.in_(PO_INBOUND_STATUSES))
    )

    if supplier_id is not None:
        query = query.filter(PurchaseOrder.supplier_id == supplier_id)

    if location_id is not None:
        query = query.filter(services.at_location(PurchaseOrder.location_id, location_id, stock.default_location_id(db, company_id)))

    total = query.count()
    today = date.today()
    rows = query.order_by(PurchaseOrder.expected_date, PurchaseOrder.id).limit(DETAIL_LIMIT).all()

    return [_po_row(po, code, loc, name, today) for po, code, name, loc in rows], total


def _supplier_details(db: Session, company_id: int, supplier: Supplier) -> dict:
    offers = (
        db.query(SupplierProduct, Product)
        .join(Product, (Product.id == SupplierProduct.product_id) & (Product.company_id == SupplierProduct.company_id))
        .filter(SupplierProduct.company_id == company_id, SupplierProduct.supplier_id == supplier.id)
        .order_by(Product.product_code)
        .all()
    )
    products, seen = [], set()

    for offer, product in offers:
        seen.add(product.id)
        products.append(
            {
                "product_id": product.id, "product_code": product.product_code, "product_name": product.name,
                "is_preferred": bool(offer.is_preferred or product.supplier_id == supplier.id),
                "lead_time_days": float(offer.lead_time_days if offer.lead_time_days is not None else supplier.lead_time),
                "unit_cost": q4(offer.unit_cost), "currency": offer.currency,
            }
        )

    # Preferred supplier without an offer row (data written before offers existed).
    for product in (
        db.query(Product).filter(Product.company_id == company_id, Product.supplier_id == supplier.id).order_by(Product.product_code)
    ):
        if product.id not in seen:
            products.append(
                {
                    "product_id": product.id, "product_code": product.product_code, "product_name": product.name,
                    "is_preferred": True, "lead_time_days": float(supplier.lead_time), "unit_cost": None, "currency": None,
                }
            )

    orders, total_orders = _open_pos(db, company_id, supplier_id=supplier.id)

    return {
        "products": products[:DETAIL_LIMIT], "products_total": len(products),
        "open_orders": orders, "open_orders_total": total_orders,
    }


def _location_details(db: Session, company_id: int, location: Location) -> dict:
    ctx = services._Context(db, company_id)
    rows = []

    for product in ctx.products:
        if location.id not in ctx.product_locations(product.id):
            continue

        row = services._location_row(ctx, product, location.id)
        rows.append(
            {
                "product_id": product.id, "product_code": product.product_code, "product_name": product.name,
                "on_hand": row["on_hand"], "available": row["available"], "daily_demand": row["daily_demand"],
                "coverage_days": row["coverage_days"], "risk": row["overall_risk"],
            }
        )

    rows.sort(key=lambda r: (-_score(r["risk"]), r["product_code"]))
    orders, total_orders = _open_pos(db, company_id, location_id=location.id)

    return {
        "products": rows[:DETAIL_LIMIT], "products_total": len(rows),
        "open_orders": orders, "open_orders_total": total_orders,
    }


def get_node(db: Session, company_id: int, node_type: str, node_id: int):
    if node_type == "supplier":
        return services.get_supplier(db, company_id, node_id)

    if node_type == "location":
        return stock.get_location(db, company_id, node_id)

    raise NotFoundError("Unknown node type.")


def node_details(db: Session, company_id: int, node_type: str, node_id: int) -> dict:
    """Products and open purchase orders of one node. NotFoundError (404) for another company's id."""

    node = get_node(db, company_id, node_type, node_id)
    detail = _supplier_details(db, company_id, node) if node_type == "supplier" else _location_details(db, company_id, node)

    return {"node_type": node_type, "node_id": node.id, "name": node.name, **detail}


# ============================================================
# DISRUPTION
# ============================================================

def _affected(ctx, node_type: str, node) -> List[dict]:
    """Products hit by the closure, most exposed first: [{product, has_alternative, exposure}]."""

    hit = []

    for product in ctx.products:
        if node_type == "supplier":
            offer = ctx.current_offer(product)

            if offer is None or offer.supplier_id != node.id:
                continue

            alternative = any(c.supplier_id != node.id for c in ctx.candidates(product))
        else:
            if node.id not in ctx.product_locations(product.id):
                continue

            alternative = False

        price = ctx.valuation(product)["price_base"]
        exposure = (dec(product.daily_demand) or ZERO) * (price or ZERO)
        hit.append({"product": product, "has_alternative": alternative, "exposure": exposure})

    hit.sort(key=lambda h: (-h["exposure"], h["product"].product_code))
    return hit


def _downstream_locations(db: Session, company_id: int, location: Location) -> List[dict]:
    since = date.today() - timedelta(days=DEFAULT_WINDOW_DAYS)
    rows = (
        db.query(Location.id, Location.code, Location.name, func.sum(TransferOrder.quantity))
        .join(TransferOrder, (TransferOrder.to_location_id == Location.id) & (TransferOrder.company_id == Location.company_id))
        .filter(
            Location.company_id == company_id, TransferOrder.from_location_id == location.id,
            TransferOrder.created_at >= datetime.combine(since, time.min),
        )
        .group_by(Location.id, Location.code, Location.name)
        .order_by(Location.code)
        .all()
    )

    return [{"location_id": i, "code": c, "name": n, "transferred_quantity": q4(q), "reason": "supplied by transfers"} for i, c, n, q in rows]


def run_disruption(
    db: Session, company_id: int, node_type: str, node_id: int, days: int,
    max_products: int = DISRUPTION_DEFAULT_PRODUCTS, runs: int = DISRUPTION_RUNS,
) -> dict:
    node = get_node(db, company_id, node_type, node_id)
    max_products = max(1, min(int(max_products), DISRUPTION_MAX_PRODUCTS))
    scenario = "supplier_failure" if node_type == "supplier" else "location_closed"
    horizon = min(max(30, days + 14), 365)

    ctx = services._Context(db, company_id)
    affected = _affected(ctx, node_type, node)
    chosen = affected[:max_products]
    location_id = node.id if node_type == "location" else None
    rows, failed = [], 0

    for hit in chosen:
        product = hit["product"]

        try:
            sim = services.simulate_product(
                db, company_id, product.id, scenario=scenario, disruption_days=days, horizon_days=horizon,
                runs=runs, location_id=location_id,
            )
        except (ValueError, NotFoundError):
            failed += 1
            continue

        impact = sim["impact"]
        lost_units = impact["additional_lost_sales"]
        rows.append(
            {
                "product_id": product.id, "product_code": product.product_code, "product_name": product.name,
                "risk": sim["risk"], "impacted": lost_units > 0,
                "stockout_probability": sim["stockout_probability"], "stockout_day": sim["stockout_day"],
                "baseline_stockout_day": sim["baseline_comparison"]["stockout_day"],
                "additional_lost_units": lost_units, "fill_rate": sim["fill_rate"],
                "fill_rate_change": impact["fill_rate_change"], "revenue_at_risk": impact["lost_revenue"],
                "has_alternative": hit["has_alternative"],
            }
        )

    rows.sort(key=lambda r: (-(r["revenue_at_risk"] or ZERO), -r["additional_lost_units"], r["product_code"]))
    impacted = [r for r in rows if r["impacted"]]

    # Locations holding the impacted products (supplier closure) or fed by the closed site (location closure).
    if node_type == "location":
        locations = [
            {"location_id": node.id, "code": node.code, "name": node.name, "impacted_products": len(impacted), "reason": "closed"}
        ]
        locations += _downstream_locations(db, company_id, node)
        blocked, blocked_qty = _open_pos(db, company_id, location_id=node.id)[1], exact_sum(
            qty for (qty,) in db.query(_OPEN_QUANTITY).filter(
                PurchaseOrder.company_id == company_id, PurchaseOrder.status.in_(PO_INBOUND_STATUSES),
                services.at_location(PurchaseOrder.location_id, node.id, ctx.default_id),
            )
        )
    else:
        impacted_ids = {r["product_id"] for r in impacted}
        counts = defaultdict(int)

        for pid in impacted_ids:
            for lid in ctx.levels[pid] or [ctx.default_id]:
                counts[lid] += 1

        locations = [
            {"location_id": lid, "code": ctx.locations[lid].code, "name": ctx.locations[lid].name,
             "impacted_products": n, "reason": "stocks impacted products"}
            for lid, n in sorted(counts.items()) if lid in ctx.locations
        ]
        blocked, blocked_qty = _open_pos(db, company_id, supplier_id=node.id)[1], exact_sum(
            qty for (qty,) in db.query(_OPEN_QUANTITY).filter(
                PurchaseOrder.company_id == company_id, PurchaseOrder.status.in_(PO_INBOUND_STATUSES),
                PurchaseOrder.supplier_id == node.id,
            )
        )

    unknown = [r for r in impacted if r["revenue_at_risk"] is None]

    return {
        "node": {"type": node_type, "id": node.id, "name": node.name},
        "scenario": {
            "name": scenario, "disruption_days": days, "horizon_days": horizon, "monte_carlo_runs": runs,
            "assumptions": (
                "Supplier is unable to ship: no orders can be placed with it and shipments due in the window are lost; "
                "other suppliers are not assumed to cover." if node_type == "supplier" else
                "Location is closed: it serves no demand and places no orders; shipments due in the window "
                "arrive when it reopens."
            ),
        },
        "summary": {
            "affected_products": len(affected), "simulated_products": len(rows), "simulation_failures": failed,
            "truncated": len(affected) > len(chosen), "max_products": max_products,
            "impacted_products": len(impacted),
            "stockout_products": sum(1 for r in rows if r["stockout_day"] is not None and r["impacted"]),
            "lost_units": float(sum(r["additional_lost_units"] for r in rows)),
            "revenue_at_risk": q4(exact_sum(r["revenue_at_risk"] for r in rows)),
            "revenue_unknown_products": len(unknown), "base_currency": ctx.currencies.base,
            "impacted_locations": len(locations), "blocked_open_orders": blocked, "blocked_open_quantity": q4(blocked_qty),
        },
        "products": rows,
        "locations": locations,
    }
