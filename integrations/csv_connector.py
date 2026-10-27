"""
The "csv" connector: reads CSV files from a folder on the server. It exists
to test the framework end to end and for companies whose ERP can export
files on a schedule (drop the files, the worker picks them up).

Where files are read from (SAFETY)
    The operator sets INTEGRATIONS_CSV_ROOT to ONE directory; without it the
    connector is disabled. A company's files live in
    <root>/<company id>/<folder>/ where "folder" is the integration's
    option (a relative path). The path is resolved (symbolic links
    followed) and must stay inside <root>/<company id>: an absolute path,
    "..", a link pointing outside, or another company's directory is
    refused, so a tenant cannot make the server read arbitrary files or
    another tenant's drop folder. Files are limited in size and rows.

Files (UTF-8, header row, comma separated), one per entity: locations.csv,
suppliers.csv, products.csv, inventory.csv, demand.csv, purchase_orders.csv.
The default column names are our field names (see entity_fields); the
integration's mappings point our field at another column. An optional
updated_at column (ISO date or date-time) makes the sync incremental: only
rows newer than the previous sync are read. demand.csv holds order lines
that are added up per product, location and day.

An "sftp" variant (the same files fetched over SFTP) is future work.
"""

import csv
import os
from collections import OrderedDict
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Dict, List, Optional, Tuple

from integrations.base import (
    BadRecord,
    Connector,
    ConnectorError,
    ExternalDemand,
    ExternalInventory,
    ExternalLocation,
    ExternalProduct,
    ExternalPurchaseOrder,
    ExternalSupplier,
    FieldSpec,
    Page,
    TestResult,
)
from integrations.registry import register


MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_ROWS = 200_000
MAX_FOLDER_LENGTH = 200
FILES = {
    "locations": "locations.csv", "suppliers": "suppliers.csv", "products": "products.csv",
    "inventory": "inventory.csv", "demand": "demand.csv", "purchase_orders": "purchase_orders.csv",
}

TRUE_VALUES = {"1", "true", "yes", "y", "t"}
FALSE_VALUES = {"0", "false", "no", "n", "f"}


def root_directory() -> Optional[Path]:
    """The allowlisted base directory (resolved), or None when the connector is disabled."""

    raw = os.getenv("INTEGRATIONS_CSV_ROOT", "").strip()

    if not raw:
        return None

    return Path(raw).resolve()


def resolve_folder(company_id: int, folder: Any) -> Path:
    """
    <root>/<company id>/<folder>, resolved; ConnectorError when the connector
    is disabled, the folder is not a plain relative path, or it leaves the
    company's directory (also through symbolic links).
    """

    root = root_directory()

    if root is None:
        raise ConnectorError("The CSV connector is not enabled on this server (INTEGRATIONS_CSV_ROOT).")

    if not isinstance(folder, str) or not folder.strip() or len(folder) > MAX_FOLDER_LENGTH or "\x00" in folder:
        raise ConnectorError("folder must be a relative folder name.")

    folder = folder.strip()
    posix, windows = PurePosixPath(folder), PureWindowsPath(folder)

    if (
        posix.is_absolute() or windows.is_absolute() or windows.drive or windows.root
        or ".." in posix.parts or ".." in windows.parts or folder.startswith(("/", "\\", "~"))
    ):
        raise ConnectorError("folder must be a relative path inside your company's directory.")

    base = (root / str(company_id)).resolve()

    if not base.is_relative_to(root):
        raise ConnectorError("The company directory is outside the allowed root.")

    target = (base / folder).resolve()

    if not target.is_relative_to(base):
        raise ConnectorError("folder must be a relative path inside your company's directory.")

    return target


def _file(folder: Path, entity: str) -> Path:
    # Resolved, so a symbolic link to a file elsewhere is refused.
    resolved = (folder / FILES[entity]).resolve()

    if not resolved.is_relative_to(folder):
        raise ConnectorError(f"{FILES[entity]} is not inside the folder.")

    if not resolved.is_file():
        raise ConnectorError(f"{FILES[entity]} was not found in the folder.")

    if resolved.stat().st_size > MAX_FILE_BYTES:
        raise ConnectorError(f"{FILES[entity]} is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB.")

    return resolved


def _read_rows(path: Path) -> List[Dict[str, str]]:
    rows = []

    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)

            if not reader.fieldnames:
                raise ConnectorError(f"{path.name} has no header row.")

            reader.fieldnames = [(name or "").strip() for name in reader.fieldnames]

            for row in reader:
                rows.append({(k or "").strip(): (v if isinstance(v, str) else "") for k, v in row.items()})

                if len(rows) > MAX_ROWS:
                    raise ConnectorError(f"{path.name} has more than {MAX_ROWS:,} rows.")
    except (OSError, UnicodeDecodeError, csv.Error):
        raise ConnectorError(f"{path.name} could not be read as a UTF-8 CSV file.") from None

    return rows


# ------------------------------------------------------------
# Value parsing (a bad value makes a BadRecord, never an exception)
# ------------------------------------------------------------

class _Bad(Exception):
    pass


