"""
Units of measure.

Each product has a BASE unit; stock, demand, purchase orders and every
planning calculation are in base units. A supplier offer may be bought in
a different PURCHASE unit with a conversion factor:

    1 purchase unit = factor base units       (1 CS = 12 EA -> factor 12)

The offer's MOQ, order multiple and unit cost are in purchase units and are
converted to base units for planning. Orders are always whole purchase units.

Codes follow UN/ECE Recommendation 20 where a common short form exists;
only this fixed list is accepted.
"""

from typing import Optional


UNITS = {
    # count
    "EA": "each",
    "PR": "pair",
    "DZ": "dozen",
    "PK": "pack",
    "BX": "box",
    "CS": "case",
    "CT": "carton",
    "BG": "bag",
    "BT": "bottle",
    "CN": "can",
    "RL": "roll",
    "ST": "set",
    "KT": "kit",
    "PL": "pallet",
    "DR": "drum",
    "TO": "tote",
    # mass
    "MG": "milligram",
    "G": "gram",
    "KG": "kilogram",
    "T": "tonne",
    "OZ": "ounce",
    "LB": "pound",
    # volume
    "ML": "millilitre",
    "L": "litre",
    "M3": "cubic metre",
    "GAL": "US gallon",
    # length / area
    "MM": "millimetre",
    "CM": "centimetre",
    "M": "metre",
    "KM": "kilometre",
    "IN": "inch",
    "FT": "foot",
    "YD": "yard",
    "M2": "square metre",
    "FT2": "square foot",
    # time-based (services, rentals)
    "HR": "hour",
    "DAY": "day",
}

DEFAULT_UNIT = "EA"


def normalise(code: Optional[str]) -> Optional[str]:
    """Upper-cased, trimmed unit code, or ValueError if it is not in the list."""

    if code is None:
        return None

    value = str(code).strip().upper()

    if not value:
        return None

    if value not in UNITS:
        raise ValueError(
            f"'{value}' is not a supported unit of measure. Use one of: {', '.join(sorted(UNITS))}."
        )

    return value


def is_valid(code: Optional[str]) -> bool:
    return code is not None and str(code).strip().upper() in UNITS
