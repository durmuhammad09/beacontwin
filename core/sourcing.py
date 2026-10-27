"""
Sourcing: which suppliers sell a product, on what terms, and which one to
order from (tenant-scoped).

supplier_products holds one row per supplier offer. An offer is ACTIVE
when today is inside [valid_from, valid_to] (empty ends are open).

products.supplier_id is the product's PREFERRED supplier and is kept for
older callers. supplier_products.is_preferred mirrors it: every offer from
the preferred supplier is flagged, all others are not. sync_preferred_flags
re-derives the flags and runs after every write that can change either side.

Costs are Decimal and compared in the company's base currency, converted
with the FX rate in effect today (core.fx). An offer whose cost is
unknown, or whose currency has no rate, cannot win on cost and is flagged.

Units: an offer is bought in its purchase_uom (1 purchase unit =
uom_factor base units). Its MOQ, order multiple and unit cost are per
purchase unit; planning converts them to base units, and orders are
always whole purchase units.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from math import ceil
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import and_, exists, or_, select, update
from sqlalchemy.orm import Session

from core import currencies as iso_currencies
from core import fx, units
from core.errors import ConflictError, NotFoundError
from core.money import ONE, ZERO, dec, q4, q_factor
from database.models import CompanySettings, Product, Supplier, SupplierProduct


RULES = ("PREFERRED", "CHEAPEST", "FASTEST", "BEST_SCORE")

# BEST_SCORE weights (fixed; documented in the README).
SCORE_WEIGHTS = {"reliability": 0.5, "speed": 0.3, "cost": 0.2}

BATCH = 5000


# ============================================================
# ORDER QUANTITY ROUNDING
# ============================================================

def _fmt(value: float) -> str:
    return f"{value:g}"


def round_order_qty(need: float, moq: Optional[float] = None, multiple: Optional[float] = None) -> Tuple[float, Optional[str]]:
    """
    Smallest quantity a supplier accepts that covers `need`:
    at least the MOQ, then rounded UP to the order multiple (so the result
    is always a multiple, even when the MOQ itself is not). No need, no order.

    Returns (quantity, reason or None when nothing was rounded).
    """

    need = max(float(need or 0), 0.0)

    if need <= 0:
        return 0, None

    moq = float(moq) if moq else None
    multiple = float(multiple) if multiple else None

    if moq is None and multiple is None:
        return int(round(need)), None

    rules = []

    if multiple is None:
        # Whole units as without terms, then at least the MOQ.
        base = int(round(need))
        quantity = max(base, moq)

        if moq > base:
            rules.append(f"MOQ {_fmt(moq)}")
    else:
        quantity = max(need, moq or 0.0)

        if moq is not None and moq > need:
            rules.append(f"MOQ {_fmt(moq)}")

    if multiple is not None:
        # The small tolerance stops 36.000000001 becoming one extra pack.
        steps = ceil(quantity / multiple - 1e-9)
        rounded = round(steps * multiple, 6)

        if abs(rounded - quantity) > 1e-9:
            rules.append(f"order multiple {_fmt(multiple)}")

        quantity = rounded

    quantity = int(quantity) if float(quantity).is_integer() else quantity
    reason = f"Rounded up from {need:.2f} to {_fmt(quantity)} ({', '.join(rules)})" if rules else None

    return quantity, reason


# ============================================================
# CURRENCIES
# ============================================================

def load_currencies(db: Session, company_id: int) -> fx.Converter:
    """The company's FX converter (base currency + dated rates)."""

    return fx.Converter(db, company_id)


def selection_rule(db: Session, company_id: int) -> str:
    settings = db.get(CompanySettings, company_id)
    rule = settings.supplier_selection_rule if settings else None
    return rule if rule in RULES else "PREFERRED"


# ============================================================
# OFFERS
# ============================================================

