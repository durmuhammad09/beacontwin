"""
The onboarding Excel workbook (3.12): one template a new customer fills in (suppliers, locations, products, supplier
offers, stock and sales history), and the reader that turns a filled-in copy into the request bodies of the normal
bulk endpoints. scripts/make_import_template.py writes the template; scripts/import_workbook.py sends a filled-in copy
through the API, so validation and tenant isolation apply exactly as for any other import.

Layout of every data sheet: row 1 the column headers, row 2 a grey hint per column (never imported), data from row 3.
Columns are matched by header text, case-insensitively, so a customer may reorder them or delete optional ones.
Rows that are completely empty are skipped.
"""

from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation


HEADER_ROW = 1
HINT_ROW = 2
FIRST_DATA_ROW = 3
MAX_ROWS = 200_000  # the largest bulk endpoint (demand history) takes 200,000 items

YES = {"yes", "y", "true", "1", "haan", "ha"}
# Unit words people type, mapped to the app's unit codes (core/uom.py); other values are sent as typed and checked by the API.
UNIT_WORDS = {
    "BOX": "BX", "BOXES": "BX", "CASE": "CS", "CASES": "CS", "CARTON": "CT", "CTN": "CT", "PACK": "PK", "PACKET": "PK",
    "PCS": "EA", "PC": "EA", "PIECE": "EA", "PIECES": "EA", "NOS": "EA", "UNIT": "EA", "EACH": "EA", "DOZEN": "DZ",
    "BAG": "BG", "BOTTLE": "BT", "ROLL": "RL", "PAIR": "PR", "LITRE": "L", "LITER": "L", "LTR": "L", "KGS": "KG",
    "GRAM": "G", "METER": "M", "METRE": "M", "TON": "T", "TONNE": "T",
}
NO = {"no", "n", "false", "0", "nahi", "nahin"}


class WorkbookError(ValueError):
    """The file is not a workbook this reader understands (no rows were checked)."""


@dataclass(frozen=True)
class Column:
    header: str
    field: str
    kind: str  # text, upper, unit, number, integer, percent, yesno, date
    hint: str
    required: bool = False
    choices: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Sheet:
    name: str
    endpoint: str
    purpose: str
    columns: Tuple[Column, ...]
    extra: Dict[str, object] = dc_field(default_factory=dict)  # fixed fields of the request body
    example: Tuple[Tuple[object, ...], ...] = ()


LOCATION_TYPES = ("WAREHOUSE", "DC", "STORE", "FACTORY")
PRODUCT_TYPES = ("RESALE", "FINISHED", "COMPONENT", "RAW")

