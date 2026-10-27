"""
Supply-chain assistant orchestrator.

answer(db, company_id, query) is the only entry point. company_id
comes from the authenticated user's token and is passed to every
tool; nothing here can load another company's data.

Questions can name a product and/or a location ("stock of P001 in
Toronto"). With a location, tools use that location's view; without
one, the network view.
"""

from typing import Optional

from sqlalchemy.orm import Session

from ai import analyst, intents
from core import billing, bom, bom_reports, countries, emissions, expiry, forecast_accuracy, fx, ledger, scenarios, services, stock, tariff_scenarios
from core.errors import ConflictError, NotFoundError
from core.money import dec
from core.money import total as exact_sum
from core.risk import RISK_SCORES, worst_risk


MAX_ROWS = 20

AGENT_NAMES = {
    "inventory": "Inventory Agent",
    "stockout": "Stockout Agent",
    "risk": "Risk Agent",
    "supplier": "Supplier Agent",
    "forecast": "Forecast Agent",
    "replenishment": "Replenishment Agent",
    "simulation": "Simulation Agent",
    "alternatives": "Sourcing Agent",
    "sourcing": "Sourcing Agent",
    "movements": "Inventory Ledger Agent",
    "expiry": "Expiry Agent",
    "bom": "Bill of Materials Agent",
    "planning": "Planning Agent",
    "alerts": "Alerts Agent",
    "forecast_accuracy": "Forecast Accuracy Agent",
    "tariff": "Tariff Agent",
    "emissions": "ESG Agent",
    "saved_scenario": "Scenario Agent",
}

HELP_TEXT = (
    "I can answer questions about inventory levels, stockout risk, supplier risk, "
    "demand forecasts, what to reorder, alternative suppliers, supplier costs and concentration, "
    "and what-if scenarios, for the whole network or one location. Try: \"Which products will run "
    "out first?\", \"Stock of P001 in Toronto\", \"Cheapest supplier for P001\" or "
    "\"Which products are single-sourced?\" or \"What if tariffs on China rise by 25%?\""
)


def _envelope(query: str, intent: str, results: dict, response: str, product=None, location=None) -> dict:
    return {
        "orchestrator": "Supply Chain Orchestrator",
        "query": query,
        "intent": intent,
        "agents_used": list(results.keys()),
        "results": results,
        "response": response,
        "provider": "rules",
        "product": (
            {"id": product.id, "name": product.name, "product_code": product.product_code}
            if product is not None
            else None
        ),
        "location": (
            {"id": location.id, "code": location.code, "name": location.name, "city": location.city}
            if location is not None
            else None
        ),
    }


def _compact(value, max_items: int = 8):
    """
    Shrink tool output before sending it to the LLM: long lists
    (daily series, bands, full tables) are cut to the first rows.
    """

    if isinstance(value, dict):
        return {
            k: _compact(v, max_items)
            for k, v in value.items()
            if k not in ("bands", "history", "assumptions")
        }

    if isinstance(value, list):
        return [_compact(v, max_items) for v in value[:max_items]]

    return value


def _by_urgency(rows, risk_key):
    def key(row):
        coverage = row.get("coverage_days")
        return (
            -RISK_SCORES.get(row.get(risk_key), 0),
            coverage if coverage is not None else 1e9,
        )

    return sorted(rows, key=key)


def _days(value) -> str:
    return f"{value:.1f} days" if value is not None else "unlimited days"


def _lid(location):
    return location.id if location is not None else None


def _base(db, company_id) -> str:
    return fx.base_currency(db, company_id)


def _qty(value) -> str:
    """1200.0000 -> '1,200'; 2.5000 -> '2.5'."""

    text = f"{dec(value):,f}"
    # Trim trailing zeros of the fraction only (never of the integer part).
    return text.rstrip("0").rstrip(".") if "." in text else text


def _where(location) -> str:
    return f" at {location.name} ({location.code})" if location is not None else ""


def _report(db, company_id, location, product=None):
    """Risk rows for the location (or the network); per-location detail only for one product."""

    return services.inventory_risk_report(
        db,
        company_id,
        location_id=_lid(location),
        breakdown="all" if product is not None else "none",
        product_id=product.id if product is not None else None,
    )


def _not_stocked(product, location) -> str:
    return f"{product.name} ({product.product_code}) is not stocked or sold{_where(location)}."


# ============================================================
# TOOLS (each returns (result_dict, response_text))
# ============================================================

def _inventory(db, company_id, product, location):
    rows = _report(db, company_id, location, product)

    if product is not None and not rows:
        text = _not_stocked(product, location)
        return {"agent": AGENT_NAMES["inventory"], "status": "NOT_STOCKED", "products": [], "response": text}, text

    if product is not None and location is not None:
        r = rows[0]
        total = services.inventory_risk_report(db, company_id, breakdown="none", product_id=product.id)[0]
        text = (
            f"{r['product_name']} ({r['product_code']}){_where(location)}: {r['on_hand']:,.0f} on hand, "
            f"{r['reserved']:,.0f} reserved, {r['available']:,.0f} available — about {_days(r['coverage_days'])} "
            f"of demand (stockout risk {r['stockout_risk']}). Network: {total['available']:,.0f} available "
            f"across {total['locations_count']} location(s)."
        )
    elif product is not None:
        r = rows[0]
        text = (
            f"You have {r['available']:,.0f} units of {r['product_name']} ({r['product_code']}) available "
            f"across {r['locations_count']} location(s), about {_days(r['coverage_days'])} of demand. "
            f"Inventory risk is {r['risk']}."
        )

        if r["imbalance"]:
            short = [loc["location_code"] for loc in r["locations"] if loc["overall_risk"] == "HIGH"]
            text += f" The network total is fine, but stock is short at {', '.join(short)}."
    else:
        total = exact_sum(r["inventory"] for r in rows)
        value = exact_sum(r["inventory_value"] for r in rows)  # at cost; None (no FX rate) is skipped
        at_price = sum(1 for r in rows if r.get("value_basis") == "price")
        text = (
            f"You have {total:,.0f} units{_where(location)} across {len(rows)} products "
            f"(stock value at cost {value:,.0f} {_base(db, company_id)}"
            + (f"; {at_price} product(s) have no cost recorded and are valued at price" if at_price else "")
            + f"). The {min(len(rows), MAX_ROWS)} lowest-coverage products are listed."
        )
        rows = _by_urgency(rows, "risk")[:MAX_ROWS]

    return {
        "agent": AGENT_NAMES["inventory"],
        "status": "SUCCESS",
        "products": rows,
        "response": text,
    }, text