@dataclass(frozen=True)
class Offer:
    """
    An offer with the supplier's figures resolved.

    unit_cost, moq and order_multiple are as recorded: per PURCHASE unit, in
    the offer currency. unit_cost_base is per BASE unit in the company's
    base currency (unit_cost / uom_factor, converted at today's rate).
    """

    id: Optional[int]  # None: synthesised from products.supplier_id (no offer row)
    product_id: int
    supplier_id: int
    supplier_name: str
    supplier_location: Optional[str]
    supplier_sku: Optional[str]
    unit_cost: Optional[Decimal]
    currency: str
    unit_cost_base: Optional[Decimal]
    lead_time: float
    reliability: float
    moq: Optional[Decimal]
    order_multiple: Optional[Decimal]
    is_preferred: bool
    valid_from: Optional[date]
    valid_to: Optional[date]
    purchase_uom: str = units.DEFAULT_UNIT
    uom_factor: Decimal = ONE
    # Landed cost inputs (3.6; core/landed_cost.py): the offer's own values, per purchase unit in `currency`.
    country_of_origin: Optional[str] = None
    hs_code: Optional[str] = None
    freight_per_unit: Optional[Decimal] = None
    insurance_percent: Optional[Decimal] = None
    other_fees_per_unit: Optional[Decimal] = None

    @property
    def moq_base(self) -> Optional[float]:
        return float(self.moq * self.uom_factor) if self.moq else None

    @property
    def multiple_base(self) -> Optional[float]:
        """Orders are whole purchase units: a case of 12 orders in 12s even without a multiple."""

        if self.order_multiple:
            return float(self.order_multiple * self.uom_factor)

        return float(self.uom_factor) if self.uom_factor != ONE else None

    @property
    def cost_note(self) -> Optional[str]:
        if self.unit_cost is None:
            return "unit cost not recorded"

        if self.unit_cost_base is None:
            return f"no exchange rate for {self.currency}"

        return None

    def as_dict(self) -> dict:
        return {
            "offer_id": self.id,
            "supplier_id": self.supplier_id,
            "supplier_name": self.supplier_name,
            "supplier_location": self.supplier_location,
            "supplier_sku": self.supplier_sku,
            "purchase_uom": self.purchase_uom,
            "uom_factor": self.uom_factor,
            "unit_cost": self.unit_cost,
            "currency": self.currency,
            "unit_cost_base": q4(self.unit_cost_base),
            "lead_time": self.lead_time,
            "reliability": self.reliability,
            "moq": self.moq,
            "order_multiple": self.order_multiple,
            "is_preferred": self.is_preferred,
            "valid_from": self.valid_from.isoformat() if self.valid_from else None,
            "valid_to": self.valid_to.isoformat() if self.valid_to else None,
            "cost_note": self.cost_note,
        }


def is_active(row, today: Optional[date] = None) -> bool:
    today = today or date.today()
    return (row.valid_from is None or row.valid_from <= today) and (row.valid_to is None or row.valid_to >= today)


def active_filter(today: Optional[date] = None):
    """SQL condition: the offer is valid today."""

    today = today or date.today()
    return and_(
        or_(SupplierProduct.valid_from.is_(None), SupplierProduct.valid_from <= today),
        or_(SupplierProduct.valid_to.is_(None), SupplierProduct.valid_to >= today),
    )


def to_offer(row: SupplierProduct, supplier: Supplier, currencies: fx.Converter) -> Offer:
    factor = dec(row.uom_factor) or ONE
    cost = dec(row.unit_cost)

    return Offer(
        id=row.id,
        product_id=row.product_id,
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        supplier_location=supplier.location,
        supplier_sku=row.supplier_sku,
        unit_cost=cost,
        currency=row.currency,
        unit_cost_base=currencies.to_base(cost / factor if cost is not None else None, row.currency),
        lead_time=float(row.lead_time_days if row.lead_time_days is not None else supplier.lead_time),
        reliability=float(supplier.reliability),
        moq=dec(row.moq),
        order_multiple=dec(row.order_multiple),
        is_preferred=bool(row.is_preferred),
        valid_from=row.valid_from,
        valid_to=row.valid_to,
        purchase_uom=row.purchase_uom or units.DEFAULT_UNIT,
        uom_factor=factor,
        country_of_origin=row.country_of_origin,
        hs_code=row.hs_code,
        freight_per_unit=dec(row.freight_per_unit),
        insurance_percent=dec(row.insurance_percent),
        other_fees_per_unit=dec(row.other_fees_per_unit),
    )


def legacy_offer(product: Product, supplier: Supplier, currencies: fx.Converter) -> Offer:
    """Supplier defaults for a product that has a supplier_id but no active offer row."""

    return Offer(
        id=None,
        product_id=product.id,
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        supplier_location=supplier.location,
        supplier_sku=None,
        unit_cost=None,
        currency=currencies.base,
        unit_cost_base=None,
        lead_time=float(supplier.lead_time),
        reliability=float(supplier.reliability),
        moq=None,
        order_multiple=None,
        is_preferred=True,
        valid_from=None,
        valid_to=None,
        purchase_uom=product.base_uom or units.DEFAULT_UNIT,
    )


