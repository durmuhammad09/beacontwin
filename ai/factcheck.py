"""
Number post-check: every number in an LLM answer must come from the facts.

The LLM only rewrites facts the rule engine already computed for the
caller's company. It must not invent numbers, so before an LLM answer is
shown, every number in it is looked up in those facts; one unknown number
and the deterministic answer is shown instead.

What counts as a number in the answer
- integers and decimals, with or without thousands separators: 1200, 1,200,
  1,200.50, .5; a minus sign is ignored (a decrease of 5 states the fact -5)
- currency amounts: $1,200 / 1,200 USD (the symbol or code is not checked)
- percentages: 85% / 85 percent
- scaled amounts: 1.2k, 1.2 thousand, 3M, 3 million, 2bn, 2 billion
- digits inside codes and dates (P001, BLT-410, 2026-10-17, 10:30) are numbers
  too, so an invented product code or date is caught as well

What is allowed
- any number in the facts: numeric values, numbers written inside fact text
  (reasons, summaries, codes, dates), dates and times split into their parts,
  and the length of every list in the facts (counts)
- numbers in the user's own question
- list markers at the start of a line (1. / 2) ) and small ordinals (1st..10th)

Matching
- Rounding of the same value to fewer decimals is accepted: an answer number
  with d decimals matches a fact within half a unit of its last digit
  (12.35 or 12 for 12.3456; 12 for 12.5; not 13 for 12.4). Scaled amounts
  are rounded at their scale (1.2k matches 1,234; 1k does not match 1,600).
- Percent vs fraction: 85% matches 0.85 (and 85); a plain 0.85 matches a
  fact written as 85%.
- Numbers written as words ("twelve") are not checked.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Iterable, List, Set


# In the answer: optional currency symbol, the number, an optional scale/percent.
ANSWER_NUMBER = re.compile(
    r"(?<![\d.])"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)"
    r"(?P<suffix>\s?(?:%|percent\b|per cent\b|k\b|K\b|thousand\b|M\b|million\b|bn\b|billion\b))?"
    r"(?P<ordinal>st\b|nd\b|rd\b|th\b)?"
)

LIST_MARKER = re.compile(r"(?m)^\s*(?:[-*]\s*)?\d{1,2}[.)](?=\s)")

# In the facts: lenient, every digit run (with separators, decimals, exponent, %).
FACT_NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][-+]?\d+)?(?:\s?%)?")

SCALES = {
    "k": Decimal(1000), "thousand": Decimal(1000),
    "m": Decimal(1000000), "million": Decimal(1000000),
    "bn": Decimal(1000000000), "billion": Decimal(1000000000),
}

HUNDRED = Decimal(100)
EPSILON = Decimal("1e-9")


@dataclass
class Facts:
    numbers: Set[Decimal] = field(default_factory=set)
    percents: Set[Decimal] = field(default_factory=set)  # written as N% in fact text

    def add(self, value, percent: bool = False) -> None:
        try:
            number = abs(Decimal(str(value)))
        except (InvalidOperation, ValueError):
            return

        if not number.is_finite():
            return

        self.numbers.add(number)

        if percent:
            self.percents.add(number)

    def add_text(self, text: str) -> None:
        for match in FACT_NUMBER.finditer(text):
            raw = match.group(0)
            percent = raw.endswith("%")
            digits = raw.rstrip("%").strip()
            self.add(digits.replace(",", ""), percent)

            # "1,234" may also be a list "1,234" written without spaces.
            if "," in digits:
                for part in digits.split(","):
                    self.add(part)

    def add_value(self, value, depth: int = 0) -> None:
        if depth > 30:
            return

        if isinstance(value, bool) or value is None:
            return

        if isinstance(value, (int, float, Decimal)):
            self.add(value)
        elif isinstance(value, str):
            self.add_text(value)
        elif isinstance(value, datetime):
            for part in (value.year, value.month, value.day, value.hour, value.minute):
                self.add(part)
        elif isinstance(value, date):
            for part in (value.year, value.month, value.day):
                self.add(part)
        elif isinstance(value, dict):
            for item in value.values():
                self.add_value(item, depth + 1)
        elif isinstance(value, (list, tuple, set)):
            self.add(len(value))

            for item in value:
                self.add_value(item, depth + 1)
        else:
            self.add_text(str(value))


def collect(*sources) -> Facts:
    facts = Facts()

    for source in sources:
        facts.add_value(source)

    return facts


@dataclass(frozen=True)
class Number:
    text: str
    value: Decimal  # absolute, scaled
    tolerance: Decimal
    percent: bool


def extract(answer: str) -> List[Number]:
    """Numbers in an LLM answer, with the rounding tolerance each was written with."""

    text = LIST_MARKER.sub(" ", answer or "")
    numbers = []

    for match in ANSWER_NUMBER.finditer(text):
        raw = match.group("num").replace(",", "")
        suffix = (match.group("suffix") or "").strip().lower()

        try:
            value = Decimal(raw)
        except InvalidOperation:  # pragma: no cover - the pattern only matches numbers
            continue

        if match.group("ordinal") and not suffix and value <= 10 and "." not in raw:
            continue  # "1st", "2nd": ordinals, not quantities

        decimals = len(raw.split(".", 1)[1]) if "." in raw else 0
        scale = SCALES.get(suffix, Decimal(1))
        tolerance = Decimal("0.5") * (Decimal(10) ** -decimals) * scale + EPSILON
        numbers.append(Number(
            text=match.group(0).strip(),
            value=value * scale,
            tolerance=tolerance,
            percent=suffix in ("%", "percent", "per cent"),
        ))

    return numbers


def _close(candidates: Iterable[Decimal], value: Decimal, tolerance: Decimal) -> bool:
    return any(abs(candidate - value) <= tolerance for candidate in candidates)


def supported(number: Number, facts: Facts) -> bool:
    if _close(facts.numbers, number.value, number.tolerance):
        return True

    if number.percent:
        # 85% of a fraction 0.85 (or 0.853 rounded).
        return _close((v * HUNDRED for v in facts.numbers), number.value, number.tolerance)

    # A plain fraction 0.85 of a fact written as 85%.
    return _close((v / HUNDRED for v in facts.percents), number.value, number.tolerance)


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    checked: int
    unsupported: List[str]


def check(answer: str, facts: Facts) -> CheckResult:
    numbers = extract(answer)
    unsupported = [n.text for n in numbers if not supported(n, facts)]
    return CheckResult(ok=not unsupported, checked=len(numbers), unsupported=unsupported)
