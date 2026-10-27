"""
Landed cost (3.6): what one base unit of a product really costs once it is in
the receiving country, in the company's base currency.

    landed = unit cost + freight + insurance + duty + other fees

Inputs (all per PURCHASE unit and in the offer's currency, like unit_cost; the
offer's uom_factor turns them into per base unit):
  - unit_cost            the supplier's price
  - freight_per_unit     carriage to the destination
  - insurance_percent    % of (unit cost + freight)
  - other_fees_per_unit  handling, brokerage, ... (not part of the customs value)

Duty is rate_percent x the CUSTOMS VALUE. The default basis is CIF (unit cost
+ freight + insurance); a company whose customs value excludes freight and
insurance switches to FOB (unit cost only) in its settings (duty_basis). The
rate comes from the company's own duty_rates table (nothing is
built in): rules match on origin country, destination country and the longest
HS code prefix, for the rule period containing the date. Origin and HS code are
the offer's own, else the product's. The destination is the receiving
location's country, else the company's default_destination_country, else the
default location's country. Goods whose origin equals the destination pay no
duty.

Every amount is converted with the FX rate in effect on the date (core.fx) and
rounded to 4 decimals (commercial rounding); the total is the sum of the
rounded parts, so a breakdown always adds up. Missing data never guesses: it is
reported in `flags`, and a missing unit cost or FX rate gives no total.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from sqlalchemy.orm import Session

from core import countries, fx, sourcing
from core.errors import NotFoundError
from core.money import ONE, ZERO, dec, q4
from database.models import CompanySettings, DutyRate, Location, Product, Supplier, SupplierProduct


HUNDRED = Decimal(100)

# Flags (missing data), also shown by the dashboard.
FLAG_UNIT_COST = "unit_cost_missing"
FLAG_FX = "fx_rate_missing"
FLAG_ORIGIN = "origin_country_missing"
FLAG_HS = "hs_code_missing"
FLAG_DESTINATION = "destination_country_missing"
FLAG_NO_RULE = "duty_rule_not_found"
FLAG_STANDARD_COST = "standard_cost_used"


# ============================================================
# DUTY RULES
# ============================================================

@dataclass(frozen=True)
class DutyRule:
    id: int
    hs_code_prefix: str
    origin_country: str
    destination_country: str
    rate_percent: Decimal
    effective_from: Optional[date]
    effective_to: Optional[date]

    def active(self, on: date) -> bool:
        return (self.effective_from is None or self.effective_from <= on) and (
            self.effective_to is None or self.effective_to >= on
        )


class DutyTable:
    """A company's duty rules, indexed for lookups (one query to load)."""

    def __init__(self, rules: Iterable[DutyRule] = ()):
        self._index: Dict[Tuple[str, str, str], List[DutyRule]] = defaultdict(list)
        self.count = 0

        for rule in rules:
            self._index[(rule.origin_country, rule.destination_country, rule.hs_code_prefix)].append(rule)
            self.count += 1

    @classmethod
    def load(cls, db: Session, company_id: int) -> "DutyTable":
        rows = db.query(DutyRate).filter(DutyRate.company_id == company_id).all()
        return cls(
            DutyRule(
                r.id, r.hs_code_prefix, r.origin_country, r.destination_country, dec(r.rate_percent),
                r.effective_from, r.effective_to,
            )
            for r in rows
        )

    def match(self, origin: Optional[str], destination: Optional[str], hs_code: Optional[str], on: date) -> Optional[DutyRule]:
        """The rule in force on `on`: the longest HS prefix of hs_code wins."""

        if not (origin and destination and hs_code) or not self.count:
            return None

        for length in range(len(hs_code), countries.HS_PREFIX_MIN - 1, -1):
            for rule in self._index.get((origin, destination, hs_code[:length]), ()):
                if rule.active(on):
                    return rule

        return None


# ============================================================
# RESULT
# ============================================================