def active_offers(
    db: Session,
    company_id: int,
    suppliers: Dict[int, Supplier],
    currencies: fx.Converter,
    product_id: Optional[int] = None,
    today: Optional[date] = None,
) -> Dict[int, List[Offer]]:
    """product_id -> active offers, preferred first, then by lead time. One query."""

    query = db.query(SupplierProduct).filter(
        SupplierProduct.company_id == company_id, active_filter(today)
    )

    if product_id is not None:
        query = query.filter(SupplierProduct.product_id == product_id)

    result = defaultdict(list)

    for row in query:
        supplier = suppliers.get(row.supplier_id)

        if supplier is not None:
            result[row.product_id].append(to_offer(row, supplier, currencies))

    for offers in result.values():
        offers.sort(key=lambda o: (not o.is_preferred, o.lead_time, o.supplier_name))

    return result


def effective_lead_time(db: Session, company_id: int, product_id: int, supplier: Supplier) -> float:
    """The supplier's lead time for this product: its active offer's override, else the supplier default."""

    override = (
        db.query(SupplierProduct.lead_time_days)
        .filter(
            SupplierProduct.company_id == company_id,
            SupplierProduct.product_id == product_id,
            SupplierProduct.supplier_id == supplier.id,
            SupplierProduct.lead_time_days.isnot(None),
            active_filter(),
        )
        .scalar()
    )
    return float(override if override is not None else supplier.lead_time)


def offer_cost_per_base_unit(
    db: Session, company_id: int, product_id: int, supplier_id: int
) -> Tuple[Optional[Decimal], Optional[str]]:
    """(cost per BASE unit, currency) from the supplier's active offer with a cost, else (None, None)."""

    row = (
        db.query(SupplierProduct.unit_cost, SupplierProduct.uom_factor, SupplierProduct.currency)
        .filter(
            SupplierProduct.company_id == company_id,
            SupplierProduct.product_id == product_id,
            SupplierProduct.supplier_id == supplier_id,
            SupplierProduct.unit_cost.isnot(None),
            active_filter(),
        )
        .first()
    )

    if row is None:
        return None, None

    return q4(dec(row.unit_cost) / (dec(row.uom_factor) or ONE)), row.currency


def candidates_for(
    product: Product, offers: List[Offer], suppliers: Dict[int, Supplier], currencies: fx.Converter
) -> List[Offer]:
    """
    Offers replenishment may choose from. A product with a supplier_id but
    no active offer at all falls back to that supplier's defaults, so data
    written outside the API is still planned.
    """

    if offers:
        return offers

    supplier = suppliers.get(product.supplier_id) if product.supplier_id else None
    return [legacy_offer(product, supplier, currencies)] if supplier else []


def current_offer(product: Product, offers: List[Offer], suppliers, currencies) -> Optional[Offer]:
    """
    The offer risk reports assume: the preferred active offer, else (no
    preferred offer active) the fastest active offer, else supplier defaults.
    """

    candidates = candidates_for(product, offers, suppliers, currencies)

    if not candidates:
        return None

    preferred = [o for o in candidates if o.is_preferred]
    return preferred[0] if preferred else min(candidates, key=lambda o: (o.lead_time, o.supplier_name))


# ============================================================
# SUPPLIER SELECTION
# ============================================================

def _fastest_key(offer: Offer):
    cost = offer.unit_cost_base if offer.unit_cost_base is not None else float("inf")
    return offer.lead_time, -offer.reliability, cost, offer.supplier_name


def pick_without_plans(offers: List[Offer], rule: str) -> Optional[Tuple[Offer, str]]:
    """
    PREFERRED (when a preferred offer is active) and FASTEST depend only on
    the offers, not on order quantities, so no per-offer plan is needed.
    Returns None when the rule needs every offer's plan (CHEAPEST,
    BEST_SCORE, or PREFERRED without an active preferred offer).
    """

    if rule == "PREFERRED":
        preferred = [o for o in offers if o.is_preferred]
        return (preferred[0], "Preferred supplier") if preferred else None

    if rule == "FASTEST":
        offer = min(offers, key=_fastest_key)
        return offer, f"Fastest: {_fmt(offer.lead_time)} days lead time"

    return None