# In the order they must be imported: offers need products and suppliers; stock and sales need locations.
SHEETS: Tuple[Sheet, ...] = (
    Sheet(
        "Locations", "/locations/bulk", "Your warehouses, branches, shops and factories.",
        (
            Column("Location Code", "code", "upper", "Required. Short code, e.g. KHI-WH", required=True),
            Column("Location Name", "name", "text", "Required. e.g. Karachi Warehouse", required=True),
            Column("Type", "type", "upper", "WAREHOUSE, DC, STORE or FACTORY", choices=LOCATION_TYPES),
            Column("City", "city", "text", "e.g. Karachi"),
            Column("Country", "country", "upper", "2 letters, e.g. PK"),
        ),
        {"update_existing": True},
        (("KHI-WH", "Karachi Warehouse", "WAREHOUSE", "Karachi", "PK"),
         ("LHR-DC", "Lahore Distribution Centre", "DC", "Lahore", "PK")),
    ),
    Sheet(
        "Suppliers", "/suppliers/bulk", "The companies you buy from.",
        (
            Column("Supplier Name", "name", "text", "Required. e.g. Karachi Components", required=True),
            Column("Lead Time (days)", "lead_time", "number", "Required. Days from order to delivery", required=True),
            Column("On-time Delivery %", "reliability", "percent", "Required. e.g. 95 (or 0.95)", required=True),
            Column("City", "city", "text", "e.g. Karachi"),
            Column("Country", "country", "upper", "2 letters, e.g. PK, CN, AE"),
        ),
        {"update_existing": True},
        (("Karachi Components", 4, 97, "Karachi", "PK"), ("Shenzhen Electronics", 21, 91, "Shenzhen", "CN")),
    ),
    Sheet(
        "Products", "/products/bulk", "Everything you stock or sell.",
        (
            Column("Product Code", "product_code", "text", "Required. Your item code / SKU", required=True),
            Column("Product Name", "name", "text", "Required", required=True),
            Column("Selling Price", "price", "number", "Required. Per unit", required=True),
            Column("Currency", "price_currency", "upper", "e.g. PKR (blank: your base currency)"),
            Column("Unit Cost", "unit_cost", "number", "Your cost per unit (optional)"),
            Column("Average Daily Sales", "daily_demand", "number",
                   "Units a day. Blank: 0, or worked out from Sales History"),
            Column("Unit", "base_uom", "unit", "e.g. EA (piece), KG, BOX, CASE, DOZEN (blank: EA)"),
            Column("Main Supplier", "supplier_name", "text", "Exactly as on the Suppliers sheet"),
            Column("Product Type", "product_type", "upper", "RESALE, FINISHED, COMPONENT or RAW", choices=PRODUCT_TYPES),
            Column("Track Batches", "track_lots", "yesno", "yes for batch / expiry tracking", choices=("yes", "no")),
            Column("Shelf Life (days)", "shelf_life_days", "integer", "For batch-tracked products"),
            Column("Category", "category", "text", "e.g. Beverages, Tablets, Yarn"),
        ),
        {"update_existing": True},
        (("SKU-001", "Mineral Water 1.5L (case of 6)", 540, "PKR", 410, 120, "CASE", "Karachi Components",
          "RESALE", "no", None, "Beverages"),
         ("SKU-002", "Paracetamol 500mg (box of 100)", 220, "PKR", 150, 60, "BOX", "Karachi Components",
          "RESALE", "yes", 730, "Tablets")),
    ),
    Sheet(
        "Supplier Offers", "/supplier-products/bulk", "Who sells you which product, at what price (optional).",
        (
            Column("Product Code", "product_code", "text", "Required. As on the Products sheet", required=True),
            Column("Supplier Name", "supplier_name", "text", "Required. As on the Suppliers sheet", required=True),
            Column("Unit Cost", "unit_cost", "number", "Price per unit from this supplier"),
            Column("Currency", "currency", "upper", "e.g. PKR, USD, CNY"),
            Column("Lead Time (days)", "lead_time_days", "number", "If different from the supplier's usual"),
            Column("Minimum Order", "moq", "number", "MOQ in units"),
            Column("Order Multiple", "order_multiple", "number", "e.g. 12 when sold in dozens"),
            Column("Preferred", "is_preferred", "yesno", "yes for your usual supplier", choices=("yes", "no")),
            Column("Supplier's Code", "supplier_sku", "text", "The supplier's own item code"),
        ),
        {"update_existing": True},
        (("SKU-001", "Karachi Components", 410, "PKR", 4, 50, 10, "yes", "KC-W15"),),
    ),
    Sheet(
        "Stock", "/inventory-levels/bulk", "How much you have today, per product and location.",
        (
            Column("Product Code", "product_code", "text", "Required", required=True),
            Column("Location Code", "location_code", "upper", "Required. As on the Locations sheet", required=True),
            Column("On Hand", "on_hand", "number", "Required. Units in stock now", required=True),
            Column("Reserved", "reserved", "number", "Promised to customers, not yet shipped"),
            Column("Minimum Stock", "safety_stock_override", "number", "Leave blank to let BeaconTwin calculate it"),
            Column("Batch / Lot", "lot_code", "text", "Batch-tracked products: one row per batch"),
            Column("Expiry Date", "expiry_date", "date", "Batch-tracked products: YYYY-MM-DD"),
        ),
        {"reason_code": "CORRECTION", "note": "Opening stock from the onboarding workbook"},
        (("SKU-001", "KHI-WH", 950, 40, None, None, None),
         ("SKU-002", "KHI-WH", 300, 0, None, "B2611", date(2027, 6, 30))),
    ),
    Sheet(
        "Sales History", "/demand-history/bulk", "Units sold (or used) per day: the more history, the better the forecast.",
        (
            Column("Date", "date", "date", "Required. One row per product, location and day", required=True),
            Column("Product Code", "product_code", "text", "Required", required=True),
            Column("Location Code", "location_code", "upper", "Blank: your main location"),
            Column("Quantity", "quantity", "number", "Required. Units sold that day", required=True),
        ),
        {"update_daily_demand": True},
        ((date(2026, 10, 1), "SKU-001", "KHI-WH", 118), (date(2026, 10, 2), "SKU-001", "KHI-WH", 131)),
    ),
)