def _decimal(value: Optional[str], name: str, required: bool = False) -> Optional[Decimal]:
    if value is None:
        if required:
            raise _Bad(f"{name} is required")

        return None

    try:
        number = Decimal(value)
    except InvalidOperation:
        raise _Bad(f"{name} is not a number") from None

    if not number.is_finite():
        raise _Bad(f"{name} is not a number")

    return number


def _float(value: Optional[str], name: str) -> Optional[float]:
    number = _decimal(value, name)
    return None if number is None else float(number)


def _date(value: Optional[str], name: str, required: bool = False) -> Optional[date]:
    if value is None:
        if required:
            raise _Bad(f"{name} is required")

        return None

    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        raise _Bad(f"{name} is not a date (YYYY-MM-DD)") from None


def _bool(value: Optional[str], name: str) -> Optional[bool]:
    if value is None:
        return None

    lowered = value.lower()

    if lowered in TRUE_VALUES:
        return True

    if lowered in FALSE_VALUES:
        return False

    raise _Bad(f"{name} must be true or false")


def _timestamp(value: Optional[str]) -> Optional[datetime]:
    """updated_at as a naive UTC datetime (date-only: midnight); None when absent or unreadable."""

    if value is None:
        return None

    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None

    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)

    return parsed


def _required(values: Dict[str, Any], *names: str) -> None:
    for name in names:
        if values.get(name) is None:
            raise _Bad(f"{name} is required")


def _spec(*items) -> Tuple[FieldSpec, ...]:
    return tuple(FieldSpec(name, required=required, description=description) for name, required, description in items)


UPDATED = ("updated_at", False, "Optional ISO date or date-time; makes the sync incremental.")