def _stockout(db, company_id, product, location):
    rows = _report(db, company_id, location, product)

    if product is not None and not rows:
        text = _not_stocked(product, location)
        return {"agent": AGENT_NAMES["stockout"], "status": "NOT_STOCKED", "products": [], "response": text}, text

    at_risk = [r for r in rows if r["stockout_risk"] in ("HIGH", "MEDIUM")]
    rows = _by_urgency(rows, "stockout_risk")[:MAX_ROWS]

    if product is not None:
        row = rows[0]
        text = f"{row['product_name']}{_where(location)}: {row['stockout_reason']}. Stockout risk is {row['stockout_risk']}."

        if location is None and row.get("locations_at_risk"):
            short = [loc["location_code"] for loc in row["locations"] if loc["stockout_risk"] == "HIGH"]
            if short:
                text += f" At location level, {', '.join(short)} will run out before replenishment."
    elif at_risk:
        first = rows[0]
        text = (
            f"{len(at_risk)} product(s){_where(location)} may run out before replenishment arrives. "
            f"Most urgent: {first['product_name']} — {first['stockout_reason']}."
        )
    else:
        text = f"No product{_where(location)} is expected to run out before its replenishment lead time."

    return {
        "agent": AGENT_NAMES["stockout"],
        "status": "SUCCESS",
        "products": rows,
        "response": text,
    }, text


def _risk(db, company_id, product, location):
    rows = _report(db, company_id, location, product)

    overall = worst_risk(*[r["overall_risk"] for r in rows]) if rows else "UNKNOWN"
    high = sum(1 for r in rows if r["overall_risk"] == "HIGH")
    rows = _by_urgency(rows, "overall_risk")[:MAX_ROWS]

    if product is not None and rows:
        r = rows[0]
        text = f"{r['product_name']}{_where(location)} has {r['overall_risk']} risk: {r['reason']}; {r['stockout_reason']}."
    elif product is not None:
        text = _not_stocked(product, location)
    else:
        text = f"Overall inventory risk{_where(location)} is {overall}; {high} product(s) are HIGH risk."

    return {
        "agent": AGENT_NAMES["risk"],
        "status": "SUCCESS",
        "overall_risk": overall,
        "products": rows,
        "response": text,
    }, text


def _supplier(db, company_id, product, location):
    rows = services.supplier_risk_report(db, company_id)

    if product is not None and product.supplier_id:
        rows = [r for r in rows if r["supplier_id"] == product.supplier_id]

    overall = worst_risk(*[r["risk"] for r in rows]) if rows else "UNKNOWN"
    rows = sorted(rows, key=lambda r: (-RISK_SCORES[r["risk"]], r["reliability"]))

    if not rows:
        text = "No suppliers are recorded yet."
    else:
        worst = rows[0]
        high = sum(1 for r in rows if r["risk"] == "HIGH")
        text = (
            f"Overall supplier risk is {overall}; {high} supplier(s) are HIGH risk. "
            f"Most exposed: {worst['supplier_name']} ({worst['reason']}, "
            f"supplies {worst['products_supplied']} product(s))."
        )

    return {
        "agent": AGENT_NAMES["supplier"],
        "status": "SUCCESS",
        "overall_risk": overall,
        "suppliers": rows[:MAX_ROWS],
        "response": text,
    }, text


def _forecast(db, company_id, product, location, query):
    days = intents.extract_days(query) or 14
    days = max(1, min(days, 90))

    if product is not None:
        targets = [product]
    else:
        targets = sorted(
            services.list_products(db, company_id),
            key=lambda p: float(p.daily_demand or 0),
            reverse=True,
        )[:5]

    forecasts = [services.product_forecast(db, company_id, p.id, days, location_id=_lid(location)) for p in targets]

    if product is not None:
        f = forecasts[0]
        total = sum(row["predicted_demand"] for row in f["forecast"])
        text = (
            f"{f['product_name']}{_where(location)}: expected demand over the next {days} days is about "
            f"{total:,.0f} units (method: {f['method']})."
        )
    else:
        text = (
            f"{days}-day forecasts{_where(location)} for the {len(forecasts)} highest-demand products. "
            "Name a product to forecast it specifically."
        )

    return {
        "agent": AGENT_NAMES["forecast"],
        "status": "SUCCESS",
        "forecast_days": days,
        "products": [
            {
                "product": f["product_name"],
                "product_code": f["product_code"],
                "method": f["method"],
                "scope": f["scope"],
                "forecast": f["forecast"],
            }
            for f in forecasts
        ],
        "response": text,
    }, text


