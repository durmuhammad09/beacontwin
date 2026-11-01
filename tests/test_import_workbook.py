"""
3.12: the onboarding Excel workbook (core/import_workbook.py) and scripts/import_workbook.py, which sends a filled-in
copy through the normal bulk endpoints of the signed-in user's company.
"""

from datetime import date, datetime

import pytest
from openpyxl import load_workbook

from core import import_workbook as iw
from scripts import import_workbook as cli
from tests.conftest import PASSWORD, auth_header, register


@pytest.fixture
def template(tmp_path):
    return iw.build_template(tmp_path / "template.xlsx")


def fill(path, sheet, rows, start=iw.FIRST_DATA_ROW, clear=True):
    wb = load_workbook(path)
    ws = wb[sheet]
    if clear:
        ws.delete_rows(iw.FIRST_DATA_ROW, ws.max_row)
    for r, values in enumerate(rows, start=start):
        for c, value in enumerate(values, start=1):
            ws.cell(row=r, column=c, value=value)
    wb.save(path)


class ClientSession:
    """requests-like adapter over the TestClient, so the command talks to the app in-process."""

    def __init__(self, client):
        self.client = client

    def post(self, url, json=None, headers=None, timeout=None):
        return self.client.post(url.replace("https://testserver", ""), json=json, headers=headers)

    def put(self, url, json=None, headers=None, timeout=None):
        return self.client.put(url.replace("https://testserver", ""), json=json, headers=headers)


def test_template_has_instructions_and_one_sheet_per_import(template):
    wb = load_workbook(template)
    assert wb.sheetnames == ["Instructions", *[s.name for s in iw.SHEETS]]

    products = wb["Products"]
    headers = [c.value for c in products[iw.HEADER_ROW]]
    assert headers[:3] == ["Product Code", "Product Name", "Selling Price"]
    assert products.cell(row=iw.HINT_ROW, column=1).value.startswith("Required")


def test_the_examples_read_back_as_valid_request_bodies(template):
    results = iw.read_workbook(template)
    assert iw.blocking_errors(results) == []
    by_name = {r.sheet.name: r for r in results}

    product = by_name["Products"].body["items"][1]
    assert product == {
        "product_code": "SKU-002", "name": "Paracetamol 500mg (box of 100)", "price": 220.0, "price_currency": "PKR",
        "unit_cost": 150.0, "daily_demand": 60.0, "base_uom": "BX", "supplier_name": "Karachi Components",
        "product_type": "RESALE", "track_lots": True, "shelf_life_days": 730, "category": "Tablets",
    }
    assert by_name["Suppliers"].body["items"][0]["reliability"] == pytest.approx(0.97)
    assert by_name["Stock"].body["items"][1]["expiry_date"] == "2027-06-30"
    assert by_name["Sales History"].body == {
        "items": [
            {"date": "2026-10-01", "product_code": "SKU-001", "location_code": "KHI-WH", "quantity": 118.0},
            {"date": "2026-10-02", "product_code": "SKU-001", "location_code": "KHI-WH", "quantity": 131.0},
        ],
        "update_daily_demand": True,
    }


def test_values_are_read_the_way_people_type_them(template):
    fill(template, "Suppliers", [
        ("Lahore Metals", "9", "86%", None, "pk"),
        ("Dubai Packaging", 6, 0.93, "Dubai", "AE"),
    ])
    fill(template, "Products", [(1001, "Bolt", "1,250", None, None, None, None, None, None, "Haan", None, None)])
    fill(template, "Sales History", [(datetime(2026, 9, 1, 0, 0), "1001", None, 5)])

    by_name = {r.sheet.name: r for r in iw.read_workbook(template)}
    lahore, dubai = by_name["Suppliers"].body["items"]
    assert (lahore["lead_time"], lahore["reliability"], lahore["country"]) == (9.0, pytest.approx(0.86), "PK")
    assert dubai["reliability"] == pytest.approx(0.93)

    product = by_name["Products"].body["items"][0]
    assert (product["product_code"], product["price"], product["track_lots"], product["daily_demand"]) == ("1001", 1250.0, True, 0)
    assert by_name["Sales History"].body["items"][0]["date"] == "2026-09-01"


def test_errors_name_the_sheet_row_and_column(template):
    fill(template, "Products", [
        ("SKU-9", None, 10),                       # no name
        ("SKU-10", "Thing", "ten"),                # price is not a number
        ("SKU-11", "Thing", 5, None, None, None, None, None, None, "maybe"),
    ])
    fill(template, "Stock", [("SKU-9", "KHI-WH", 5, None, None, "B1", "31/12/2026")])

    errors = iw.blocking_errors(iw.read_workbook(template))
    assert 'Products row 3: "Product Name" is required.' in errors
    assert any(e.startswith('Products row 4: "Selling Price" is not a number') for e in errors)
    assert any(e.startswith('Products row 5: "Track Batches" must be yes or no') for e in errors)
    assert any(e.startswith('Stock row 3: "Expiry Date" must be a date') for e in errors)


