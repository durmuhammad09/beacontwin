"""
Risk rules. Pure functions on plain numbers.

Every risk label shown anywhere in the product comes from here.
"""

from typing import Optional

from core.thresholds import DEFAULT_THRESHOLDS, Thresholds


RISK_SCORES = {
    "UNKNOWN": 0,
    "LOW": 1,
    "MEDIUM": 2,
    "HIGH": 3,
    "CRITICAL": 4,
}


def worst_risk(*risks: str) -> str:
    """
    Return the most severe of the given risk labels.
    """

    known = [r for r in risks if r in RISK_SCORES]

    if not known:
        return "UNKNOWN"

    return max(known, key=lambda r: RISK_SCORES[r])


def coverage_days(inventory: float, daily_demand: float) -> Optional[float]:
    """
    Days of stock at the current demand rate. None when there is
    no demand (stock never runs out).
    """

    inventory = float(inventory or 0)
    daily_demand = float(daily_demand or 0)

    if daily_demand <= 0:
        return None

    return max(inventory, 0.0) / daily_demand


# ============================================================
# SUPPLIER RISK
# ============================================================

def supplier_risk(
    reliability: float,
    lead_time: float,
    t: Thresholds = DEFAULT_THRESHOLDS,
) -> dict:
    reliability = float(reliability or 0)
    lead_time = float(lead_time or 0)

    reasons = []

    if reliability < t.supplier_high_reliability:
        reasons.append(
            f"reliability {reliability:.0%} is below {t.supplier_high_reliability:.0%}"
        )

    if lead_time >= t.supplier_high_lead_time:
        reasons.append(
            f"lead time {lead_time:g} days is at or above {t.supplier_high_lead_time:g}"
        )

    if reasons:
        risk = "HIGH"

    else:
        if reliability < t.supplier_medium_reliability:
            reasons.append(
                f"reliability {reliability:.0%} is below {t.supplier_medium_reliability:.0%}"
            )

        if lead_time >= t.supplier_medium_lead_time:
            reasons.append(
                f"lead time {lead_time:g} days is at or above {t.supplier_medium_lead_time:g}"
            )

        risk = "MEDIUM" if reasons else "LOW"

    return {
        "risk": risk,
        "score": RISK_SCORES[risk],
        "reliability": reliability,
        "lead_time": lead_time,
        "reason": "; ".join(reasons) if reasons else "Reliability and lead time are within targets",
    }


# ============================================================
# INVENTORY (COVERAGE) RISK
# ============================================================

def inventory_risk(
    inventory: float,
    daily_demand: float,
    t: Thresholds = DEFAULT_THRESHOLDS,
) -> dict:
    inventory = float(inventory or 0)
    daily_demand = float(daily_demand or 0)
    coverage = coverage_days(inventory, daily_demand)

    if coverage is None:
        risk = "LOW"
        reason = "No daily demand recorded"

    elif inventory <= 0:
        risk = "HIGH"
        reason = "Out of stock"

    elif coverage < t.coverage_high_days:
        risk = "HIGH"
        reason = f"Only {coverage:.1f} days of stock (target ≥ {t.coverage_high_days:g})"

    elif coverage < t.coverage_medium_days:
        risk = "MEDIUM"
        reason = f"{coverage:.1f} days of stock (target ≥ {t.coverage_medium_days:g})"

    else:
        risk = "LOW"
        reason = f"{coverage:.1f} days of stock"

    return {
        "risk": risk,
        "score": RISK_SCORES[risk],
        "coverage_days": round(coverage, 2) if coverage is not None else None,
        "inventory": inventory,
        "daily_demand": daily_demand,
        "reason": reason,
    }


# ============================================================
# STOCKOUT BEFORE REPLENISHMENT
# ============================================================

def stockout_risk(
    inventory: float,
    daily_demand: float,
    lead_time: Optional[float],
    t: Thresholds = DEFAULT_THRESHOLDS,
) -> dict:
    """
    Will stock run out before a replenishment order placed today
    can arrive?
    """

    coverage = coverage_days(inventory, daily_demand)

    if lead_time is None:
        return {
            "risk": "UNKNOWN",
            "score": 0,
            "stockout_days": round(coverage, 2) if coverage is not None else None,
            "lead_time": None,
            "reason": "No supplier assigned, so the replenishment lead time is unknown",
        }

    lead_time = float(lead_time)

    if coverage is None:
        risk = "LOW"
        reason = "No daily demand recorded"

    elif coverage < lead_time:
        risk = "HIGH"
        reason = (
            f"Stock lasts {coverage:.1f} days but replenishment takes "
            f"{lead_time:g} days"
        )

    elif coverage < lead_time + t.stockout_buffer_days:
        risk = "MEDIUM"
        reason = (
            f"Stock lasts {coverage:.1f} days, within "
            f"{t.stockout_buffer_days:g} days of the {lead_time:g}-day lead time"
        )

    else:
        risk = "LOW"
        reason = f"Stock lasts {coverage:.1f} days versus a {lead_time:g}-day lead time"

    return {
        "risk": risk,
        "score": RISK_SCORES[risk],
        "stockout_days": round(coverage, 2) if coverage is not None else None,
        "lead_time": lead_time,
        "reason": reason,
    }


# ============================================================
# EXTERNAL RISK COMPONENT (3.5)
# ============================================================

# The three supplier risk labels as 0-100 anchors, and the label boundaries of the blended score (chosen so the
# anchors map back to their own label: with no external events the label never changes).
INTERNAL_SCORES = {"UNKNOWN": 0, "LOW": 20, "MEDIUM": 50, "HIGH": 80}
MEDIUM_FROM, HIGH_FROM = 30.0, 65.0


def label_for_score(score: float) -> str:
    return "HIGH" if score >= HIGH_FROM else "MEDIUM" if score >= MEDIUM_FROM else "LOW"


def blend_external(assessment: dict, external_score: float, weight: float) -> dict:
    """
    Fold the external risk component (0-100, from matched outside events) into a supplier assessment:
        blended = internal + weight x max(0, external - internal)
    so external events can only raise the score, by `weight` of the gap to the external level; weight 0 or no
    events leaves score and label exactly as they were. The label follows the blended score only when the
    external component contributes.
    """

    internal_risk = assessment["risk"]
    internal = float(INTERNAL_SCORES.get(internal_risk, 0))
    weight = min(max(float(weight or 0.0), 0.0), 1.0)
    external = min(max(float(external_score or 0.0), 0.0), 100.0)
    blended = internal + weight * max(0.0, external - internal)
    contributes = weight > 0 and external > 0 and blended > internal

    return {
        "risk": label_for_score(blended) if contributes else internal_risk,
        "score": round(blended, 1),
        "internal_risk": internal_risk,
        "internal_score": internal,
        "external_score": round(external, 1),
        "external_weight": weight,
    }