def _replenishment(db, company_id, product, location):
    rows = services.replenishment_report(
        db,
        company_id,
        actionable_only=product is None,
        location_id=_lid(location),
        breakdown="all" if product is not None else "none",
        product_id=product.id if product is not None else None,
    )

    if product is not None:
        if not rows:
            text = _not_stocked(product, location)
            return {"agent": AGENT_NAMES["replenishment"], "status": "NOT_STOCKED", "rows": [], "response": text}, text

        r = rows[0]

        if r["action"] == "REORDER_NOW":
            text = (
                f"Reorder {_qty(r['recommended_order_qty'])} {r.get('base_uom') or 'units'} of "
                f"{r['product_name']}{_where(location)} now"
                + (
                    f" ({_qty(r['recommended_purchase_qty'])} {r['purchase_uom']})"
                    if r.get("purchase_uom") and r.get("purchase_uom") != r.get("base_uom")
                    else ""
                )
                + f" from {r['supplier_name']} "
                f"(position {r['inventory_position']:,.0f} ≤ reorder point {r['reorder_point']:,.0f})."
            )

            if r.get("rounding_reason"):
                text += f" {r['rounding_reason']}."

            if r.get("suppliers_considered", 0) > 1:
                text += f" Supplier choice ({r['selection_rule'].replace('_', ' ').lower()}): {r['selection_reason']}."
        elif r["action"] == "ASSIGN_SUPPLIER":
            text = f"{r['product_name']} has no supplier, so a reorder point cannot be computed."
        else:
            text = (
                f"No reorder needed for {r['product_name']}{_where(location)} yet; about "
                f"{r.get('days_until_reorder', 0):.1f} days until it reaches the reorder point."
            )

        if location is None and r.get("locations_to_reorder"):
            sites = [s["location_code"] for s in r["locations"] if s["action"] == "REORDER_NOW"]
            text += f" Locations at their reorder point: {', '.join(sites)}."
    else:
        reorder = [r for r in rows if r["action"] == "REORDER_NOW"]
        sites = sum(r.get("locations_to_reorder", 0) for r in rows)
        cost = exact_sum(r["estimated_order_cost"] for r in reorder)

        if reorder:
            text = (
                f"{len(reorder)} product(s){_where(location)} should be reordered now "
                f"(estimated cost {cost:,.0f} {_base(db, company_id)})."
            )
        else:
            text = f"Nothing{_where(location)} needs to be reordered right now."

        if location is None and sites:
            text += f" {sites} product-location combination(s) are at their reorder point."

    return {
        "agent": AGENT_NAMES["replenishment"],
        "status": "SUCCESS",
        "rows": [{k: v for k, v in r.items() if k != "locations"} for r in rows[:MAX_ROWS]],
        "response": text,
    }, text


def _simulation(db, company_id, product, location, query):
    if product is None:
        text = (
            "Which product should I simulate? Include its name or code, e.g. "
            "\"What if the supplier for P001 is delayed 10 days?\""
        )
        return {"agent": AGENT_NAMES["simulation"], "status": "NEEDS_PRODUCT", "response": text}, text

    scenario = intents.extract_scenario(query)
    days = intents.extract_days(query) or (7 if scenario != "demand_spike" else 14)
    multiplier = intents.extract_multiplier(query) or (1.5 if scenario == "demand_spike" else 1.0)

    result = services.simulate_product(
        db,
        company_id,
        product.id,
        scenario=scenario,
        disruption_days=days,
        demand_multiplier=multiplier,
        horizon_days=max(30, days + 14),
        runs=200,
        location_id=_lid(location),
    )

    stockout = (
        f"stock runs out on day {result['stockout_day']}"
        if result["stockout_day"]
        else "no stockout occurs"
    )
    probability = result.get("stockout_probability")

    text = (
        f"Scenario '{scenario.replace('_', ' ')}' for {result['product_name']}{_where(location)} "
        f"({days} days"
        + (f", demand ×{multiplier:g}" if scenario == "demand_spike" else "")
        + f"): {stockout}; fill rate {result['fill_rate']:.0%}, "
        f"lost revenue vs baseline {result['impact']['lost_revenue']:,.0f}. "
        + (f"Stockout probability across {result['monte_carlo_runs']} runs: {probability:.0%}. " if probability is not None else "")
        + f"Risk: {result['risk']}."
    )

    result["agent"] = AGENT_NAMES["simulation"]
    result["status"] = "SUCCESS"
    result["response"] = text

    return result, text


def _alternatives(db, company_id, product, location):
    if product is None:
        text = "Which product needs an alternative supplier? Include its name or code."
        return {"agent": AGENT_NAMES["alternatives"], "status": "NEEDS_PRODUCT", "response": text}, text

    result = services.alternative_suppliers(db, company_id, product.id, location_id=_lid(location))
    options = result["alternative_suppliers"]

    if options:
        best = options[0]
        text = (
            f"Best alternative for {result['product_name']}{_where(location)}: {best['supplier_name']} "
            f"({best['lead_time']:g}-day lead time, {best['reliability']:.0%} reliability, "
            f"{best['risk']} risk). {len(options)} option(s) found."
        )
    else:
        text = f"No other supplier has an active offer for {result['product_name']}; it is single-sourced."

    result.update({"agent": AGENT_NAMES["alternatives"], "status": "SUCCESS", "response": text})
    return result, text