def select_offer(evaluations: List[dict], rule: str, fallback_need: float) -> Tuple[dict, str, List[dict]]:
    """
    Pick one evaluation by `rule`.

    evaluations: [{"offer": Offer, "need": unrounded order qty under that
    offer's lead time, "landed_extra_base": optional freight + insurance +
    duty + fees per base unit (core.landed_cost), ...}]. CHEAPEST compares
    landed cost: the unit cost plus that extra (none: the unit cost alone, as
    before 3.6). Costs are compared on a common reference
    quantity (the largest need, or `fallback_need` when nothing is needed
    now), rounded to each offer's MOQ / multiple, so an MOQ that forces a
    bigger order counts against the offer.

    Returns (chosen evaluation, reason, evaluations with comparison fields).
    """

    if rule not in RULES:
        raise ValueError(f"rule must be one of {', '.join(RULES)}")

    reference = max([e["need"] for e in evaluations] + [0.0])

    if reference <= 0:
        reference = max(float(fallback_need or 0), 1.0)

    longest = max([e["offer"].lead_time for e in evaluations] + [1.0])

    reference_dec = dec(round(reference, 4))

    for e in evaluations:
        offer = e["offer"]
        # Quantities in base units; cost per base unit in base currency (Decimal).
        quantity, _ = round_order_qty(reference, offer.moq_base, offer.multiple_base)
        e["compare_qty"] = quantity
        e["compare_cost"] = (
            q4((dec(offer.unit_cost_base) + (dec(e.get("landed_extra_base")) or ZERO)) * dec(quantity))
            if offer.unit_cost_base is not None else None
        )
        e["effective_unit_cost"] = (
            q4(e["compare_cost"] / reference_dec) if e["compare_cost"] is not None else None
        )

    known = [e["effective_unit_cost"] for e in evaluations if e["effective_unit_cost"] is not None]
    cheapest_unit = min(known) if known else None

    for e in evaluations:
        offer = e["offer"]
        unit = e["effective_unit_cost"]

        if unit is None:
            cost_score = 0.0
        elif unit <= ZERO or cheapest_unit is None:
            cost_score = 1.0
        else:
            cost_score = float(cheapest_unit / unit)

        e["score"] = round(
            100
            * (
                SCORE_WEIGHTS["reliability"] * offer.reliability
                + SCORE_WEIGHTS["speed"] * (1 - offer.lead_time / longest)
                + SCORE_WEIGHTS["cost"] * cost_score
            ),
            1,
        )

    def best_score():
        return max(evaluations, key=lambda e: (e["score"], -e["offer"].lead_time, e["offer"].is_preferred))

    quick = pick_without_plans([e["offer"] for e in evaluations], rule)

    if quick is not None:
        offer, reason = quick
        return next(e for e in evaluations if e["offer"] is offer), reason, evaluations

    if rule == "PREFERRED":
        chosen = best_score()
        return chosen, f"No preferred supplier offer is active; best score {chosen['score']}", evaluations

    if rule == "CHEAPEST":
        priced = [e for e in evaluations if e["compare_cost"] is not None]

        if not priced:
            preferred = [e for e in evaluations if e["offer"].is_preferred]
            chosen = preferred[0] if preferred else best_score()
            return chosen, "No offer has a comparable cost; using the preferred supplier", evaluations

        priced.sort(key=lambda e: (e["compare_cost"], e["offer"].lead_time))
        chosen = priced[0]
        # All offers are priced for the same reference quantity (the largest
        # need among them), so the comparison is like for like.
        reason = (
            f"Cheapest landed cost: {chosen['compare_cost']:,.2f} "
            f"(offers compared on {_fmt(round(reference, 2))} units)"
        )

        if len(priced) > 1:
            runner = priced[1]
            reason += f" (next: {runner['offer'].supplier_name} {runner['compare_cost']:,.2f})"

        return chosen, reason, evaluations

    chosen = best_score()
    return chosen, f"Best score {chosen['score']} (reliability 50%, speed 30%, cost 20%)", evaluations


# ============================================================
# CONCENTRATION
# ============================================================

def _level(share: float, high: float, medium: float) -> str:
    if share >= high:
        return "HIGH"

    if share >= medium:
        return "MEDIUM"

    return "LOW"


