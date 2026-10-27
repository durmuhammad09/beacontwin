"""
Tenant-scoped services.

Every function takes `company_id` and only ever reads rows that
belong to that company. The API routers and the AI assistant call
these functions; neither queries business tables directly.

Two views of every stock report:
    network   location_id=None  one row per product, stock summed over all
                                locations, plus a per-location breakdown
    location  location_id=X     one row per product stocked (or sold) at X

Risk uses AVAILABLE stock (on hand minus reserved). For lot-tracked
products, expired lots are not counted (core.lots).
"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from math import sqrt
from typing import Dict, List, Optional, Tuple

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from core import risk as risk_rules
from core import bom, forecast_accuracy, landed_cost, lots, sourcing, stock
from core.errors import ConflictError, NotFoundError  # noqa: F401  (re-exported for routers)
from core.forecasting import demand_statistics, forecast_series
from core.inventory_policy import replenishment_plan
from core.money import ZERO, dec, q4
from core.money import total as exact_sum
from core.simulation import ComponentSupply, SimulationInput, simulate
from core.thresholds import Thresholds
from database.models import (
    PO_INBOUND_STATUSES,
    CompanySettings,
    DemandHistory,
    Product,
    PurchaseOrder,
    Supplier,
    SupplierProduct,
)


DEMAND_STATS_WINDOW_DAYS = 90
DAILY_DEMAND_WINDOW_DAYS = 28


# ============================================================
# SETTINGS
# ============================================================

def get_or_create_settings(db: Session, company_id: int) -> CompanySettings:
    settings = db.get(CompanySettings, company_id)

    if settings is None:
        settings = CompanySettings(company_id=company_id)
        db.add(settings)
        db.commit()
        db.refresh(settings)

    return settings


def get_thresholds(db: Session, company_id: int) -> Thresholds:
    return Thresholds.from_settings(db.get(CompanySettings, company_id))


# ============================================================
# LOOKUPS
# ============================================================

def get_product(db: Session, company_id: int, product_id: int) -> Product:
    product = (
        db.query(Product)
        .filter(Product.id == product_id, Product.company_id == company_id)
        .first()
    )

    if product is None:
        raise NotFoundError("Product not found.")

    return product


def get_supplier(db: Session, company_id: int, supplier_id: int) -> Supplier:
    supplier = (
        db.query(Supplier)
        .filter(Supplier.id == supplier_id, Supplier.company_id == company_id)
        .first()
    )

    if supplier is None:
        raise NotFoundError("Supplier not found.")

    return supplier


def list_products(db: Session, company_id: int) -> List[Product]:
    return (
        db.query(Product)
        .filter(Product.company_id == company_id)
        .order_by(Product.id)
        .all()
    )


def list_suppliers(db: Session, company_id: int) -> List[Supplier]:
    return (
        db.query(Supplier)
        .filter(Supplier.company_id == company_id)
        .order_by(Supplier.id)
        .all()
    )


def supplier_map(db: Session, company_id: int) -> Dict[int, Supplier]:
    return {s.id: s for s in list_suppliers(db, company_id)}


def at_location(column, location_id: int, default_id: int):
    """
    Filter for rows at a location. Rows written before migration 0003 have
    no location and belong to the default location.
    """

    if location_id == default_id:
        return or_(column == location_id, column.is_(None))

    return column == location_id


def open_orders(
    db: Session,
    company_id: int,
    product_id: Optional[int] = None,
    location_id: Optional[int] = None,
) -> List[PurchaseOrder]:
    # 3.9: every order whose goods are still to arrive (APPROVED, SENT, CONFIRMED, PARTIALLY_RECEIVED).
    query = db.query(PurchaseOrder).filter(
        PurchaseOrder.company_id == company_id,
        PurchaseOrder.status.in_(PO_INBOUND_STATUSES),
    )

    if product_id is not None:
        query = query.filter(PurchaseOrder.product_id == product_id)

    if location_id is not None:
        default_id = stock.default_location_id(db, company_id)
        query = query.filter(at_location(PurchaseOrder.location_id, location_id, default_id))

    return query.order_by(PurchaseOrder.expected_date).all()


def _on_order_by_product_location(
    db: Session, company_id: int, default_id: int, product_id: Optional[int] = None
) -> Dict[Tuple[int, int], float]:
    query = db.query(
        PurchaseOrder.product_id, PurchaseOrder.location_id,
        func.sum(PurchaseOrder.quantity - PurchaseOrder.quantity_received),  # 3.9: the open quantity
    ).filter(PurchaseOrder.company_id == company_id, PurchaseOrder.status.in_(PO_INBOUND_STATUSES))

    if product_id is not None:
        query = query.filter(PurchaseOrder.product_id == product_id)

    rows = query.group_by(PurchaseOrder.product_id, PurchaseOrder.location_id).all()

    result = defaultdict(float)

    for product_id, location_id, total in rows:
        result[(product_id, location_id or default_id)] += float(total or 0)

    return dict(result)


def on_order_by_product(db: Session, company_id: int) -> Dict[int, float]:
    totals = defaultdict(float)

    for (product_id, _), quantity in _on_order_by_product_location(
        db, company_id, stock.default_location_id(db, company_id)
    ).items():
        totals[product_id] += quantity

    return dict(totals)


# ============================================================
# DEMAND HISTORY
# ============================================================

def demand_history(
    db: Session,
    company_id: int,
    product_id: int,
    days: Optional[int] = 365,
    location_id: Optional[int] = None,
) -> List[DemandHistory]:
    """Raw rows (one per location per day)."""

    query = db.query(DemandHistory).filter(
        DemandHistory.company_id == company_id,
        DemandHistory.product_id == product_id,
    )

    if location_id is not None:
        default_id = stock.default_location_id(db, company_id)
        query = query.filter(at_location(DemandHistory.location_id, location_id, default_id))

    if days:
        query = query.filter(DemandHistory.date >= date.today() - timedelta(days=days))

    return query.order_by(DemandHistory.date, DemandHistory.location_id).all()


def demand_series(
    db: Session,
    company_id: int,
    product_id: int,
    days: Optional[int] = 365,
    location_id: Optional[int] = None,
) -> List[Tuple[date, float]]:
    """
    Daily demand as (date, quantity): at one location, or summed over the
    network when location_id is None.
    """

    query = db.query(DemandHistory.date, func.sum(DemandHistory.quantity)).filter(
        DemandHistory.company_id == company_id,
        DemandHistory.product_id == product_id,
    )

    if location_id is not None:
        default_id = stock.default_location_id(db, company_id)
        query = query.filter(at_location(DemandHistory.location_id, location_id, default_id))

    if days:
        query = query.filter(DemandHistory.date >= date.today() - timedelta(days=days))

    return [(d, float(q)) for d, q in query.group_by(DemandHistory.date).order_by(DemandHistory.date).all()]


def _std(n, total, total_sq) -> Optional[float]:
    if n is None or n < 7:
        return None

    mean = total / n
    return sqrt(max((total_sq - n * mean * mean) / (n - 1), 0.0))


def demand_std_by_product(db: Session, company_id: int, product_id: Optional[int] = None) -> Dict[int, float]:
    """
    Std-dev of NETWORK daily demand per product over the recent window:
    quantities are summed per day across locations first. Computed with
    sums so it works on any database. Fewer than 7 days -> omitted.
    """

    since = date.today() - timedelta(days=DEMAND_STATS_WINDOW_DAYS)

    daily = db.query(
        DemandHistory.product_id.label("product_id"),
        func.sum(DemandHistory.quantity).label("q"),
    ).filter(DemandHistory.company_id == company_id, DemandHistory.date >= since)

    if product_id is not None:
        daily = daily.filter(DemandHistory.product_id == product_id)

    daily = daily.group_by(DemandHistory.product_id, DemandHistory.date).subquery()

    rows = (
        db.query(daily.c.product_id, func.count(), func.sum(daily.c.q), func.sum(daily.c.q * daily.c.q))
        .group_by(daily.c.product_id)
        .all()
    )

    result = {}

    # Statistics in float: NUMERIC sums come back as Decimal.
    for product_id, n, sum_q, sum_sq in rows:
        std = _std(n, float(sum_q or 0), float(sum_sq or 0))

        if std is not None:
            result[product_id] = std

    return result


def _location_demand_sums(
    db: Session, company_id: int, default_id: int, days: int, product_id: Optional[int] = None
) -> Dict[Tuple[int, int], list]:
    """{(product_id, location_id): [n, sum, sum_sq]} over the last `days` days."""

    since = date.today() - timedelta(days=days)

    query = (
        db.query(
            DemandHistory.product_id,
            DemandHistory.location_id,
            func.count(DemandHistory.id),
            func.sum(DemandHistory.quantity),
            func.sum(DemandHistory.quantity * DemandHistory.quantity),
        )
        .filter(DemandHistory.company_id == company_id, DemandHistory.date >= since)
    )

    if product_id is not None:
        query = query.filter(DemandHistory.product_id == product_id)

    rows = query.group_by(DemandHistory.product_id, DemandHistory.location_id).all()

    result = {}

    for product_id, location_id, n, total, total_sq in rows:
        key = (product_id, location_id or default_id)
        acc = result.setdefault(key, [0, 0.0, 0.0])
        acc[0] += int(n or 0)
        acc[1] += float(total or 0)
        acc[2] += float(total_sq or 0)

    return result


def refresh_daily_demand(db: Session, company_id: int, product_ids) -> int:
    """
    Set Product.daily_demand to the average NETWORK daily demand over the
    last 28 days (all locations summed, divided by the number of days with
    data). Returns the number of products updated.
    """

    since = date.today() - timedelta(days=DAILY_DEMAND_WINDOW_DAYS)
    ids = sorted(set(product_ids))
    means = {}

    # One grouped query per batch instead of two queries per product.
    for start in range(0, len(ids), 5000):
        batch = ids[start:start + 5000]

        for product_id, total, days in (
            db.query(
                DemandHistory.product_id,
                func.sum(DemandHistory.quantity),
                func.count(func.distinct(DemandHistory.date)),
            )
            .filter(
                DemandHistory.company_id == company_id,
                DemandHistory.product_id.in_(batch),
                DemandHistory.date >= since,
            )
            .group_by(DemandHistory.product_id)
        ):
            if days:
                means[product_id] = float(total) / days

    if not means:
        return 0

    # Only the caller's products are updated, even if foreign ids were passed.
    products = (
        db.query(Product)
        .filter(Product.company_id == company_id, Product.id.in_(list(means)))
        .all()
    )

    for product in products:
        product.daily_demand = round(means[product.id], 4)

    return len(products)


# ============================================================
# CONTEXT: everything a report needs, in a fixed number of queries
# ============================================================

class _Context:
    """
    Pass product_id for single-product work (forecast, simulation, one
    stockout check): every load is then filtered to that product instead
    of the whole company.
    """

    def __init__(self, db: Session, company_id: int, product_id: Optional[int] = None):
        self.db = db
        self.company_id = company_id
        self.t = get_thresholds(db, company_id)
        self.default_id = stock.default_location_id(db, company_id)
        self.products = (
            [get_product(db, company_id, product_id)] if product_id is not None else list_products(db, company_id)
        )
        self.product_by_id = {p.id: p for p in self.products}
        self.suppliers = supplier_map(db, company_id)
        self.locations = stock.location_map(db, company_id)

        # product_id -> {location_id: (on_hand, reserved, override)}
        self.levels = defaultdict(dict)

        for pid, location_id, on_hand, reserved, override in stock.level_rows(db, company_id, product_id):
            self.levels[pid][location_id] = (float(on_hand), float(reserved), override)

        # Expired lots stay on hand until written off, but are not available:
        # planning leaves them out (lot-tracked products only).
        self.expired = {key: float(qty) for key, qty in lots.expired_by_level(db, company_id, product_id).items()}
        self._expired_by_product = defaultdict(float)

        for (pid, _), qty in self.expired.items():
            self._expired_by_product[pid] += qty

        sums_28 = _location_demand_sums(db, company_id, self.default_id, DAILY_DEMAND_WINDOW_DAYS, product_id)
        sums_90 = _location_demand_sums(db, company_id, self.default_id, DEMAND_STATS_WINDOW_DAYS, product_id)

        # product_id -> {location_id: mean daily demand with history}
        self.known_demand = defaultdict(dict)

        # Loop names must not reuse `product_id`: the loads below need the
        # constructor argument (None = whole company).
        for (pid, location_id), (n, total, _) in sums_28.items():
            if n:
                self.known_demand[pid][location_id] = total / n

        self.location_std = {key: _std(*acc) for key, acc in sums_90.items()}
        self.network_std = demand_std_by_product(db, company_id, product_id)
        self.on_order = _on_order_by_product_location(db, company_id, self.default_id, product_id)
        self._network_on_order = defaultdict(float)

        for (pid, _), quantity in self.on_order.items():
            self._network_on_order[pid] += quantity

        self._estimated = {}

        # Sourcing: active supplier offers per product, in base currency.
        self.currencies = sourcing.load_currencies(db, company_id)
        self.rule = sourcing.selection_rule(db, company_id)
        self.offers = sourcing.active_offers(db, company_id, self.suppliers, self.currencies, product_id)
        self._current_offer = {}
        self._valuation = {}
        self._landed = None
        self.product_id = product_id

        # Bills of materials valid today (one query; empty for most companies).
        self.bom = bom.load_graph(db, company_id)
        self._dependent = None
        self._dependent_split = {}

    def landed_extra(self, product, offer, location_id: Optional[int]) -> Optional[Decimal]:
        """Freight + insurance + duty + fees per base unit of an offer (3.6), loading duty rules once."""

        if self._landed is None:
            self._landed = landed_cost.LandedCostEngine(self.db, self.company_id, self.currencies)

        return self._landed.extra_per_base_unit(product, offer, location_id)

    def valuation(self, product) -> dict:
        """Unit cost and price per base unit in base currency (today's rate), cached."""

        if product.id not in self._valuation:
            cost, basis = unit_cost_basis(self.currencies, product, self.current_offer(product))
            self._valuation[product.id] = {
                "unit_cost_base": cost,
                "value_basis": basis,
                "price_base": self.currencies.to_base(product.price, product.price_currency),
            }

        return self._valuation[product.id]

    # ---------- lookups ----------

    def location(self, location_id: int):
        location = self.locations.get(location_id)

        if location is None:
            raise NotFoundError("Location not found.")

        return location

    def supplier_for(self, product):
        """The preferred supplier (products.supplier_id)."""

        return self.suppliers.get(product.supplier_id)

    def candidates(self, product) -> List["sourcing.Offer"]:
        return sourcing.candidates_for(product, self.offers.get(product.id, []), self.suppliers, self.currencies)

    def current_offer(self, product) -> Optional["sourcing.Offer"]:
        """The offer risk reports assume the product is bought from."""

        if product.id not in self._current_offer:
            self._current_offer[product.id] = sourcing.current_offer(
                product, self.offers.get(product.id, []), self.suppliers, self.currencies
            )

        return self._current_offer[product.id]

    def expired_stock(self, product_id: int, location_id: Optional[int] = None) -> float:
        if location_id is not None:
            return self.expired.get((product_id, location_id), 0.0)

        return self._expired_by_product.get(product_id, 0.0)

    def network_stock(self, product_id: int) -> Tuple[float, float, float]:
        """(on hand, reserved, available); available leaves out expired lots."""

        on_hand = sum(v[0] for v in self.levels[product_id].values())
        reserved = sum(v[1] for v in self.levels[product_id].values())
        return on_hand, reserved, stock.available(on_hand - self.expired_stock(product_id), reserved)

    def location_stock(self, product_id: int, location_id: int) -> Tuple[float, float, float, Optional[float]]:
        on_hand, reserved, override = self.levels[product_id].get(location_id, (0.0, 0.0, None))
        usable = on_hand - self.expired_stock(product_id, location_id)
        return on_hand, reserved, stock.available(usable, reserved), override

    def product_locations(self, product_id: int) -> List[int]:
        """Locations where the product is stocked or has recent demand."""

        ids = set(self.levels[product_id]) | set(self.known_demand[product_id])

        # A component needed by production but stocked nowhere yet: its
        # dependent demand sits at the default location (see _dependent_shares).
        if not self.levels[product_id] and self.dependent_demand(product_id) > 0:
            ids.add(self.default_id)

        return sorted(ids, key=lambda i: (i != self.default_id, getattr(self.locations.get(i), "code", "")))

    def network_on_order(self, product_id: int) -> float:
        return self._network_on_order.get(product_id, 0.0)

    # ---------- demand ----------

    def _dependent_by_product(self) -> Dict[int, float]:
        """product_id -> dependent daily demand from bills of materials (network), cached."""

        if self._dependent is None:
            if self.bom.empty:
                self._dependent = {}
            else:
                nodes = self.bom.nodes
                own = {n: float(self.product_by_id[n].daily_demand or 0) for n in nodes if n in self.product_by_id}
                # Single-product contexts: the other BOM products' demand (one query).
                own.update(bom.daily_demands(self.db, self.company_id, [n for n in nodes if n not in own]))
                self._dependent = bom.dependent_demand(self.bom, own)

        return self._dependent

    def _dependent_shares(self, product_id: int) -> Dict[int, float]:
        """
        Where a component's dependent demand is consumed: the locations that
        stock it, by on-hand share (equally if all are empty), or the default
        location when it is stocked nowhere.
        """

        if product_id not in self._dependent_split:
            levels = self.levels[product_id]
            total = sum(v[0] for v in levels.values())

            if not levels:
                shares = {self.default_id: 1.0}
            elif total > 0:
                shares = {lid: v[0] / total for lid, v in levels.items()}
            else:
                shares = {lid: 1.0 / len(levels) for lid in levels}

            self._dependent_split[product_id] = shares

        return self._dependent_split[product_id]

    def dependent_demand(self, product_id: int, location_id: Optional[int] = None) -> float:
        """Daily demand from parents' bills of materials (multi-level), network or at one location."""

        if not self.bom.has_parents(product_id):
            return 0.0

        dependent = self._dependent_by_product().get(product_id, 0.0)

        if location_id is None or dependent <= 0:
            return dependent

        return dependent * self._dependent_shares(product_id).get(location_id, 0.0)

    def network_demand(self, product) -> Tuple[float, float]:
        """(independent, dependent) network daily demand; planning uses their sum."""

        return float(product.daily_demand or 0), self.dependent_demand(product.id)

    def location_demand(self, product_id: int, location_id: int) -> Tuple[float, bool]:
        """
        (daily demand at the location, estimated?): its own demand
        (independent_location_demand) plus dependent demand from bills of materials.
        """

        demand, estimated = self.independent_location_demand(product_id, location_id)
        return demand + self.dependent_demand(product_id, location_id), estimated

    def independent_location_demand(self, product_id: int, location_id: int) -> Tuple[float, bool]:
        """
        (the product's own daily demand at the location, estimated?).

        Locations with history use their own 28-day average. Demand the
        network figure does not attribute to any location is split over the
        remaining stocked locations by on-hand share, and flagged estimated.
        """

        known = self.known_demand[product_id]

        if location_id in known:
            return known[location_id], False

        if product_id not in self._estimated:
            product = self.product_by_id[product_id]
            unattributed = max(float(product.daily_demand or 0) - sum(known.values()), 0.0)
            candidates = [lid for lid in self.levels[product_id] if lid not in known]
            stock_total = sum(self.levels[product_id][lid][0] for lid in candidates)

            shares = {}

            for lid in candidates:
                if stock_total > 0:
                    shares[lid] = unattributed * self.levels[product_id][lid][0] / stock_total
                else:
                    shares[lid] = unattributed / len(candidates)

            self._estimated[product_id] = shares

        return self._estimated[product_id].get(location_id, 0.0), True


# ============================================================
# RISK ROWS
# ============================================================

def unit_cost_basis(converter, product: Product, offer) -> Tuple[Optional[Decimal], str]:
    """
    Cost of one base unit in the base currency, and where it came from:
        standard_cost   products.unit_cost
        supplier_cost   the current supplier offer (cost / UoM factor)
        price           the selling price (an estimate: no cost recorded)
        no_rate         nothing convertible (missing FX rate)
    """

    if product.unit_cost is not None:
        value = converter.to_base(product.unit_cost, product.cost_currency)

        if value is not None:
            return value, "standard_cost"

    if offer is not None and offer.unit_cost_base is not None:
        return offer.unit_cost_base, "supplier_cost"

    value = converter.to_base(product.price, product.price_currency)
    return (value, "price") if value is not None else (None, "no_rate")


def _stock_value(ctx: "_Context", product: Product, on_hand) -> Optional[Decimal]:
    """Stock value at cost only (per-location rows: called ~products x locations times)."""

    cost = ctx.valuation(product)["unit_cost_base"]
    return q4(dec(on_hand) * cost) if cost is not None else None


def _value_fields(ctx: "_Context", product: Product, on_hand) -> dict:
    """Stock value at cost (working capital) and at selling price, in base currency."""

    v = ctx.valuation(product)
    qty = dec(on_hand) or ZERO

    return {
        "unit_cost_base": q4(v["unit_cost_base"]),
        "value_basis": v["value_basis"],
        "inventory_value": q4(qty * v["unit_cost_base"]) if v["unit_cost_base"] is not None else None,
        "inventory_value_at_price": q4(qty * v["price_base"]) if v["price_base"] is not None else None,
    }


def _supplier_fields(offer) -> dict:
    """Supplier of the offer the product is bought from (lead time includes any offer override)."""

    return {
        "supplier_id": offer.supplier_id if offer else None,
        "supplier_name": offer.supplier_name if offer else None,
        "lead_time": offer.lead_time if offer else None,
    }


def _risk_fields(available: float, demand: float, lead_time, t: Thresholds) -> dict:
    inv = risk_rules.inventory_risk(available, demand, t)
    out = risk_rules.stockout_risk(available, demand, lead_time, t)

    return {
        "coverage_days": inv["coverage_days"],
        "risk": inv["risk"],
        "reason": inv["reason"],
        "stockout_risk": out["risk"],
        "stockout_reason": out["reason"],
        "overall_risk": risk_rules.worst_risk(inv["risk"], out["risk"]),
    }


_NO_DEMAND = q4(0)


def _demand_fields(demand: float, dependent: float) -> dict:
    """
    daily_demand is what planning uses: the product's own (independent)
    demand plus dependent demand from parents' bills of materials.
    """

    total = q4(demand)

    if dependent <= 0:
        return {"daily_demand": total, "independent_demand": total, "dependent_demand": _NO_DEMAND}

    dependent = q4(dependent)
    return {"daily_demand": total, "independent_demand": total - dependent, "dependent_demand": dependent}


def _location_row(ctx: _Context, product: Product, location_id: int) -> dict:
    location = ctx.location(location_id)
    offer = ctx.current_offer(product)
    on_hand, reserved, avail, override = ctx.location_stock(product.id, location_id)
    own, estimated = ctx.independent_location_demand(product.id, location_id)
    dependent = ctx.dependent_demand(product.id, location_id)
    demand = own + dependent

    return {
        "location_id": location.id,
        "location_code": location.code,
        "location_name": location.name,
        "on_hand": q4(on_hand),
        "reserved": q4(reserved),
        "expired": q4(ctx.expired_stock(product.id, location_id)),
        "available": q4(avail),
        "safety_stock_override": q4(override),
        **_demand_fields(demand, dependent),
        "demand_estimated": estimated,
        "inventory_value": _stock_value(ctx, product, on_hand),
        **_risk_fields(avail, demand, offer.lead_time if offer else None, ctx.t),
    }


def _product_fields(product: Product) -> dict:
    return {
        "product_id": product.id,
        "product_code": product.product_code,
        "product_name": product.name,
        "base_uom": product.base_uom,
        "price": q4(product.price or 0),
        "price_currency": product.price_currency,
        # The product's own cost per base unit ("unit_cost" in report rows is
        # the supplier offer's, per purchase unit).
        "standard_cost": q4(product.unit_cost),
        "cost_currency": product.cost_currency,
    }


BREAKDOWNS = ("at_risk", "all", "none")


def _breakdown_mode(value) -> str:
    """
    How much per-location detail network rows carry:
        at_risk  only locations that are not LOW risk / need action (default)
        all      every location (large: products x locations rows)
        none     counts only
    Booleans are accepted for internal callers (True=all, False=none).
    """

    if value is True:
        return "all"

    if value is False:
        return "none"

    if value not in BREAKDOWNS:
        raise ValueError(f"breakdown must be one of {', '.join(BREAKDOWNS)}")

    return value


def _network_row(ctx: _Context, product: Product, breakdown="at_risk") -> dict:
    breakdown = _breakdown_mode(breakdown)
    offer = ctx.current_offer(product)
    on_hand, reserved, avail = ctx.network_stock(product.id)
    own, dependent = ctx.network_demand(product)
    demand = own + dependent
    locations = [_location_row(ctx, product, lid) for lid in ctx.product_locations(product.id)]
    network = _risk_fields(avail, demand, offer.lead_time if offer else None, ctx.t)
    at_risk = [loc for loc in locations if loc["overall_risk"] == "HIGH"]

    row = {
        **_product_fields(product),
        "inventory": q4(on_hand),  # kept for backward compatibility (= on_hand)
        "on_hand": q4(on_hand),
        "reserved": q4(reserved),
        "expired": q4(ctx.expired_stock(product.id)),
        "available": q4(avail),
        **_demand_fields(demand, dependent),
        **_value_fields(ctx, product, on_hand),
        **_supplier_fields(offer),
        **network,
        "locations_count": len(locations),
        "locations_at_risk": len(at_risk),
        # The network looks fine but at least one site is short.
        "imbalance": network["overall_risk"] in ("LOW", "MEDIUM") and bool(at_risk),
    }

    if breakdown == "all":
        row["locations"] = locations
    elif breakdown == "at_risk":
        row["locations"] = [loc for loc in locations if loc["overall_risk"] != "LOW"]

    return row


def _location_view_row(ctx: _Context, product: Product, location_id: int) -> dict:
    loc = _location_row(ctx, product, location_id)

    return {
        **_product_fields(product),
        "inventory": loc["on_hand"],
        **_value_fields(ctx, product, loc["on_hand"]),
        **_supplier_fields(ctx.current_offer(product)),
        **loc,
    }


def inventory_risk_report(
    db: Session,
    company_id: int,
    location_id: Optional[int] = None,
    breakdown="at_risk",
    ctx: Optional[_Context] = None,
    product_id: Optional[int] = None,
) -> List[dict]:
    """
    product_id restricts the report (and every query behind it) to one product.
    """

    breakdown = _breakdown_mode(breakdown)
    ctx = ctx or _Context(db, company_id, product_id)

    if location_id is None:
        return [_network_row(ctx, p, breakdown) for p in ctx.products]

    ctx.location(location_id)

    return [
        _location_view_row(ctx, p, location_id)
        for p in ctx.products
        if location_id in ctx.product_locations(p.id)
    ]


SINGLE_SOURCE_LIST_LIMIT = 100


def supplier_concentration(db: Session, company_id: int) -> dict:
    """
    How much spend and how many SKUs depend on single suppliers.
    Loads products, suppliers and active offers only (three queries).
    """

    t = get_thresholds(db, company_id)
    suppliers = supplier_map(db, company_id)
    currencies = sourcing.load_currencies(db, company_id)
    offers = sourcing.active_offers(db, company_id, suppliers, currencies)
    products = list_products(db, company_id)

    current, offer_suppliers = {}, {}

    for product in products:
        offer = sourcing.current_offer(product, offers.get(product.id, []), suppliers, currencies)

        if offer is not None:
            current[product.id] = offer
            offer_suppliers[product.id] = {o.supplier_id for o in offers.get(product.id, [])} or {offer.supplier_id}

    def fallback_cost(product):
        """No offer cost: the product's standard cost, else its price (base currency, today)."""

        cost, _ = unit_cost_basis(currencies, product, None)
        return cost

    result = sourcing.concentration(products, current, offer_suppliers, t, fallback_cost)

    single = []

    for product in products:
        offer = current.get(product.id)

        if offer is not None and len(offer_suppliers[product.id]) == 1:
            unit = offer.unit_cost_base if offer.unit_cost_base is not None else (fallback_cost(product) or ZERO)
            single.append(
                {
                    "product_id": product.id,
                    "product_code": product.product_code,
                    "product_name": product.name,
                    "supplier_id": offer.supplier_id,
                    "supplier_name": offer.supplier_name,
                    "estimated_annual_spend": q4((dec(product.daily_demand) or ZERO) * 365 * unit),
                    "cost_estimated": offer.unit_cost_base is None,
                }
            )

    single.sort(key=lambda r: r["estimated_annual_spend"], reverse=True)

    result["base_currency"] = currencies.base
    result["single_source_products"] = single[:SINGLE_SOURCE_LIST_LIMIT]
    result["thresholds"] = {"high_share": t.concentration_high_share, "medium_share": t.concentration_medium_share}
    return result


def supplier_risk_report(db: Session, company_id: int, concentration: Optional[dict] = None) -> List[dict]:
    t = get_thresholds(db, company_id)
    concentration = concentration or supplier_concentration(db, company_id)
    shares = {row["supplier_id"]: row for row in concentration["suppliers"]}

    product_counts = dict(
        db.query(Product.supplier_id, func.count(Product.id))
        .filter(Product.company_id == company_id)
        .group_by(Product.supplier_id)
        .all()
    )

    offered = dict(
        db.query(SupplierProduct.supplier_id, func.count(func.distinct(SupplierProduct.product_id)))
        .filter(SupplierProduct.company_id == company_id, sourcing.active_filter())
        .group_by(SupplierProduct.supplier_id)
        .all()
    )

    rows = []
    # 3.5: external risk component (matched weather / disaster / news events), one query for all suppliers.
    from core import external_signals  # late: that module imports alerts, which imports this one

    external = external_signals.supplier_adjustments(db, company_id)

    for supplier in list_suppliers(db, company_id):
        assessment = risk_rules.supplier_risk(supplier.reliability, supplier.lead_time, t)
        blended = external_signals.apply_to_assessment(assessment, external, supplier.id)
        share = shares.get(supplier.id, {})

        rows.append(
            {
                "supplier_id": supplier.id,
                "supplier_name": supplier.name,
                "location": supplier.location,
                "lead_time": float(supplier.lead_time),
                "reliability": float(supplier.reliability),
                # Products with this supplier as preferred supplier.
                "products_supplied": int(product_counts.get(supplier.id, 0)),
                # Products this supplier has an active offer for.
                "products_offered": int(offered.get(supplier.id, 0)),
                "risk": blended["risk"],
                "reason": assessment["reason"] + (f"; {blended['explanation']}" if blended["explanation"] else ""),
                # 3.5: 0-100 score and its parts. internal = reliability and lead time (LOW 20, MEDIUM 50, HIGH 80);
                # external = matched outside events; score = internal + weight x (external - internal), if higher.
                "risk_score": blended["score"],
                "internal_risk": blended["internal_risk"],
                "internal_risk_score": blended["internal_score"],
                "external_risk_score": blended["external_score"],
                "external_risk_weight": blended["external_weight"],
                "external_events": blended["external_events"],
                "external_events_total": blended["external_events_total"],
                "explanation": blended["explanation"],
                "estimated_annual_spend": share.get("estimated_annual_spend", 0.0),
                "spend_share": share.get("spend_share", 0.0),
                "sku_share": share.get("sku_share", 0.0),
                "single_source_skus": share.get("single_source_skus", 0),
                "concentration_risk": share.get("concentration_risk", "LOW"),
                "concentration_reason": share.get("concentration_reason", "No products are bought from this supplier"),
            }
        )

    return rows


def stockout_for_product(db: Session, company_id: int, product_id: int, location_id: Optional[int] = None) -> dict:
    ctx = _Context(db, company_id, product_id)
    product = get_product(db, company_id, product_id)

    if location_id is not None:
        row = _location_view_row(ctx, product, location_id)
    else:
        row = _network_row(ctx, product, breakdown="all")

    return {
        "product_id": product.id,
        "product_name": product.name,
        "location_id": location_id,
        "inventory": row["inventory"],
        "available": row["available"],
        "daily_demand": row["daily_demand"],
        "independent_demand": row["independent_demand"],
        "dependent_demand": row["dependent_demand"],
        "supplier_lead_time": row["lead_time"],
        "stockout_days": row["coverage_days"],
        "stockout_risk": row["stockout_risk"],
        "reason": row["stockout_reason"],
        "locations": [
            {k: loc[k] for k in ("location_id", "location_code", "available", "daily_demand", "dependent_demand",
                                 "coverage_days", "stockout_risk", "stockout_reason", "demand_estimated")}
            for loc in row.get("locations", [])
        ],
    }


# ============================================================
# FORECAST
# ============================================================

def product_forecast(
    db: Session,
    company_id: int,
    product_id: int,
    days: int = 14,
    location_id: Optional[int] = None,
) -> dict:
    product = get_product(db, company_id, product_id)

    if location_id is not None:
        location = stock.get_location(db, company_id, location_id)

    series = demand_series(db, company_id, product_id, days=365, location_id=location_id)

    if series:
        # The model chosen for this product by backtesting (core.forecast_accuracy), if any.
        chosen = forecast_accuracy.selected_model(db, company_id, product_id)
        result = forecast_series([q for _, q in series], days, model=chosen.model if chosen else None)
        result["selected_model"] = forecast_accuracy.selection_out(chosen) if chosen else None
        result["history"] = [{"date": d.isoformat(), "quantity": q} for d, q in series]
    else:
        # The product's own demand: forecasts never include BOM (dependent) demand.
        if location_id is None:
            demand, estimated = float(product.daily_demand or 0), False
        else:
            demand, estimated = _Context(db, company_id, product.id).independent_location_demand(product.id, location_id)

        result = {
            "method": "baseline_daily_demand",
            "mae": None,
            "history_points": 0,
            "forecast": [
                {"day": d, "predicted_demand": round(demand, 4), "lower": round(demand, 4), "upper": round(demand, 4)}
                for d in range(1, days + 1)
            ],
            "history": [],
            "note": (
                "No demand history recorded here; using an estimated share of the product's daily demand."
                if estimated
                else "No demand history recorded; using the product's daily demand."
            ),
        }

    result.update(
        {
            "product_id": product.id,
            "product_code": product.product_code,
            "product_name": product.name,
            "current_daily_demand": float(product.daily_demand or 0),
            "location_id": location_id,
            "location_code": location.code if location_id is not None else None,
            "scope": "location" if location_id is not None else "network",
        }
    )

    return result


# ============================================================
# REPLENISHMENT
# ============================================================

def _plan_inputs(ctx: _Context, product: Product, location_id: Optional[int]) -> dict:
    if location_id is None:
        _, _, avail = ctx.network_stock(product.id)
        own, dependent = ctx.network_demand(product)
        return {
            "inventory": avail,
            "daily_demand": own + dependent,
            "on_order": ctx.network_on_order(product.id),
            "demand_std": ctx.network_std.get(product.id),
            "safety_stock_override": None,
        }

    _, _, avail, override = ctx.location_stock(product.id, location_id)
    demand, _ = ctx.location_demand(product.id, location_id)
    return {
        "inventory": avail,
        "daily_demand": demand,
        "on_order": ctx.on_order.get((product.id, location_id), 0.0),
        "demand_std": ctx.location_std.get((product.id, location_id)),
        "safety_stock_override": override,
    }


def _evaluate(
    ctx: _Context, product: Product, inputs: dict, offers, location_id: Optional[int] = None, landed: bool = False
) -> List[dict]:
    """
    A replenishment plan per candidate offer (safety stock depends on lead time).
    landed: also the offer's freight + insurance + duty + fees per base unit, for the CHEAPEST rule (3.6).
    """

    evaluations = []

    for offer in offers:
        # Planning runs in BASE units: the supplier's terms are converted.
        plan = replenishment_plan(
            lead_time=offer.lead_time,
            reliability=offer.reliability,
            moq=offer.moq_base,
            order_multiple=offer.multiple_base,
            t=ctx.t,
            **inputs,
        )
        evaluation = {"offer": offer, "plan": plan, "need": plan["unrounded_order_qty"]}

        if landed and offer.unit_cost_base is not None:
            evaluation["landed_extra_base"] = ctx.landed_extra(product, offer, location_id)

        evaluations.append(evaluation)

    return evaluations


PLAN_QUANTITIES = (
    "inventory_position", "on_order", "safety_stock", "reorder_point", "order_up_to",
    "recommended_order_qty", "unrounded_order_qty",
)


def _exact_plan(plan: dict) -> dict:
    """Plan quantities (computed in float) as exact Decimals for the API."""

    return {**plan, **{key: q4(plan[key]) for key in PLAN_QUANTITIES if key in plan}}


def _plan(ctx: _Context, product: Product, location_id: Optional[int], rule: Optional[str] = None) -> dict:
    """
    Replenishment plan with the supplier chosen by `rule` (default: the
    company's setting) among the product's active offers. Quantities are in
    the product's BASE unit; the order quantity respects that supplier's MOQ
    and order multiple (converted from its purchase unit) and is also given
    in purchase units. Costs are Decimal, in the base currency.
    """

    rule = rule or ctx.rule
    inputs = _plan_inputs(ctx, product, location_id)
    demand = inputs["daily_demand"]
    dependent = ctx.dependent_demand(product.id, location_id)
    candidates = ctx.candidates(product)

    if not candidates:
        plan = replenishment_plan(lead_time=None, reliability=None, t=ctx.t, **inputs)
        return {
            "available": q4(inputs["inventory"]),
            **_demand_fields(demand, dependent),
            "base_uom": product.base_uom,
            "purchase_uom": None,
            "uom_factor": None,
            "recommended_purchase_qty": q4(0),
            "supplier_id": None,
            "supplier_name": None,
            "lead_time": None,
            "reliability": None,
            "offer_id": None,
            "selection_rule": rule,
            "selection_reason": "No supplier has an active offer for this product",
            "suppliers_considered": 0,
            "unit_cost": None,
            "currency": None,
            "unit_cost_base": None,
            "base_currency": ctx.currencies.base,
            "moq": None,
            "order_multiple": None,
            "estimated_order_cost": q4(0),
            "order_cost_basis": "none",
            **_exact_plan(plan),
        }

    quick = sourcing.pick_without_plans(candidates, rule) if len(candidates) > 1 else None

    if len(candidates) == 1:
        chosen, reason = _evaluate(ctx, product, inputs, candidates)[0], "Only supplier with an active offer"
    elif quick is not None:
        # PREFERRED / FASTEST: only the chosen offer needs a plan.
        chosen, reason = _evaluate(ctx, product, inputs, [quick[0]])[0], quick[1]
    else:
        evaluations = _evaluate(ctx, product, inputs, candidates, location_id, landed=rule == "CHEAPEST")
        chosen, reason, _ = sourcing.select_offer(evaluations, rule, demand * ctx.t.review_period_days)

    offer, plan = chosen["offer"], chosen["plan"]
    quantity = dec(plan["recommended_order_qty"])

    if offer.unit_cost_base is not None:
        unit, basis = offer.unit_cost_base, "supplier_cost"
    else:
        unit, basis = ctx.valuation(product)["unit_cost_base"], ctx.valuation(product)["value_basis"]

    return {
        "available": q4(inputs["inventory"]),
        **_demand_fields(demand, dependent),
        "base_uom": product.base_uom,
        "purchase_uom": offer.purchase_uom,
        "uom_factor": offer.uom_factor,
        "recommended_purchase_qty": q4(quantity / offer.uom_factor),
        "supplier_id": offer.supplier_id,
        "supplier_name": offer.supplier_name,
        "lead_time": offer.lead_time,
        "reliability": offer.reliability,
        "offer_id": offer.id,
        "selection_rule": rule,
        "selection_reason": reason,
        "suppliers_considered": len(candidates),
        # Per PURCHASE unit, in the offer currency, as agreed with the supplier.
        "unit_cost": offer.unit_cost,
        "currency": offer.currency,
        # Per BASE unit, in the base currency.
        "unit_cost_base": q4(offer.unit_cost_base),
        "base_currency": ctx.currencies.base,
        "moq": offer.moq,
        "order_multiple": offer.order_multiple,
        "estimated_order_cost": q4(quantity * unit) if unit is not None else None,
        "order_cost_basis": basis if unit is not None else "no_rate",
        **_exact_plan(plan),
    }


ACTIONABLE = ("REORDER_NOW", "ASSIGN_SUPPLIER")
_PRIORITY = {"REORDER_NOW": 0, "ASSIGN_SUPPLIER": 1, "OK": 2, "NO_DEMAND": 3}


def replenishment_report(
    db: Session,
    company_id: int,
    actionable_only: bool = False,
    location_id: Optional[int] = None,
    ctx: Optional[_Context] = None,
    breakdown="at_risk",
    product_id: Optional[int] = None,
    rule: Optional[str] = None,
) -> List[dict]:
    """
    Network rows carry per-location plans per `breakdown` (at_risk = only
    locations that need action). product_id restricts to one product.

    rule: supplier selection rule for this report (PREFERRED, CHEAPEST,
    FASTEST, BEST_SCORE); default the company's setting. Each row (and each
    location) carries the chosen supplier and why.
    """

    if rule is not None and rule not in sourcing.RULES:
        raise ValueError(f"rule must be one of {', '.join(sourcing.RULES)}")

    breakdown = _breakdown_mode(breakdown)
    ctx = ctx or _Context(db, company_id, product_id)
    rows = []

    if location_id is not None:
        location = ctx.location(location_id)

    for product in ctx.products:
        # Supplier fields come from the plan (the chosen offer).
        base = _product_fields(product)

        if location_id is not None:
            if location_id not in ctx.product_locations(product.id):
                continue

            plan = _plan(ctx, product, location_id, rule)

            if actionable_only and plan["action"] not in ACTIONABLE:
                continue

            on_hand, _, _, _ = ctx.location_stock(product.id, location_id)
            rows.append(
                {
                    **base,
                    "location_id": location.id,
                    "location_code": location.code,
                    "inventory": q4(on_hand),
                    **plan,
                }
            )
            continue

        plan = _plan(ctx, product, None, rule)
        on_hand, _, _ = ctx.network_stock(product.id)
        sites = []

        for lid in ctx.product_locations(product.id):
            site = _plan(ctx, product, lid, rule)
            location = ctx.location(lid)
            sites.append({"location_id": lid, "location_code": location.code, "location_name": location.name, **site})

        to_reorder = [s for s in sites if s["action"] == "REORDER_NOW"]

        if actionable_only and plan["action"] not in ACTIONABLE and not to_reorder:
            continue

        row = {
            **base,
            "inventory": q4(on_hand),
            **plan,
            "locations_count": len(sites),
            "locations_to_reorder": len(to_reorder),
        }

        if breakdown == "all":
            row["locations"] = sites
        elif breakdown == "at_risk":
            row["locations"] = [s for s in sites if s["action"] in ACTIONABLE]

        rows.append(row)

    def sort_key(row):
        action = row["action"]

        if location_id is None and row.get("locations_to_reorder") and action not in ACTIONABLE:
            action = "REORDER_NOW"

        return (_PRIORITY.get(action, 9), row.get("days_until_reorder") or 0)

    rows.sort(key=sort_key)
    return rows


# ============================================================
# SIMULATION
# ============================================================

def simulate_product(
    db: Session,
    company_id: int,
    product_id: int,
    scenario: str = "baseline",
    disruption_days: int = 0,
    demand_multiplier: float = 1.0,
    horizon_days: int = 30,
    runs: int = 200,
    replenish: bool = True,
    use_forecast: bool = True,
    location_id: Optional[int] = None,
) -> dict:
    ctx = _Context(db, company_id, product_id)
    product = ctx.product_by_id[product_id]
    location = ctx.location(location_id) if location_id is not None else None

    series = demand_series(db, company_id, product_id, days=365, location_id=location_id)
    values = [q for _, q in series]

    if location_id is None:
        _, _, start_stock = ctx.network_stock(product.id)
        base_demand = float(product.daily_demand or 0)
    else:
        _, _, start_stock, _ = ctx.location_stock(product.id, location_id)
        base_demand, _ = ctx.independent_location_demand(product.id, location_id)

    # Components: parents' production adds a steady dependent demand on top
    # of the product's own (forecast) demand. 0 for everything else.
    dependent = ctx.dependent_demand(product.id, location_id)

    if use_forecast and len(values) >= 4:
        forecast = forecast_series(values, horizon_days)
        daily_demand = [row["predicted_demand"] + dependent for row in forecast["forecast"]]
        demand_source = forecast["method"] + (" + bill-of-materials demand" if dependent > 0 else "")
    else:
        daily_demand = [base_demand + dependent]
        demand_source = "daily_demand" + (" + bill-of-materials demand" if dependent > 0 else "")

    stats = demand_statistics(values)
    demand_std = stats["std"] if stats else (base_demand + dependent) * 0.25
    base_demand += dependent

    today = date.today()
    # 3.9: open quantity on its best-known arrival day (supplier ETA, else confirmed date, else expected date).
    inbound = [
        (max((po.arrival_date - today).days, 1), float(po.open_quantity))
        for po in open_orders(db, company_id, product_id, location_id)
    ]

    # Perishables: unexpired lots in the starting stock expire on their last
    # usable day (day 1 = today); receipts get the product's shelf life.
    perishable_lots = []

    if product.track_lots:
        perishable_lots = [
            ((b.expiry_date - today).days + 1, float(b.on_hand))
            for b in lots.balances(db, company_id, product.id, location_id)
            if b.expiry_date is not None and not lots.is_expired(b.expiry_date, today)
        ]

    # The supplier replenishment would order from (company selection rule).
    plan = _plan(ctx, product, location_id)
    lead_time = plan["lead_time"]
    reliability = plan["reliability"] if plan["reliability"] is not None else 1.0

    inp = SimulationInput(
        inventory=start_stock,
        daily_demand=daily_demand,
        lead_time=lead_time,
        reliability=reliability,
        inbound=inbound,
        # The simulation is statistics: floats in, floats out.
        reorder_point=float(plan["reorder_point"]) if replenish and plan["reorder_point"] is not None else None,
        order_up_to=float(plan["order_up_to"]) if replenish and plan["order_up_to"] is not None else None,
        horizon_days=horizon_days,
        scenario=scenario,
        disruption_days=disruption_days,
        demand_multiplier=demand_multiplier,
        demand_std=demand_std,
        lots=perishable_lots,
        shelf_life_days=product.shelf_life_days if product.track_lots else None,
    )

    production = _production_inputs(ctx, product, location_id, horizon_days)

    if production is not None:
        inp.components = production["supplies"]

    result = simulate(inp, runs=runs)

    # Compare with the undisrupted path so the impact is explicit.
    baseline = simulate(SimulationInput(**{**inp.__dict__, "scenario": "baseline"}), runs=0)
    extra_lost = round(result["lost_sales"] - baseline["lost_sales"], 4)
    price_base = ctx.valuation(product)["price_base"]

    result.update(
        {
            "product_id": product.id,
            "product_name": product.name,
            "location_id": location_id,
            "location_code": location.code if location else None,
            "scope": "location" if location else "network",
            "supplier_name": plan["supplier_name"],
            "initial_inventory": start_stock,
            "daily_demand": round(base_demand, 4),
            "independent_demand": round(base_demand - dependent, 4),
            "dependent_demand": round(dependent, 4),
            "demand_source": demand_source,
            "lead_time": lead_time,
            "reliability": reliability,
            "replenishment_enabled": replenish and lead_time is not None,
            "reorder_point": plan["reorder_point"],
            "order_up_to": plan["order_up_to"],
            "open_inbound": [{"day": d, "quantity": q} for d, q in inbound],
            "baseline_comparison": {
                "stockout_day": baseline["stockout_day"],
                "lost_sales": baseline["lost_sales"],
                "fill_rate": baseline["fill_rate"],
            },
            "impact": {
                "additional_lost_sales": round(extra_lost, 2),
                "fill_rate_change": round(result["fill_rate"] - baseline["fill_rate"], 4),
                # Money: exact, at selling price in the base currency.
                "lost_revenue": q4(dec(extra_lost) * price_base) if price_base is not None else None,
                # Expired stock thrown away, at unit cost (perishables only).
                "waste_cost": (
                    q4(dec(result["waste"]) * ctx.valuation(product)["unit_cost_base"])
                    if ctx.valuation(product)["unit_cost_base"] is not None else None
                ),
                "base_currency": ctx.currencies.base,
            },
            "bom": _production_summary(production, result, inp) if production is not None else None,
        }
    )

    return result


def _production_inputs(ctx: _Context, product: Product, location_id: Optional[int], horizon_days: int) -> Optional[dict]:
    """
    The direct components of a product with a bill of materials (valid today):
    what the simulation may use to produce it. None for other products.

    A component shared with other parents (or sold on its own) is allocated
    to this product by its share of the component's total demand, so the
    same stock is not counted twice. Sub-assemblies count their own stock
    only. Component purchase orders due within the horizon are added on
    their expected day, with the same share.
    """

    edges = ctx.bom.children.get(product.id)

    if not edges:
        return None

    db, company_id = ctx.db, ctx.company_id
    ids = sorted({e.component_id for e in edges})
    available = bom.available_stock(db, company_id, ids, location_id)
    own = bom.daily_demands(db, company_id, ids)
    dependent = ctx._dependent_by_product()
    codes = {p.id: p for p in db.query(Product).filter(Product.company_id == company_id, Product.id.in_(ids))}
    parent_total = sum(ctx.network_demand(product))

    query = db.query(
        PurchaseOrder.product_id,
        func.coalesce(PurchaseOrder.supplier_eta, PurchaseOrder.confirmed_date, PurchaseOrder.expected_date),
        PurchaseOrder.quantity - PurchaseOrder.quantity_received,
    ).filter(
        PurchaseOrder.company_id == company_id, PurchaseOrder.status.in_(PO_INBOUND_STATUSES),
        PurchaseOrder.product_id.in_(ids),
    )

    if location_id is not None:
        query = query.filter(at_location(PurchaseOrder.location_id, location_id, ctx.default_id))

    today = date.today()
    inbound = defaultdict(list)

    for pid, expected, quantity in query:
        day = max((expected - today).days, 1)

        if day <= horizon_days:
            inbound[pid].append((day, float(quantity)))

    rows, supplies = [], []

    for pid in ids:
        per_unit = sum(e.gross_f for e in edges if e.component_id == pid)
        component = codes[pid]
        total = own.get(pid, 0.0) + dependent.get(pid, 0.0)
        need = parent_total * per_unit
        share = min(need / total, 1.0) if total > 0 and need > 0 else 1.0
        allocated = available.get(pid, 0.0) * share
        arriving = [(day, qty * share) for day, qty in inbound[pid]]

        supplies.append(ComponentSupply(code=component.product_code, per_unit=per_unit, stock=allocated, inbound=arriving))
        rows.append({
            "product_id": pid,
            "product_code": component.product_code,
            "product_name": component.name,
            "base_uom": component.base_uom,
            "gross_quantity": round(per_unit, 6),
            "available": round(available.get(pid, 0.0), 4),
            "allocated_share": round(share, 4),
            "allocated": round(allocated, 4),
            "inbound": round(sum(q for _, q in arriving), 4),
            "buildable_units": round(allocated / per_unit, 2),
            "buildable_with_inbound": round((allocated + sum(q for _, q in arriving)) / per_unit, 2),
        })

    return {"rows": rows, "supplies": supplies}


def _production_summary(production: dict, result: dict, inp: SimulationInput) -> dict:
    """Buildable units now, the bottleneck component(s), and what the components cost in lost sales."""

    rows = production["rows"]
    buildable = min(r["buildable_units"] for r in rows)
    bottlenecks = [r for r in rows if r["buildable_units"] <= buildable + 1e-9]

    for r in rows:
        r["is_bottleneck"] = r in bottlenecks

    # The same scenario with unlimited components: the difference is caused by them.
    unlimited = simulate(SimulationInput(**{**inp.__dict__, "components": []}), runs=0)
    run = result.get("production") or {}

    return {
        "buildable_units": buildable,
        "buildable_with_inbound": min(r["buildable_with_inbound"] for r in rows),
        "bottleneck": {k: bottlenecks[0][k] for k in ("product_id", "product_code", "product_name", "buildable_units")},
        "bottlenecks": [r["product_code"] for r in bottlenecks],
        "components": rows,
        "produced": run.get("produced"),
        "production_capped": run.get("first_capped_day") is not None,
        "first_capped_day": run.get("first_capped_day"),
        "binding_component": run.get("binding_component"),
        "lost_sales_from_components": round(max(result["lost_sales"] - unlimited["lost_sales"], 0.0), 2),
    }


# ============================================================
# ALTERNATIVE SUPPLIERS
# ============================================================

def alternative_suppliers(
    db: Session,
    company_id: int,
    product_id: int,
    max_lead_time: Optional[float] = None,
    min_reliability: Optional[float] = None,
    location_id: Optional[int] = None,
) -> dict:
    """
    Other suppliers that actually sell this product (an active offer in
    supplier_products), ranked by the BEST_SCORE weighting: reliability 50%,
    speed 30%, landed cost 20%. Costs are compared for the same order
    quantity after each offer's MOQ / multiple rounding.
    """

    ctx = _Context(db, company_id, product_id)
    t = ctx.t
    product = ctx.product_by_id[product_id]

    if location_id is not None:
        ctx.location(location_id)

    inputs = _plan_inputs(ctx, product, location_id)
    avail, demand = inputs["inventory"], inputs["daily_demand"]
    coverage = risk_rules.coverage_days(avail, demand)

    current = ctx.current_offer(product)
    # Landed cost (3.6): freight, insurance, duty and fees count in the cost comparison.
    evaluations = _evaluate(ctx, product, inputs, ctx.candidates(product), location_id, landed=True)

    if evaluations:
        sourcing.select_offer(evaluations, "BEST_SCORE", demand * t.review_period_days)

    by_supplier = {e["offer"].supplier_id: e for e in evaluations}
    current_eval = by_supplier.get(current.supplier_id) if current else None

    candidates = [e for e in evaluations if current is None or e["offer"].supplier_id != current.supplier_id]

    if max_lead_time is not None:
        candidates = [e for e in candidates if e["offer"].lead_time <= max_lead_time]

    if min_reliability is not None:
        candidates = [e for e in candidates if e["offer"].reliability >= min_reliability]

    def describe(e) -> dict:
        offer = e["offer"]
        return {
            **offer.as_dict(),
            "location": offer.supplier_location,
            "risk": risk_rules.supplier_risk(offer.reliability, offer.lead_time, t)["risk"],
            "score": e["score"],
            "base_uom": product.base_uom,
            "compare_qty": q4(e["compare_qty"]),
            # Per base unit, in base currency, after MOQ / multiple overbuy.
            "effective_unit_cost": e["effective_unit_cost"],
            # Freight + insurance + duty + fees per base unit included in effective_unit_cost (3.6).
            "landed_extra_base": q4(e.get("landed_extra_base")) if e.get("landed_extra_base") is not None else None,
            "recommended_order_qty": q4(e["plan"]["recommended_order_qty"]),
            "recommended_purchase_qty": q4(dec(e["plan"]["recommended_order_qty"]) / offer.uom_factor),
            "rounding_reason": e["plan"]["rounding_reason"],
            "arrives_before_stockout": coverage is None or offer.lead_time <= coverage,
        }

    alternatives = []

    for e in candidates:
        row = describe(e)
        row["lead_time_vs_current"] = round(e["offer"].lead_time - current.lead_time, 2) if current else None
        row["unit_cost_vs_current"] = (
            q4(e["effective_unit_cost"] - current_eval["effective_unit_cost"])
            if current_eval
            and e["effective_unit_cost"] is not None
            and current_eval["effective_unit_cost"] is not None
            else None
        )
        alternatives.append(row)

    alternatives.sort(key=lambda a: a["score"], reverse=True)

    message = None

    if not alternatives:
        message = (
            "No other supplier has an active offer for this product"
            + (" that meets the filters" if (max_lead_time is not None or min_reliability is not None) and len(evaluations) > 1 else "")
            + ". Add offers under Supplier offers (/supplier-products) to qualify alternatives."
        )

    return {
        "product_id": product.id,
        "product_name": product.name,
        "location_id": location_id,
        "coverage_days": round(coverage, 2) if coverage is not None else None,
        "base_currency": ctx.currencies.base,
        "current_supplier": (
            {
                **(describe(current_eval) if current_eval else current.as_dict()),
                "risk": risk_rules.supplier_risk(current.reliability, current.lead_time, t)["risk"],
            }
            if current
            else None
        ),
        "alternative_suppliers": alternatives,
        "message": message,
    }


# ============================================================
# BUSINESS INTELLIGENCE
# ============================================================

def open_order_value(db: Session, company_id: int, ctx: "_Context", location_id: Optional[int] = None) -> dict:
    """
    Value of open purchase orders in the base currency. Each order is
    converted at the rate on its ORDER date (when the cost was agreed).
    Orders without a recorded cost (placed before costs were captured) are
    valued at the product's cost basis today and counted as estimated.
    """

    value, estimated, missing = ZERO, 0, 0

    for order in open_orders(db, company_id, location_id=location_id):
        quantity = dec(order.open_quantity) or ZERO

        if order.unit_cost is not None:
            amount = ctx.currencies.to_base(quantity * dec(order.unit_cost), order.currency, order.order_date)
        else:
            product = ctx.product_by_id.get(order.product_id)
            unit = ctx.valuation(product)["unit_cost_base"] if product is not None else None
            amount = quantity * unit if unit is not None else None
            estimated += 1

        if amount is None:
            missing += 1
        else:
            value += amount

    return {"value": q4(value), "estimated": estimated, "missing": missing}


def _location_summaries(ctx: _Context, products: List[dict], replenishment: List[dict]) -> List[dict]:
    summary = {
        lid: {
            "location_id": lid,
            "location_code": loc.code,
            "location_name": loc.name,
            "type": loc.type,
            "city": loc.city,
            "country": loc.country,
            "is_active": loc.is_active,
            "is_default": lid == ctx.default_id,
            "products": 0,
            # Units are summed across products as a rough volume indicator only
            # (products may have different base units).
            "on_hand_units": ZERO,
            "stock_value": ZERO,  # at cost, base currency
            "stockout_high": 0,
            "coverage_high": 0,
            "reorder_now": 0,
        }
        for lid, loc in ctx.locations.items()
    }

    for row in products:
        for loc in row.get("locations", []):
            s = summary[loc["location_id"]]
            s["products"] += 1
            s["on_hand_units"] += loc["on_hand"]
            s["stock_value"] += loc["inventory_value"] or ZERO
            s["stockout_high"] += loc["stockout_risk"] == "HIGH"
            s["coverage_high"] += loc["risk"] == "HIGH"

    for row in replenishment:
        for site in row.get("locations", []):
            summary[site["location_id"]]["reorder_now"] += site["action"] == "REORDER_NOW"

    for s in summary.values():
        s["on_hand_units"] = q4(s["on_hand_units"])
        s["stock_value"] = q4(s["stock_value"])

    return sorted(summary.values(), key=lambda s: (-s["stockout_high"], s["location_code"]))


def business_intelligence(
    db: Session,
    company_id: int,
    top_n: int = 10,
    location_id: Optional[int] = None,
) -> dict:
    ctx = _Context(db, company_id)
    # Full breakdowns are needed for the per-location summary; they are not
    # returned (top_risks drops them), so the response stays small.
    products = inventory_risk_report(db, company_id, location_id=location_id, ctx=ctx, breakdown="all")
    concentration = supplier_concentration(db, company_id)
    suppliers = supplier_risk_report(db, company_id, concentration=concentration)
    replenishment = replenishment_report(db, company_id, location_id=location_id, ctx=ctx, breakdown="all")

    open_po_count = len(open_orders(db, company_id, location_id=location_id))

    inventory_distribution = defaultdict(int)
    stockout_distribution = defaultdict(int)

    for row in products:
        inventory_distribution[row["risk"]] += 1
        stockout_distribution[row["stockout_risk"]] += 1

    supplier_distribution = defaultdict(int)

    for row in suppliers:
        supplier_distribution[row["risk"]] += 1

    def urgency(row):
        coverage = row["coverage_days"] if row["coverage_days"] is not None else 1e9
        return (-risk_rules.RISK_SCORES.get(row["overall_risk"], 0), coverage)

    top_risks = [
        {k: v for k, v in row.items() if k != "locations"}
        for row in sorted(products, key=urgency)[:top_n]
    ]

    reorder_now = [r for r in replenishment if r["action"] == "REORDER_NOW"]
    sites_to_reorder = sum(r.get("locations_to_reorder", 0) for r in replenishment)
    unassigned = [r for r in replenishment if r["action"] == "ASSIGN_SUPPLIER"]
    imbalanced = [r for r in products if r.get("imbalance")]

    high_risk_suppliers = sorted(
        [s for s in suppliers if s["risk"] == "HIGH"],
        key=lambda s: s["products_supplied"],
        reverse=True,
    )

    overall = risk_rules.worst_risk(
        *[r["overall_risk"] for r in products],
        *[r["overall_risk"] for row in products for r in row.get("locations", [])],
        *[s["risk"] for s in suppliers],
    )

    recommendations = []

    if reorder_now:
        total_cost = exact_sum(r["estimated_order_cost"] for r in reorder_now)
        recommendations.append(
            f"Place replenishment orders for {len(reorder_now)} product(s) at or below "
            f"their reorder point (estimated cost {total_cost:,.0f})."
        )

    if location_id is None and sites_to_reorder > len(reorder_now):
        recommendations.append(
            f"{sites_to_reorder} product-location combination(s) are at their reorder point; "
            "see Replenishment by location."
        )

    if stockout_distribution.get("HIGH"):
        recommendations.append(
            f"{stockout_distribution['HIGH']} product(s) will run out before a new order can arrive; "
            "expedite open orders or source from a faster supplier."
        )

    if imbalanced:
        recommendations.append(
            f"{len(imbalanced)} product(s) have enough stock in the network but are short at some "
            "locations; consider rebalancing."
        )

    if high_risk_suppliers:
        names = ", ".join(s["supplier_name"] for s in high_risk_suppliers[:3])
        recommendations.append(
            f"Review high-risk suppliers ({names}) and qualify alternatives for their products."
        )

    if unassigned:
        recommendations.append(
            f"Assign a supplier to {len(unassigned)} product(s) so lead-time risk can be assessed."
        )

    conc = concentration["summary"]

    if conc["concentration_risk"] != "LOW" and conc["top_supplier_name"]:
        recommendations.append(
            f"{conc['top_supplier_name']} accounts for {conc['top_supplier_spend_share']:.0%} of estimated spend, "
            f"and {conc['single_source_skus']} product(s) have only one supplier; qualify second sources."
        )

    if not recommendations:
        recommendations.append("Inventory and supplier positions are within targets.")

    stock_value = exact_sum(r["inventory_value"] for r in products)
    on_order = open_order_value(db, company_id, ctx, location_id)
    scope = f"At {ctx.location(location_id).code}: " if location_id is not None else ""

    summary = (
        f"{scope}{len(products)} products and {len(suppliers)} suppliers analysed. "
        f"Overall risk is {overall}. "
        f"{inventory_distribution.get('HIGH', 0)} product(s) have low coverage, "
        f"{stockout_distribution.get('HIGH', 0)} may stock out before replenishment, "
        f"and {len(reorder_now)} need reordering now."
    )

    result = {
        "company_id": company_id,
        "scope": "location" if location_id is not None else "network",
        "location_id": location_id,
        "overall_risk": overall,
        "summary": summary,
        "kpis": {
            "products": len(products),
            "suppliers": len(suppliers),
            "locations": len(ctx.locations),
            "base_currency": ctx.currencies.base,
            # Unit totals add different base units together: a volume indicator only.
            "total_inventory_units": q4(exact_sum(r["inventory"] for r in products)),
            # Stock at cost (working capital) and at selling price, base currency.
            "total_inventory_value": q4(stock_value),
            "total_inventory_value_at_price": q4(exact_sum(r["inventory_value_at_price"] for r in products)),
            "open_order_value": on_order["value"],
            "working_capital": q4(stock_value + on_order["value"]),
            "products_valued_at_price": sum(1 for r in products if r["value_basis"] == "price"),
            "products_without_value": sum(1 for r in products if r["inventory_value"] is None),
            "open_orders_cost_estimated": on_order["estimated"],
            "open_orders_without_value": on_order["missing"],
            "total_daily_demand": q4(exact_sum(r["daily_demand"] for r in products)),
            "reorder_now": len(reorder_now),
            "locations_to_reorder": sites_to_reorder,
            "imbalanced_products": len(imbalanced),
            "open_purchase_orders": open_po_count,
        },
        "distributions": {
            "inventory_risk": dict(inventory_distribution),
            "stockout_risk": dict(stockout_distribution),
            "supplier_risk": dict(supplier_distribution),
        },
        "top_risks": top_risks,
        "high_risk_suppliers": high_risk_suppliers[:top_n],
        "supplier_concentration": {**conc, "base_currency": concentration["base_currency"]},
        "recommendations": recommendations,
    }

    if location_id is None:
        result["by_location"] = _location_summaries(ctx, products, replenishment)

    return result
