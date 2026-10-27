"""
Saved-scenario exports (3.10): a PDF summary (core/simple_pdf.py) and an Excel workbook (openpyxl: Summary,
Parameters, Products). Text cells that start with = + - @ (or a tab / carriage return) are neutralised with a leading
apostrophe so a product name cannot become a formula when the file is opened in Excel.
"""

import io
from datetime import datetime
from decimal import Decimal
from typing import List, Optional

from core.simple_pdf import PAGE_HEIGHT, PAGE_WIDTH, SimplePdf
from database.models import Scenario
from database.session import utcnow


MARGIN = 40
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")

SUMMARY_ROWS = (
    ("Products simulated", "products_simulated", "int"),
    ("Products with a stockout", "products_with_stockout", "int"),
    ("Stockout probability (average)", "stockout_probability_avg", "ratio"),
    ("Stockout probability (worst product)", "stockout_probability_max", "ratio"),
    ("Lost sales (units)", "lost_units", "units"),
    ("Lost sales (value)", "lost_value", "money"),
    ("Inventory value (average)", "inventory_value_avg", "money"),
    ("Inventory value (end of horizon)", "inventory_value_end", "money"),
    ("Cost: purchasing", "cost_purchasing", "money"),
    ("Cost: holding", "cost_holding", "money"),
    ("Cost: waste", "cost_waste", "money"),
    ("Cost: total", "cost_total", "money"),
    ("Emissions (tCO2e, estimate)", "emissions_tco2e", "tco2e"),
)


def safe_cell(value):
    """Text that Excel could read as a formula gets a leading apostrophe; other values pass through."""

    if isinstance(value, str) and value.startswith(FORMULA_STARTS):
        return "'" + value

    return value


def _show(value, unit: str, currency: str) -> str:
    if value is None:
        return "n/a"

    if unit == "ratio":
        return f"{float(value) * 100:.1f}%"

    if unit == "money":
        return f"{currency} {Decimal(str(value)):,.2f}"

    if unit == "tco2e":
        return f"{Decimal(str(value)):,.2f}"

    return f"{float(value):,.0f}"


def _require_results(scenario: Scenario) -> dict:
    if scenario.status != "SUCCEEDED" or not scenario.results:
        raise ValueError("Only a finished scenario can be exported.")

    return scenario.results


def _scope_text(scenario: Scenario) -> str:
    ids = {"PRODUCT": scenario.product_id, "LOCATION": scenario.location_id, "SUPPLIER": scenario.supplier_id}
    return scenario.scope.title() + (f" #{ids[scenario.scope]}" if ids.get(scenario.scope) else "")