def concentration(
    products: Iterable[Product],
    current: Dict[int, Offer],
    offer_suppliers: Dict[int, set],
    t,
    fallback_cost: Callable[[Product], Optional[Decimal]],
) -> dict:
    """
    Dependence on single suppliers.

    Spend per product = daily_demand x 365 x unit cost per base unit of the
    offer it is bought from, in base currency (Decimal). Where that cost is
    unknown, fallback_cost(product) is used (the product's standard cost,
    else its price, in base currency) and the product counts as estimated.

    current: product_id -> the offer the product is bought from.
    offer_suppliers: product_id -> supplier ids with an active offer.
    """

    by_supplier = defaultdict(lambda: {"spend": ZERO, "skus": 0, "single_source_skus": 0, "single_source_spend": ZERO})
    total_spend = ZERO
    sourced = estimated = single_total = 0
    single_spend_total = ZERO
    names = {}

    for product in products:
        offer = current.get(product.id)

        if offer is None:
            continue

        sourced += 1
        names[offer.supplier_id] = offer.supplier_name
        unit = offer.unit_cost_base

        if unit is None:
            unit = fallback_cost(product) or ZERO
            estimated += 1

        spend = (dec(product.daily_demand) or ZERO) * 365 * unit
        single = len(offer_suppliers.get(product.id) or {offer.supplier_id}) <= 1

        s = by_supplier[offer.supplier_id]
        s["spend"] += spend
        s["skus"] += 1
        total_spend += spend

        if single:
            s["single_source_skus"] += 1
            s["single_source_spend"] += spend
            single_total += 1
            single_spend_total += spend

    rows = {}

    for supplier_id, s in by_supplier.items():
        # Shares are ratios (floats); amounts stay exact.
        spend_share = float(s["spend"] / total_spend) if total_spend else 0.0
        sku_share = s["skus"] / sourced if sourced else 0.0
        level = _level(max(spend_share, sku_share), t.concentration_high_share, t.concentration_medium_share)

        rows[supplier_id] = {
            "supplier_id": supplier_id,
            "supplier_name": names[supplier_id],
            "estimated_annual_spend": q4(s["spend"]),
            "spend_share": round(spend_share, 4),
            "skus": s["skus"],
            "sku_share": round(sku_share, 4),
            "single_source_skus": s["single_source_skus"],
            "single_source_spend": q4(s["single_source_spend"]),
            "concentration_risk": level,
            "concentration_reason": (
                f"{spend_share:.0%} of spend and {sku_share:.0%} of SKUs; "
                f"{s['single_source_skus']} SKU(s) have no other supplier"
            ),
        }

    ranked = sorted(rows.values(), key=lambda r: (r["spend_share"], r["sku_share"]), reverse=True)
    hhi = round(sum((r["spend_share"] * 100) ** 2 for r in ranked), 1)
    top = ranked[0] if ranked else None
    single_share = float(single_spend_total / total_spend) if total_spend else 0.0

    overall = "LOW"

    if top:
        overall = _level(max(top["spend_share"], top["sku_share"]), t.concentration_high_share, t.concentration_medium_share)

    # Most spend resting on single-sourced SKUs is a risk even when spread.
    if single_share >= t.concentration_high_share and overall != "HIGH":
        overall = "MEDIUM" if overall == "LOW" else "HIGH"

    return {
        "summary": {
            "sourced_products": sourced,
            "products_with_estimated_cost": estimated,
            "total_estimated_annual_spend": q4(total_spend),
            "top_supplier_id": top["supplier_id"] if top else None,
            "top_supplier_name": top["supplier_name"] if top else None,
            "top_supplier_spend_share": top["spend_share"] if top else 0.0,
            "hhi": hhi,
            "single_source_skus": single_total,
            "single_source_spend_share": round(single_share, 4),
            "concentration_risk": overall,
        },
        "suppliers": ranked,
    }


# ============================================================
# WRITES (do not commit; routers commit)
# ============================================================

def get_offer(db: Session, company_id: int, offer_id: int) -> SupplierProduct:
    offer = (
        db.query(SupplierProduct)
        .filter(SupplierProduct.id == offer_id, SupplierProduct.company_id == company_id)
        .first()
    )

    if offer is None:
        raise NotFoundError("Supplier offer not found.")

    return offer


def _product(db: Session, company_id: int, product_id: int, lock: bool = False) -> Product:
    query = db.query(Product).filter(Product.id == product_id, Product.company_id == company_id)

    if lock:
        # Serialises offer writes per product, so two requests cannot both
        # pass the overlap check.
        query = query.with_for_update()

    product = query.first()

    if product is None:
        raise NotFoundError("Product not found.")

    return product


def _lock_products(db: Session, company_id: int, product_ids: List[int]) -> None:
    """
    Lock product rows (the same lock single-offer writes take), so concurrent
    offer writes for a product run one after another. Sorted order keeps two
    multi-product writers from deadlocking each other.
    """

    ids = sorted(set(product_ids))

    for start in range(0, len(ids), BATCH):
        (
            db.query(Product.id)
            .filter(Product.company_id == company_id, Product.id.in_(ids[start:start + BATCH]))
            .order_by(Product.id)
            .with_for_update()
            .all()
        )


def _supplier(db: Session, company_id: int, supplier_id: int) -> Supplier:
    supplier = db.query(Supplier).filter(Supplier.id == supplier_id, Supplier.company_id == company_id).first()

    if supplier is None:
        raise NotFoundError("Supplier not found.")

    return supplier


def _overlaps(a_from, a_to, b_from, b_to) -> bool:
    return (a_from is None or b_to is None or a_from <= b_to) and (b_from is None or a_to is None or b_from <= a_to)


def _check_window(valid_from, valid_to) -> None:
    if valid_from is not None and valid_to is not None and valid_to < valid_from:
        raise ValueError("valid_to cannot be before valid_from.")