SHEET_BY_NAME = {s.name.lower(): s for s in SHEETS}


# ============================================================
# TEMPLATE
# ============================================================

BLUE = "2457F5"
HEADER_FILL = PatternFill("solid", fgColor=BLUE)
HINT_FILL = PatternFill("solid", fgColor="EEF2F8")

INSTRUCTIONS = [
    ("BeaconTwin data template", "title"),
    ("Fill in the sheets you have data for and send the file back to us; we import it for you.", None),
    ("", None),
    ("How to fill it in", "heading"),
    ("1. Row 1 has the column names: do not rename them. Row 2 (grey) explains each column: leave it as it is.", None),
    ("2. Start your data on row 3. One product, supplier or location per row.", None),
    ("3. Columns marked Required must be filled. You may delete optional columns you do not use.", None),
    ("4. Use the same codes everywhere: a Product Code on the Stock sheet must exist on the Products sheet.", None),
    ("5. Dates as YYYY-MM-DD (for example 2026-10-31), or normal Excel dates.", None),
    ("6. Delete the example rows (Pakistani sample data) before you add your own.", None),
    ("", None),
    ("Which sheets do I need?", "heading"),
    ("Start with: Locations, Suppliers, Products and Stock. That is enough to see your stock risk on day one.", None),
    ("Add Sales History (ideally 6-12 months, one row per product per day) for forecasts and reorder suggestions.", None),
    ("Supplier Offers is optional: add it when a product has more than one supplier or a minimum order.", None),
    ("", None),
    ("Sheets", "heading"),
]


def build_template(path: Path, with_examples: bool = True) -> Path:
    """Write the onboarding workbook (an Instructions sheet, then one sheet per import)."""

    wb = Workbook()
    info = wb.active
    info.title = "Instructions"
    info.column_dimensions["A"].width = 120

    rows = list(INSTRUCTIONS) + [(f"{s.name}: {s.purpose}", None) for s in SHEETS]

    for n, (text, style) in enumerate(rows, start=1):
        cell = info.cell(row=n, column=1, value=text)
        if style == "title":
            cell.font = Font(bold=True, size=16, color=BLUE)
        elif style == "heading":
            cell.font = Font(bold=True, size=12)

    for sheet in SHEETS:
        ws = wb.create_sheet(sheet.name)
        ws.freeze_panes = ws.cell(row=FIRST_DATA_ROW, column=1)

        for col, column in enumerate(sheet.columns, start=1):
            header = ws.cell(row=HEADER_ROW, column=col, value=column.header)
            header.font = Font(bold=True, color="FFFFFF")
            header.fill = HEADER_FILL
            header.comment = Comment(f"{'Required. ' if column.required else ''}{column.hint}", "BeaconTwin")

            hint = ws.cell(row=HINT_ROW, column=col, value=column.hint)
            hint.font = Font(italic=True, size=9, color="475569")
            hint.fill = HINT_FILL
            hint.alignment = Alignment(wrap_text=True, vertical="top")

            letter = header.column_letter
            ws.column_dimensions[letter].width = max(16, min(34, len(column.header) + 6))

            if column.choices:
                dv = DataValidation(type="list", formula1='"' + ",".join(column.choices) + '"', allow_blank=True)
                dv.error, dv.errorTitle = f"Choose one of: {', '.join(column.choices)}", column.header
                ws.add_data_validation(dv)
                dv.add(f"{letter}{FIRST_DATA_ROW}:{letter}{FIRST_DATA_ROW + 50000}")

            if column.kind == "date":
                for row in range(FIRST_DATA_ROW, FIRST_DATA_ROW + 1000):
                    ws.cell(row=row, column=col).number_format = "yyyy-mm-dd"

        ws.row_dimensions[HINT_ROW].height = 42

        if with_examples:
            for r, values in enumerate(sheet.example, start=FIRST_DATA_ROW):
                for c, value in enumerate(values, start=1):
                    ws.cell(row=r, column=c, value=value)

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


# ============================================================
# READER
# ============================================================

