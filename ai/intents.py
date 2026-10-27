"""
Deterministic intent detection and entity extraction.
"""

import re
from typing import Iterable, Optional


CASUAL = {
    "hi": "Hello! I'm your supply chain analyst. Ask me about inventory, stockouts, suppliers, forecasts, reorders or what-if scenarios.",
    "hello": "Hello! I'm your supply chain analyst. Ask me about inventory, stockouts, suppliers, forecasts, reorders or what-if scenarios.",
    "hey": "Hello! I'm your supply chain analyst. Ask me about inventory, stockouts, suppliers, forecasts, reorders or what-if scenarios.",
    "thanks": "You're welcome!",
    "thank you": "You're welcome!",
    "bye": "Goodbye!",
}


# Checked in order; the first match wins. More specific intents
# come first so "what if supplier X is delayed" is a simulation,
# not a supplier lookup.
INTENT_KEYWORDS = [
    # 3.6: before the others, so "which products are affected by tariffs on China" is a tariff
    # what-if and not a bill-of-materials or simulation question.
    ("tariff", ["tariff", "tariffs", "import duty", "import duties", "customs duty", "customs duties", "duty rate", "duty on", "duties on", "landed cost"]),
    # 3.7: carbon questions ("what are our biggest emission sources?") are answered from the emissions estimate.
    ("emissions", ["emission", "emissions", "carbon", "co2", "co2e", "scope 3", "greenhouse", "footprint", "ghg"]),
    ("alerts", ["alert", "alerts", "notification", "notifications", "inbox"]),
    ("forecast_accuracy", ["how accurate", "forecast accuracy", "forecasting accuracy", "accuracy of our forecast", "accuracy of the forecast", "accuracy of forecast", "forecast error", "forecast quality", "forecast bias", "forecast performance", "wmape", "mape", "backtest", "back-test", "worst forecast", "accurate are our", "forecasts accurate", "forecast miss"]),
    ("bom", ["bill of materials", "bills of materials", "bom", "where used", "where-used", "used in", "made of", "made from", "components of", "components for", "component of", "affected if", "affected by", "goes into", "go into", "sub-assembl", "subassembl", "explode", "explosion"]),
    ("simulation", ["what if", "what-if", "simulate", "simulation", "scenario", "disruption", "if demand", "if our supplier", "if the supplier"]),
    ("alternatives", ["alternative supplier", "alternative suppliers", "backup supplier", "other supplier", "switch supplier", "replace supplier", "different supplier"]),
    ("sourcing", ["cheapest supplier", "cheapest source", "lowest cost supplier", "fastest supplier", "who sells", "who else sells", "who supplies", "who can supply", "supplier offers", "sourcing", "single source", "single-source", "single sourced", "single-sourced", "sole supplier", "only one supplier", "concentration", "depend on one supplier", "dependent on one supplier", "dependency on", "moq", "minimum order"]),
    ("expiry", ["expire", "expires", "expiring", "expired", "expiry", "expiration", "shelf life", "best before", "use by", "perishable", "spoil", "go off", "lots", "lot ", "batch", "batches"]),
    ("movements", ["stock movement", "stock movements", "movements", "movement", "stock history", "ledger", "transfers", "transferred", "adjustments", "adjusted", "who changed", "stock changes", "audit trail"]),
    ("replenishment", ["reorder", "re-order", "replenish", "order more", "purchase order", "how much should i order", "how much to order", "what should i order", "need to order"]),
    ("stockout", ["stockout", "stock out", "run out", "runs out", "running out", "how long will", "days of inventory", "days of stock", "inventory coverage", "stock coverage"]),
    ("forecast", ["forecast", "predict demand", "demand prediction", "future demand", "expected demand", "next week", "next month", "next 7 days"]),
    ("supplier", ["supplier", "suppliers", "vendor", "vendors", "lead time", "reliability"]),
    ("risk", ["risk", "risky", "shortage", "problem", "issue", "danger", "critical"]),
    ("planning", ["plan", "planning", "what should i do", "what should we do", "recommend", "recommendation", "action", "strategy", "priorit", "summary", "overview", "status", "how are we doing", "report"]),
    ("inventory", ["inventory", "stock", "how much", "how many", "units", "quantity", "do i have", "do we have", "available"]),
]