def _movements(db, company_id, product, location, query):
    """Recent stock movements (the inventory ledger), optionally for one product and/or location."""

    q = intents.normalize(query)
    types = ["TRANSFER_OUT", "TRANSFER_IN"] if "transfer" in q else (["ADJUSTMENT", "COUNT"] if "adjust" in q else None)
    rows = (
        ledger.transactions_query(
            db, company_id,
            product_id=product.id if product is not None else None,
            location_id=_lid(location),
            types=types,
        )
        .limit(MAX_ROWS)
        .all()
    )
    codes = ledger.product_codes(db, company_id, [r.product_id for r in rows])
    sites = {loc.id: loc.code for loc in stock.list_locations(db, company_id)}
    items = [
        {
            "occurred_at": r.occurred_at.isoformat(timespec="minutes"), "type": r.type,
            "product_code": codes.get(r.product_id), "location_code": sites.get(r.location_id),
            "quantity": r.quantity, "balance_after": r.balance_after, "reason_code": r.reason_code,
            "reference_type": r.reference_type, "reference_id": r.reference_id,
        }
        for r in rows
    ]
    what = f" of {product.name}" if product is not None else ""
    kind = "transfers" if types and "TRANSFER_IN" in types else ("adjustments" if types else "stock movements")

    if not items:
        text = f"No {kind}{what}{_where(location)} are recorded yet."
    else:
        latest = items[0]
        text = (
            f"Latest {len(items)} {kind}{what}{_where(location)}. Most recent: {latest['type'].replace('_', ' ').lower()} "
            f"of {_qty(latest['quantity'])} {latest['product_code']} at {latest['location_code']} on "
            f"{latest['occurred_at'][:10]}"
            + (f" (reason {latest['reason_code'].lower()})" if latest["reason_code"] else "")
            + f", leaving {_qty(latest['balance_after'])} on hand."
        )

    result = {"agent": AGENT_NAMES["movements"], "status": "SUCCESS", "movements": items, "response": text}
    return result, text


def _expiry(db, company_id, product, location, query):
    """Lots that will expire before they are used (FEFO at planning demand), plus expired lots."""

    days = intents.extract_horizon(query)
    report = expiry.expiry_risk_report(db, company_id, _lid(location), days)
    rows = [r for r in report["lots"] if product is None or r["product_id"] == product.id]
    what = f" of {product.name}" if product is not None else ""
    expired = [r for r in rows if r["status"] == "EXPIRED"]
    soon = [r for r in rows if r["status"] == "AT_RISK"]

    if not rows:
        text = f"No stock{what}{_where(location)} is expected to expire unused in the next {days} days."
    else:
        parts = []

        if soon:
            quantity = exact_sum(r["at_risk_quantity"] for r in soon)
            values = [r["at_risk_value"] for r in soon if r["at_risk_value"] is not None]
            first = soon[0]
            parts.append(
                f"{len(soon)} lot(s){what}{_where(location)} will expire within {days} days with "
                f"{_qty(quantity)} units not used in time"
                + (f" (about {_money(exact_sum(values), report['base_currency'])} at cost)" if values else "")
                + f". First: lot {first['lot_code']} of {first['product_code']} at {first['location_code']} "
                f"expires {first['expiry_date'].isoformat()} with {_qty(first['at_risk_quantity'])} left over."
            )

        if expired:
            parts.append(
                f"{len(expired)} lot(s) have already expired ({_qty(exact_sum(r['at_risk_quantity'] for r in expired))} "
                "units); write them off with an EXPIRY adjustment."
            )

        text = " ".join(parts)

    result = {
        "agent": AGENT_NAMES["expiry"], "status": "SUCCESS", "days": days,
        "lots": rows[:MAX_ROWS], "summary": report["summary"], "response": text,
    }
    return result, text


WHERE_USED_WORDS = ("where", "used", "affected", "short", "go into", "goes into", "depend", "need")


def _bom(db, company_id, product, location, query):
    """
    Bills of materials: where a component (or a supplier's components) is
    used and what is at risk, or the multi-level BOM of a product.
    """

    q = intents.normalize(query)
    supplier = intents.find_supplier(query, services.list_suppliers(db, company_id)) if product is None else None
    agent = AGENT_NAMES["bom"]

    if supplier is not None:
        report = bom_reports.where_used(db, company_id, supplier_id=supplier.id)
        rows = report["products"][:MAX_ROWS]
        text = report["summary"]

        if rows and report["at_risk_count"]:
            text += " At risk: " + ", ".join(r["product_code"] for r in rows if r["at_risk"])[:300] + "."

        return {"agent": agent, "status": "SUCCESS", "mode": "supplier", "supplier": report["supplier"],
                "components": [{k: v for k, v in c.items() if k != "used_in"} for c in report["components"][:MAX_ROWS]],
                "products": rows, "response": text}, text

    if product is None:
        parents = bom.parents_with_bom(db, company_id)
        text = (
            f"{len(parents)} product(s) have a bill of materials. Name a product, e.g. \"bill of materials for X\" "
            "or \"where is X used?\", or a supplier: \"which products are affected by <supplier>?\""
            if parents else "No bills of materials are recorded yet. Add them under Bill of Materials."
        )
        return {"agent": agent, "status": "NEEDS_PRODUCT", "mode": "none", "response": text}, text

    if any(word in q for word in WHERE_USED_WORDS):
        report = bom_reports.where_used(db, company_id, component_id=product.id)
        rows = report["used_in"][:MAX_ROWS]
        text = report["summary"]
        finished = [r["product_code"] for r in rows if r["product_type"] == "FINISHED"]

        if finished:
            text += f" Finished products affected: {', '.join(finished[:10])}."

        return {"agent": agent, "status": "SUCCESS", "mode": "component", "component": report["component"],
                "used_in": rows, "response": text}, text

    tree = bom_reports.explode(db, company_id, product.id, location_id=_lid(location))

    if not tree["has_bom"]:
        text = f"{product.name} ({product.product_code}) has no bill of materials valid today."
    else:
        direct = [r for r in tree["requirements"] if r["is_direct"]]
        text = (
            f"{product.name} ({product.product_code}) is made of {len(direct)} component(s) over {tree['depth']} level(s): "
            + ", ".join(f"{_qty(r['total_quantity'])} {r['base_uom']} {r['product_code']}" for r in direct[:10])
            + f". Stock on hand{_where(location)} allows {_qty(tree['buildable_units'])} unit(s)"
            + (f"; the bottleneck is {', '.join(tree['bottlenecks'])}." if tree["bottlenecks"] else ".")
        )

    return {"agent": agent, "status": "SUCCESS", "mode": "tree", "lines": tree["lines"][:50],
            "requirements": tree["requirements"][:MAX_ROWS], "buildable_units": tree["buildable_units"],
            "bottlenecks": tree["bottlenecks"], "response": text}, text