def pdf_bytes(scenario: Scenario, company_name: str, generated: Optional[datetime] = None) -> bytes:
    results = _require_results(scenario)
    metrics, currency = results["metrics"], results["metrics"]["base_currency"]
    generated = generated or utcnow()
    width = PAGE_WIDTH - 2 * MARGIN
    pdf = SimplePdf(title=f"Scenario - {scenario.name}")
    y = 40
    pdf.text(MARGIN, y, "Scenario report", size=20, bold=True)
    y += 28
    pdf.text(MARGIN, y, company_name, size=11, bold=True, gray=0.25)
    pdf.text(PAGE_WIDTH - MARGIN - 150, y + 2, f"Generated {generated:%Y-%m-%d} (UTC)", size=8, gray=0.4)
    y += 18
    pdf.rule(MARGIN, y, PAGE_WIDTH - MARGIN)
    y += 10
    pdf.text(MARGIN, y, scenario.name, size=14, bold=True)
    y += 20
    engine = results["engine"]
    detail = (
        f"{scenario.kind.title()} - {engine['scenario'].replace('_', ' ')}"
        + (f" for {engine['disruption_days']} days" if engine["disruption_days"] else "")
        + f" - scope: {_scope_text(scenario)} - horizon {engine['horizon_days']} days - "
        f"{engine['monte_carlo_runs']} Monte Carlo runs - amounts in {currency}"
    )
    y = pdf.paragraph(MARGIN, y, detail, width, size=8.5, gray=0.25) + 4

    if scenario.description:
        y = pdf.paragraph(MARGIN, y, scenario.description, width, size=8.5, gray=0.25) + 4

    y += 6
    pdf.text(MARGIN, y, "Results", size=11, bold=True)
    y += 18

    for label, key, unit in SUMMARY_ROWS:
        pdf.text(MARGIN + 6, y, label, size=9)
        pdf.text(MARGIN + 260, y, _show(metrics.get(key), unit, currency), size=9, bold=True)
        y += 14

    y += 8

    for note in results.get("notes", []):
        y = pdf.paragraph(MARGIN, y, "Note: " + note, width, size=8, gray=0.35) + 2

    y += 10
    pdf.text(MARGIN, y, "Most exposed products", size=11, bold=True)
    y += 18
    columns = (MARGIN + 6, MARGIN + 200, MARGIN + 290, MARGIN + 370, MARGIN + 450)

    def header(top):
        for x, title in zip(columns, ("Product", "Stockout prob.", "Lost units", "Lost value", "Cost"), strict=True):
            pdf.text(x, top, title, size=8, bold=True, gray=0.3)

        pdf.rule(MARGIN, top + 11, PAGE_WIDTH - MARGIN)
        return top + 16

    y = header(y)

    for row in results["products"][:40]:
        if y > PAGE_HEIGHT - 60:
            pdf.new_page()
            y = header(MARGIN)

        cells = (
            f"{row['product_code']} {row['product_name']}"[:34], _show(row["stockout_probability"], "ratio", currency),
            _show(row["lost_units"], "units", currency), _show(row["lost_value"], "money", currency),
            _show(row["cost_total"], "money", currency),
        )

        for x, cell in zip(columns, cells, strict=True):
            pdf.text(x, y, cell, size=8)

        y += 12

    if results["products_total"] > 40:
        pdf.text(MARGIN, y + 4, f"Showing 40 of {results['products_total']} products; the Excel export lists more.", size=7.5, gray=0.4)

    pdf.text(MARGIN, PAGE_HEIGHT - 32, "Supply Chain Digital Twin - saved scenario. Figures are model estimates.", size=7, gray=0.5)
    return pdf.render()


def xlsx_bytes(scenario: Scenario, company_name: str) -> bytes:
    from openpyxl import Workbook

    results = _require_results(scenario)
    metrics, currency = results["metrics"], results["metrics"]["base_currency"]
    book = Workbook()
    summary = book.active
    summary.title = "Summary"
    summary.append([safe_cell("Scenario"), safe_cell(scenario.name)])
    summary.append(["Company", safe_cell(company_name)])
    summary.append(["Kind", scenario.kind])
    summary.append(["Scope", _scope_text(scenario)])
    summary.append(["Status", scenario.status])
    summary.append(["Base currency", currency])
    summary.append(["Finished (UTC)", scenario.finished_at.strftime("%Y-%m-%d %H:%M") if scenario.finished_at else ""])
    summary.append([])
    summary.append(["Metric", "Value"])

    for label, key, _unit in SUMMARY_ROWS:
        value = metrics.get(key)
        summary.append([label, float(Decimal(str(value))) if value is not None else None])

    summary.append([])

    for note in results.get("notes", []):
        summary.append([safe_cell("Note: " + note)])

    parameters = book.create_sheet("Parameters")
    parameters.append(["Parameter", "Value"])

    for key, value in {**results["engine"], **(scenario.parameters or {})}.items():
        parameters.append([safe_cell(str(key)), safe_cell(value if isinstance(value, (int, float)) else str(value))])

    products = book.create_sheet("Products")
    columns: List[str] = [
        "product_code", "product_name", "risk", "stockout_probability", "stockout_day", "fill_rate", "lost_units", "lost_value",
        "inventory_value_avg", "inventory_value_end", "purchasing", "holding", "waste_cost", "cost_total", "emissions_tco2e",
        "replenished_units",
    ]
    products.append(columns)
    numeric = {c for c in columns if c not in ("product_code", "product_name", "risk")}

    for row in results["products"]:
        products.append([
            (None if row.get(c) is None else float(Decimal(str(row[c])))) if c in numeric else safe_cell(row.get(c))
            for c in columns
        ])

    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()