def normalize(text: str) -> str:
    return " ".join(str(text or "").lower().strip().split())


def casual_reply(text: str) -> Optional[str]:
    return CASUAL.get(normalize(text).rstrip("!.?"))


# 3.10: "run scenario Port closure", "summarise the scenario ...", "compare scenarios A and B" name a SAVED scenario.
# Before the keyword table: "scenario" alone is the what-if simulator's word.
SAVED_SCENARIO = re.compile(
    r"\b(run|re-?run|execute|summari[sz]e|summary of|explain|compare|show)\s+(?:the\s+|my\s+|our\s+|saved\s+)*(?:what-?if\s+)?scenarios?\b"
)


def saved_scenario_action(text: str) -> Optional[str]:
    """run, summarise or compare when the text asks about a saved scenario, else None."""

    found = SAVED_SCENARIO.search(normalize(text))

    if found is None:
        return None

    word = found.group(1)
    return "compare" if word == "compare" else "run" if word in ("run", "execute") or word.startswith(("re-run", "rerun")) else "summarise"


def detect_intent(text: str) -> str:
    text = normalize(text)

    if casual_reply(text):
        return "casual"

    if saved_scenario_action(text):
        return "saved_scenario"

    # "Where is X used?" / "where does X go?": bill-of-materials where-used.
    if re.search(r"\bwhere (?:is|are|do|does) .+ (?:used|go|needed)\b", text):
        return "bom"

    for intent, keywords in INTENT_KEYWORDS:
        if any(keyword in text for keyword in keywords):
            return intent

    return "unknown"


def _best_match(text: str, items: Iterable, names) -> Optional[object]:
    """
    Return the item whose name (any of names(item)) appears in the text,
    preferring the longest match ("Steel Bolt M8" over "Bolt"). Matches on
    word boundaries so "pen" does not match "spend".
    """

    text = normalize(text)
    best = None
    best_length = 0

    for item in items:
        for candidate in names(item):
            candidate = normalize(candidate)

            if len(candidate) < 2 or len(candidate) <= best_length:
                continue

            # Cheap substring test first: with thousands of items, compiling
            # a regex for every one dominated the assistant's response time.
            if candidate not in text:
                continue

            pattern = r"(?<![a-z0-9])" + re.escape(candidate) + r"(?:s|es)?(?![a-z0-9])"

            if re.search(pattern, text):
                best = item
                best_length = len(candidate)

    return best


def find_product(text: str, products: Iterable) -> Optional[object]:
    return _best_match(text, products, lambda p: (p.product_code, p.name))


def find_supplier(text: str, suppliers: Iterable) -> Optional[object]:
    return _best_match(text, suppliers, lambda s: (s.name,))


def find_location(text: str, locations: Iterable, exclude: Iterable[str] = ()) -> Optional[object]:
    """
    A location mentioned by code, name or city: "stock of P001 in Toronto".
    Words already matched as the product (exclude) are ignored, so a
    product called "Main Valve" does not select the MAIN location.
    """

    locations = list(locations)
    raw = str(text or "")

    for word in exclude:
        if word:
            raw = re.sub(re.escape(str(word)), " ", raw, flags=re.IGNORECASE)

    # Names and cities match case-insensitively ("toronto")...
    by_name = _best_match(raw, locations, lambda loc: (loc.name, loc.city or ""))

    if by_name is not None:
        return by_name

    # ...codes only as written ("TOR", "MAIN"), so everyday words such as
    # "main" in "what is the main risk" do not select a location.
    for loc in sorted(locations, key=lambda loc: -len(loc.code)):
        if re.search(r"(?<![A-Za-z0-9])" + re.escape(loc.code) + r"(?![A-Za-z0-9])", raw):
            return loc

    return None