def _money(value, currency) -> str:
    return f"{value:,.2f} {currency}" if value is not None else "cost unknown"


def _sourcing(db, company_id, product, location, query):
    """Offers for one product (cheapest / fastest), or company-wide concentration."""

    q = intents.normalize(query)

    if product is None:
        result = services.supplier_concentration(db, company_id)
        s = result["summary"]

        if not s["sourced_products"]:
            text = "No product has a supplier yet, so there is no concentration to measure."
        else:
            text = (
                f"Supplier concentration is {s['concentration_risk']}. "
                f"{s['top_supplier_name']} accounts for {s['top_supplier_spend_share']:.0%} of estimated annual "
                f"spend ({s['total_estimated_annual_spend']:,.0f} {result['base_currency']} in total; "
                f"concentration index {s['hhi']:,.0f} of 10,000). "
                f"{s['single_source_skus']} product(s) have only one supplier, "
                f"{s['single_source_spend_share']:.0%} of spend."
            )

            if result["single_source_products"]:
                top = ", ".join(p["product_code"] for p in result["single_source_products"][:5])
                text += f" Largest single-sourced: {top}."

            if s["products_with_estimated_cost"]:
                text += (
                    f" {s['products_with_estimated_cost']} product(s) have no supplier cost recorded; "
                    "their spend is estimated from price."
                )

        result.update({"agent": AGENT_NAMES["sourcing"], "status": "SUCCESS", "response": text})
        return result, text

    result = services.alternative_suppliers(db, company_id, product.id, location_id=_lid(location))
    offers = ([result["current_supplier"]] if result["current_supplier"] else []) + result["alternative_suppliers"]
    base = result["base_currency"]

    if not offers:
        text = f"No supplier has an active offer for {result['product_name']}."
    elif "fastest" in q:
        best = min(offers, key=lambda o: o["lead_time"])
        text = (
            f"Fastest supplier for {result['product_name']}: {best['supplier_name']} "
            f"({best['lead_time']:g}-day lead time, {_money(best['unit_cost_base'], base)} per unit)."
        )
    elif "cheapest" in q or "lowest cost" in q:
        priced = [o for o in offers if o.get("effective_unit_cost") is not None]

        if priced:
            best = min(priced, key=lambda o: o["effective_unit_cost"])
            text = (
                f"Cheapest supplier for {result['product_name']}: {best['supplier_name']} at "
                f"{_money(best['effective_unit_cost'], base)} per unit landed for an order of "
                f"{best['compare_qty']:g} (MOQ {format(best['moq'], 'g') if best['moq'] else 'none'}, "
                f"{best['lead_time']:g}-day lead time)."
            )
            unknown = len(offers) - len(priced)

            if unknown:
                text += f" {unknown} offer(s) have no comparable cost and were not ranked."
        else:
            text = f"No offer for {result['product_name']} has a comparable cost; record unit costs to compare."
    else:
        names = ", ".join(
            f"{o['supplier_name']} ({o['lead_time']:g} days, {_money(o['unit_cost_base'], base)}"
            + (", MOQ " + f"{o['moq']:g}" if o.get("moq") else "")
            + (", preferred" if o.get("is_preferred") else "")
            + ")"
            for o in offers
        )
        text = f"{len(offers)} supplier(s) offer {result['product_name']}: {names}."

        if len(offers) == 1:
            text += " It is single-sourced."

    result.update({"agent": AGENT_NAMES["sourcing"], "status": "SUCCESS", "response": text})
    return result, text


def _planning(db, company_id, location):
    bi = services.business_intelligence(db, company_id, location_id=_lid(location))
    text = bi["summary"] + " " + " ".join(bi["recommendations"][:3])

    return {
        "agent": AGENT_NAMES["planning"],
        "status": "SUCCESS",
        "priority": bi["overall_risk"],
        "recommendations": bi["recommendations"],
        "kpis": bi["kpis"],
        "top_risks": bi["top_risks"],
        "by_location": bi.get("by_location", []),
        "response": text,
    }, text


def _alerts(db, company_id, product, location):
    """Open (and acknowledged) alerts from the nightly job, most severe first."""

    from core import alerts as alert_rules
    from database.models import Alert

    query = db.query(Alert).filter(Alert.company_id == company_id, Alert.status.in_(alert_rules.LIVE))

    if product is not None:
        query = query.filter(Alert.product_id == product.id)

    if location is not None:
        query = query.filter(Alert.location_id == location.id)

    live = sorted(query.all(), key=lambda a: (alert_rules.SEVERITY_ORDER.get(a.severity, 9), -a.id))
    what = f" for {product.name}" if product is not None else ""

    if not live:
        text = f"There are no open alerts{what}{_where(location)}."
    else:
        critical = sum(1 for a in live if a.severity == "CRITICAL")
        top = "; ".join(a.message for a in live[:3])
        text = (
            f"{len(live)} open alert(s){what}{_where(location)}"
            + (f", {critical} critical" if critical else "")
            + f". Most urgent: {top}"
        )

    rows = alert_rules.alert_rows(db, company_id, live[:MAX_ROWS])
    return {"agent": AGENT_NAMES["alerts"], "status": "SUCCESS", "alerts": rows, "open": len(live), "response": text}, text


