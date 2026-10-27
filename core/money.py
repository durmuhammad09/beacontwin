"""
Exact money and quantity handling.

Money and stored quantities are Decimal end to end: NUMERIC(18,4) in the
database, Decimal in Python, decimal strings ("1234.5000") in the API.
Statistics (forecasts, standard deviations, safety-stock maths) run in
float and are converted back with `dec` at the edges.

Rounding is commercial (ROUND_HALF_UP): 2.345 -> 2.35.
"""

from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation
from typing import Optional


# Rounding uses its own context: the default 28 significant digits are not
# enough to quantize the largest allowed values (1e12 x 1e12) to 4 places.
_ROUNDING = Context(prec=60, rounding=ROUND_HALF_UP)

_INF = float("inf")


SCALE = Decimal("0.0001")  # stored precision: NUMERIC(18,4)
FACTOR_SCALE = Decimal("0.000001")  # UoM conversion factors: NUMERIC(18,6)
RATE_SCALE = Decimal("0.0000000001")  # FX rates: NUMERIC(20,10)
CENTS = Decimal("0.01")
ZERO = Decimal("0")
ONE = Decimal("1")

# Largest absolute value accepted from users (NUMERIC(18,4) holds ~1e14).
MAX_VALUE = Decimal("1000000000000")


def dec(value) -> Optional[Decimal]:
    """
    Decimal from int / float / str / Decimal; None stays None.
    Floats go through str() so 0.1 becomes Decimal("0.1"), not its binary
    expansion. NaN and infinity are rejected.
    """

    if value is None:
        return None

    if type(value) is float:
        # Hot path (report rows): repr() is the shortest text that round-trips,
        # the same text str() gives, without the general checks below.
        if value != value or value in (_INF, -_INF):
            raise ValueError("Numbers must be finite.")

        return Decimal(repr(value))

    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, bool):
        raise ValueError("A boolean is not a number.")
    elif isinstance(value, int):
        result = Decimal(value)
    else:
        try:
            result = Decimal(str(value).strip())
        except InvalidOperation:
            # The submitted text is not echoed back.
            raise ValueError("Not a number.") from None

    if not result.is_finite():
        raise ValueError("Numbers must be finite.")

    return result


def _quantize(value, scale: Decimal) -> Optional[Decimal]:
    value = dec(value)
    return None if value is None else value.quantize(scale, context=_ROUNDING)


def q4(value) -> Optional[Decimal]:
    """Stored precision (4 decimals), commercial rounding."""

    return _quantize(value, SCALE)


def q2(value) -> Optional[Decimal]:
    """Display precision for money totals (2 decimals), commercial rounding."""

    return _quantize(value, CENTS)


def q_rate(value) -> Optional[Decimal]:
    return _quantize(value, RATE_SCALE)


def q_factor(value) -> Optional[Decimal]:
    return _quantize(value, FACTOR_SCALE)


def to_float(value) -> float:
    """For statistics only. None counts as 0."""

    return 0.0 if value is None else float(value)


def total(values) -> Decimal:
    """Exact sum; None values are skipped."""

    return sum((dec(v) for v in values if v is not None), ZERO)
