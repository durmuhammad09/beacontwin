"""
Helpers shared by the ERP connectors (Business Central, NetSuite): value
parsing that turns a bad value into a BadRecord instead of an exception,
a validated reader for the optional numeric options, and the clock / sleep
hooks tests replace (no real waiting, no real time in unit tests).

A connector builds, per source record, a flat dict whose keys are the
source's own field names (JSON property or SuiteQL column). The default
source field of each of OUR fields is declared by the connector (DEFAULTS);
the integration's mappings ("our field": "source field") override them.
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Optional

from integrations.base import ConnectorError


MAX_HISTORY_DAYS = 1095
DEFAULT_HISTORY_DAYS = 365
MAX_BUFFERED_ROWS = 500_000  # lines held in memory while one day's demand is added up


class Bad(Exception):
    """A source value that cannot be read: becomes a BadRecord."""


def utc_now() -> datetime:
    """Naive UTC now (the clock tests replace through Clock.now)."""

    return datetime.now(timezone.utc).replace(tzinfo=None)


def decimal(value: Any, name: str, required: bool = False) -> Optional[Decimal]:
    if value is None or value == "":
        if required:
            raise Bad(f"{name} is required")

        return None

    if isinstance(value, bool):
        raise Bad(f"{name} is not a number")

    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise Bad(f"{name} is not a number") from None

    if not number.is_finite():
        raise Bad(f"{name} is not a number")

    return number


def text(value: Any) -> Optional[str]:
    """A trimmed string, or None for null / blank."""

    if value is None:
        return None

    if isinstance(value, (dict, list)):
        raise Bad("an unexpected structure was found where text was expected")

    value = str(value).strip()
    return value or None


def parse_date(value: Any, name: str, required: bool = False) -> Optional[date]:
    """An ISO date or date-time (also with a trailing Z or offset): the date part."""

    value = text(value)

    if value is None:
        if required:
            raise Bad(f"{name} is required")

        return None

    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        raise Bad(f"{name} is not a date") from None


def parse_stamp(value: Any) -> Optional[datetime]:
    """An ISO date-time as a naive UTC datetime (date only: midnight); None when unreadable."""

    value = text(value)

    if value is None:
        return None

    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None

    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)

    return parsed


def history_days(options: Dict[str, Any]) -> int:
    """The first-sync lookback of demand in days (option demand_history_days)."""

    raw = options.get("demand_history_days")

    if raw in (None, ""):
        return DEFAULT_HISTORY_DAYS

    try:
        days = int(str(raw).strip())
    except ValueError:
        raise ValueError("demand_history_days must be a whole number of days.") from None

    if not 1 <= days <= MAX_HISTORY_DAYS:
        raise ValueError(f"demand_history_days must be between 1 and {MAX_HISTORY_DAYS}.")

    return days


def lookback_start(options: Dict[str, Any], today: date) -> date:
    return today - timedelta(days=history_days(options))


def page_offset(page: Optional[str]) -> int:
    try:
        offset = int(page) if page else 0
    except ValueError:
        raise ConnectorError("Invalid page token.") from None

    if offset < 0:
        raise ConnectorError("Invalid page token.")

    return offset


def mapped(defaults: Dict[str, Dict[str, str]], mappings: Dict[str, Dict[str, str]], entity: str) -> Dict[str, str]:
    """Our field -> source field for an entity: the connector's defaults overridden by the integration's mappings."""

    return {**defaults.get(entity, {}), **mappings.get(entity, {})}