def _pct(value) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _forecast_accuracy(db, company_id, product, location):
    """How accurate the published forecasts were (core.forecast_accuracy); one product or the company."""

    agent = AGENT_NAMES["forecast_accuracy"]

    if product is not None:
        data = forecast_accuracy.product_accuracy(db, company_id, product.id, _lid(location))
        rows = [r for r in data["accuracy"] if r["window_days"] == 30]
        chosen = data["selected_model"]

        if not rows:
            text = (
                f"No forecast accuracy for {product.name}{_where(location)} yet: forecasts are published nightly "
                "and judged once the demand they predicted is recorded."
            )
        else:
            n = sum(r["n_points"] for r in rows)
            text = (
                f"{product.name}{_where(location)}, last 30 days ({n} forecast days): "
                + "; ".join(f"{r['model']} WMAPE {_pct(r['wmape'])}, bias {_pct(r['bias'])}, coverage {_pct(r['coverage'])}" for r in rows)
                + "."
            )

        if chosen:
            text += f" Chosen model: {chosen['model']} ({chosen['reason']})"

        result = {"agent": agent, "status": "SUCCESS", "accuracy": rows, "selected_model": chosen, "response": text}
        return result, text

    report = forecast_accuracy.accuracy_report(db, company_id, 30, _lid(location), limit=5)

    if report["summary"] is None or not report["summary"]["n_points"]:
        text = (
            "No forecast accuracy yet: forecasts are published every night and compared with actual demand "
            "once it is recorded, so the first figures appear a day or two after the first nightly run."
        )
        return {"agent": agent, "status": "SUCCESS", "windows": [], "worst_products": [], "response": text}, text

    s = report["summary"]
    worst = report["worst_products"]
    text = (
        f"Forecast accuracy{_where(location)} over the last 30 days: WMAPE {_pct(s['wmape'])} "
        f"(forecasts miss by about that share of demand), bias {_pct(s['bias'])} "
        f"({'over' if (s['bias'] or 0) > 0 else 'under'}-forecasting), 95% interval coverage {_pct(s['coverage'])}, "
        f"{s['products']} product(s)."
    )

    if worst:
        text += " Least accurate: " + ", ".join(f"{w['product_name']} ({_pct(w['wmape'])})" for w in worst[:3]) + "."

    result = {
        "agent": agent, "status": "SUCCESS", "as_of": report["as_of"], "windows": report["windows"],
        "by_model": report["by_model"], "worst_products": worst, "response": text,
    }
    return result, text


def tariff_scenario(db, company_id, origin, mode, value, effective_from=None, hs_prefix=None, location=None):
    """
    Tariff what-if (core.tariff_scenarios) with a deterministic answer. mode: "percentage_points" or
    "multiplier"; origin: an ISO country code. Shared by the intent handler and the LLM tool.
    """

    agent = AGENT_NAMES["tariff"]
    kwargs = {"increase_percent_points": value} if mode == "percentage_points" else {"rate_multiplier": value}
    result = tariff_scenarios.simulate(
        db, company_id, origin, effective_from=effective_from, hs_code_prefix=hs_prefix,
        location_id=_lid(location), limit=10, **kwargs,
    )
    s, base = result["summary"], result["base_currency"]
    country = countries.name_of(origin) or origin
    change = (
        f"{'rose' if value >= 0 else 'fell'} by {_qty(abs(dec(value)))} percentage points"
        if mode == "percentage_points"
        else f"was multiplied by {_qty(value)}"
    )
    when = f" from {result['effective_from'].isoformat()}"
    scope = f" (HS {hs_prefix}...)" if hs_prefix else ""

    if not s["skus_affected"]:
        text = (
            f"If the duty on goods from {country}{scope} {change}{when}, no SKU's landed cost changes: no product is bought "
            f"from {country} with a known cost"
            + (f" ({s['skus_incomplete']} lack a cost or exchange rate)" if s["skus_incomplete"] else "")
            + ". Record the country of origin on products or supplier offers (Data Management), and duty rates under "
            "Landed Cost & Tariffs."
        )
    else:
        top = result["rows"][:3]
        text = (
            f"If the duty on goods from {country}{scope} {change}{when}: {s['skus_affected']} SKU(s) are affected and the "
            f"annual landed cost {'rises' if s['annual_cost_delta'] >= 0 else 'falls'} by {_money(abs(s['annual_cost_delta']), base)}"
            f" (to {_money(s['annual_cost_after'], base)}). Biggest: "
            + "; ".join(
                f"{r['product_code']} {r['landed_before']:,.2f} -> {r['landed_after']:,.2f} {base} per unit"
                + (f", margin {r['margin_percent_before']:.1f}% -> {r['margin_percent_after']:.1f}%" if r["margin_percent_before"] is not None else "")
                for r in top
            )
            + "."
        )

        if s["skus_with_cheaper_alternative"]:
            switches = [r for r in result["rows"] if r["switch"]][:3]
            text += (
                f" Cheaper alternatives after the change for {s['skus_with_cheaper_alternative']} SKU(s), e.g. "
                + "; ".join(f"{r['product_code']} from {r['switch']['supplier_name']}" for r in switches)
                + f" (saving up to {_money(s['annual_saving_if_switched'], base)} a year)."
            )

        if s["skus_incomplete"]:
            text += f" {s['skus_incomplete']} SKU(s) from {country} could not be costed (missing cost or exchange rate)."

    if mode == "percentage_points":
        text += " (A percentage-point change adds to the rate; say \"x1.25\" for a relative change.)"

    for warning in result["warnings"]:
        text += f" Note: {warning}"

    result.update({"agent": agent, "status": "SUCCESS", "response": text})
    return result, text


