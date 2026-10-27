"""
Bill-of-materials reports (tenant-scoped):

    explode      the multi-level tree of one product, with the gross quantity
                 of every component for N units, and component stock
    where_used   every product that needs a component (multi-level, with the
                 paths and risk), or every product that depends on a supplier
                 through its components

Kept apart from core.bom because they build on core.services (risk rows),
which itself uses core.bom for dependent demand.
"""

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

from core import bom, services, stock
from core import risk as risk_rules
from core.money import ZERO, dec, q4, q_factor
from database.models import Product


MAX_TREE_LINES = 5000  # lines shown in one explosion (shared sub-assemblies repeat)
MAX_PATHS = 10  # paths listed per where-used product


def _product_info(product: Product) -> dict:
    return {
        "product_id": product.id,
        "product_code": product.product_code,
        "product_name": product.name,
        "product_type": product.product_type or "RESALE",
        "base_uom": product.base_uom,
    }


# ============================================================
# EXPLOSION (tree)
# ============================================================

def explode(
    db: Session,
    company_id: int,
    product_id: int,
    quantity=1,
    on: Optional[date] = None,
    location_id: Optional[int] = None,
) -> dict:
    """
    The product's bill of materials, every level, as valid on `on` (default
    today), for `quantity` units. Each line carries its gross quantity per
    parent unit and the extended quantity for the requested units;
    `requirements` totals each component over the whole tree (gross: stock of
    sub-assemblies is not netted off) against its available stock.
    """

    product = services.get_product(db, company_id, product_id)

    if location_id is not None:
        stock.get_location(db, company_id, location_id)

    on = on or date.today()
    quantity = dec(quantity)
    graph = bom.load_graph(db, company_id, on)
    products = {product.id: product}
    ids = sorted(graph.descendants(product.id))

    for start in range(0, len(ids), bom.BATCH):
        products.update(
            (p.id, p) for p in db.query(Product).filter(
                Product.company_id == company_id, Product.id.in_(ids[start:start + bom.BATCH])
            )
        )

    lines: List[dict] = []
    requirements: Dict[int, Decimal] = defaultdict(lambda: ZERO)
    levels: Dict[int, set] = defaultdict(set)
    state = {"truncated": False, "depth": 0}

    def visit(parent_id: int, parent_qty: Decimal, level: int, path: List[int]) -> None:
        """Depth first, components in code order (recursion is bounded by MAX_DEPTH)."""

        for edge in sorted(graph.children.get(parent_id, ()), key=lambda e: products[e.component_id].product_code):
            if len(lines) >= MAX_TREE_LINES:
                state["truncated"] = True
                return

            component = products[edge.component_id]
            extended = parent_qty * edge.gross
            state["depth"] = max(state["depth"], level)
            requirements[component.id] += extended
            levels[component.id].add(level)
            lines.append({
                "level": level,
                "path": [products[n].product_code for n in path] + [component.product_code],
                "line_id": edge.line_id,
                "parent_id": parent_id,
                "parent_code": products[parent_id].product_code,
                **_product_info(component),
                "quantity_per": q4(edge.quantity_per),
                "scrap_rate": q4(edge.scrap_rate),
                "gross_quantity": q_factor(edge.gross),
                "extended_quantity": q4(extended),
                "has_bom": graph.has_children(component.id),
            })

            if graph.has_children(component.id):
                if level >= bom.MAX_DEPTH or component.id in path:
                    state["truncated"] = True
                else:
                    visit(component.id, extended, level + 1, path + [component.id])

    visit(product.id, quantity, 1, [product.id])
    truncated, depth = state["truncated"], state["depth"]

    available = bom.available_stock(db, company_id, list(requirements), location_id) if requirements else {}
    direct = {e.component_id: e.gross for e in graph.children.get(product.id, ())}
    buildable = {
        pid: dec(available.get(pid, 0.0)) / gross for pid, gross in direct.items()
    }
    limit = min(buildable.values()) if buildable else None

    req_rows = []

    for pid, total in requirements.items():
        have = q4(available.get(pid, 0.0))
        req_rows.append({
            **_product_info(products[pid]),
            "levels": sorted(levels[pid]),
            "total_quantity": q4(total),
            "available": have,
            "shortage": q4(max(q4(total) - have, ZERO)),
            "is_direct": pid in direct,
            "buildable_units": q4(buildable[pid]) if pid in buildable else None,
            "is_bottleneck": pid in buildable and buildable[pid] == limit,
        })

    req_rows.sort(key=lambda r: (min(r["levels"]), r["product_code"]))

    return {
        **_product_info(product),
        "has_bom": graph.has_children(product.id),
        "quantity": q4(quantity),
        "as_of": on,
        "location_id": location_id,
        "depth": depth,
        "truncated": truncated,
        "lines": lines,
        "requirements": req_rows,
        # Units the direct components on hand allow (sub-assemblies: their own stock only).
        "buildable_units": q4(limit) if limit is not None else None,
        "bottlenecks": [r["product_code"] for r in req_rows if r["is_bottleneck"]],
    }