def extract_days(text: str) -> Optional[int]:
    match = re.search(r"(\d{1,3})\s*(?:day|days|d)\b", normalize(text))

    if match:
        return int(match.group(1))

    match = re.search(r"(\d{1,2})\s*(?:week|weeks)\b", normalize(text))

    if match:
        return int(match.group(1)) * 7

    return None


def extract_horizon(text: str, default: int = 30) -> int:
    """Days ahead a question means: "this week", "this month", "in 10 days"..."""

    import calendar
    from datetime import date

    days = extract_days(text)

    if days:
        return days

    text = normalize(text)
    today = date.today()

    if "today" in text:
        return 1

    if "this week" in text:
        return 7 - today.weekday()

    if "next week" in text:
        return 14 - today.weekday()

    if "this month" in text:
        return calendar.monthrange(today.year, today.month)[1] - today.day + 1

    if "next month" in text:
        return calendar.monthrange(today.year, today.month)[1] - today.day + 31

    if "this quarter" in text or "next 3 months" in text:
        return 90

    return default


def extract_multiplier(text: str) -> Optional[float]:
    text = normalize(text)

    if "double" in text or "doubles" in text:
        return 2.0

    if "triple" in text:
        return 3.0

    match = re.search(r"(\d{1,3})\s*%", text)

    if match:
        return 1 + int(match.group(1)) / 100

    match = re.search(r"(\d+(?:\.\d+)?)\s*x\b", text)

    if match:
        return float(match.group(1))

    return None


def extract_scenario(text: str) -> str:
    text = normalize(text)

    if any(w in text for w in ["fail", "failure", "bankrupt", "shut down", "shutdown", "stops supplying", "unavailable"]):
        return "supplier_failure"

    if any(w in text for w in ["transport", "shipping", "shipment", "port", "freight", "logistics", "truck"]):
        return "transport_delay"

    if any(w in text for w in ["spike", "surge", "increase", "jump", "double", "triple", "%", "demand"]):
        return "demand_spike"

    if any(w in text for w in ["delay", "delayed", "late"]):
        return "supplier_delay"

    return "baseline"


def extract_tariff_change(text: str):
    """
    How a tariff question changes the duty rate: ("percentage_points", +25) for "rise by 25%" /
    "+25 points" (a fall, cut or drop is negative), or ("multiplier", 1.25) for "x1.25" /
    "1.25 times" / "25% of the current rate". None when no number is given.
    """

    text = normalize(text)

    match = re.search(r"(?:\bx|×)\s*(\d+(?:\.\d+)?)\b|\b(\d+(?:\.\d+)?)\s*(?:x|times)\b|multipl\w*\s+(?:it\s+)?by\s+(\d+(?:\.\d+)?)", text)

    if match:
        return "multiplier", float(next(g for g in match.groups() if g))

    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|percent|percentage points?|pp|points?)", text)

    if not match:
        return None

    value = float(match.group(1))

    # "25% of the current rate" / "a relative 25%": relative, not additive.
    if re.search(r"relative|of (?:the |its |their )?(?:current|existing|present) (?:rate|duty|tariff)", text):
        return "multiplier", 1 + value / 100 * (-1 if _falls(text) else 1)

    return "percentage_points", -value if _falls(text) else value


def _falls(text: str) -> bool:
    return bool(re.search(r"\b(?:fall|falls|fell|drop|drops|cut|cuts|reduce|reduced|reduces|decrease|decreases|lower|lowered|lowers|down)\b", text))


def extract_hs_prefix(text: str) -> Optional[str]:
    """An HS code mentioned as "HS 8501" or "hs code 8501.10" (dots removed), else None."""

    match = re.search(r"\bhs(?:\s*code)?\s*(\d[\d.\s]{0,12}\d)", normalize(text))

    if not match:
        return None

    digits = re.sub(r"\D", "", match.group(1))
    return digits if 2 <= len(digits) <= 10 else None


def extract_iso_date(text: str):
    """The first ISO date (2027-01-01) in the text, else None."""

    from datetime import date

    match = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", str(text or ""))

    if not match:
        return None

    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None