def test_missing_required_column_and_unknown_columns(template):
    wb = load_workbook(template)
    ws = wb["Suppliers"]
    ws.cell(row=iw.HEADER_ROW, column=2, value="Delivery Days")  # renamed: Lead Time (days) is now missing
    wb.save(template)

    results = iw.read_workbook(template)
    errors = iw.blocking_errors(results)
    assert 'Suppliers: the required column "Lead Time (days)" is missing from row 1.' in errors
    warnings = [e for r in results for e in r.errors if e.endswith("(ignored).")]
    assert warnings == ["Suppliers: unknown column(s) 'delivery days' (ignored)."]


def test_empty_sheets_are_skipped_and_other_files_refused(template, tmp_path):
    for sheet in ("Supplier Offers", "Sales History"):
        fill(template, sheet, [])
    by_name = {r.sheet.name: r for r in iw.read_workbook(template)}
    assert by_name["Supplier Offers"].body is None and by_name["Sales History"].rows == 0

    not_excel = tmp_path / "data.xlsx"
    not_excel.write_text("Product Code,Name\n", encoding="utf-8")
    with pytest.raises(iw.WorkbookError, match="not an Excel"):
        iw.read_workbook(not_excel)


# ------------------------------------------------------------
# The command, against the app
# ------------------------------------------------------------

def test_check_only_reads_the_file(template, capsys):
    assert cli.main([str(template), "--check"]) == 0
    assert "The file looks good." in capsys.readouterr().out


def test_import_puts_everything_in_the_signed_in_company(template, client, monkeypatch, capsys):
    register(client, "Mehran Distributors", "owner@mehran.example.com")
    other = auth_header(register(client, "Other Co", "owner@other.example.com"))
    monkeypatch.setenv("IMPORT_PASSWORD", PASSWORD)

    code = cli.main([str(template), "--email", "owner@mehran.example.com", "--api", "https://testserver", "--base-currency", "pkr"],
                    session=ClientSession(client))
    out = capsys.readouterr().out
    assert code == 0, out
    assert "ok     base currency PKR" in out and "ok     Sales History" in out

    login = client.post("/auth/login", json={"email": "owner@mehran.example.com", "password": PASSWORD}).json()
    mine = {"Authorization": f"Bearer {login['access_token']}"}
    codes = sorted(p["product_code"] for p in client.get("/products", headers=mine).json())
    assert codes == ["SKU-001", "SKU-002"]
    assert client.get("/settings", headers=mine).json()["base_currency"] == "PKR"
    assert client.get("/settings", headers=other).json()["base_currency"] == "USD"
    assert {loc["code"] for loc in client.get("/locations", headers=mine).json()} >= {"KHI-WH", "LHR-DC"}

    # Nothing reached the other company.
    assert client.get("/products", headers=other).json() == []

    # Running it again updates instead of duplicating.
    assert cli.main([str(template), "--email", "owner@mehran.example.com", "--api", "https://testserver"],
                    session=ClientSession(client)) == 0
    assert len(client.get("/products", headers=mine).json()) == 2


def test_import_stops_on_bad_rows_before_signing_in(template, monkeypatch, capsys):
    fill(template, "Products", [("SKU-9", None, 10)])

    class NoNetwork:
        def post(self, *a, **k):  # pragma: no cover - must not be called
            raise AssertionError("no request may be sent")

    assert cli.main([str(template), "--email", "a@b.example.com"], session=NoNetwork()) == 1
    assert "Nothing imported" in capsys.readouterr().out


def test_credentials_only_over_https_or_to_this_machine(template, monkeypatch, capsys):
    monkeypatch.setenv("IMPORT_PASSWORD", PASSWORD)
    assert cli.main([str(template), "--email", "a@b.example.com", "--api", "http://203.0.113.5:8000"]) == 1
    assert "Refusing to send credentials" in capsys.readouterr().out


def test_template_dates_are_dates(template):
    ws = load_workbook(template)["Sales History"]
    assert isinstance(ws.cell(row=iw.FIRST_DATA_ROW, column=1).value, (date, datetime))


@pytest.mark.parametrize("typed, code", [("box", "BX"), ("Case", "CS"), ("pcs", "EA"), ("Dozen", "DZ"), ("KG", "KG"), ("ltr.", "L")])
def test_unit_words_become_unit_codes(typed, code):
    unit = next(c for c in iw.SHEET_BY_NAME["products"].columns if c.field == "base_uom")
    assert iw._convert(unit, typed) == code


def test_api_errors_are_listed_by_row():
    body = {"detail": "Invalid request data.", "errors": [{"field": "Row 2: price", "message": "must be positive"}]}
    assert cli.problem_lines(body) == ["Row 2: price: must be positive"]
    assert cli.problem_lines({"detail": "Not allowed"}) == ["Not allowed"]