def _check_no_overlap(db, company_id, supplier_id, product_id, valid_from, valid_to, exclude_id=None) -> None:
    query = db.query(SupplierProduct).filter(
        SupplierProduct.company_id == company_id,
        SupplierProduct.supplier_id == supplier_id,
        SupplierProduct.product_id == product_id,
    )

    if exclude_id is not None:
        query = query.filter(SupplierProduct.id != exclude_id)

    for other in query:
        if _overlaps(valid_from, valid_to, other.valid_from, other.valid_to):
            raise ConflictError(
                "This supplier already has an offer for this product in an overlapping validity period "
                f"(offer {other.id}). Change its dates or update it instead."
            )


def sync_preferred_flags(db: Session, company_id: int, product_ids: Iterable[int]) -> None:
    """is_preferred = (offer.supplier_id == products.supplier_id), one statement per batch."""

    ids = sorted(set(product_ids))

    for start in range(0, len(ids), BATCH):
        batch = ids[start:start + BATCH]
        matches = exists(
            select(Product.id).where(
                Product.id == SupplierProduct.product_id,
                Product.company_id == SupplierProduct.company_id,
                Product.supplier_id == SupplierProduct.supplier_id,
            )
        )
        db.execute(
            update(SupplierProduct)
            .where(SupplierProduct.company_id == company_id, SupplierProduct.product_id.in_(batch))
            .values(is_preferred=matches)
            .execution_options(synchronize_session="fetch")
        )


def ensure_offers_for_products(db: Session, company_id: int, product_ids: Iterable[int]) -> int:
    """
    Legacy path: products.supplier_id was set directly. Give each such
    product a basic offer from that supplier (if it has none, in any period)
    and re-derive the preferred flags. Returns the number of offers created.
    """

    ids = sorted(set(product_ids))
    base = fx.base_currency(db, company_id)
    created = 0
    _lock_products(db, company_id, ids)

    for start in range(0, len(ids), BATCH):
        batch = ids[start:start + BATCH]
        pairs = (
            db.query(Product.id, Product.supplier_id, Product.base_uom)
            .filter(Product.company_id == company_id, Product.id.in_(batch), Product.supplier_id.isnot(None))
            .all()
        )
        existing = set(
            db.query(SupplierProduct.product_id, SupplierProduct.supplier_id)
            .filter(SupplierProduct.company_id == company_id, SupplierProduct.product_id.in_(batch))
            .all()
        )

        for product_id, supplier_id, base_uom in pairs:
            if (product_id, supplier_id) not in existing:
                db.add(
                    SupplierProduct(
                        company_id=company_id, product_id=product_id, supplier_id=supplier_id,
                        currency=base, is_preferred=True,
                        purchase_uom=base_uom or units.DEFAULT_UNIT, uom_factor=ONE,
                    )
                )
                created += 1

    db.flush()
    sync_preferred_flags(db, company_id, ids)
    return created


def _set_preferred(db: Session, company_id: int, product: Product, supplier_id: Optional[int]) -> None:
    product.supplier_id = supplier_id
    db.flush()
    sync_preferred_flags(db, company_id, [product.id])


OFFER_FIELDS = (
    "supplier_sku", "unit_cost", "currency", "lead_time_days", "moq", "order_multiple", "valid_from", "valid_to",
    "purchase_uom", "uom_factor", "country_of_origin", "hs_code", "freight_per_unit", "insurance_percent",
    "other_fees_per_unit",
)


def _resolve_units(product: Product, purchase_uom, uom_factor) -> Tuple[str, Decimal]:
    """
    (purchase unit, factor) for an offer, validated. The purchase unit
    defaults to the product's base unit; buying in the base unit means a
    factor of exactly 1.
    """

    base_uom = product.base_uom or units.DEFAULT_UNIT
    uom = units.normalise(purchase_uom) or base_uom
    factor = q_factor(uom_factor) if uom_factor is not None else None

    if factor is not None and factor <= ZERO:
        raise ValueError("uom_factor must be greater than 0.")

    if uom == base_uom:
        if factor not in (None, ONE):
            raise ValueError(f"Bought in the base unit ({base_uom}), so uom_factor must be 1.")

        return uom, ONE

    if factor is None:
        raise ValueError(
            f"uom_factor is required when buying in {uom}: how many {base_uom} are in one {uom}?"
        )

    return uom, factor


def _currency(value, default: str) -> str:
    return iso_currencies.normalise(value) or default