def _text(value) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # a code typed as a number (1001) arrives as 1001.0
    return str(value).strip()


def _number(value) -> Decimal:
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return Decimal(str(value))
    try:
        return Decimal(_text(value).replace(",", ""))
    except InvalidOperation:
        raise ValueError("is not a number") from None


def _convert(column: Column, value):
    if column.kind == "text":
        return _text(value)
    if column.kind == "upper":
        return _text(value).upper()
    if column.kind == "unit":
        word = _text(value).upper().rstrip(".")
        return UNIT_WORDS.get(word, word)
    if column.kind == "number":
        return float(_number(value))
    if column.kind == "integer":
        number = _number(value)
        if number != number.to_integral_value():
            raise ValueError("must be a whole number")
        return int(number)
    if column.kind == "percent":
        number = float(_number(_text(value).rstrip("%")))
        number = number / 100 if number > 1 else number
        if not 0 <= number <= 1:
            raise ValueError("must be between 0 and 100%")
        return number
    if column.kind == "yesno":
        word = _text(value).lower()
        if word in YES:
            return True
        if word in NO:
            return False
        raise ValueError("must be yes or no")
    if column.kind == "date":
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        try:
            return date.fromisoformat(_text(value)[:10]).isoformat()
        except ValueError:
            raise ValueError("must be a date (YYYY-MM-DD)") from None
    raise AssertionError(column.kind)  # pragma: no cover


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


@dataclass
class SheetResult:
    sheet: Sheet
    body: Optional[dict]  # None when the sheet has no data rows
    rows: int
    errors: List[str]


def read_sheet(ws, sheet: Sheet) -> SheetResult:
    headers = [(_text(c.value).lower() if not _blank(c.value) else "") for c in ws[HEADER_ROW]]
    by_header = {column.header.lower(): column for column in sheet.columns}
    positions: List[Tuple[int, Column]] = [(i, by_header[h]) for i, h in enumerate(headers) if h in by_header]
    errors: List[str] = []
    found = {column.field for _, column in positions}

    for column in sheet.columns:
        if column.required and column.field not in found:
            errors.append(f"{sheet.name}: the required column \"{column.header}\" is missing from row 1.")

    unknown = [h for h in headers if h and h not in by_header]
    if unknown:
        errors.append(f"{sheet.name}: unknown column(s) {', '.join(repr(h) for h in unknown)} (ignored).")

    if any(e.endswith("missing from row 1.") for e in errors):
        return SheetResult(sheet, None, 0, errors)

    items = []
    for r, row in enumerate(ws.iter_rows(min_row=FIRST_DATA_ROW, values_only=True), start=FIRST_DATA_ROW):
        if all(_blank(v) for v in row):
            continue

        if len(items) >= MAX_ROWS:
            errors.append(f"{sheet.name}: more than {MAX_ROWS:,} rows; split the file.")
            break

        item = {}
        for i, column in positions:
            value = row[i] if i < len(row) else None

            if _blank(value):
                if column.required:
                    errors.append(f"{sheet.name} row {r}: \"{column.header}\" is required.")
                continue

            try:
                item[column.field] = _convert(column, value)
            except ValueError as exc:
                errors.append(f"{sheet.name} row {r}: \"{column.header}\" {exc} ({_text(value)[:40]!r}).")

        if sheet.name == "Products":
            item.setdefault("daily_demand", 0)
        items.append(item)

    body = {"items": items, **sheet.extra} if items else None
    return SheetResult(sheet, body, len(items), errors)


def read_workbook(path: Path) -> List[SheetResult]:
    """Every known sheet of a filled-in workbook, in import order. Unknown sheets (and Instructions) are ignored."""

    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises several types for a non-xlsx file
        raise WorkbookError(f"{Path(path).name} is not an Excel .xlsx workbook ({type(exc).__name__}).") from None

    present = {ws.title.strip().lower(): ws for ws in wb.worksheets}
    results = [read_sheet(present[s.name.lower()], s) for s in SHEETS if s.name.lower() in present]
    wb.close()

    if not results:
        raise WorkbookError("No BeaconTwin sheets found (expected names such as Products, Stock, Sales History).")

    return results


def blocking_errors(results: List[SheetResult]) -> List[str]:
    """Errors that stop the import (unknown columns are only warnings)."""

    return [e for r in results for e in r.errors if not e.endswith("(ignored).")]