@register
class CsvConnector(Connector):
    type = "csv"
    label = "CSV files (folder)"
    description = (
        "Reads CSV files (locations, suppliers, products, inventory, demand, purchase_orders) from a folder "
        "on the server, inside the directory the operator allows."
    )
    option_fields = (
        FieldSpec("folder", "Folder", "Folder with the files, relative to your company's directory.", required=True),
    )
    entity_fields = OrderedDict(
        locations=_spec(
            ("external_id", True, ""), ("code", True, ""), ("name", True, ""), ("type", False, "WAREHOUSE, DC, STORE or FACTORY"),
            ("country", False, "ISO 3166 alpha-2"), ("city", False, ""), ("timezone", False, "IANA name"),
            ("is_active", False, "true / false"), UPDATED,
        ),
        suppliers=_spec(
            ("external_id", True, ""), ("name", True, ""), ("location", False, ""),
            ("lead_time", False, "Days"), ("reliability", False, "0 to 1"), UPDATED,
        ),
        products=_spec(
            ("external_id", True, ""), ("product_code", True, ""), ("name", True, ""), ("base_uom", False, "e.g. EA, KG"),
            ("price", False, ""), ("price_currency", False, "ISO 4217"), ("unit_cost", False, ""),
            ("cost_currency", False, "ISO 4217"), ("supplier_external_id", False, "external_id of the supplier"),
            ("product_type", False, "RAW, COMPONENT, FINISHED or RESALE"), UPDATED,
        ),
        inventory=_spec(
            ("product_external_id", True, ""), ("location_external_id", True, ""), ("on_hand", True, "Base units"),
            ("lot_code", False, "Required for lot-tracked products"), UPDATED,
        ),
        demand=_spec(
            ("product_external_id", True, ""), ("location_external_id", False, "Default location when empty"),
            ("date", True, "YYYY-MM-DD"), ("quantity", True, "One order line; lines are added up per day"), UPDATED,
        ),
        purchase_orders=_spec(
            ("external_id", True, "One per order line"), ("product_external_id", True, ""),
            ("supplier_external_id", False, ""), ("location_external_id", False, ""), ("quantity", True, ""),
            ("unit_cost", False, "Per base unit"), ("currency", False, "ISO 4217"), ("order_date", True, "YYYY-MM-DD"),
            ("expected_date", True, "YYYY-MM-DD"), ("status", False, "OPEN, RECEIVED or CANCELLED"), UPDATED,
        ),
    )

    @classmethod
    def available(cls) -> bool:
        return root_directory() is not None

    @classmethod
    def unavailable_reason(cls) -> str:
        return "" if cls.available() else "Not enabled on this server (INTEGRATIONS_CSV_ROOT is not set)."

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._cache: Dict[str, Tuple[list, Optional[str]]] = {}

    def _folder(self) -> Path:
        return resolve_folder(self.company_id, self.options.get("folder"))

    def test_connection(self) -> TestResult:
        folder = self._folder()

        if not folder.is_dir():
            raise ConnectorError("The folder does not exist.")

        found = sorted(name for name in FILES.values() if (folder / name).is_file())
        return TestResult(
            ok=bool(found),
            message=f"{len(found)} of {len(FILES)} files found." if found else "The folder has none of the expected files.",
            details={"files": found},
        )

    # -- reading ---------------------------------------------------

    def _records(self, entity: str, since: Optional[str]) -> Tuple[list, Optional[str]]:
        if entity not in self._cache:
            rows = _read_rows(_file(self._folder(), entity))
            self._cache[entity] = getattr(self, f"_parse_{entity}")(rows, _timestamp(since))

        return self._cache[entity]

    def _page(self, entity: str, since: Optional[str], page: Optional[str]) -> Page:
        records, watermark = self._records(entity, since)

        try:
            offset = int(page) if page else 0
        except ValueError:
            raise ConnectorError("Invalid page token.") from None

        chunk = records[offset:offset + self.page_size]
        more = offset + self.page_size < len(records)
        return Page(records=chunk, next_page=str(offset + self.page_size) if more else None, watermark=watermark)

    def _convert(self, entity: str, rows: List[Dict[str, str]], since: Optional[datetime], build) -> Tuple[list, Optional[str]]:
        out, newest = [], None

        for raw in rows:
            values = self.map_row(entity, raw)
            stamp = _timestamp(values.get("updated_at"))

            if stamp is not None and (newest is None or stamp > newest):
                newest = stamp

            if since is not None and stamp is not None and stamp <= since:
                continue

            try:
                out.append(build(values))
            except _Bad as exc:
                out.append(BadRecord(values.get("external_id") or values.get("product_external_id"), str(exc)))

        return out, newest.isoformat() if newest is not None else None

    def _parse_locations(self, rows, since):
        def build(v):
            _required(v, "external_id", "code", "name")
            return ExternalLocation(
                v["external_id"], v["code"], v["name"], type=v["type"], country=v["country"], city=v["city"],
                timezone=v["timezone"], is_active=_bool(v["is_active"], "is_active"),
            )

        return self._convert("locations", rows, since, build)

    def _parse_suppliers(self, rows, since):
        def build(v):
            _required(v, "external_id", "name")
            return ExternalSupplier(
                v["external_id"], v["name"], location=v["location"],
                lead_time=_float(v["lead_time"], "lead_time"), reliability=_float(v["reliability"], "reliability"),
            )

        return self._convert("suppliers", rows, since, build)

    def _parse_products(self, rows, since):
        def build(v):
            _required(v, "external_id", "product_code", "name")
            return ExternalProduct(
                v["external_id"], v["product_code"], v["name"], base_uom=v["base_uom"],
                price=_decimal(v["price"], "price"), price_currency=v["price_currency"],
                unit_cost=_decimal(v["unit_cost"], "unit_cost"), cost_currency=v["cost_currency"],
                supplier_external_id=v["supplier_external_id"], product_type=v["product_type"],
            )

        return self._convert("products", rows, since, build)

    def _parse_inventory(self, rows, since):
        def build(v):
            _required(v, "product_external_id", "location_external_id")
            return ExternalInventory(
                v["product_external_id"], v["location_external_id"], _decimal(v["on_hand"], "on_hand", required=True),
                lot_code=v["lot_code"],
            )

        return self._convert("inventory", rows, since, build)

    def _parse_purchase_orders(self, rows, since):
        def build(v):
            _required(v, "external_id", "product_external_id")
            return ExternalPurchaseOrder(
                v["external_id"], v["product_external_id"], _decimal(v["quantity"], "quantity", required=True),
                _date(v["order_date"], "order_date", required=True), _date(v["expected_date"], "expected_date", required=True),
                supplier_external_id=v["supplier_external_id"], location_external_id=v["location_external_id"],
                unit_cost=_decimal(v["unit_cost"], "unit_cost"), currency=v["currency"],
                status=(v["status"] or "OPEN").upper(),
            )

        return self._convert("purchase_orders", rows, since, build)

    def _parse_demand(self, rows, since):
        """
        Order lines added up per product, location and day. ALL lines are
        summed (so a day is complete); a day is emitted when any of its
        lines is newer than `since`.
        """

        totals: "OrderedDict[tuple, list]" = OrderedDict()
        out, newest = [], None

        for raw in rows:
            v = self.map_row("demand", raw)
            stamp = _timestamp(v.get("updated_at"))

            if stamp is not None and (newest is None or stamp > newest):
                newest = stamp

            try:
                _required(v, "product_external_id")
                key = (v["product_external_id"], v["location_external_id"], _date(v["date"], "date", required=True))
                quantity = _decimal(v["quantity"], "quantity", required=True)
            except _Bad as exc:
                out.append(BadRecord(v.get("product_external_id"), str(exc)))
                continue

            entry = totals.setdefault(key, [Decimal(0), False])
            entry[0] += quantity
            entry[1] = entry[1] or since is None or stamp is None or stamp > since

        for (product, location, day), (quantity, changed) in totals.items():
            if changed:
                out.append(ExternalDemand(product, day, quantity, location_external_id=location))

        return out, newest.isoformat() if newest is not None else None


def _page_method(entity: str):
    def method(self, since: Optional[str], page: Optional[str]) -> Page:
        return self._page(entity, since, page)

    method.__name__ = f"sync_{entity}"
    return method


for _entity in FILES:
    setattr(CsvConnector, f"sync_{_entity}", _page_method(_entity))