def _tariff(db, company_id, product, location, query):
    """"What if tariffs on China rise by 25%?": country, change, optional HS prefix and ISO date from the text."""

    agent = AGENT_NAMES["tariff"]
    origin = countries.find_in_text(query)
    change = intents.extract_tariff_change(query)

    if origin is None:
        text = "Which country of origin should I change the tariff for? For example: \"What if tariffs on China rise by 25%?\""
        return {"agent": agent, "status": "NEEDS_COUNTRY", "response": text}, text

    if change is None:
        text = (
            f"By how much does the tariff on goods from {countries.name_of(origin)} change? For example: "
            "\"rise by 25%\" (percentage points) or \"x1.25\" (relative)."
        )
        return {"agent": agent, "status": "NEEDS_CHANGE", "response": text}, text

    mode, value = change
    return tariff_scenario(
        db, company_id, origin, mode, dec(value), intents.extract_iso_date(query), intents.extract_hs_prefix(query), location
    )


def _scenario_matches(db, company_id, viewer, text: str, limit: int = scenarios.MAX_COMPARE):
    """The viewer's visible saved scenarios whose names appear in the text (longest first; own before others')."""

    visible = scenarios.list_visible(db, company_id, viewer, limit=500)
    remaining, found = intents.normalize(text), []

    while len(found) < limit:
        best = intents._best_match(remaining, [s for s in visible if s.name.lower() not in {f.name.lower() for f in found}], lambda s: (s.name,))

        if best is None:
            break

        # Same name twice (two people): the caller's own, then the newest.
        same = [s for s in visible if intents.normalize(s.name) == intents.normalize(best.name)]
        found.append(min(same, key=lambda s: (s.created_by != viewer.user_id, -s.id)))
        remaining = remaining.replace(intents.normalize(best.name), " ", 1)

    return found


def _scenario_compare_text(comparison: dict) -> str:
    base = comparison["base_currency"]
    names = [s["name"] for s in comparison["scenarios"]]
    lines = []

    def show(value, unit):
        if value is None:
            return "n/a"

        return {
            "ratio": lambda: f"{float(value) * 100:.1f}%", "money": lambda: f"{base} {dec(value):,.2f}",
            "tco2e": lambda: f"{dec(value):,.2f} tCO2e", "units": lambda: f"{float(value):,.0f} units",
        }[unit]()

    for m in comparison["metrics"]:
        if all(v is None for v in m["values"]):
            continue

        lines.append(f"{m['label']}: " + "; ".join(f"{n} {show(v, m['unit'])}" for n, v in zip(names, m["values"], strict=True)))

    return (
        f"Comparison against '{names[0]}' (baseline) of {', '.join(repr(n) for n in names[1:])}. " + " | ".join(lines)
        + ". Emissions are an estimate."
    )


def saved_scenario(db, company_id, viewer, query, action=None):
    """
    3.10: run, summarise or compare SAVED scenarios by name. Tenant-bound and permission-bound: only scenarios the
    viewer may see are found (another company's, or another user's private one, simply does not exist here), running
    needs the planning roles and ownership (or ADMIN / OWNER), and a large scope is queued for the worker, not run
    inside the chat request. Shared by the intent handler and the LLM tool.
    """

    agent = AGENT_NAMES["saved_scenario"]

    def reply(status, text, **extra):
        return {"agent": agent, "status": status, "response": text, **extra}, text

    if viewer is None:
        return reply("NO_USER", "Saved scenarios can only be used by a signed-in user.")

    matches = _scenario_matches(db, company_id, viewer, query)
    visible = scenarios.list_visible(db, company_id, viewer, limit=6)

    if action == "compare":
        if len(matches) < 2:
            names = ", ".join(f"'{s.name}'" for s in visible[:5]) or "none saved yet"
            return reply("NEEDS_SCENARIOS", f"Name two to four saved scenarios to compare, for example \"compare scenarios A and B\". You can use: {names}.")

        try:
            comparison = scenarios.compare(db, company_id, viewer, [s.id for s in matches])
        except (ConflictError, NotFoundError) as exc:
            return reply("NOT_COMPARABLE", str(exc))

        text = _scenario_compare_text(comparison)
        return reply("SUCCESS", text, comparison=comparison)

    if not matches:
        if not visible:
            return reply("NO_SCENARIOS", "There are no saved scenarios you can see yet. Create one under Scenarios.")

        names = ", ".join(f"'{s.name}'" for s in visible[:5])
        return reply("NEEDS_SCENARIO", f"Which saved scenario? Name one of: {names}.")

    scenario = matches[0]

    if action == "run":
        if not scenarios.can_modify(scenario, viewer):
            return reply("FORBIDDEN", f"You cannot run '{scenario.name}': only its creator or an administrator can, and viewers cannot run scenarios.")

        try:
            scenario = scenarios.start(db, scenario)
        except ConflictError as exc:
            return reply("BUSY", str(exc))

        if scenario.status == "QUEUED":
            text = (
                f"Scenario '{scenario.name}' covers {scenario.total_items} products, so it was queued for the background worker. "
                "Ask me to summarise it when it has finished, or watch its progress under Scenarios."
            )
            return reply("QUEUED", text, scenario=scenarios.to_dict(scenario))

    text = scenarios.summary_text(scenario)
    top = ((scenario.results or {}).get("products") or [])[:3]
    return reply("SUCCESS", text, scenario=scenarios.to_dict(scenario), top_products=top)