@dataclass(frozen=True)
class LandedCost:
    """Per BASE unit, in `currency` (the company's base currency)."""

    on: date
    currency: str
    unit_cost: Optional[Decimal]
    freight: Optional[Decimal]
    insurance: Optional[Decimal]
    duty: Optional[Decimal]
    other_fees: Optional[Decimal]
    total: Optional[Decimal]
    customs_value: Optional[Decimal]
    duty_basis: str
    duty_rate_percent: Decimal
    duty_rule_id: Optional[int]
    fx_rate: Optional[Decimal]
    origin_country: Optional[str]
    destination_country: Optional[str]
    hs_code: Optional[str]
    cost_basis: str  # "offer" or "standard_cost"
    flags: Tuple[str, ...] = ()

    @property
    def extra(self) -> Optional[Decimal]:
        """Everything on top of the unit cost: freight + insurance + duty + other fees."""

        if self.total is None:
            return None

        return self.freight + self.insurance + self.duty + self.other_fees

    def as_dict(self) -> dict:
        return {
            "on": self.on.isoformat(),
            "currency": self.currency,
            "unit_cost": self.unit_cost,
            "freight": self.freight,
            "insurance": self.insurance,
            "duty": self.duty,
            "other_fees": self.other_fees,
            "landed_cost": self.total,
            "customs_value": self.customs_value,
            "duty_basis": self.duty_basis,
            "duty_rate_percent": self.duty_rate_percent,
            "duty_rule_id": self.duty_rule_id,
            "fx_rate": self.fx_rate,
            "origin_country": self.origin_country,
            "destination_country": self.destination_country,
            "hs_code": self.hs_code,
            "cost_basis": self.cost_basis,
            "flags": list(self.flags),
        }


# An optional rate change applied while computing (tariff scenarios): (origin, destination, hs_code, rate) -> rate.
RateAdjust = Callable[[str, str, Optional[str], Decimal], Decimal]


# ============================================================
# ENGINE
# ============================================================

class LandedCostEngine:
    """
    Landed cost for many offers with a fixed number of queries: duty rules,
    locations and settings load once, FX rates once per currency pair.
    """

    def __init__(self, db: Session, company_id: int, converter: Optional[fx.Converter] = None, on: Optional[date] = None):
        self.db = db
        self.company_id = company_id
        self.on = on or date.today()
        self.converter = converter or fx.Converter(db, company_id)
        settings = db.get(CompanySettings, company_id)
        self.basis = settings.duty_basis if settings and settings.duty_basis in ("CIF", "FOB") else "CIF"
        self._setting_destination = settings.default_destination_country if settings else None
        self._default_location_id = settings.default_location_id if settings else None
        self.table = DutyTable.load(db, company_id)
        self._location_countries: Optional[Dict[int, Optional[str]]] = None

    @property
    def base(self) -> str:
        return self.converter.base

    # ---------- destination ----------

    def _countries(self) -> Dict[int, Optional[str]]:
        if self._location_countries is None:
            self._location_countries = dict(
                self.db.query(Location.id, Location.country).filter(Location.company_id == self.company_id).all()
            )

        return self._location_countries

    def destination(self, location_id: Optional[int] = None) -> Optional[str]:
        """The receiving location's country, else the company default, else the default location's country."""

        known = self._countries()

        if location_id is not None and known.get(location_id):
            return known[location_id]

        return self._setting_destination or known.get(self._default_location_id)

    # ---------- calculation ----------

    def compute(
        self,
        product,
        terms,
        *,
        location_id: Optional[int] = None,
        destination: Optional[str] = None,
        on: Optional[date] = None,
        adjust: Optional[RateAdjust] = None,
        standard_cost_fallback: bool = True,
    ) -> LandedCost:
        """
        Landed cost of buying `product` on `terms` (a SupplierProduct row or a
        core.sourcing.Offer: unit_cost, currency, uom_factor, freight_per_unit,
        insurance_percent, other_fees_per_unit, country_of_origin, hs_code).
        With no unit cost on the offer, the product's standard cost stands in
        (flag standard_cost_used) unless standard_cost_fallback is off.
        """

        on = on or self.on
        cost = dec(terms.unit_cost)
        currency = terms.currency
        factor = dec(terms.uom_factor) or ONE
        freight, fees, insurance_pct = dec(terms.freight_per_unit), dec(terms.other_fees_per_unit), dec(terms.insurance_percent)
        flags: List[str] = []
        cost_basis = "offer"

        if cost is None and standard_cost_fallback and product.unit_cost is not None:
            cost, currency, factor = dec(product.unit_cost), product.cost_currency, ONE
            freight = fees = insurance_pct = None
            cost_basis = "standard_cost"
            flags.append(FLAG_STANDARD_COST)

        origin = terms.country_of_origin or product.country_of_origin
        hs_code = terms.hs_code or product.hs_code
        dest = destination or self.destination(location_id)
        rate = None

        if cost is None:
            flags.append(FLAG_UNIT_COST)
        else:
            rate = self.converter.rate(currency, self.base, on)

            if rate is None:
                flags.append(FLAG_FX)

        for missing, flag in ((origin, FLAG_ORIGIN), (hs_code, FLAG_HS), (dest, FLAG_DESTINATION)):
            if not missing:
                flags.append(flag)

        def result(**values) -> LandedCost:
            defaults = dict(
                on=on, currency=self.base, unit_cost=None, freight=None, insurance=None, duty=None, other_fees=None,
                total=None, customs_value=None, duty_basis=self.basis, duty_rate_percent=q4(ZERO), duty_rule_id=None,
                fx_rate=rate.value if rate else None, origin_country=origin, destination_country=dest,
                hs_code=hs_code, cost_basis=cost_basis, flags=tuple(flags),
            )
            return LandedCost(**{**defaults, **values})

        if cost is None or rate is None:
            return result()

        per_base = rate.value / factor
        unit = q4(cost * per_base)
        freight_base = q4((freight or ZERO) * per_base)
        insurance = q4((unit + freight_base) * (insurance_pct or ZERO) / HUNDRED)
        fees_base = q4((fees or ZERO) * per_base)
        customs_value = unit + freight_base + insurance if self.basis == "CIF" else unit

        duty_rate, rule = ZERO, None

        if origin and dest and origin != dest:
            rule = self.table.match(origin, dest, hs_code, on)
            duty_rate = rule.rate_percent if rule else ZERO

            if adjust is not None:
                duty_rate = adjust(origin, dest, hs_code, duty_rate)
            elif rule is None and hs_code:
                flags.append(FLAG_NO_RULE)

        duty = q4(customs_value * duty_rate / HUNDRED)

        return result(
            unit_cost=unit, freight=freight_base, insurance=insurance, duty=duty, other_fees=fees_base,
            total=unit + freight_base + insurance + duty + fees_base, customs_value=customs_value,
            duty_rate_percent=q4(duty_rate), duty_rule_id=rule.id if rule else None, flags=tuple(flags),
        )

    def extra_per_base_unit(self, product, offer, location_id: Optional[int] = None) -> Optional[Decimal]:
        """
        What the supplier selection adds to an offer's unit cost: freight +
        insurance + duty + other fees per base unit, today. None when it cannot
        be computed (the offer then cannot win on cost anyway).
        """

        return self.compute(product, offer, location_id=location_id, standard_cost_fallback=False).extra