def create_offer(db: Session, company_id: int, data: dict) -> SupplierProduct:
    product = _product(db, company_id, data["product_id"], lock=True)
    supplier = _supplier(db, company_id, data["supplier_id"])

    _check_window(data.get("valid_from"), data.get("valid_to"))
    uom, factor = _resolve_units(product, data.get("purchase_uom"), data.get("uom_factor"))
    _check_no_overlap(db, company_id, supplier.id, product.id, data.get("valid_from"), data.get("valid_to"))

    offer = SupplierProduct(
        company_id=company_id,
        product_id=product.id,
        supplier_id=supplier.id,
        is_preferred=False,
        **{k: data.get(k) for k in OFFER_FIELDS},
    )
    offer.currency = _currency(data.get("currency"), fx.base_currency(db, company_id))
    offer.purchase_uom, offer.uom_factor = uom, factor
    db.add(offer)
    db.flush()

    if data.get("is_preferred"):
        _set_preferred(db, company_id, product, supplier.id)
    else:
        sync_preferred_flags(db, company_id, [product.id])

    return offer


def update_offer(db: Session, company_id: int, offer_id: int, changes: dict) -> SupplierProduct:
    offer = get_offer(db, company_id, offer_id)
    product = _product(db, company_id, offer.product_id, lock=True)

    if "currency" in changes:
        if changes["currency"] is None:
            raise ValueError("currency cannot be empty.")

        changes["currency"] = iso_currencies.normalise(changes["currency"])

    if "purchase_uom" in changes or "uom_factor" in changes:
        new_uom = changes.get("purchase_uom") or offer.purchase_uom
        # A new purchase unit needs its own factor: never carry the old one over.
        unit_changed = new_uom != offer.purchase_uom
        uom, factor = _resolve_units(
            product,
            new_uom,
            changes["uom_factor"] if "uom_factor" in changes else (None if unit_changed else offer.uom_factor),
        )
        changes["purchase_uom"], changes["uom_factor"] = uom, factor

    valid_from = changes.get("valid_from", offer.valid_from)
    valid_to = changes.get("valid_to", offer.valid_to)
    _check_window(valid_from, valid_to)

    if "valid_from" in changes or "valid_to" in changes:
        _check_no_overlap(db, company_id, offer.supplier_id, offer.product_id, valid_from, valid_to, exclude_id=offer.id)

    for field in OFFER_FIELDS:
        if field in changes:
            setattr(offer, field, changes[field])

    db.flush()

    if changes.get("is_preferred") is True:
        _set_preferred(db, company_id, product, offer.supplier_id)
    elif changes.get("is_preferred") is False and product.supplier_id == offer.supplier_id:
        _set_preferred(db, company_id, product, None)

    return offer


def delete_offer(db: Session, company_id: int, offer_id: int) -> None:
    offer = get_offer(db, company_id, offer_id)
    product = _product(db, company_id, offer.product_id, lock=True)
    supplier_id = offer.supplier_id

    db.delete(offer)
    db.flush()

    others = (
        db.query(SupplierProduct.id)
        .filter(
            SupplierProduct.company_id == company_id,
            SupplierProduct.product_id == product.id,
            SupplierProduct.supplier_id == supplier_id,
        )
        .first()
    )

    # Last offer from the preferred supplier: the product no longer has one.
    if others is None and product.supplier_id == supplier_id:
        _set_preferred(db, company_id, product, None)


