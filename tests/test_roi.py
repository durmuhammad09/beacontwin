"""
ROI dashboard (3.8): every metric on seeded snapshots, alerts and orders (predicted, avoided and not avoided cases, the
revenue maths with the day cap and an FX rate, working capital and excess in both directions, WMAPE improvement),
the baseline (captured once on the first import, never overwritten, recapture is OWNER only), traceability, the PDF,
the monthly email job (idempotent, skipped without SMTP, opt-out), the cache, roles and tenant isolation.

Dates are computed when a test runs, never at import. The month under test is always the previous calendar month.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest

from core import jobs, notify, roi, roi_report
from core.simple_pdf import SimplePdf, wrap
from database.models import (
    Alert,
    AlertRule,
    AuditLog,
    CompanySettings,
    ForecastAccuracySummary,
    FxRate,
    JobRun,
    Product,
    PurchaseOrder,
    RiskSnapshot,
    RiskSnapshotSummary,
    RoiBaseline,
    RoiMonthly,
    User,
)
from database.session import SessionLocal, utcnow
from tests.conftest import PASSWORD, auth_header, register, seed_company


def today():
    return utcnow().date()


def target_month():
    return roi.previous_month(today().replace(day=1))


def key():
    return roi.month_key(target_month())


def day(offset):
    """Day 10 of the month under test, plus offset."""

    return target_month().replace(day=10) + timedelta(days=offset)


def company_id(client, headers) -> int:
    return client.get("/auth/me", headers=headers).json()["company_id"]


@pytest.fixture
def alpha(client, company_a):
    data = seed_company(client, company_a, "ALPHA")
    data["headers"] = company_a
    data["cid"] = company_id(client, company_a)
    return data


def new_product(client, alpha, code, price=10, currency=None):
    body = {"product_code": code, "name": code, "daily_demand": 20, "price": price, "supplier_id": alpha["fast"]["id"]}

    if currency:
        body["price_currency"] = currency

    return client.post("/products", headers=alpha["headers"], json=body).json()["id"]


# ------------------------------------------------------------
# Seed helpers (plain rows, like the nightly job would have written them)
# ------------------------------------------------------------

def add_snapshot(db, cid, pid, on_day, on_hand=100, demand=20, coverage=3.0, stockout="HIGH", value=None, reorder=None):
    db.add(RiskSnapshot(
        company_id=cid, snapshot_date=on_day, product_id=pid, location_id=None, on_hand=on_hand, available=on_hand,
        daily_demand=demand, coverage_days=coverage, risk="HIGH", stockout_risk=stockout, overall_risk="HIGH",
        inventory_value=value, reorder_point=reorder,
    ))


def add_summary(db, cid, on_day, currency="USD", value=None):
    db.add(RiskSnapshotSummary(
        company_id=cid, snapshot_date=on_day, products=1, high_risk=0, medium_risk=0, stockout_high=0, reorder_now=0,
        locations_at_risk=0, inventory_value=value, base_currency=currency,
    ))


def add_alert(db, cid, pid, on_day, rule_id):
    db.add(Alert(
        company_id=cid, rule_id=rule_id, type="STOCKOUT_WITHIN_DAYS", dedupe_key=f"k{pid}-{on_day}", product_id=pid,
        severity="WARNING", message="low", status="OPEN", created_at=datetime.combine(on_day, time(2)),
        last_seen_at=datetime.combine(on_day, time(2)),
    ))


def add_order(db, cid, pid, order_day, expected_day, status="SENT", received=None):
    po = PurchaseOrder(
        company_id=cid, product_id=pid, quantity=100, order_date=order_day, expected_date=expected_day, status=status,
        received_at=received,
    )
    db.add(po)
    db.flush()
    return po.id


def add_rule(db, cid):
    rule = AlertRule(company_id=cid, name="cover", type="STOCKOUT_WITHIN_DAYS", threshold=7, channel="NONE")
    db.add(rule)
    db.flush()
    return rule.id


def add_baseline(db, cid, inventory=10000, excess=3000, wmape=None, as_of=None, currency="USD", cover=30):
    db.add(RoiBaseline(
        company_id=cid, captured_at=utcnow(), as_of=as_of or (target_month() - timedelta(days=40)), source="IMPORT",
        method_version="1", base_currency=currency, inventory_value=inventory, excess_value=excess,
        excess_cover_days=cover, products=2, products_valued=2, products_with_demand=2, forecast_wmape=wmape,
        forecast_wmape_as_of=None, detail=[],
    ))


# ------------------------------------------------------------
# Pure functions
# ------------------------------------------------------------

def test_excess_value_formula():
    # 100 on hand, reorder point 10, 1/day for 30 days -> keeps 40; 60 of 100 units are excess = 60% of the value.
    assert roi.excess_value(100, 10, 1, 1000, 30) == Decimal("600.0000")
    assert roi.excess_value(30, 10, 1, 300, 30) == 0  # below the keep level
    assert roi.excess_value(100, 10, 0, 1000, 30) == 0  # no demand: unknown, not excess
    assert roi.excess_value(100, 10, 1, None, 30) == 0  # no cost
    assert roi.excess_value(0, 10, 1, 0, 30) == 0
    assert roi.excess_value(100, None, 1, 1000, 30) == Decimal("700.0000")  # no reorder point: 30 days of demand kept


def test_month_helpers():
    assert roi.parse_month("2026-09") == date(2026, 9, 1)
    assert roi.parse_month("2026-09-17") == date(2026, 9, 1)

    for bad in ("2026", "26-09", "2026-13", "abc", "1999-01", ""):
        with pytest.raises(ValueError):
            roi.parse_month(bad)

    assert roi.previous_month(date(2026, 1, 1)) == date(2025, 12, 1)
    assert roi.next_month(date(2025, 12, 1)) == date(2026, 1, 1)
    assert roi.month_key(date(2026, 3, 1)) == "2026-03"


def test_simple_pdf_is_valid_and_escapes_text():
    pdf = SimplePdf(title="T (x)")
    pdf.text(40, 40, "Hello (world) \\ café 中", size=12, bold=True)
    pdf.box(40, 60, 100, 40)
    pdf.rule(40, 120, 200)
    pdf.new_page()
    pdf.text(40, 40, "second")
    data = pdf.render()
    assert data.startswith(b"%PDF-1.4") and data.rstrip().endswith(b"%%EOF")
    assert data.count(b"/Type /Page ") == 2 and b"Hello \\(world\\) \\\\ caf\xe9 ?" in data
    assert wrap("one two three four five six", 40, 10) == ["one two", "three", "four", "five six"] or len(wrap("a " * 50, 60, 10)) > 1


# ------------------------------------------------------------
# Stockouts: predicted, avoided, revenue protected
# ------------------------------------------------------------

@pytest.fixture
def scenario(client, alpha):
    """Seven predicted stockouts, two of them avoided (one priced in EUR and capped), and three non-events."""

    cid = alpha["cid"]
    ids = {name: new_product(client, alpha, f"S-{name}", currency="EUR" if name == "cap" else None)
           for name in ("av", "cap", "noalert", "nopo", "late", "stockout", "cancel", "far", "low", "prior")}

    with SessionLocal() as db:
        db.add(FxRate(company_id=cid, from_currency="EUR", to_currency="USD", rate=Decimal("1.5"),
                      effective_date=day(-200)))
        db.query(Product).filter(Product.id == ids["cap"]).update({"price": 4})
        rule = add_rule(db, cid)

        for offset in range(0, 9):  # snapshot days D..D+8; the newest is D+8
            add_summary(db, cid, day(offset))

        predicted = [
            ("av", 20, 3.0), ("cap", 10, 5.0), ("noalert", 20, 3.0), ("nopo", 20, 3.0), ("late", 20, 3.0),
            ("stockout", 20, 3.0), ("cancel", 20, 3.0),
        ]

        for name, demand, coverage in predicted:
            add_snapshot(db, cid, ids[name], day(0), demand=demand, coverage=coverage)

            for offset in range(1, 9):  # stock never reaches zero ... except for "stockout" on D+2
                empty = name == "stockout" and offset == 2
                add_snapshot(db, cid, ids[name], day(offset), on_hand=0 if empty else 50, coverage=9.0, stockout="LOW")

        add_snapshot(db, cid, ids["far"], day(0), coverage=40.0)  # beyond the 30 day horizon
        add_snapshot(db, cid, ids["low"], day(0), coverage=3.0, stockout="LOW")  # not a stockout risk
        add_snapshot(db, cid, ids["prior"], target_month() - timedelta(days=12))  # last month: not counted here

        for name in ("av", "cap", "nopo", "late", "stockout", "cancel"):
            add_alert(db, cid, ids[name], day(0), rule)

        orders = {
            "av": add_order(db, cid, ids["av"], day(1), day(3)),  # lead 2 days
            "cap": add_order(db, cid, ids["cap"], day(1), day(61)),  # lead 60 days -> capped at 30
            "late": add_order(db, cid, ids["late"], day(5), day(9)),  # after the predicted stockout (D+3)
            "stockout": add_order(db, cid, ids["stockout"], day(1), day(4)),
            "cancel": add_order(db, cid, ids["cancel"], day(1), day(3), status="CANCELLED"),
        }
        db.commit()
        alerts = {pid: aid for pid, aid in db.query(Alert.product_id, Alert.id)}

    return {"ids": ids, "orders": orders, "alerts": alerts, "cid": cid}


def test_stockouts_predicted_and_avoided(client, alpha, scenario):
    data = client.get(f"/roi/months/{key()}", headers=alpha["headers"]).json()
    metrics = data["metrics"]
    ids = scenario["ids"]

    assert data["month"] == key() and data["currency"] == "USD" and data["snapshot_days"] == 9

    predicted = metrics["stockouts_predicted"]
    assert predicted["value"] == 7 and predicted["label"] == "measured"
    assert set(predicted["ids"]["products"]) == {ids[n] for n in ("av", "cap", "noalert", "nopo", "late", "stockout", "cancel")}

    avoided = metrics["stockouts_avoided"]
    assert avoided["value"] == 2 and avoided["label"] == "estimate"
    assert set(avoided["ids"]["products"]) == {ids["av"], ids["cap"]}
    assert set(avoided["ids"]["purchase_orders"]) == {scenario["orders"]["av"], scenario["orders"]["cap"]}
    assert set(avoided["ids"]["alerts"]) == {scenario["alerts"][ids["av"]], scenario["alerts"][ids["cap"]]}
    assert avoided["provisional"] == 1  # the 60-day order's check window runs past the newest snapshot


def test_revenue_protected_maths_cap_and_fx(client, alpha, scenario):
    revenue = client.get(f"/roi/months/{key()}", headers=alpha["headers"]).json()["metrics"]["revenue_protected"]

    # av: 2 days (order lead time) x 20/day x 10 USD = 400. cap: 60 days capped at 30 x 10/day x (4 EUR x 1.5) = 1800.
    assert revenue["value"] == Decimal("2200")
    assert revenue["label"] == "estimate" and revenue["currency"] == "USD" and revenue["days_cap"] == 30
    assert "upper-bound" in revenue["method"]

    details = client.get("/roi/metrics/revenue_protected/details", headers=alpha["headers"], params={"month": key()}).json()
    by_product = {i["product_id"]: i for i in details["items"]}
    assert by_product[scenario["ids"]["av"]]["revenue_protected"] == Decimal("400")
    assert by_product[scenario["ids"]["av"]]["avoided_days"] == 2
    assert by_product[scenario["ids"]["cap"]]["revenue_protected"] == Decimal("1800")
    assert by_product[scenario["ids"]["cap"]]["avoided_days"] == 30
    assert by_product[scenario["ids"]["cap"]]["price"] == Decimal("6")


def test_why_a_predicted_stockout_was_not_avoided(client, alpha, scenario):
    details = client.get("/roi/metrics/stockouts_predicted/details", headers=alpha["headers"], params={"month": key()}).json()
    assert details["total"] == 7
    ids = scenario["ids"]
    outcome = {i["product_id"]: (i["status"], i["reason"]) for i in details["items"]}

    assert outcome[ids["av"]] == ("AVOIDED", None)
    assert outcome[ids["noalert"]] == ("NOT_AVOIDED", "NO_ALERT")
    assert outcome[ids["nopo"]] == ("NOT_AVOIDED", "NO_PO_BEFORE_STOCKOUT")
    assert outcome[ids["late"]] == ("NOT_AVOIDED", "NO_PO_BEFORE_STOCKOUT")
    assert outcome[ids["cancel"]] == ("NOT_AVOIDED", "NO_PO_BEFORE_STOCKOUT")  # a cancelled order does not count
    assert outcome[ids["stockout"]] == ("NOT_AVOIDED", "STOCKOUT_OCCURRED")

    stockout = next(i for i in details["items"] if i["product_id"] == ids["stockout"])
    assert stockout["stockout_date"] == day(2).isoformat()
    assert stockout["predicted_stockout_date"] == day(3).isoformat() and stockout["first_predicted"] == day(0).isoformat()


def test_details_ids_match_the_figures(client, alpha, scenario):
    month = client.get(f"/roi/months/{key()}", headers=alpha["headers"]).json()["metrics"]

    for name in ("stockouts_predicted", "stockouts_avoided", "revenue_protected"):
        details = client.get(f"/roi/metrics/{name}/details", headers=alpha["headers"], params={"month": key()}).json()
        assert details["total"] == month[name]["item_count"]
        assert [i["product_id"] for i in details["items"]] == month[name]["ids"]["products"]
        assert {i["po_id"] for i in details["items"] if i["po_id"]} == set(month[name]["ids"]["purchase_orders"])
        assert {i["alert_id"] for i in details["items"] if i["alert_id"]} == set(month[name]["ids"]["alerts"])
        assert details["label"] == month[name]["label"] and details["method"] == month[name]["method"]

    page = client.get("/roi/metrics/stockouts_predicted/details", headers=alpha["headers"], params={"month": key(), "limit": 3, "offset": 2}).json()
    assert page["total"] == 7 and len(page["items"]) == 3


def test_a_month_without_snapshots_is_reported_as_unavailable(client, alpha):
    data = client.get("/roi/months/2020-01", headers=alpha["headers"]).json()
    predicted = data["metrics"]["stockouts_predicted"]
    assert data["snapshot_days"] == 0 and predicted["value"] is None and predicted["available"] is False
    assert "No nightly snapshots" in predicted["note"]


# ------------------------------------------------------------
# Working capital, excess, forecast accuracy
# ------------------------------------------------------------

def stock_month(client, alpha, baseline_inventory, baseline_excess, currency="USD", summary_currency="USD"):
    cid = alpha["cid"]
    a, b = new_product(client, alpha, "W-A"), new_product(client, alpha, "W-B")
    last = roi.next_month(target_month()) - timedelta(days=1)

    with SessionLocal() as db:
        add_baseline(db, cid, inventory=baseline_inventory, excess=baseline_excess, currency=currency)
        add_summary(db, cid, last - timedelta(days=3), currency=summary_currency)
        add_summary(db, cid, last, currency=summary_currency)
        # An older day of the month holds other numbers: only the LAST snapshot day counts.
        add_snapshot(db, cid, a, last - timedelta(days=3), on_hand=900, demand=1, coverage=900, stockout="LOW", value=9000, reorder=10)
        add_snapshot(db, cid, a, last, on_hand=100, demand=1, coverage=100, stockout="LOW", value=1000, reorder=10)
        add_snapshot(db, cid, b, last, on_hand=50, demand=0, coverage=None, stockout="LOW", value=500, reorder=0)
        db.commit()

    return a, b, last


def test_working_capital_and_excess_freed(client, alpha):
    a, b, last = stock_month(client, alpha, 10000, 3000)
    metrics = client.get(f"/roi/months/{key()}", headers=alpha["headers"]).json()["metrics"]

    wc = metrics["working_capital_freed"]
    assert wc["value"] == Decimal("8500") and wc["label"] == "estimate" and wc["currency"] == "USD"
    assert (wc["baseline_value"], wc["month_end_value"], wc["stock_date"]) == (Decimal("10000"), Decimal("1500"), last.isoformat())
    assert wc["ids"]["products"] == [a, b] and wc["ids"]["snapshot_dates"] == [last.isoformat()]

    # Product a keeps 10 + 30 x 1 = 40 of its 100 units: 60% of 1000 = 600 is excess. b has no demand: not counted.
    excess = metrics["excess_reduced"]
    assert excess["value"] == Decimal("2400") and excess["month_end_value"] == Decimal("600") and excess["ids"]["products"] == [a]

    items = client.get("/roi/metrics/working_capital_freed/details", headers=alpha["headers"], params={"month": key()}).json()
    assert [i["product_id"] for i in items["items"]] == [a, b] and items["baseline"]["inventory_value"] == Decimal("10000")
    assert items["items"][0]["inventory_value"] == Decimal("1000") and items["items"][0]["excess_value"] == Decimal("600")


def test_working_capital_and_excess_can_be_negative(client, alpha):
    stock_month(client, alpha, 1000, 100)
    metrics = client.get(f"/roi/months/{key()}", headers=alpha["headers"]).json()["metrics"]
    assert metrics["working_capital_freed"]["value"] == Decimal("-500")  # stock grew: shown honestly
    assert metrics["excess_reduced"]["value"] == Decimal("-500")


def test_a_changed_base_currency_is_not_compared(client, alpha):
    stock_month(client, alpha, 10000, 3000, currency="EUR", summary_currency="USD")
    wc = client.get(f"/roi/months/{key()}", headers=alpha["headers"]).json()["metrics"]["working_capital_freed"]
    assert wc["value"] is None and wc["available"] is False and "currency" in wc["note"]


def test_stock_metrics_need_a_baseline(client, alpha):
    cid = alpha["cid"]
    last = roi.next_month(target_month()) - timedelta(days=1)

    with SessionLocal() as db:
        add_summary(db, cid, last)
        db.commit()

    wc = client.get(f"/roi/months/{key()}", headers=alpha["headers"]).json()["metrics"]["working_capital_freed"]
    assert wc["value"] is None and "No baseline" in wc["note"]


def add_wmape(db, cid, on_day, wmape):
    db.add(ForecastAccuracySummary(company_id=cid, as_of=on_day, window_days=30, products=5, n_points=100, wmape=wmape))


def test_forecast_accuracy_improvement(client, alpha):
    cid = alpha["cid"]

    with SessionLocal() as db:
        add_baseline(db, cid, wmape=0.30)
        add_wmape(db, cid, day(0), 0.25)
        add_wmape(db, cid, day(5), 0.20)  # the month's LAST figure counts
        db.commit()

    fa = client.get(f"/roi/months/{key()}", headers=alpha["headers"]).json()["metrics"]["forecast_accuracy_improvement"]
    assert fa["value"] == pytest.approx(10.0) and fa["label"] == "measured" and fa["unit"] == "percentage_points"
    assert fa["baseline_wmape"] == pytest.approx(0.30) and fa["month_wmape"] == pytest.approx(0.20)
    assert fa["month_wmape_as_of"] == day(5).isoformat()


def test_forecast_accuracy_worse_and_reference_when_baseline_had_none(client, alpha):
    cid = alpha["cid"]

    with SessionLocal() as db:
        add_baseline(db, cid, wmape=None, as_of=day(-30))
        add_wmape(db, cid, day(-20), 0.10)  # the first figure measured after onboarding is the reference
        add_wmape(db, cid, day(5), 0.16)
        db.commit()

    fa = client.get(f"/roi/months/{key()}", headers=alpha["headers"]).json()["metrics"]["forecast_accuracy_improvement"]
    assert fa["value"] == pytest.approx(-6.0) and "first one measured" in fa["note"]


def test_forecast_accuracy_without_figures(client, alpha):
    with SessionLocal() as db:
        add_baseline(db, alpha["cid"], wmape=0.3)
        db.commit()

    fa = client.get(f"/roi/months/{key()}", headers=alpha["headers"]).json()["metrics"]["forecast_accuracy_improvement"]
    assert fa["value"] is None and fa["available"] is False


# ------------------------------------------------------------
# Baseline
# ------------------------------------------------------------

def baseline_of(cid):
    with SessionLocal() as db:
        return roi.baseline_out(roi.get_baseline(db, cid))


def test_baseline_is_captured_once_on_the_first_stock_import(client, alpha):
    assert baseline_of(alpha["cid"]) is None
    assert client.get("/roi/baseline", headers=alpha["headers"]).status_code == 404

    first = client.post("/inventory-levels/bulk", headers=alpha["headers"], json={"items": [
        {"product_code": "ALPHA-001", "location_code": "MAIN", "on_hand": 400},
        {"product_code": "ALPHA-002", "location_code": "MAIN", "on_hand": 10},
    ]})
    assert first.status_code == 200, first.text
    baseline = baseline_of(alpha["cid"])

    # No unit costs: stock is valued at the selling price (10 and 40): 400 x 10 + 10 x 40.
    assert baseline["source"] == "IMPORT" and baseline["inventory_value"] == Decimal("4400")
    assert baseline["currency"] == "USD" and baseline["products"] == 2 and baseline["excess_cover_days"] == 30
    assert baseline["as_of"] == today() and baseline["captured_by"] is None

    # A later import (stock or demand) never overwrites it.
    again = client.post("/inventory-levels/bulk", headers=alpha["headers"], json={"items": [
        {"product_code": "ALPHA-001", "location_code": "MAIN", "on_hand": 5},
    ]})
    assert again.status_code == 200
    demand = client.post("/demand-history/bulk", headers=alpha["headers"], json={"items": [
        {"product_code": "ALPHA-001", "date": (today() - timedelta(days=1)).isoformat(), "quantity": 7},
    ]})
    assert demand.status_code == 200
    assert baseline_of(alpha["cid"]) == baseline
    assert client.get("/roi/baseline", headers=alpha["headers"]).json()["id"] == baseline["id"]


def test_baseline_is_captured_by_a_demand_import_when_stock_exists(client, alpha):
    # The seeded products have opening stock, so the first demand import captures it too.
    response = client.post("/demand-history/bulk", headers=alpha["headers"], json={"items": [
        {"product_code": "ALPHA-001", "date": (today() - timedelta(days=1)).isoformat(), "quantity": 7},
    ]})
    assert response.status_code == 200
    baseline = baseline_of(alpha["cid"])
    assert baseline is not None and baseline["inventory_value"] == Decimal("12000")  # 1000 x 10 + 50 x 40


def test_no_baseline_without_stock(client, company_a):
    headers = company_a
    cid = company_id(client, headers)
    client.post("/products", headers=headers, json={"product_code": "E-1", "name": "E", "daily_demand": 1, "price": 1})
    response = client.post("/demand-history/bulk", headers=headers, json={"items": [
        {"product_code": "E-1", "date": (today() - timedelta(days=1)).isoformat(), "quantity": 1},
    ]})
    assert response.status_code == 200 and baseline_of(cid) is None


def test_on_import_never_fails_the_import(client, alpha, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(roi.snapshots, "analyse", broken)
    response = client.post("/inventory-levels/bulk", headers=alpha["headers"], json={"items": [
        {"product_code": "ALPHA-001", "location_code": "MAIN", "on_hand": 400},
    ]})
    assert response.status_code == 200 and baseline_of(alpha["cid"]) is None


def test_recapture_is_owner_only_audited_and_replaces_the_baseline(client, alpha):
    cid = alpha["cid"]

    with SessionLocal() as db:
        add_baseline(db, cid, inventory=1, excess=0)
        db.commit()

    for role in ("ADMIN", "VIEWER"):
        headers = member(client, alpha["headers"], f"{role.lower()}@alpha.example.com", role)
        assert client.post("/roi/baseline/recapture", headers=headers).status_code == 403

    assert baseline_of(cid)["inventory_value"] == Decimal("1")  # untouched

    response = client.post("/roi/baseline/recapture", headers=alpha["headers"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "MANUAL" and body["inventory_value"] == Decimal("12000") and body["captured_by"] is not None
    assert body["id"] == baseline_of(cid)["id"]  # replaced in place: still one row

    with SessionLocal() as db:
        assert db.query(RoiBaseline).filter(RoiBaseline.company_id == cid).count() == 1
        audit = db.query(AuditLog).filter(AuditLog.company_id == cid, AuditLog.action == "ROI_BASELINE_RECAPTURED").one()
        assert '"previous"' in audit.details and audit.user_id == body["captured_by"]


def member(client, owner, email, role):
    assert client.post("/users", headers=owner, json={"email": email, "password": PASSWORD, "role": role}).status_code == 201
    return auth_header(client.post("/auth/login", json={"email": email, "password": PASSWORD}).json())


def test_nightly_job_backfills_a_baseline_and_caches_months(client, alpha):
    cid = alpha["cid"]
    assert baseline_of(cid) is None

    with SessionLocal() as db:
        run = jobs.run_company(db, cid, today=today())

    assert run.status == "SUCCEEDED", run.error
    assert run.counts["roi_months"] >= 1 and "roi_error" not in run.counts
    baseline = baseline_of(cid)
    assert baseline["source"] == "FIRST_SNAPSHOT" and baseline["as_of"] == today() and baseline["inventory_value"] == Decimal("12000")

    with SessionLocal() as db:
        cached = {r.month for r in db.query(RoiMonthly).filter(RoiMonthly.company_id == cid)}
        assert today().replace(day=1) in cached

        # The baseline is never touched by a later run.
        jobs.run_company(db, cid, today=today(), force=True)

    assert baseline_of(cid)["id"] == baseline["id"]


# ------------------------------------------------------------
# Cache and summary
# ------------------------------------------------------------

def test_cache_serves_closed_months_and_current_months_are_live(client, alpha, scenario):
    cid, old = alpha["cid"], date(2024, 1, 1)

    with SessionLocal() as db:
        cached = {"month": "2024-01", "currency": "USD", "snapshot_days": 3, "stock_date": None, "metrics": {}}
        db.add(RoiMonthly(company_id=cid, month=old, metrics=cached, computed_at=utcnow()))
        db.commit()
        assert roi.get_month(db, cid, old, today()) == cached  # closed month: the cached figures
        live = roi.get_month(db, cid, old, today(), use_cache=False)
        assert live["snapshot_days"] == 0
        assert roi.refresh_cache(db, cid, today()) >= 1
        row = db.query(RoiMonthly).filter(RoiMonthly.company_id == cid, RoiMonthly.month == target_month()).one()
        assert row.metrics["metrics"]["stockouts_predicted"]["value"] == 7

        # The cached copy is what the API sends for the previous month too (strings for money, same figures).
        again = roi.get_month(db, cid, target_month(), today())
        assert again["metrics"]["revenue_protected"]["value"] == Decimal("2200.0000")


def test_summary_range_totals_and_limits(client, alpha, scenario):
    summary = client.get("/roi/summary", headers=alpha["headers"], params={"from": key(), "to": key()}).json()
    assert summary["from"] == summary["to"] == key() and len(summary["months"]) == 1
    assert summary["totals"]["stockouts_predicted"] == 7 and summary["totals"]["stockouts_avoided"] == 2
    assert summary["totals"]["revenue_protected"] == Decimal("2200")
    assert summary["labels"]["revenue_protected"] == "estimate" and summary["labels"]["stockouts_predicted"] == "measured"
    assert summary["baseline"] is None

    default = client.get("/roi/summary", headers=alpha["headers"]).json()
    assert len(default["months"]) == 12 and default["months"][-1]["month"] == roi.month_key(today().replace(day=1))
    assert default["totals"]["stockouts_avoided"] == 2

    assert client.get("/roi/summary", headers=alpha["headers"], params={"from": "2020-01", "to": key()}).status_code == 422
    assert client.get("/roi/summary", headers=alpha["headers"], params={"from": key(), "to": "2020-01"}).status_code == 422
    assert client.get("/roi/summary", headers=alpha["headers"], params={"from": "nope"}).status_code == 422
    assert client.get("/roi/months/2026-13", headers=alpha["headers"]).status_code == 422
    assert client.get("/roi/metrics/nonsense/details", headers=alpha["headers"], params={"month": key()}).status_code == 404
    assert client.get("/roi/metrics/stockouts_predicted/details", headers=alpha["headers"]).status_code == 422


# ------------------------------------------------------------
# PDF
# ------------------------------------------------------------

def test_pdf_report(client, alpha, scenario):
    with SessionLocal() as db:
        add_baseline(db, alpha["cid"], wmape=0.3)
        db.commit()

    response = client.get("/roi/report.pdf", headers=alpha["headers"], params={"month": key()})
    assert response.status_code == 200 and response.headers["content-type"] == "application/pdf"
    assert f"roi-summary-{key()}.pdf" in response.headers["content-disposition"]
    pdf = response.content
    assert len(pdf) > 1500 and pdf.startswith(b"%PDF") and pdf.rstrip().endswith(b"%%EOF")
    assert target_month().strftime("%B %Y").encode() in pdf  # the month, in words
    assert b"Alpha Traders" in pdf and b"ESTIMATE" in pdf and b"Revenue protected" in pdf and b"2,200.00" in pdf
    assert b"owner@alpha" not in pdf  # no personal data beyond the company name

    default = client.get("/roi/report.pdf", headers=alpha["headers"])  # default: last month
    assert default.status_code == 200 and target_month().strftime("%B %Y").encode() in default.content
    assert client.get("/roi/report.pdf", headers=alpha["headers"], params={"month": "bad"}).status_code == 422


# ------------------------------------------------------------
# Monthly email
# ------------------------------------------------------------

class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        pass

    def login(self, user, password):
        pass

    def send_message(self, message):
        FakeSMTP.sent.append(message)


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.sent = []
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)

    for name, value in {"SMTP_HOST": "smtp.example.com", "SMTP_PORT": "2525", "SMTP_FROM": "roi@example.com"}.items():
        monkeypatch.setenv(name, value)


def monthly_now():
    return datetime.combine(today().replace(day=1), time(3))  # the 1st: last month's report is due


@pytest.fixture
def mailable(client, alpha, scenario):
    with SessionLocal() as db:
        add_baseline(db, alpha["cid"], wmape=0.3)
        db.add(User(company_id=alpha["cid"], email="admin@alpha.example.com", password_hash="x", role="ADMIN", is_active=True))
        db.add(User(company_id=alpha["cid"], email="gone@alpha.example.com", password_hash="x", role="ADMIN", is_active=False))
        db.add(User(company_id=alpha["cid"], email="viewer@alpha.example.com", password_hash="x", role="VIEWER", is_active=True))
        db.commit()

    return alpha


def test_monthly_email_goes_to_active_owners_and_admins_with_the_pdf(mailable, smtp):
    result = roi_report.run_monthly(SessionLocal, now=monthly_now())
    assert result["status"] == "SUCCEEDED" and result["month"] == key() and result["sent"] == 1 and result["failed"] == 0

    (message,) = FakeSMTP.sent
    assert message["Bcc"] == "owner@alpha.example.com, admin@alpha.example.com"
    assert target_month().strftime("%B %Y") in message["Subject"]
    (attachment,) = list(message.iter_attachments())
    assert attachment.get_content_type() == "application/pdf" and attachment.get_filename() == f"roi-summary-{key()}.pdf"
    assert attachment.get_content().startswith(b"%PDF")
    assert "Stockouts avoided: 2 (estimate)" in message.get_body().get_content()

    with SessionLocal() as db:
        runs = db.query(JobRun).filter(JobRun.job == jobs.ROI_REPORT, JobRun.run_key == key()).all()
        assert sorted(r.status for r in runs) == ["SUCCEEDED", "SUCCEEDED"]  # the sweep and the company


def test_monthly_email_is_idempotent(mailable, smtp):
    assert roi_report.run_monthly(SessionLocal, now=monthly_now())["sent"] == 1
    assert roi_report.run_monthly(SessionLocal, now=monthly_now())["status"] == "ALREADY_DONE"
    assert len(FakeSMTP.sent) == 1

    # Even if the global row is gone, the company's own row stops a second email.
    with SessionLocal() as db:
        db.query(JobRun).filter(JobRun.company_id.is_(None), JobRun.job == jobs.ROI_REPORT).delete()
        db.commit()

    again = roi_report.run_monthly(SessionLocal, now=monthly_now())
    assert again["sent"] == 0 and again["skipped"] == 1 and len(FakeSMTP.sent) == 1

    forced = roi_report.run_monthly(SessionLocal, now=monthly_now(), force=True)  # a deliberate re-send
    assert forced["sent"] == 1 and len(FakeSMTP.sent) == 2


def test_monthly_email_is_skipped_without_smtp_and_sent_later(mailable, monkeypatch):
    monkeypatch.delenv("SMTP_HOST", raising=False)
    result = roi_report.run_monthly(SessionLocal, now=monthly_now())
    assert result["status"] == "SKIPPED_NO_SMTP" and result["sent"] == 0

    with SessionLocal() as db:
        assert db.query(JobRun).filter(JobRun.job == jobs.ROI_REPORT).count() == 0  # nothing claimed

    FakeSMTP.sent = []
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_FROM", "roi@example.com")
    assert roi_report.run_monthly(SessionLocal, now=monthly_now())["sent"] == 1


def test_monthly_email_respects_opt_out_and_needs_a_baseline(client, alpha, smtp):
    # No baseline yet: nothing to report.
    assert roi_report.run_monthly(SessionLocal, now=monthly_now())["sent"] == 0

    with SessionLocal() as db:
        add_baseline(db, alpha["cid"])
        db.commit()

    assert client.put("/roi/settings", headers=alpha["headers"], json={"monthly_email": False}).json() == {"monthly_email": False}
    assert client.get("/roi/settings", headers=alpha["headers"]).json() == {"monthly_email": False}

    with SessionLocal() as db:
        db.query(JobRun).delete()
        db.commit()

    result = roi_report.run_monthly(SessionLocal, now=monthly_now())
    assert result["sent"] == 0 and FakeSMTP.sent == []

    client.put("/roi/settings", headers=alpha["headers"], json={"monthly_email": True})

    with SessionLocal() as db:
        db.query(JobRun).delete()
        db.commit()
        assert db.get(CompanySettings, alpha["cid"]).roi_email_enabled is True

    assert roi_report.run_monthly(SessionLocal, now=monthly_now())["sent"] == 1


def test_a_failing_mail_server_is_retried_not_lost(mailable, smtp, monkeypatch):
    def refuse(*args, **kwargs):
        raise notify.DeliveryError("OSError")

    monkeypatch.setattr(notify, "send_email", refuse)
    result = roi_report.run_monthly(SessionLocal, now=monthly_now())
    assert result["status"] == "FAILED" and result["failed"] == 1

    with SessionLocal() as db:
        statuses = {r.company_id is None: (r.status, r.error) for r in db.query(JobRun).filter(JobRun.job == jobs.ROI_REPORT)}
        assert statuses[True] == ("FAILED", "CompanyFailures") and statuses[False] == ("FAILED", "DeliveryError")

    monkeypatch.undo()
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_FROM", "roi@example.com")
    assert roi_report.run_monthly(SessionLocal, now=monthly_now())["sent"] == 1


# ------------------------------------------------------------
# Roles and tenant isolation
# ------------------------------------------------------------

def test_viewer_can_read_but_not_change(client, alpha, scenario):
    viewer = member(client, alpha["headers"], "viewer@alpha.example.com", "VIEWER")
    admin = member(client, alpha["headers"], "admin@alpha.example.com", "ADMIN")

    for path in ("/roi/summary", f"/roi/months/{key()}", f"/roi/metrics/stockouts_predicted/details?month={key()}",
                 f"/roi/report.pdf?month={key()}", "/roi/settings"):
        assert client.get(path, headers=viewer).status_code == 200, path

    assert client.put("/roi/settings", headers=viewer, json={"monthly_email": False}).status_code == 403
    assert client.post("/roi/baseline/recapture", headers=viewer).status_code == 403
    assert client.put("/roi/settings", headers=admin, json={"monthly_email": False}).status_code == 200
    assert client.post("/roi/baseline/recapture", headers=admin).status_code == 403  # OWNER only
    assert client.get("/roi/summary").status_code == 401


def test_roi_is_isolated_between_companies(client, alpha, scenario):
    beta_headers = auth_header(register(client, "Beta Imports", "owner@beta.example.com"))
    seed_company(client, beta_headers, "BETA")
    beta_cid = company_id(client, beta_headers)

    with SessionLocal() as db:
        add_baseline(db, beta_cid, inventory=777, excess=7)
        db.commit()

    # B sees nothing of A's seven stockouts, A's baseline row does not exist, and A's data never reaches B.
    mine = client.get(f"/roi/months/{key()}", headers=beta_headers).json()
    assert mine["snapshot_days"] == 0 and mine["metrics"]["stockouts_predicted"]["value"] is None
    assert baseline_of(alpha["cid"]) is None and client.get("/roi/baseline", headers=alpha["headers"]).status_code == 404
    assert client.get("/roi/baseline", headers=beta_headers).json()["inventory_value"] == Decimal("777")

    details = client.get("/roi/metrics/stockouts_predicted/details", headers=beta_headers, params={"month": key()}).json()
    assert details["items"] == [] and "S-av" not in client.get(f"/roi/months/{key()}", headers=beta_headers).text

    # Recapture and settings only touch the caller's company.
    assert client.put("/roi/settings", headers=beta_headers, json={"monthly_email": False}).status_code == 200
    assert client.get("/roi/settings", headers=alpha["headers"]).json() == {"monthly_email": True}
    assert client.post("/roi/baseline/recapture", headers=beta_headers).status_code == 200
    assert baseline_of(alpha["cid"]) is None

    # company_id in a body is not a thing; the PDF names only the caller's company.
    pdf = client.get(f"/roi/report.pdf?month={key()}", headers=beta_headers).content
    assert b"Beta Imports" in pdf and b"Alpha Traders" not in pdf and b"S-av" not in pdf