# ============================================================
# REPORT (GET /landed-cost)
# ============================================================

def landed_cost_report(
    db: Session,
    company_id: int,
    product_id: Optional[int] = None,
    supplier_id: Optional[int] = None,
    location_id: Optional[int] = None,
    on: Optional[date] = None,
    limit: int = 500,
    offset: int = 0,
) -> Tuple[List[dict], int]:
    """
    (rows, total) for the supplier offers valid on `on`: each offer with its
    landed cost breakdown at the receiving location. Filters are checked
    against the caller's own rows (404 otherwise).
    """

    on = on or date.today()

    if location_id is not None:
        found = db.query(Location.id).filter(Location.id == location_id, Location.company_id == company_id).first()

        if found is None:
            raise NotFoundError("Location not found.")

    query = db.query(SupplierProduct).filter(SupplierProduct.company_id == company_id, sourcing.active_filter(on))

    if product_id is not None:
        if db.query(Product.id).filter(Product.id == product_id, Product.company_id == company_id).first() is None:
            raise NotFoundError("Product not found.")

        query = query.filter(SupplierProduct.product_id == product_id)

    if supplier_id is not None:
        if db.query(Supplier.id).filter(Supplier.id == supplier_id, Supplier.company_id == company_id).first() is None:
            raise NotFoundError("Supplier not found.")

        query = query.filter(SupplierProduct.supplier_id == supplier_id)

    total = query.count()
    offers = query.order_by(SupplierProduct.product_id, SupplierProduct.supplier_id, SupplierProduct.id).offset(offset).limit(limit).all()
    engine = LandedCostEngine(db, company_id, on=on)
    rows = []

    for offer, supplier, product in sourcing.offers_with_suppliers(db, company_id, offers):
        landed = engine.compute(product, offer, location_id=location_id)
        rows.append({
            "offer_id": offer.id,
            "product_id": product.id,
            "product_code": product.product_code,
            "product_name": product.name,
            "supplier_id": supplier.id,
            "supplier_name": supplier.name,
            "offer_currency": offer.currency,
            "purchase_uom": offer.purchase_uom,
            "uom_factor": offer.uom_factor,
            **landed.as_dict(),
        })

    return rows, total