def bulk_upsert(db: Session, company_id: int, items: List[dict], update_existing: bool) -> Tuple[int, int, List[str]]:
    """
    Create or update offers by (product_code, supplier_name, valid_from).
    Validates everything first and writes nothing if any row is invalid.
    Returns (created, updated, errors).

    is_preferred: true makes that supplier the product's preferred supplier;
    false on the current preferred supplier clears it; omitted keeps it.
    """

    products = {p.product_code: p for p in db.query(Product).filter(Product.company_id == company_id)}
    product_by_id = {p.id: p for p in products.values()}
    suppliers = dict(db.query(Supplier.name, Supplier.id).filter(Supplier.company_id == company_id).all())
    base = fx.base_currency(db, company_id)

    # Names match exactly, or case-insensitively when that is unambiguous
    # (as in the product import).
    folded = defaultdict(list)

    for name, supplier_id in suppliers.items():
        folded[name.lower()].append(supplier_id)

    def supplier_by_name(name):
        if name in suppliers:
            return suppliers[name]

        matches = folded.get(name.lower(), [])
        return matches[0] if len(matches) == 1 else None

    errors, resolved, keys = [], [], set()

    for index, item in enumerate(items, start=1):
        product = products.get(item["product_code"])
        supplier_id = supplier_by_name(item["supplier_name"])

        if product is None:
            errors.append(f"Row {index}: unknown product code '{item['product_code']}'.")

        if supplier_id is None:
            errors.append(f"Row {index}: unknown supplier '{item['supplier_name']}'.")

        if item.get("valid_from") and item.get("valid_to") and item["valid_to"] < item["valid_from"]:
            errors.append(f"Row {index}: valid_to is before valid_from.")

        key = (item["product_code"], item["supplier_name"], item.get("valid_from"))

        if key in keys:
            errors.append(f"Row {index}: duplicate row for {item['product_code']} / {item['supplier_name']}.")

        keys.add(key)

        if product is not None and supplier_id is not None:
            resolved.append((index, item, product, supplier_id))

    product_ids = sorted({p.id for _, _, p, _ in resolved})
    existing = defaultdict(list)

    _lock_products(db, company_id, product_ids)

    for start in range(0, len(product_ids), BATCH):
        for row in db.query(SupplierProduct).filter(
            SupplierProduct.company_id == company_id, SupplierProduct.product_id.in_(product_ids[start:start + BATCH])
        ):
            existing[(row.product_id, row.supplier_id)].append(row)

    # Match rows to existing offers, then check every (product, supplier)
    # timeline for overlaps as it will be after the import.
    plan, timelines, preferred = [], defaultdict(list), defaultdict(set)
    cleared = set()

    for index, item, product, supplier_id in resolved:
        match = next((o for o in existing[(product.id, supplier_id)] if o.valid_from == item.get("valid_from")), None)

        if match is not None and not update_existing:
            errors.append(f"Row {index}: an offer for {item['product_code']} / {item['supplier_name']} already exists.")

        # Units: columns not in the file keep the existing offer's values,
        # but a new purchase unit needs its own factor.
        try:
            uom = item["purchase_uom"] if "purchase_uom" in item else (match.purchase_uom if match else None)
            same_unit = match is not None and (uom or product.base_uom) == match.purchase_uom
            uom_factor = _resolve_units(
                product,
                uom,
                item["uom_factor"] if "uom_factor" in item else (match.uom_factor if same_unit else None),
            )
        except ValueError as exc:
            errors.append(f"Row {index}: {exc}")
            uom_factor = None

        plan.append((index, item, product, supplier_id, match, uom_factor))
        timelines[(product.id, supplier_id)].append((index, item.get("valid_from"), item.get("valid_to"), match))

        if item.get("is_preferred") is True:
            preferred[product.id].add(supplier_id)
        elif item.get("is_preferred") is False and product.supplier_id == supplier_id:
            cleared.add(product.id)

    for (product_id, supplier_id), incoming in timelines.items():
        replaced = {m.id for _, _, _, m in incoming if m is not None}
        windows = [(f"offer {o.id}", o.valid_from, o.valid_to) for o in existing[(product_id, supplier_id)] if o.id not in replaced]
        windows += [(f"row {i}", f, t) for i, f, t, _ in incoming]

        for a in range(len(windows)):
            for b in range(a + 1, len(windows)):
                if _overlaps(windows[a][1], windows[a][2], windows[b][1], windows[b][2]):
                    errors.append(f"{windows[b][0].capitalize()}: validity overlaps {windows[a][0]} for the same supplier and product.")

    for product_id, chosen in preferred.items():
        if len(chosen) > 1:
            errors.append(f"{product_by_id[product_id].product_code}: more than one supplier is marked preferred.")

    if errors:
        return 0, 0, errors

    created = updated = 0

    for _, item, product, supplier_id, match, (uom, factor) in plan:
        values = {k: item.get(k) for k in OFFER_FIELDS if k in item}
        values["currency"] = item.get("currency") or (match.currency if match else base)
        values["purchase_uom"], values["uom_factor"] = uom, factor

        if match is None:
            db.add(SupplierProduct(company_id=company_id, product_id=product.id, supplier_id=supplier_id, **values))
            created += 1
        else:
            for field, value in values.items():
                setattr(match, field, value)
            updated += 1

    for product_id, chosen in preferred.items():
        product_by_id[product_id].supplier_id = next(iter(chosen))

    for product_id in cleared - set(preferred):
        product_by_id[product_id].supplier_id = None

    db.flush()
    sync_preferred_flags(db, company_id, product_ids)

    return created, updated, []


def offers_with_suppliers(db: Session, company_id: int, rows: List[SupplierProduct]) -> List[Tuple[SupplierProduct, Supplier, Product]]:
    """Attach supplier and product to offer rows (two queries, any number of rows)."""

    supplier_ids = {r.supplier_id for r in rows}
    product_ids = {r.product_id for r in rows}
    suppliers = {
        s.id: s for s in db.query(Supplier).filter(Supplier.company_id == company_id, Supplier.id.in_(supplier_ids))
    } if supplier_ids else {}
    products = {
        p.id: p for p in db.query(Product).filter(Product.company_id == company_id, Product.id.in_(product_ids))
    } if product_ids else {}

    return [(r, suppliers[r.supplier_id], products[r.product_id]) for r in rows]