# ============================================================
# WHERE USED
# ============================================================

def _uses(graph: bom.Graph, component_id: int) -> Dict[int, dict]:
    """
    Every ancestor of a component: {product_id: {"level", "quantity", "paths"}}.
    quantity is the component's gross quantity per ONE unit of the ancestor,
    summed over every path; level is the shortest path's length.
    """

    ancestors = graph.ancestors(component_id)

    if not ancestors:
        return {}

    nodes = ancestors | {component_id}
    quantity, level = {component_id: 1.0}, {component_id: 0}

    # Components before their parents.
    for node in reversed(graph.topological(nodes)):
        if node == component_id:
            continue

        below = [e for e in graph.children.get(node, ()) if e.component_id in quantity]

        if below:
            quantity[node] = sum(quantity[e.component_id] * e.gross_f for e in below)
            level[node] = min(level[e.component_id] for e in below) + 1

    paths = defaultdict(list)
    queue, explored = [[component_id]], 0

    while queue and explored < 10000:
        path = queue.pop()
        explored += 1

        for edge in graph.parents.get(path[0], ()):
            if edge.parent_id in path or len(path) > bom.MAX_DEPTH + 1:
                continue

            longer = [edge.parent_id, *path]

            if len(paths[edge.parent_id]) < MAX_PATHS:
                paths[edge.parent_id].append(longer)

            queue.append(longer)

    return {
        a: {"level": level.get(a), "quantity": quantity.get(a, 0.0), "paths": paths.get(a, [])}
        for a in ancestors
    }


def _component_row(ctx, product: Product) -> dict:
    row = services._network_row(ctx, product, breakdown="none")
    return {
        **_product_info(product),
        "available": row["available"],
        "daily_demand": row["daily_demand"],
        "independent_demand": row["independent_demand"],
        "dependent_demand": row["dependent_demand"],
        "coverage_days": row["coverage_days"],
        "stockout_risk": row["stockout_risk"],
        "overall_risk": row["overall_risk"],
        "reason": row["stockout_reason"],
        "supplier_name": row["supplier_name"],
        "lead_time": row["lead_time"],
    }


def _used_in(ctx, component: Product, component_risk: str, finished_only: bool) -> List[dict]:
    rows = []
    available = ctx.network_stock(component.id)[2]

    for ancestor_id, use in _uses(ctx.bom, component.id).items():
        parent = ctx.product_by_id[ancestor_id]

        if finished_only and parent.product_type != "FINISHED":
            continue

        own = services._network_row(ctx, parent, breakdown="none")
        per_unit = use["quantity"]
        rows.append({
            **_product_info(parent),
            "level": use["level"],
            "paths": [[ctx.product_by_id[n].product_code for n in path] for path in use["paths"]],
            "quantity_per_unit": q_factor(per_unit),
            # Units of this product the component's available stock alone covers.
            "component_buildable_units": q4(available / per_unit) if per_unit > 0 else None,
            "available": own["available"],
            "coverage_days": own["coverage_days"],
            "risk": own["overall_risk"],
            "component_risk": component_risk,
            "at_risk": component_risk in ("HIGH", "MEDIUM") or own["overall_risk"] == "HIGH",
        })

    rows.sort(key=lambda r: (not r["at_risk"], r["product_type"] != "FINISHED", r["level"], r["product_code"]))
    return rows