def _emissions(db, company_id, product, location, query):
    """"What are our biggest emission sources?": the emissions estimate of the last 12 months, top suppliers and products."""

    agent = AGENT_NAMES["emissions"]
    suppliers = emissions.estimate(db, company_id, group_by="supplier", limit=3)
    products = emissions.estimate(db, company_id, group_by="product", limit=3)
    totals = suppliers["totals"]

    if not suppliers["factors_defined"]:
        text = (
            "No emission factors are entered yet, so no emissions can be estimated. Add the factors you are licensed to use "
            "under ESG & Emissions (or Data Management), then product categories, weights and supplier lanes."
        )
        return {"agent": agent, "status": "NO_FACTORS", "estimate": True, "response": text}, text

    def line(rows):
        return "; ".join(
            f"{r['name']} {r['total_tco2e']:,.2f} tCO2e ({r['share_percent'] or 0:.0f}%)" for r in rows if r["total_tco2e"] > 0
        ) or "none yet"

    coverage = totals["coverage_spend_percent"]
    text = (
        f"Estimate (not an audited figure): purchases from {suppliers['from_date']} to {suppliers['to_date']} cause about "
        f"{totals['total_tco2e']:,.2f} tCO2e, spend-based on your own emission factors plus distance-based transport"
        + (f"; the spend factors cover {coverage:.0f}% of spend" if coverage is not None else "")
        + f". Biggest suppliers: {line(suppliers['rows'])}. Biggest products: {line(products['rows'])}."
    )

    if suppliers["data_gaps"]:
        text += f" Data gaps: {', '.join(g['flag'].replace('_', ' ') for g in suppliers['data_gaps'][:3])}."

    result = {
        "agent": agent, "status": "SUCCESS", "estimate": True, "method": suppliers["method"],
        "period": {"from": suppliers["from_date"].isoformat(), "to": suppliers["to_date"].isoformat()},
        "totals": totals, "top_suppliers": suppliers["rows"], "top_products": products["rows"],
        "data_gaps": suppliers["data_gaps"], "response": text,
    }
    return result, text


# ============================================================
# ENTRY POINT
# ============================================================

def answer(db: Session, company_id: int, query: str, use_llm: Optional[bool] = None, viewer=None) -> dict:
    query = (query or "").strip()

    if not query:
        return _envelope(query, "unknown", {}, "Please enter a supply chain question.")

    # Monthly AI quota of the company's plan: counts the question, 402 when
    # used up (no-op when billing is off).
    billing.consume_ai_query(db, company_id)

    reply = intents.casual_reply(query)

    if reply:
        return _envelope(query, "casual", {}, reply)

    intent = intents.detect_intent(query)
    products = services.list_products(db, company_id)
    product = intents.find_product(query, products)

    locations = stock.list_locations(db, company_id)
    exclude = (product.product_code, product.name) if product is not None else ()
    # Only worth matching when there is more than one place stock can be.
    location = intents.find_location(query, locations, exclude) if len(locations) > 1 else None

    if intent == "unknown" and (product is not None or location is not None):
        intent = "inventory"

    if not products and intent not in ("supplier", "unknown", "saved_scenario"):
        return _envelope(
            query,
            intent,
            {},
            "No products are recorded yet. Add products in Data Management first.",
        )

    if intent == "inventory":
        result, text = _inventory(db, company_id, product, location)
    elif intent == "stockout":
        result, text = _stockout(db, company_id, product, location)
    elif intent == "risk":
        result, text = _risk(db, company_id, product, location)
    elif intent == "supplier":
        result, text = _supplier(db, company_id, product, location)
    elif intent == "forecast":
        result, text = _forecast(db, company_id, product, location, query)
    elif intent == "replenishment":
        result, text = _replenishment(db, company_id, product, location)
    elif intent == "simulation":
        result, text = _simulation(db, company_id, product, location, query)
    elif intent == "alternatives":
        result, text = _alternatives(db, company_id, product, location)
    elif intent == "sourcing":
        result, text = _sourcing(db, company_id, product, location, query)
    elif intent == "movements":
        result, text = _movements(db, company_id, product, location, query)
    elif intent == "expiry":
        result, text = _expiry(db, company_id, product, location, query)
    elif intent == "bom":
        result, text = _bom(db, company_id, product, location, query)
    elif intent == "planning":
        result, text = _planning(db, company_id, location)
    elif intent == "forecast_accuracy":
        result, text = _forecast_accuracy(db, company_id, product, location)
    elif intent == "alerts":
        result, text = _alerts(db, company_id, product, location)
    elif intent == "tariff":
        result, text = _tariff(db, company_id, product, location, query)
    elif intent == "emissions":
        result, text = _emissions(db, company_id, product, location, query)
    elif intent == "saved_scenario":
        result, text = saved_scenario(db, company_id, viewer, query, intents.saved_scenario_action(query))
    else:
        # Not understood by the rules: with tool calling on, the LLM may still pick tools.
        envelope = _envelope(query, "unknown", {}, HELP_TEXT, product, location)
        return analyst.finish(db, company_id, query, envelope, use_llm, viewer)

    envelope = _envelope(query, intent, {intent: result}, text, product, location)

    # Optional LLM narration / tool calling (ai/analyst.py). Falls back to this
    # deterministic envelope on any failure or unverified number.
    return analyst.finish(db, company_id, query, envelope, use_llm, viewer)