def where_used(
    db: Session,
    company_id: int,
    component_id: Optional[int] = None,
    supplier_id: Optional[int] = None,
    finished_only: bool = False,
) -> dict:
    """
    By component: every product whose bill of materials needs it (any level).
    By supplier: every component bought from the supplier (an active offer, or
    the preferred supplier), and the products that need them. A component is
    single-sourced when no other supplier offers it.

    Rows are flagged at_risk when the component may run out (stockout or
    coverage risk HIGH/MEDIUM) or the product itself is HIGH risk.
    """

    if (component_id is None) == (supplier_id is None):
        raise ValueError("Give either component_id or supplier_id.")

    if component_id is not None:
        services.get_product(db, company_id, component_id)
    else:
        supplier = services.get_supplier(db, company_id, supplier_id)

    ctx = services._Context(db, company_id)

    if component_id is not None:
        component = ctx.product_by_id[component_id]
        info = _component_row(ctx, component)
        used_in = _used_in(ctx, component, info["overall_risk"], finished_only)
        at_risk = [r for r in used_in if r["at_risk"]]
        finished = [r for r in used_in if r["product_type"] == "FINISHED"]

        if not used_in:
            summary = f"{component.product_code} is not used in any bill of materials valid today."
        else:
            summary = (
                f"{component.product_code} is used in {len(used_in)} product(s), {len(finished)} of them finished. "
                f"Its risk is {info['overall_risk']} ({info['reason']})"
                + (f"; {len(at_risk)} product(s) are at risk." if at_risk else ".")
            )

        return {"mode": "component", "component": info, "used_in": used_in, "at_risk_count": len(at_risk),
                "summary": summary}

    supplier_risk = risk_rules.supplier_risk(supplier.reliability, supplier.lead_time, ctx.t)["risk"]
    components, affected = [], {}

    for pid in sorted(n for n in ctx.bom.nodes if ctx.bom.has_parents(n)):
        product = ctx.product_by_id[pid]
        sources = {o.supplier_id for o in ctx.candidates(product)}

        if supplier.id not in sources:
            continue

        info = _component_row(ctx, product)
        single = sources == {supplier.id}
        # Exposure: a single source carries the supplier's own risk.
        exposure = risk_rules.worst_risk(info["overall_risk"], supplier_risk if single else "LOW")
        used_in = _used_in(ctx, product, exposure, finished_only)
        components.append({**info, "single_source": single, "exposure_risk": exposure, "used_in": used_in})

        for row in used_in:
            entry = affected.setdefault(row["product_id"], {
                **{k: row[k] for k in ("product_id", "product_code", "product_name", "product_type", "risk",
                                       "coverage_days")},
                "via": [], "single_source_via": [], "at_risk": False,
            })
            entry["via"].append(product.product_code)

            if single:
                entry["single_source_via"].append(product.product_code)

            entry["at_risk"] = entry["at_risk"] or row["at_risk"]

    products = sorted(affected.values(), key=lambda r: (not r["at_risk"], r["product_type"] != "FINISHED", r["product_code"]))
    at_risk = [r for r in products if r["at_risk"]]

    if not components:
        summary = f"No component used in a bill of materials is bought from {supplier.name}."
    else:
        single = [c["product_code"] for c in components if c["single_source"]]
        summary = (
            f"{len(components)} component(s) bought from {supplier.name} (supplier risk {supplier_risk}) go into "
            f"{len(products)} product(s)"
            + (f"; {', '.join(single[:5])} only come from this supplier" if single else "")
            + (f". {len(at_risk)} product(s) are at risk." if at_risk else ".")
        )

    return {
        "mode": "supplier",
        "supplier": {"supplier_id": supplier.id, "supplier_name": supplier.name, "risk": supplier_risk,
                     "lead_time": float(supplier.lead_time), "reliability": float(supplier.reliability)},
        "components": components,
        "products": products,
        "at_risk_count": len(at_risk),
        "summary": summary,
    }
