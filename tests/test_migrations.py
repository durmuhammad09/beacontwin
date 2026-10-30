"""
Migrations 0003 (locations), 0004 (supplier products), 0005 (exact money,
FX, units of measure), 0006 (inventory ledger) and 0007 (ledger fixes)
against real PostgreSQL.

Needs a DISPOSABLE database (it is wiped):
    MIGRATION_TEST_DATABASE_URL=postgresql://user:pass@localhost:5432/scdt_migration_test
Skipped when the variable is not set; CI sets it.
"""

import os
from datetime import date, timedelta
from decimal import Decimal

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
URL = os.getenv("MIGRATION_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(not URL, reason="MIGRATION_TEST_DATABASE_URL not set")


def _config() -> Config:
    config = Config(os.path.join(ROOT, "alembic.ini"))
    config.set_main_option("script_location", os.path.join(ROOT, "migrations"))
    config.attributes["database_url"] = URL
    return config


@pytest.fixture
def pg():
    engine = create_engine(URL)

    with engine.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE"))
        c.execute(text("CREATE SCHEMA public"))

    command.upgrade(_config(), "0002")
    yield engine
    engine.dispose()


def _seed_legacy(c) -> dict:
    """Two companies of pre-0003 data, written with plain SQL."""

    ids = {}

    for name, stock in (("Alpha", (500.0, 0.0)), ("Beta", (75.5, 12.0))):
        cid = c.execute(
            text("INSERT INTO companies (name, is_active, created_at) VALUES (:n, true, now()) RETURNING id"),
            {"n": name},
        ).scalar()
        c.execute(text("INSERT INTO company_settings (company_id) VALUES (:c)"), {"c": cid})
        sid = c.execute(
            text("INSERT INTO suppliers (company_id, name, lead_time, reliability) VALUES (:c, 'S', 5, 0.9) RETURNING id"),
            {"c": cid},
        ).scalar()

        products = []

        for n, inventory in enumerate(stock):
            pid = c.execute(
                text(
                    "INSERT INTO products (company_id, product_code, name, inventory, daily_demand, price, supplier_id) "
                    "VALUES (:c, :code, 'P', :inv, 10, 1, :s) RETURNING id"
                ),
                {"c": cid, "code": f"P{n}", "inv": inventory, "s": sid},
            ).scalar()
            products.append(pid)

            for d in range(5):
                c.execute(
                    text("INSERT INTO demand_history (company_id, product_id, date, quantity) VALUES (:c, :p, :d, 10)"),
                    {"c": cid, "p": pid, "d": date.today() - timedelta(days=d + 1)},
                )

        c.execute(
            text(
                "INSERT INTO purchase_orders (company_id, product_id, supplier_id, quantity, order_date, expected_date, status, created_at) "
                "VALUES (:c, :p, :s, 100, current_date, current_date + 5, 'OPEN', now())"
            ),
            {"c": cid, "p": products[0], "s": sid},
        )

        ids[name] = {"company": cid, "products": products}

    return ids


def test_upgrade_backfills_main_location(pg):
    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "head")

    with pg.connect() as c:
        for name, expected in (("Alpha", [500.0, 0.0]), ("Beta", [75.5, 12.0])):
            cid = ids[name]["company"]

            main = c.execute(
                text("SELECT id, name, type, is_active FROM locations WHERE company_id = :c AND code = 'MAIN'"),
                {"c": cid},
            ).one()
            assert main.type == "WAREHOUSE" and main.is_active

            assert c.execute(text("SELECT count(*) FROM locations WHERE company_id = :c"), {"c": cid}).scalar() == 1
            assert c.execute(
                text("SELECT default_location_id FROM company_settings WHERE company_id = :c"), {"c": cid}
            ).scalar() == main.id

            levels = c.execute(
                text(
                    "SELECT product_id, location_id, on_hand, reserved FROM inventory_levels "
                    "WHERE company_id = :c ORDER BY product_id"
                ),
                {"c": cid},
            ).all()
            assert [(r.product_id, r.location_id, r.on_hand, r.reserved) for r in levels] == [
                (pid, main.id, inv, 0.0) for pid, inv in zip(ids[name]["products"], expected, strict=True)
            ]

            # products.inventory is untouched (deprecated network total)
            totals = c.execute(
                text("SELECT inventory FROM products WHERE company_id = :c ORDER BY id"), {"c": cid}
            ).scalars().all()
            assert totals == expected

            for table in ("demand_history", "purchase_orders"):
                unassigned = c.execute(
                    text(f"SELECT count(*) FROM {table} WHERE company_id = :c AND location_id IS DISTINCT FROM :l"),  # noqa: S608
                    {"c": cid, "l": main.id},
                ).scalar()
                assert unassigned == 0, table

    # The schema now matches the models exactly.
    command.check(_config())


def test_database_rejects_cross_company_location(pg):
    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "head")

    alpha, beta = ids["Alpha"], ids["Beta"]

    with pg.connect() as c:
        beta_main = c.execute(
            text("SELECT id FROM locations WHERE company_id = :c"), {"c": beta["company"]}
        ).scalar()

    # Alpha's product stocked at Beta's location: the composite FK refuses it.
    with pytest.raises(Exception, match="fk_inventory_levels_location"):
        with pg.begin() as c:
            c.execute(
                text(
                    "INSERT INTO inventory_levels (company_id, product_id, location_id, on_hand, reserved, updated_at) "
                    "VALUES (:c, :p, :l, 1, 0, now())"
                ),
                {"c": alpha["company"], "p": alpha["products"][0], "l": beta_main},
            )

    with pytest.raises(Exception, match="fk_inventory_levels_product"):
        with pg.begin() as c:
            alpha_main = c.execute(
                text("SELECT id FROM locations WHERE company_id = :c"), {"c": alpha["company"]}
            ).scalar()
            c.execute(
                text(
                    "INSERT INTO inventory_levels (company_id, product_id, location_id, on_hand, reserved, updated_at) "
                    "VALUES (:c, :p, :l, 1, 0, now())"
                ),
                {"c": alpha["company"], "p": beta["products"][0], "l": alpha_main},
            )


def test_downgrade_restores_totals_and_merges_location_demand(pg):
    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "head")
    alpha = ids["Alpha"]
    product = alpha["products"][0]
    day = date.today() - timedelta(days=1)

    # A second location with stock and demand on a day that MAIN also has.
    with pg.begin() as c:
        toronto = c.execute(
            text(
                "INSERT INTO locations (company_id, code, name, type, is_active, created_at) "
                "VALUES (:c, 'TOR', 'Toronto DC', 'DC', true, now()) RETURNING id"
            ),
            {"c": alpha["company"]},
        ).scalar()
        c.execute(
            text(
                "INSERT INTO inventory_levels (company_id, product_id, location_id, on_hand, reserved, updated_at) "
                "VALUES (:c, :p, :l, 250, 0, now())"
            ),
            {"c": alpha["company"], "p": product, "l": toronto},
        )
        c.execute(
            text("INSERT INTO demand_history (company_id, product_id, location_id, date, quantity) VALUES (:c, :p, :l, :d, 7)"),
            {"c": alpha["company"], "p": product, "l": toronto, "d": day},
        )

    command.downgrade(_config(), "0002")

    with pg.connect() as c:
        assert "locations" not in inspect(pg).get_table_names()
        assert "inventory_levels" not in inspect(pg).get_table_names()

        # 500 at MAIN + 250 at Toronto
        assert c.execute(text("SELECT inventory FROM products WHERE id = :p"), {"p": product}).scalar() == 750

        # MAIN's 10 + Toronto's 7 merged into one row for that day
        rows = c.execute(
            text("SELECT quantity FROM demand_history WHERE product_id = :p AND date = :d"), {"p": product, "d": day}
        ).scalars().all()
        assert rows == [17]

    # And it upgrades cleanly again.
    command.upgrade(_config(), "head")
    command.check(_config())


def test_0004_backfills_preferred_offers(pg, capsys):
    with pg.begin() as c:
        ids = _seed_legacy(c)
        alpha, beta = ids["Alpha"], ids["Beta"]

        # A product with no supplier, and legacy bad data: an Alpha product
        # pointing at Beta's supplier.
        c.execute(
            text(
                "INSERT INTO products (company_id, product_code, name, inventory, daily_demand, price) "
                "VALUES (:c, 'NOSUP', 'P', 0, 1, 1)"
            ),
            {"c": alpha["company"]},
        )
        beta_supplier = c.execute(text("SELECT id FROM suppliers WHERE company_id = :c"), {"c": beta["company"]}).scalar()
        bad = c.execute(
            text(
                "INSERT INTO products (company_id, product_code, name, inventory, daily_demand, price, supplier_id) "
                "VALUES (:c, 'BAD', 'P', 0, 1, 1, :s) RETURNING id"
            ),
            {"c": alpha["company"], "s": beta_supplier},
        ).scalar()

    command.upgrade(_config(), "head")
    assert "1 product(s) reference another company's supplier" in capsys.readouterr().out

    with pg.connect() as c:
        rows = c.execute(
            text(
                "SELECT sp.company_id, sp.product_id, sp.supplier_id, sp.is_preferred, sp.currency, sp.unit_cost, "
                "sp.lead_time_days, p.supplier_id AS product_supplier "
                "FROM supplier_products sp JOIN products p ON p.id = sp.product_id ORDER BY sp.product_id"
            )
        ).all()

        expected_products = sorted(alpha["products"] + beta["products"])
        assert [r.product_id for r in rows] == expected_products
        assert all(r.is_preferred and r.currency == "USD" and r.unit_cost is None and r.lead_time_days is None for r in rows)
        assert all(r.supplier_id == r.product_supplier for r in rows)
        assert bad not in [r.product_id for r in rows]

        settings = c.execute(
            text("SELECT supplier_selection_rule, base_currency, concentration_high_share FROM company_settings")
        ).all()
        assert {tuple(s) for s in settings} == {("PREFERRED", "USD", 0.5)}

    command.check(_config())

    # Cross-company offers are refused by the database itself.
    with pytest.raises(Exception, match="fk_supplier_products_supplier"):
        with pg.begin() as c:
            c.execute(
                text(
                    "INSERT INTO supplier_products (company_id, supplier_id, product_id, currency, is_preferred) "
                    "VALUES (:c, :s, :p, 'USD', false)"
                ),
                {"c": alpha["company"], "s": beta_supplier, "p": alpha["products"][0]},
            )


def _alpha_with_rate(pg) -> dict:
    """Legacy data at 0004 plus an old-style EUR rate and a float price that is not exact in binary."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0004")
    alpha = ids["Alpha"]

    with pg.begin() as c:
        c.execute(
            text("INSERT INTO currency_rates (company_id, currency, rate_to_base, updated_at) VALUES (:c, 'EUR', 1.1, now())"),
            {"c": alpha["company"]},
        )
        c.execute(text("UPDATE products SET price = 19.99 WHERE id = :p"), {"p": alpha["products"][0]})

    return alpha


def test_0005_converts_to_exact_numbers_and_dated_rates(pg):
    alpha = _alpha_with_rate(pg)
    command.upgrade(_config(), "head")

    columns = {col["name"]: col["type"] for col in inspect(pg).get_columns("demand_history")}
    assert str(columns["quantity"]) == "NUMERIC(18, 4)"

    with pg.connect() as c:
        product = c.execute(
            text("SELECT price, price_currency, cost_currency, unit_cost, base_uom FROM products WHERE id = :p"),
            {"p": alpha["products"][0]},
        ).one()
        assert tuple(product) == (Decimal("19.9900"), "USD", "USD", None, "EA")

        offers = c.execute(text("SELECT DISTINCT purchase_uom, uom_factor FROM supplier_products")).all()
        assert [tuple(o) for o in offers] == [("EA", Decimal("1.000000"))]

        rate = c.execute(
            text("SELECT from_currency, to_currency, rate, effective_date FROM fx_rates WHERE company_id = :c"),
            {"c": alpha["company"]},
        ).one()
        assert tuple(rate) == ("EUR", "USD", Decimal("1.1000000000"), date(1900, 1, 1))

        assert c.execute(text("SELECT count(*) FROM purchase_orders WHERE unit_cost IS NOT NULL")).scalar() == 0

        # Exact arithmetic in the database: 0.1 + 0.2 is 0.3, not 0.30000000000000004.
        c.execute(text("UPDATE inventory_levels SET on_hand = 0.1 WHERE product_id = :p"), {"p": alpha["products"][0]})
        c.execute(text("UPDATE inventory_levels SET on_hand = 0.2 WHERE product_id = :p"), {"p": alpha["products"][1]})
        total = c.execute(
            text("SELECT sum(on_hand) FROM inventory_levels WHERE company_id = :c"), {"c": alpha["company"]}
        ).scalar()
        assert total == Decimal("0.3000")
        c.rollback()

    assert "currency_rates" not in inspect(pg).get_table_names()
    command.check(_config())


def test_0005_precheck_stops_before_changing_anything(pg):
    alpha = _alpha_with_rate(pg)

    with pg.begin() as c:
        c.execute(text("UPDATE products SET daily_demand = 'NaN' WHERE id = :p"), {"p": alpha["products"][0]})

    with pytest.raises(RuntimeError, match="products.daily_demand: 1 row"):
        command.upgrade(_config(), "head")

    columns = {col["name"]: col["type"] for col in inspect(pg).get_columns("products")}
    assert "price_currency" not in columns  # nothing was changed

    with pg.begin() as c:
        c.execute(text("UPDATE products SET daily_demand = 1 WHERE id = :p"), {"p": alpha["products"][0]})

    command.upgrade(_config(), "head")
    command.check(_config())


def test_0005_downgrade_keeps_latest_rate_and_values(pg):
    alpha = _alpha_with_rate(pg)
    command.upgrade(_config(), "head")

    with pg.begin() as c:
        c.execute(
            text(
                "INSERT INTO fx_rates (company_id, from_currency, to_currency, rate, effective_date, created_at) "
                "VALUES (:c, 'EUR', 'USD', 1.2345, DATE '2026-06-01', now())"
            ),
            {"c": alpha["company"]},
        )
        # An offer bought in cases of 12: 120.00 per case, MOQ 10 cases.
        c.execute(
            text(
                "UPDATE supplier_products SET purchase_uom = 'CS', uom_factor = 12, unit_cost = 120, moq = 10 "
                "WHERE product_id = :p"
            ),
            {"p": alpha["products"][0]},
        )
        # A global rate is not any company's, so it does not become one.
        c.execute(
            text(
                "INSERT INTO fx_rates (company_id, from_currency, to_currency, rate, effective_date, created_at) "
                "VALUES (NULL, 'EUR', 'GBP', 0.85, DATE '2026-06-01', now())"
            )
        )

    command.downgrade(_config(), "0004")

    with pg.connect() as c:
        rows = c.execute(text("SELECT company_id, currency, rate_to_base FROM currency_rates")).all()
        assert [tuple(r) for r in rows] == [(alpha["company"], "EUR", 1.2345)]
        price = c.execute(text("SELECT price FROM products WHERE id = :p"), {"p": alpha["products"][0]}).scalar()
        assert price == pytest.approx(19.99)

        # Review fix: the case offer keeps its meaning per base unit (10.00 each, MOQ 120 each).
        offer = c.execute(
            text("SELECT unit_cost, moq FROM supplier_products WHERE product_id = :p"), {"p": alpha["products"][0]}
        ).one()
        assert tuple(offer) == (pytest.approx(10.0), pytest.approx(120.0))

    assert "fx_rates" not in inspect(pg).get_table_names()

    command.upgrade(_config(), "head")
    command.check(_config())


def test_0006_opening_balances_reconcile(pg):
    with pg.begin() as c:
        ids = _seed_legacy(c)  # Alpha: 500 and 0; Beta: 75.5 and 12

    command.upgrade(_config(), "head")

    with pg.connect() as c:
        rows = c.execute(
            text(
                "SELECT product_id, type, quantity, balance_after, reason_code, reference_type "
                "FROM inventory_transactions ORDER BY product_id"
            )
        ).all()

    # One opening row per stock level that is not zero (Alpha's second product has none).
    expected = [
        (ids["Alpha"]["products"][0], Decimal("500")),
        (ids["Beta"]["products"][0], Decimal("75.5")),
        (ids["Beta"]["products"][1], Decimal("12")),
    ]
    assert [(r.product_id, r.quantity) for r in rows] == sorted(expected)
    assert {(r.type, r.reason_code, r.reference_type) for r in rows} == {("ADJUSTMENT", "OPENING", "MIGRATION")}
    assert all(r.quantity == r.balance_after for r in rows)

    from sqlalchemy.orm import Session

    from core import ledger

    with Session(pg) as db:
        assert ledger.reconcile(db) == []

    command.check(_config())

    # Downgrade keeps stock as it is; upgrading again does not duplicate openings.
    command.downgrade(_config(), "0005")
    assert "inventory_transactions" not in inspect(pg).get_table_names()

    with pg.connect() as c:
        assert c.execute(text("SELECT sum(on_hand) FROM inventory_levels")).scalar() == Decimal("587.5")

    command.upgrade(_config(), "head")

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM inventory_transactions")).scalar() == 3


def test_0007_opening_balances_in_utc_and_location_indexes(pg):
    """0006 wrote openings in server local time; 0007 converts them to UTC (and back on downgrade)."""

    from sqlalchemy.engine import make_url

    with pg.begin() as c:
        _seed_legacy(c)

    # Migrate as a server east of UTC would (Berlin: always 1-2 hours ahead).
    berlin = _config()
    berlin.attributes["database_url"] = (
        make_url(URL).update_query_dict({"options": "-c timezone=Europe/Berlin"}).render_as_string(hide_password=False)
    )

    def opening_offset_minutes():
        with pg.connect() as c:
            return c.execute(
                text(
                    "SELECT EXTRACT(EPOCH FROM (min(occurred_at) - (now() AT TIME ZONE 'UTC'))) / 60, "
                    "       EXTRACT(EPOCH FROM (max(created_at) - (now() AT TIME ZONE 'UTC'))) / 60 "
                    "FROM inventory_transactions"
                )
            ).one()

    def location_indexes():
        names = {ix["name"] for ix in inspect(pg).get_indexes("inventory_transactions")}
        names |= {ix["name"] for ix in inspect(pg).get_indexes("transfer_orders")}
        return names & {"ix_inventory_tx_company_location", "ix_transfer_orders_company_from",
                        "ix_transfer_orders_company_to"}

    command.upgrade(berlin, "0006")
    assert all(offset > 50 for offset in opening_offset_minutes())  # local time: "in the future"
    assert location_indexes() == set()

    command.upgrade(berlin, "0007")
    assert all(abs(offset) < 5 for offset in opening_offset_minutes())  # UTC, like every other row
    assert len(location_indexes()) == 3

    command.downgrade(berlin, "0006")
    assert all(offset > 50 for offset in opening_offset_minutes())
    assert location_indexes() == set()

    command.upgrade(berlin, "head")
    assert all(abs(offset) < 5 for offset in opening_offset_minutes())
    assert len(location_indexes()) == 3
    command.check(_config())

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM inventory_transactions")).scalar() == 3


def test_0008_lots_keep_existing_lot_codes(pg):
    """The 2.4 free-text lot_id becomes lot_code (and back on downgrade); nothing tracks lots yet."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0007")
    product = ids["Alpha"]["products"][0]

    with pg.begin() as c:
        c.execute(text(
            "INSERT INTO inventory_transactions (company_id, product_id, location_id, type, quantity, balance_after, "
            " reason_code, lot_id, occurred_at, created_at) "
            "SELECT company_id, product_id, location_id, 'ADJUSTMENT', -1, on_hand - 1, 'DAMAGE', 'L-2024-07', now(), now() "
            "FROM inventory_levels WHERE product_id = :p"
        ), {"p": product})
        c.execute(text("UPDATE inventory_levels SET on_hand = on_hand - 1 WHERE product_id = :p"), {"p": product})

    command.upgrade(_config(), "0008")

    with pg.connect() as c:
        assert c.execute(text("SELECT lot_code, lot_id FROM inventory_transactions WHERE reason_code = 'DAMAGE'")).one() \
            == ("L-2024-07", None)
        assert c.execute(text("SELECT count(*) FROM products WHERE track_lots")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM lots")).scalar() == 0

    from sqlalchemy.orm import Session

    from core import ledger

    with Session(pg) as db:
        assert ledger.reconcile(db) == [] and ledger.reconcile_lots(db) == []

    command.downgrade(_config(), "0007")

    with pg.connect() as c:
        assert c.execute(text("SELECT lot_id FROM inventory_transactions WHERE reason_code = 'DAMAGE'")).scalar() \
            == "L-2024-07"

    assert not {"lots", "lot_levels"} & set(inspect(pg).get_table_names())
    assert "track_lots" not in {col["name"] for col in inspect(pg).get_columns("products")}
    command.upgrade(_config(), "head")
    command.check(_config())


def test_0009_bill_of_materials(pg):
    """Existing products become RESALE; BOM lines are tenant-bound; downgrade drops only the BOM data."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0008")
    alpha, beta = ids["Alpha"], ids["Beta"]
    command.upgrade(_config(), "0009")

    with pg.connect() as c:
        assert c.execute(text("SELECT DISTINCT product_type FROM products")).scalars().all() == ["RESALE"]

    with pg.begin() as c:
        c.execute(text("UPDATE products SET product_type = 'FINISHED' WHERE id = :p"), {"p": alpha["products"][0]})
        c.execute(text(
            "INSERT INTO boms (company_id, parent_product_id, component_product_id, quantity_per, scrap_rate, "
            "created_at, updated_at) VALUES (:c, :p, :k, 2.5, 0.1, now(), now())"
        ), {"c": alpha["company"], "p": alpha["products"][0], "k": alpha["products"][1]})

    # The database refuses another company's component, a self-reference and bad types.
    for sql, params, constraint in (
        ("INSERT INTO boms (company_id, parent_product_id, component_product_id, quantity_per, created_at, updated_at) "
         "VALUES (:c, :p, :k, 1, now(), now())",
         {"c": alpha["company"], "p": alpha["products"][0], "k": beta["products"][0]}, "fk_boms_component"),
        ("INSERT INTO boms (company_id, parent_product_id, component_product_id, quantity_per, created_at, updated_at) "
         "VALUES (:c, :p, :p, 1, now(), now())",
         {"c": alpha["company"], "p": alpha["products"][0]}, "ck_boms_not_self"),
        ("UPDATE products SET product_type = 'KIT' WHERE id = :p", {"p": alpha["products"][1]}, "ck_products_type"),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(sql), params)

    command.upgrade(_config(), "head")
    command.check(_config())

    from sqlalchemy.orm import Session

    from core import services

    with Session(pg) as db:
        rows = {r["product_id"]: r for r in services.inventory_risk_report(db, alpha["company"], breakdown="none")}
        assert rows[alpha["products"][1]]["dependent_demand"] == Decimal("27.7778")  # 10 x 2.5 / 0.9

    command.downgrade(_config(), "0008")
    assert "boms" not in inspect(pg).get_table_names()
    assert "product_type" not in {col["name"] for col in inspect(pg).get_columns("products")}

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM products")).scalar() == 4

    command.upgrade(_config(), "head")
    command.check(_config())

    with pg.connect() as c:
        assert c.execute(text("SELECT DISTINCT product_type FROM products")).scalars().all() == ["RESALE"]


def test_0010_billing_grandfathers_existing_companies(pg):
    """Existing companies get an active UNLIMITED subscription (never locked out); downgrade drops only billing."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0009")
    command.upgrade(_config(), "0010")

    with pg.connect() as c:
        plans = dict(c.execute(text("SELECT code, limits FROM plans")).all())
        assert set(plans) == {"STARTER", "GROWTH", "ENTERPRISE", "UNLIMITED"}
        assert plans["STARTER"]["max_products"] == 500 and plans["ENTERPRISE"]["max_products"] is None

        rows = c.execute(text(
            "SELECT company_id, plan_code, status, provider, trial_ends_at FROM subscriptions ORDER BY company_id"
        )).all()
        assert [tuple(r) for r in rows] == [
            (ids[name]["company"], "UNLIMITED", "active", "none", None) for name in ("Alpha", "Beta")
        ]

    # One subscription per company, and webhook events are unique per provider.
    with pytest.raises(Exception, match="uq_subscriptions_company"):
        with pg.begin() as c:
            c.execute(text(
                "INSERT INTO subscriptions (company_id, plan_code, status, provider, created_at, updated_at) "
                "VALUES (:c, 'STARTER', 'active', 'none', now(), now())"
            ), {"c": ids["Alpha"]["company"]})

    with pytest.raises(Exception, match="uq_billing_events_provider_event"):
        with pg.begin() as c:
            for _ in range(2):
                c.execute(text(
                    "INSERT INTO billing_events (provider, event_id, event_type, outcome, received_at) "
                    "VALUES ('paddle', 'evt_1', 'subscription.created', 'applied', now())"
                ))

    # Atomic usage increments on PostgreSQL (INSERT .. ON CONFLICT DO UPDATE).
    from sqlalchemy.orm import Session

    from core import billing

    with Session(pg) as db:
        cid = ids["Alpha"]["company"]
        assert [billing.increment_usage(db, cid, "api_calls") for _ in range(3)] == [1, 2, 3]
        db.commit()

    command.downgrade(_config(), "0009")
    tables = set(inspect(pg).get_table_names())
    assert not {"plans", "subscriptions", "usage_counters", "billing_events"} & tables
    assert "boms" in tables  # the earlier migration is untouched

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM products")).scalar() == 4  # business data untouched

    command.upgrade(_config(), "head")
    command.check(_config())

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM subscriptions WHERE plan_code = 'UNLIMITED'")).scalar() == 2


def test_0011_jobs_and_alerts(pg):
    """New tables only; tenant keys and the dedupe / run indexes hold on PostgreSQL; clean downgrade."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0010")
    command.upgrade(_config(), "0011")
    alpha, beta = ids["Alpha"], ids["Beta"]
    new = {"job_runs", "risk_snapshots", "risk_snapshot_summaries", "alert_rules", "alerts", "alert_notifications"}
    assert new <= set(inspect(pg).get_table_names())

    with pg.begin() as c:
        rule = c.execute(text(
            "INSERT INTO alert_rules (company_id, name, type, channel, digest, is_active, created_at, updated_at) "
            "VALUES (:c, 'r', 'STOCKOUT_WITHIN_DAYS', 'NONE', false, true, now(), now()) RETURNING id"
        ), {"c": alpha["company"]}).scalar()

    alert_sql = (
        "INSERT INTO alerts (company_id, rule_id, type, dedupe_key, product_id, severity, message, status, "
        "created_at, last_seen_at, notify_attempts) VALUES (:c, :r, 'STOCKOUT_WITHIN_DAYS', 'k', :p, 'WARNING', 'm', "
        ":s, now(), now(), 0)"
    )

    with pg.begin() as c:
        c.execute(text(alert_sql), {"c": alpha["company"], "r": rule, "p": alpha["products"][0], "s": "OPEN"})
        # A resolved alert with the same key is history, not a duplicate.
        c.execute(text(alert_sql), {"c": alpha["company"], "r": rule, "p": alpha["products"][0], "s": "RESOLVED"})

    for params, constraint in (
        ({"c": alpha["company"], "r": rule, "p": alpha["products"][0], "s": "ACKNOWLEDGED"}, "uq_alerts_open_dedupe"),
        ({"c": alpha["company"], "r": rule, "p": beta["products"][0], "s": "RESOLVED"}, "fk_alerts_product"),
        ({"c": beta["company"], "r": rule, "p": beta["products"][0], "s": "RESOLVED"}, "fk_alerts_rule"),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(alert_sql), params)

    run_sql = (
        "INSERT INTO job_runs (company_id, job, run_key, status, trigger, attempts, started_at) "
        "VALUES (:c, 'nightly', '2026-10-17', 'RUNNING', 'cli', 1, now())"
    )

    for company, constraint in ((alpha["company"], "uq_job_runs_company"), (None, "uq_job_runs_global")):
        with pg.begin() as c:
            c.execute(text(run_sql), {"c": company})

        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(run_sql), {"c": company})

    # The nightly job on PostgreSQL (bulk snapshot insert, alerts). The application code
    # matches the head schema, so the job runs at head (later migrations add columns it reads).
    from sqlalchemy.orm import Session

    from core import jobs

    command.upgrade(_config(), "head")

    command.upgrade(_config(), "head")  # the job code needs the head columns

    command.upgrade(_config(), "head")  # the job code needs the head schema

    with Session(pg) as db:
        run = jobs.run_company(db, beta["company"], today=date.today(), trigger="cli")
        assert run.status == "SUCCEEDED", run.error
        assert run.counts["snapshot_rows"] >= 2

    command.downgrade(_config(), "0010")
    assert not new & set(inspect(pg).get_table_names())

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM products")).scalar() == 4

    command.upgrade(_config(), "head")
    command.check(_config())


def test_0013_forecast_accuracy(pg):
    """New tables only: tenant keys, one choice per product, clean downgrade, existing data untouched."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0012")
    new = {"published_forecasts", "forecast_accuracy", "forecast_accuracy_summaries", "product_forecast_models"}
    assert not new & set(inspect(pg).get_table_names())
    command.upgrade(_config(), "0013")
    assert new <= set(inspect(pg).get_table_names())
    alpha, beta = ids["Alpha"], ids["Beta"]

    choice_sql = (
        "INSERT INTO product_forecast_models (company_id, product_id, model, reason, selected_at) "
        "VALUES (:c, :p, :m, 'r', now())"
    )

    with pg.begin() as c:
        c.execute(text(choice_sql), {"c": alpha["company"], "p": alpha["products"][0], "m": "holt"})
        c.execute(text(
            "INSERT INTO published_forecasts (company_id, product_id, generated_at, generated_on, target_date, "
            "horizon, point, lower, upper, model) VALUES (:c, :p, now(), current_date, current_date, 1, 5, 4, 6, 'holt')"
        ), {"c": alpha["company"], "p": alpha["products"][0]})

    for params, constraint in (
        ({"c": alpha["company"], "p": alpha["products"][0], "m": "mean"}, "uq_product_forecast_models_product"),
        ({"c": alpha["company"], "p": beta["products"][0], "m": "mean"}, "fk_product_forecast_models_product"),
        ({"c": alpha["company"], "p": alpha["products"][1], "m": "arima"}, "ck_product_forecast_models_model"),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(choice_sql), params)

    command.downgrade(_config(), "0012")
    assert not new & set(inspect(pg).get_table_names())

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM products")).scalar() == 4

    command.upgrade(_config(), "head")
    command.check(_config())

    with pg.connect() as c:  # the rerun path: tables exist -> upgrade is a no-op, not an error
        assert c.execute(text("SELECT count(*) FROM published_forecasts")).scalar() == 0


# The revision 0012 builds on (re-chain this when 0012 moves).
AI_PREVIOUS = "0011"


def test_0012_ai_settings_default_to_unchanged_behaviour(pg):
    """Existing companies follow AI_PROVIDER with narration and tool calling on; downgrade drops only the columns."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), AI_PREVIOUS)
    command.upgrade(_config(), "0012")

    with pg.connect() as c:
        rows = c.execute(text(
            "SELECT company_id, ai_provider, ai_narration_enabled, ai_tool_calling_enabled "
            "FROM company_settings ORDER BY company_id"
        )).all()
        assert [tuple(r) for r in rows] == [(ids[name]["company"], None, True, True) for name in ("Alpha", "Beta")]

    with pg.begin() as c:
        c.execute(text("UPDATE company_settings SET ai_provider = 'anthropic', ai_narration_enabled = false "
                       "WHERE company_id = :c"), {"c": ids["Alpha"]["company"]})

    with pytest.raises(Exception, match="ck_settings_ai_provider"):
        with pg.begin() as c:
            c.execute(text("UPDATE company_settings SET ai_provider = 'gpt'"))

    command.downgrade(_config(), AI_PREVIOUS)
    columns = {col["name"] for col in inspect(pg).get_columns("company_settings")}
    assert not {"ai_provider", "ai_narration_enabled", "ai_tool_calling_enabled"} & columns
    assert "subscriptions" in inspect(pg).get_table_names()  # the earlier migration is untouched

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM company_settings")).scalar() == 2

    command.upgrade(_config(), "head")
    command.check(_config())

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM company_settings WHERE ai_narration_enabled")).scalar() == 2


def test_0004_downgrade_keeps_preferred_supplier(pg):
    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "head")
    product = ids["Alpha"]["products"][0]

    with pg.connect() as c:
        before = c.execute(text("SELECT supplier_id FROM products WHERE id = :p"), {"p": product}).scalar()

    command.downgrade(_config(), "0003")

    tables = inspect(pg).get_table_names()
    assert "supplier_products" not in tables and "currency_rates" not in tables
    assert "supplier_selection_rule" not in {col["name"] for col in inspect(pg).get_columns("company_settings")}

    with pg.connect() as c:
        assert c.execute(text("SELECT supplier_id FROM products WHERE id = :p"), {"p": product}).scalar() == before

    command.upgrade(_config(), "head")
    command.check(_config())


# The revision 0014 builds on (re-chain this when 0014 moves).
API_PREVIOUS = "0013"


def test_0014_api_keys_and_webhooks(pg):
    """New tables only; unique prefix, composite tenant key and per-endpoint event dedupe hold; clean downgrade."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), API_PREVIOUS)
    command.upgrade(_config(), "0014")
    alpha, beta = ids["Alpha"]["company"], ids["Beta"]["company"]
    new = {"api_keys", "webhook_endpoints", "webhook_deliveries"}
    assert new <= set(inspect(pg).get_table_names())

    key_sql = (
        "INSERT INTO api_keys (company_id, name, prefix, hashed_key, scopes, created_at) "
        "VALUES (:c, 'k', :p, :h, '[\"read\"]', now())"
    )

    with pg.begin() as c:
        c.execute(text(key_sql), {"c": alpha, "p": "0123456789ab", "h": "a" * 64})
        endpoint = c.execute(text(
            "INSERT INTO webhook_endpoints (company_id, url, secret, events, is_active, consecutive_failures, "
            "created_at, updated_at) VALUES (:c, 'https://hooks.example.com/x', 's', '[\"risk.changed\"]', true, 0, "
            "now(), now()) RETURNING id"
        ), {"c": alpha}).scalar()

    with pytest.raises(Exception, match="uq_api_keys_prefix"):
        with pg.begin() as c:
            c.execute(text(key_sql), {"c": beta, "p": "0123456789ab", "h": "b" * 64})

    delivery_sql = (
        "INSERT INTO webhook_deliveries (company_id, endpoint_id, delivery_id, event, event_id, payload, "
        "payload_sha256, payload_size, status, attempts, next_attempt_at, created_at) "
        "VALUES (:c, :e, :d, 'risk.changed', :ev, '{}', :h, 2, 'PENDING', 0, now(), now())"
    )

    with pg.begin() as c:
        c.execute(text(delivery_sql), {"c": alpha, "e": endpoint, "d": "d1", "ev": "evt_1", "h": "0" * 64})

    for params, constraint in (
        ({"c": alpha, "e": endpoint, "d": "d2", "ev": "evt_1", "h": "0" * 64}, "uq_webhook_deliveries_endpoint_event"),
        ({"c": beta, "e": endpoint, "d": "d3", "ev": "evt_2", "h": "0" * 64}, "fk_webhook_deliveries_endpoint"),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(delivery_sql), params)

    command.downgrade(_config(), API_PREVIOUS)
    assert not new & set(inspect(pg).get_table_names())

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM products")).scalar() == 4

    # Re-runnable: upgrading again over existing tables is a no-op.
    command.upgrade(_config(), "head")
    command.downgrade(_config(), API_PREVIOUS)
    command.upgrade(_config(), "head")
    command.check(_config())


INTEGRATIONS_PREVIOUS = "0014"
EXTERNAL_TABLES = ("suppliers", "products", "locations", "purchase_orders")


def test_0015_integrations_and_external_ids(pg):
    """Existing rows keep NULL external ids; uniqueness is per company and source; clean downgrade and re-upgrade."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), INTEGRATIONS_PREVIOUS)
    alpha, beta = ids["Alpha"]["company"], ids["Beta"]["company"]
    command.upgrade(_config(), "0015")
    inspector = inspect(pg)
    assert {"integrations", "sync_runs"} <= set(inspector.get_table_names())

    for table in EXTERNAL_TABLES:
        assert {"external_id", "source"} <= {col["name"] for col in inspector.get_columns(table)}

    with pg.connect() as c:
        # Nothing changed for existing data: both columns are NULL, counts are intact.
        assert c.execute(text("SELECT count(*) FROM products WHERE external_id IS NOT NULL OR source IS NOT NULL")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM products")).scalar() == 4
        assert c.execute(text("SELECT count(*) FROM purchase_orders")).scalar() == 2
        assert c.execute(text("SELECT count(*) FROM demand_history")).scalar() == 20

    supplier_sql = (
        "INSERT INTO suppliers (company_id, name, lead_time, reliability, source, external_id) "
        "VALUES (:c, :n, 5, 0.9, :s, :e)"
    )

    with pg.begin() as c:
        c.execute(text(supplier_sql), {"c": alpha, "n": "S-ext", "s": "csv:1", "e": "X1"})
        c.execute(text(supplier_sql), {"c": beta, "n": "S-ext", "s": "csv:1", "e": "X1"})  # another company: fine
        c.execute(text(supplier_sql), {"c": alpha, "n": "H1", "s": None, "e": None})
        c.execute(text(supplier_sql), {"c": alpha, "n": "H2", "s": None, "e": None})  # NULLs never collide

    for params, constraint in (
        ({"c": alpha, "n": "Dup", "s": "csv:1", "e": "X1"}, "uq_suppliers_company_source_external"),
        ({"c": alpha, "n": "Half", "s": "csv:1", "e": None}, "ck_suppliers_external"),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(supplier_sql), params)

    with pg.begin() as c:
        integration = c.execute(text(
            "INSERT INTO integrations (company_id, type, name, status, settings, cursors, created_at, updated_at) "
            "VALUES (:c, 'csv', 'ERP', 'ACTIVE', '{}', '{}', now(), now()) RETURNING id"
        ), {"c": alpha}).scalar()

    run_sql = (
        "INSERT INTO sync_runs (company_id, integration_id, status, trigger, started_at, errors_total) "
        "VALUES (:c, :i, :s, 'MANUAL', now(), 0)"
    )

    with pg.begin() as c:
        c.execute(text(run_sql), {"c": alpha, "i": integration, "s": "RUNNING"})
        c.execute(text(run_sql), {"c": alpha, "i": integration, "s": "SUCCEEDED"})

    for params, constraint in (
        ({"c": alpha, "i": integration, "s": "RUNNING"}, "uq_sync_runs_running"),  # one running run per integration
        ({"c": beta, "i": integration, "s": "FAILED"}, "fk_sync_runs_integration"),  # composite tenant key
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(run_sql), params)

    command.downgrade(_config(), INTEGRATIONS_PREVIOUS)
    inspector = inspect(pg)
    assert not {"integrations", "sync_runs"} & set(inspector.get_table_names())

    for table in EXTERNAL_TABLES:
        assert not {"external_id", "source"} & {col["name"] for col in inspector.get_columns(table)}

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM products")).scalar() == 4
        assert c.execute(text("SELECT count(*) FROM suppliers")).scalar() == 2 + 4  # the seed's two plus the four inserted above

    # Re-runnable, and the models match the migrations.
    command.upgrade(_config(), "head")
    command.downgrade(_config(), INTEGRATIONS_PREVIOUS)
    command.upgrade(_config(), "head")
    command.check(_config())


def test_0016_shopify_events(pg):
    """The table is tenant-keyed, remembers a webhook id once, cascades with its integration; clean downgrade and re-upgrade."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0015")
    alpha, beta = ids["Alpha"]["company"], ids["Beta"]["company"]
    assert "shopify_events" not in inspect(pg).get_table_names()
    command.upgrade(_config(), "0016")
    assert "shopify_events" in inspect(pg).get_table_names()

    with pg.begin() as c:
        integration = c.execute(text(
            "INSERT INTO integrations (company_id, type, name, status, settings, cursors, created_at, updated_at) "
            "VALUES (:c, 'shopify', 'Shop', 'ACTIVE', '{}', '{}', now(), now()) RETURNING id"
        ), {"c": alpha}).scalar()

    event_sql = (
        "INSERT INTO shopify_events (company_id, integration_id, kind, key, created_at) VALUES (:c, :i, :k, :key, now())"
    )

    with pg.begin() as c:
        c.execute(text(event_sql), {"c": alpha, "i": integration, "k": "WEBHOOK", "key": "wh-1"})
        c.execute(text(event_sql), {"c": alpha, "i": integration, "k": "OAUTH_STATE", "key": "wh-1"})  # another kind: fine

    for params, constraint in (
        ({"c": alpha, "i": integration, "k": "WEBHOOK", "key": "wh-1"}, "uq_shopify_events_key"),  # a webhook id counts once
        ({"c": beta, "i": integration, "k": "WEBHOOK", "key": "wh-2"}, "fk_shopify_events_integration"),  # composite tenant key
        ({"c": alpha, "i": integration, "k": "OTHER", "key": "wh-3"}, "ck_shopify_events_kind"),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(event_sql), params)

    with pg.begin() as c:
        c.execute(text("DELETE FROM integrations WHERE id = :i"), {"i": integration})

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM shopify_events")).scalar() == 0  # cascaded
        assert c.execute(text("SELECT count(*) FROM products")).scalar() == 4  # existing data untouched

    command.downgrade(_config(), "0015")
    assert "shopify_events" not in inspect(pg).get_table_names()
    assert "integrations" in inspect(pg).get_table_names()

    command.upgrade(_config(), "head")
    command.check(_config())
    command.upgrade(_config(), "head")


def test_0017_sso_mfa_scim(pg):
    """Existing users keep signing in as before (no MFA, not break-glass); new tables are tenant-keyed; clean round trip."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0016")
    alpha, beta = ids["Alpha"]["company"], ids["Beta"]["company"]

    with pg.begin() as c:
        for cid, email in ((alpha, "owner@alpha.example.com"), (beta, "owner@beta.example.com")):
            c.execute(text(
                "INSERT INTO users (company_id, email, password_hash, role, is_active, created_at) "
                "VALUES (:c, :e, 'argon2-hash', 'OWNER', true, now())"
            ), {"c": cid, "e": email})

    command.upgrade(_config(), "0017")
    tables = set(inspect(pg).get_table_names())
    assert {"company_domains", "sso_configs", "sso_events", "scim_tokens", "scim_groups", "scim_group_members"} <= tables

    with pg.connect() as c:
        rows = c.execute(text(
            "SELECT email, password_hash, sso_break_glass, mfa_enabled_at, mfa_secret_encrypted FROM users ORDER BY id"
        )).all()
        assert [tuple(r) for r in rows] == [
            ("owner@alpha.example.com", "argon2-hash", False, None, None),
            ("owner@beta.example.com", "argon2-hash", False, None, None),
        ]
        a_user = c.execute(text("SELECT id FROM users WHERE company_id = :c"), {"c": alpha}).scalar()
        b_user = c.execute(text("SELECT id FROM users WHERE company_id = :c"), {"c": beta}).scalar()

    with pg.begin() as c:
        config = c.execute(text(
            "INSERT INTO sso_configs (company_id, name, protocol, is_active, enforce_sso, issuer, attribute_mapping, "
            "default_role, jit_provisioning, created_at, updated_at) VALUES (:c, 'IdP', 'OIDC', true, false, "
            "'https://idp.test', '{}', 'VIEWER', false, now(), now()) RETURNING id"
        ), {"c": alpha}).scalar()
        group = c.execute(text(
            "INSERT INTO scim_groups (company_id, display_name, created_at, updated_at) VALUES (:c, 'Admins', now(), now()) "
            "RETURNING id"
        ), {"c": alpha}).scalar()
        c.execute(text("INSERT INTO scim_group_members (company_id, group_id, user_id) VALUES (:c, :g, :u)"),
                  {"c": alpha, "g": group, "u": a_user})
        c.execute(text(
            "INSERT INTO company_domains (company_id, domain, verification_token, verified_at, created_at) "
            "VALUES (:c, 'alpha.example.com', 't1', now(), now())"
        ), {"c": alpha})
        c.execute(text(
            "INSERT INTO company_domains (company_id, domain, verification_token, created_at) "
            "VALUES (:c, 'alpha.example.com', 't2', now())"
        ), {"c": beta})  # claimed but unverified by another company: allowed

    event_sql = (
        "INSERT INTO sso_events (company_id, sso_config_id, kind, key, expires_at, created_at) "
        "VALUES (:c, :s, :k, :key, now(), now())"
    )

    for sql, params, constraint in (
        (event_sql, {"c": beta, "s": config, "k": "STATE", "key": "k1"}, "fk_sso_events_config"),  # composite tenant key
        (event_sql, {"c": alpha, "s": config, "k": "OTHER", "key": "k1"}, "ck_sso_events_kind"),
        ("INSERT INTO scim_group_members (company_id, group_id, user_id) VALUES (:c, :g, :u)",
         {"c": alpha, "g": group, "u": b_user}, "fk_scim_group_members_user"),  # B's user in A's group
        ("UPDATE company_domains SET verified_at = now() WHERE company_id = :c", {"c": beta}, "uq_company_domains_verified_domain"),
        ("UPDATE sso_configs SET default_role = 'OWNER' WHERE id = :c", {"c": config}, "ck_sso_configs_default_role"),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(sql), params)

    with pg.begin() as c:
        c.execute(text(event_sql), {"c": alpha, "s": config, "k": "SAML_ASSERTION", "key": "a1"})

    with pytest.raises(Exception, match="uq_sso_events_kind_key"):  # a replayed assertion id hits the unique key
        with pg.begin() as c:
            c.execute(text(event_sql), {"c": alpha, "s": config, "k": "SAML_ASSERTION", "key": "a1"})

    with pg.begin() as c:
        c.execute(text("DELETE FROM sso_configs WHERE id = :i"), {"i": config})

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM sso_events")).scalar() == 0  # cascaded
        assert c.execute(text("SELECT count(*) FROM products")).scalar() == 4  # existing data untouched

    command.downgrade(_config(), "0016")
    assert not {"company_domains", "sso_configs", "scim_group_members"} & set(inspect(pg).get_table_names())
    assert "mfa_secret_encrypted" not in {col["name"] for col in inspect(pg).get_columns("users")}

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM users")).scalar() == 2

    command.upgrade(_config(), "head")
    command.check(_config())
    command.upgrade(_config(), "head")


def test_0018_privacy_region_backfill_and_tables(pg, monkeypatch):
    """Existing companies get this stack's region and no pending deletion; new tables round-trip cleanly."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0017")
    alpha = ids["Alpha"]["company"]
    monkeypatch.setenv("DEPLOYMENT_REGION", "eu")
    command.upgrade(_config(), "0018")
    tables = set(inspect(pg).get_table_names())
    assert {"privacy_settings", "company_deletion_log"} <= tables

    with pg.connect() as c:
        rows = c.execute(text("SELECT region, deletion_requested_at, deletion_scheduled_for FROM companies ORDER BY id")).all()
        assert [tuple(r) for r in rows] == [("eu", None, None), ("eu", None, None)]

    with pg.begin() as c:
        c.execute(text(
            "INSERT INTO privacy_settings (company_id, audit_log_retention_days, ip_mask_after_days, updated_at) "
            "VALUES (:c, 365, 30, now())"
        ), {"c": alpha})
        c.execute(text(
            "INSERT INTO company_deletion_log (former_company_id, region, deleted_at, row_counts, total_rows, billing_status) "
            "VALUES (999, 'eu', now(), '{}', 0, 'NOT_NEEDED')"
        ))

    for sql, constraint in (
        ("INSERT INTO privacy_settings (company_id, ip_mask_after_days, updated_at) VALUES (:c, 0, now())", "ck_privacy_settings_ip_mask"),
        ("INSERT INTO companies (name, is_active, created_at) VALUES ('NoRegion', true, now())", "region"),
        ("INSERT INTO company_deletion_log (former_company_id, region, deleted_at, row_counts, total_rows, billing_status) "
         "VALUES (1, 'eu', now(), '{}', 0, 'MAYBE')", "ck_company_deletion_log_billing"),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(sql), {"c": ids["Beta"]["company"]})

    with pg.begin() as c:  # the settings go with their company (ON DELETE CASCADE); the log has no foreign key
        c.execute(text("DELETE FROM privacy_settings WHERE company_id = :c"), {"c": alpha})

    command.downgrade(_config(), "0017")
    assert not {"privacy_settings", "company_deletion_log"} & set(inspect(pg).get_table_names())
    assert "region" not in {col["name"] for col in inspect(pg).get_columns("companies")}

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM companies")).scalar() == 2
        assert c.execute(text("SELECT count(*) FROM products")).scalar() == 4

    command.upgrade(_config(), "head")
    command.check(_config())
    command.upgrade(_config(), "head")


def test_0019_network_map_columns_cache_and_downgrade(pg):
    """Existing suppliers and locations get empty address / position columns; coordinates are range-checked."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0018")
    alpha, beta = ids["Alpha"]["company"], ids["Beta"]["company"]

    with pg.connect() as c:
        suppliers = c.execute(text("SELECT count(*) FROM suppliers")).scalar()
        locations = c.execute(text("SELECT count(*) FROM locations")).scalar()

    command.upgrade(_config(), "0019")
    inspector = inspect(pg)
    supplier_columns = {col["name"] for col in inspector.get_columns("suppliers")}
    location_columns = {col["name"] for col in inspector.get_columns("locations")}
    assert {"address", "city", "postal_code", "country", "latitude", "longitude", "geocoded_at", "geocode_source"} <= supplier_columns
    assert {"address", "postal_code", "geocoded_at", "geocode_source"} <= location_columns
    assert "geocode_cache" in inspector.get_table_names()

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM suppliers")).scalar() == suppliers
        assert c.execute(text("SELECT count(*) FROM locations")).scalar() == locations
        assert c.execute(text(
            "SELECT count(*) FROM suppliers WHERE latitude IS NOT NULL OR longitude IS NOT NULL OR geocode_source IS NOT NULL"
        )).scalar() == 0

    with pg.connect() as c:
        supplier = c.execute(text("SELECT id FROM suppliers WHERE company_id = :c ORDER BY id LIMIT 1"), {"c": alpha}).scalar()

    with pg.begin() as c:
        c.execute(text("UPDATE suppliers SET latitude = 24.86, longitude = 67.0, geocode_source = 'manual' WHERE id = :s"), {"s": supplier})
        c.execute(text(
            "INSERT INTO geocode_cache (company_id, provider, lookup_key, latitude, longitude, created_at) "
            "VALUES (:c, 'nominatim', :k, 1.5, 2.5, now())"
        ), {"c": alpha, "k": "a" * 64})
        c.execute(text(
            "INSERT INTO geocode_cache (company_id, provider, lookup_key, created_at) VALUES (:c, 'nominatim', :k, now())"
        ), {"c": alpha, "k": "b" * 64})

    for sql, constraint in (
        ("UPDATE suppliers SET latitude = 91 WHERE id = :s", "ck_supplier_latitude"),
        ("UPDATE suppliers SET longitude = -181 WHERE id = :s", "ck_supplier_longitude"),
        ("INSERT INTO geocode_cache (company_id, provider, lookup_key, created_at) VALUES (:c, 'nominatim', :k, now())", "uq_geocode_cache"),
        ("INSERT INTO geocode_cache (company_id, provider, lookup_key, latitude, created_at) VALUES (:c, 'x', 'k', 1, now())", "ck_geocode_cache_coordinates"),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(sql), {"s": supplier, "c": alpha, "k": "a" * 64})

    with pytest.raises(Exception, match="geocode_cache_company_id_fkey"):
        with pg.begin() as c:
            c.execute(text(
                "INSERT INTO geocode_cache (company_id, provider, lookup_key, created_at) VALUES (999999, 'x', 'k', now())"
            ))

    assert beta != alpha

    command.downgrade(_config(), "0018")
    inspector = inspect(pg)
    assert "geocode_cache" not in inspector.get_table_names()
    assert not {"latitude", "longitude", "geocode_source", "address"} & {col["name"] for col in inspector.get_columns("suppliers")}
    assert not {"address", "postal_code", "geocode_source"} & {col["name"] for col in inspector.get_columns("locations")}
    # Locations keep the coordinates they always had.
    assert {"latitude", "longitude", "city"} <= {col["name"] for col in inspector.get_columns("locations")}

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM suppliers")).scalar() == suppliers

    command.upgrade(_config(), "head")
    command.check(_config())
    command.upgrade(_config(), "head")


def test_0020_external_signals_tables_and_alert_type(pg):
    """New tables are empty (nothing changes for existing companies); EXTERNAL_EVENT rules are accepted, then removed on downgrade."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0019")
    alpha, beta = ids["Alpha"]["company"], ids["Beta"]["company"]

    with pg.begin() as c:
        c.execute(text(
            "INSERT INTO alert_rules (company_id, name, type, channel, digest, is_active, created_at, updated_at) "
            "VALUES (:c, 'Old', 'PO_OVERDUE', 'NONE', false, true, now(), now())"
        ), {"c": alpha})

    with pytest.raises(Exception, match="ck_alert_rules_type"):
        with pg.begin() as c:
            c.execute(text(
                "INSERT INTO alert_rules (company_id, name, type, channel, digest, is_active, created_at, updated_at) "
                "VALUES (:c, 'New', 'EXTERNAL_EVENT', 'NONE', false, true, now(), now())"
            ), {"c": alpha})

    command.upgrade(_config(), "0020")
    inspector = inspect(pg)
    assert {"external_events", "signal_matches", "signal_fetch_state", "signal_settings"} <= set(inspector.get_table_names())

    with pg.connect() as c:
        for table in ("external_events", "signal_matches", "signal_fetch_state", "signal_settings"):
            assert c.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 0, table  # noqa: S608

        assert c.execute(text("SELECT count(*) FROM alert_rules WHERE type = 'PO_OVERDUE'")).scalar() == 1
        supplier = c.execute(text("SELECT id FROM suppliers WHERE company_id = :c ORDER BY id LIMIT 1"), {"c": alpha}).scalar()
        other = c.execute(text("SELECT id FROM suppliers WHERE company_id = :c ORDER BY id LIMIT 1"), {"c": beta}).scalar()

    with pg.begin() as c:
        c.execute(text(
            "INSERT INTO alert_rules (company_id, name, type, channel, digest, is_active, created_at, updated_at) "
            "VALUES (:c, 'New', 'EXTERNAL_EVENT', 'NONE', false, true, now(), now())"
        ), {"c": alpha})
        event = c.execute(text(
            "INSERT INTO external_events (provider, external_id, type, severity, title, latitude, longitude, fetched_at, created_at) "
            "VALUES ('gdacs', 'FL1', 'DISASTER', 'CRITICAL', 'Red flood', 24.9, 67.2, now(), now()) RETURNING id"
        )).scalar()
        c.execute(text(
            "INSERT INTO signal_matches (company_id, event_id, supplier_id, match_kind, distance_km, created_at, last_seen_at) "
            "VALUES (:c, :e, :s, 'RADIUS', 12.5, now(), now())"
        ), {"c": alpha, "e": event, "s": supplier})
        c.execute(text("INSERT INTO signal_settings (company_id, updated_at) VALUES (:c, now())"), {"c": alpha})

    with pg.connect() as c:
        weight, enabled, minimum = c.execute(text(
            "SELECT external_risk_weight, enabled, alert_min_severity FROM signal_settings WHERE company_id = :c"), {"c": alpha}
        ).one()
        assert (weight, enabled, minimum) == (0.2, True, "WARNING")

    for sql, constraint, params in (
        ("INSERT INTO external_events (provider, external_id, type, severity, title, fetched_at, created_at) "
         "VALUES ('gdacs', 'FL1', 'DISASTER', 'CRITICAL', 'dup', now(), now())", "uq_external_events_global", {}),
        ("INSERT INTO external_events (provider, external_id, type, severity, title, fetched_at, created_at) "
         "VALUES ('x', '1', 'BOGUS', 'CRITICAL', 't', now(), now())", "ck_external_events_type", {}),
        ("INSERT INTO external_events (provider, external_id, type, severity, title, latitude, fetched_at, created_at) "
         "VALUES ('x', '2', 'NEWS', 'INFO', 't', 5, now(), now())", "ck_external_events_coordinates", {}),
        ("INSERT INTO signal_matches (company_id, event_id, supplier_id, match_kind, created_at, last_seen_at) "
         "VALUES (:c, :e, :s, 'COUNTRY', now(), now())", "uq_signal_matches_supplier", {"c": alpha, "e": event, "s": supplier}),
        ("INSERT INTO signal_matches (company_id, event_id, match_kind, created_at, last_seen_at) "
         "VALUES (:c, :e, 'COUNTRY', now(), now())", "ck_signal_matches_node", {"c": alpha, "e": event}),
        # A company cannot match another company's supplier (composite tenant key).
        ("INSERT INTO signal_matches (company_id, event_id, supplier_id, match_kind, created_at, last_seen_at) "
         "VALUES (:c, :e, :s, 'COUNTRY', now(), now())", "fk_signal_matches_supplier", {"c": alpha, "e": event, "s": other}),
        ("UPDATE signal_settings SET external_risk_weight = 1.5 WHERE company_id = :c", "ck_signal_settings_weight", {"c": alpha}),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(sql), params)

    with pg.begin() as c:  # deleting the event removes its matches
        c.execute(text("DELETE FROM external_events WHERE id = :e"), {"e": event})

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM signal_matches")).scalar() == 0

    command.downgrade(_config(), "0019")
    inspector = inspect(pg)
    assert not {"external_events", "signal_matches", "signal_fetch_state", "signal_settings"} & set(inspector.get_table_names())

    with pg.connect() as c:
        assert [r[0] for r in c.execute(text("SELECT type FROM alert_rules WHERE company_id = :c"), {"c": alpha})] == ["PO_OVERDUE"]

    command.upgrade(_config(), "head")
    command.check(_config())
    command.upgrade(_config(), "head")


def test_0021_tariff_columns_duty_rates_and_downgrade(pg):
    """Existing rows keep working (no origin, no freight, CIF basis); the new checks hold; downgrade drops it all."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0020")
    alpha = ids["Alpha"]["company"]

    with pg.connect() as c:
        counts = {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in ("products", "supplier_products", "company_settings")}  # noqa: S608

    assert counts["products"] and counts["supplier_products"] and counts["company_settings"]

    command.upgrade(_config(), "0021")
    inspector = inspect(pg)
    assert {"country_of_origin", "hs_code"} <= {c["name"] for c in inspector.get_columns("products")}
    assert {"country_of_origin", "hs_code", "freight_per_unit", "insurance_percent", "other_fees_per_unit"} <= {
        c["name"] for c in inspector.get_columns("supplier_products")}
    assert {"default_destination_country", "duty_basis"} <= {c["name"] for c in inspector.get_columns("company_settings")}
    assert "duty_rates" in inspector.get_table_names()

    with pg.connect() as c:
        for table, count in counts.items():
            assert c.execute(text(f"SELECT count(*) FROM {table}")).scalar() == count  # noqa: S608

        assert c.execute(text("SELECT count(*) FROM duty_rates")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM products WHERE country_of_origin IS NOT NULL OR hs_code IS NOT NULL")).scalar() == 0
        assert c.execute(text(
            "SELECT count(*) FROM supplier_products WHERE freight_per_unit IS NOT NULL OR insurance_percent IS NOT NULL "
            "OR other_fees_per_unit IS NOT NULL OR country_of_origin IS NOT NULL")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM company_settings WHERE duty_basis <> 'CIF' OR default_destination_country IS NOT NULL")).scalar() == 0
        offer = c.execute(text("SELECT id FROM supplier_products WHERE company_id = :c LIMIT 1"), {"c": alpha}).scalar()

    insert = (
        "INSERT INTO duty_rates (company_id, hs_code_prefix, origin_country, destination_country, rate_percent, "
        "effective_from, effective_to, created_at, updated_at) VALUES (:c, '8501', :o, :d, :r, :f, :t, now(), now())"
    )
    good = {"c": alpha, "o": "CN", "d": "US", "r": 7.5, "f": date(2026, 1, 1), "t": None}

    with pg.begin() as c:
        c.execute(text(insert), good)
        c.execute(text("UPDATE supplier_products SET freight_per_unit = 1.5, insurance_percent = 2.25, hs_code = '850110' WHERE id = :o"), {"o": offer})

    for sql, params, constraint in (
        (insert, {**good, "r": 1001}, "ck_duty_rates_rate"),
        (insert, {**good, "r": -1}, "ck_duty_rates_rate"),
        (insert, {**good, "t": date(2025, 1, 1)}, "ck_duty_rates_window"),
        (insert, {**good, "d": "CN"}, "ck_duty_rates_countries"),
        (insert, {**good, "c": 999999}, "duty_rates_company_id_fkey"),
        ("UPDATE supplier_products SET insurance_percent = 101 WHERE id = :o", {"o": offer}, "ck_supplier_products_insurance"),
        ("UPDATE supplier_products SET freight_per_unit = -1 WHERE id = :o", {"o": offer}, "ck_supplier_products_freight"),
        ("UPDATE supplier_products SET other_fees_per_unit = -1 WHERE id = :o", {"o": offer}, "ck_supplier_products_fees"),
        ("UPDATE company_settings SET duty_basis = 'DDP' WHERE company_id = :c", {"c": alpha}, "ck_settings_duty_basis"),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(sql), params)

    command.downgrade(_config(), "0020")
    inspector = inspect(pg)
    assert "duty_rates" not in inspector.get_table_names()
    assert not {"country_of_origin", "hs_code"} & {c["name"] for c in inspector.get_columns("products")}
    assert not {"freight_per_unit", "insurance_percent", "other_fees_per_unit", "hs_code"} & {c["name"] for c in inspector.get_columns("supplier_products")}
    assert not {"default_destination_country", "duty_basis"} & {c["name"] for c in inspector.get_columns("company_settings")}

    with pg.connect() as c:
        for table, count in counts.items():
            assert c.execute(text(f"SELECT count(*) FROM {table}")).scalar() == count  # noqa: S608

    command.upgrade(_config(), "head")
    command.check(_config())
    command.upgrade(_config(), "head")


def test_0022_emissions_columns_tables_and_downgrade(pg):
    """Existing rows keep working (no category, no weight); the new checks and tenant keys hold; downgrade drops it all."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0021")
    alpha, beta = ids["Alpha"]["company"], ids["Beta"]["company"]

    with pg.connect() as c:
        products = c.execute(text("SELECT count(*) FROM products")).scalar()
        supplier = c.execute(text("SELECT id FROM suppliers WHERE company_id = :c LIMIT 1"), {"c": alpha}).scalar()
        beta_supplier = c.execute(text("SELECT id FROM suppliers WHERE company_id = :c LIMIT 1"), {"c": beta}).scalar()
        location = c.execute(text("SELECT id FROM locations WHERE company_id = :c LIMIT 1"), {"c": alpha}).scalar()
        product = c.execute(text("SELECT id FROM products WHERE company_id = :c LIMIT 1"), {"c": alpha}).scalar()

    assert products

    command.upgrade(_config(), "0022")
    inspector = inspect(pg)
    assert {"category", "weight_kg"} <= {c["name"] for c in inspector.get_columns("products")}
    assert {"emission_factors", "supplier_lanes"} <= set(inspector.get_table_names())

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM products")).scalar() == products
        assert c.execute(text("SELECT count(*) FROM products WHERE category IS NOT NULL OR weight_kg IS NOT NULL")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM emission_factors")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM supplier_lanes")).scalar() == 0

    factor = (
        "INSERT INTO emission_factors (company_id, kind, category, mode, country, unit, currency, value, valid_from, valid_to, "
        "created_at, updated_at) VALUES (:c, :k, :cat, :m, NULL, 'u', :cur, :v, :f, :t, now(), now())"
    )
    spend = {"c": alpha, "k": "SPEND", "cat": "Widgets", "m": None, "cur": "USD", "v": 0.5, "f": None, "t": None}
    transport = {"c": alpha, "k": "TRANSPORT", "cat": None, "m": "SEA", "cur": None, "v": 0.01, "f": None, "t": None}
    lane = (
        "INSERT INTO supplier_lanes (company_id, supplier_id, location_id, mode, distance_km, created_at, updated_at) "
        "VALUES (:c, :s, :l, :m, :d, now(), now())"
    )
    good_lane = {"c": alpha, "s": supplier, "l": location, "m": "ROAD", "d": 120.5}

    with pg.begin() as c:
        c.execute(text(factor), spend)
        c.execute(text(factor), transport)
        c.execute(text(lane), good_lane)
        c.execute(text("UPDATE products SET category = 'Widgets', weight_kg = 0.25 WHERE id = :p"), {"p": product})

    for sql, params, constraint in (
        (factor, {**spend, "k": "OTHER"}, "ck_emission_factors_kind"),
        (factor, {**spend, "cat": None}, "ck_emission_factors_shape"),
        (factor, {**spend, "cur": None}, "ck_emission_factors_shape"),
        (factor, {**transport, "m": None}, "ck_emission_factors_shape"),
        (factor, {**transport, "cat": "Widgets"}, "ck_emission_factors_shape"),
        (factor, {**transport, "m": "ROCKET"}, "ck_emission_factors_mode"),
        (factor, {**spend, "v": -1}, "ck_emission_factors_value"),
        (factor, {**spend, "f": date(2026, 2, 1), "t": date(2026, 1, 1)}, "ck_emission_factors_window"),
        (factor, {**spend, "c": 999999}, "emission_factors_company_id_fkey"),
        (lane, {**good_lane, "l": location}, "uq_supplier_lanes_pair"),
        (lane, {**good_lane, "s": beta_supplier}, "fk_supplier_lanes_supplier"),
        (lane, {**good_lane, "m": "BOAT"}, "ck_supplier_lanes_mode"),
        (lane, {**good_lane, "d": 0}, "ck_supplier_lanes_distance"),
        ("UPDATE products SET weight_kg = 0 WHERE id = :p", {"p": product}, "ck_products_weight"),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(sql), params)

    # Deleting a supplier removes its lanes.
    with pg.begin() as c:
        c.execute(text("DELETE FROM supplier_lanes WHERE company_id = :c"), {"c": alpha})
        c.execute(text(lane), good_lane)
        c.execute(text("DELETE FROM purchase_orders WHERE supplier_id = :s"), {"s": supplier})
        c.execute(text("UPDATE products SET supplier_id = NULL WHERE supplier_id = :s"), {"s": supplier})
        c.execute(text("DELETE FROM suppliers WHERE id = :s"), {"s": supplier})

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM supplier_lanes")).scalar() == 0

    command.downgrade(_config(), "0021")
    inspector = inspect(pg)
    assert not {"emission_factors", "supplier_lanes"} & set(inspector.get_table_names())
    assert not {"category", "weight_kg"} & {c["name"] for c in inspector.get_columns("products")}

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM products")).scalar() == products

    command.upgrade(_config(), "head")
    command.check(_config())
    command.upgrade(_config(), "head")


def test_0023_roi_tables_settings_column_and_downgrade(pg):
    """Existing companies get the email setting switched on and no baseline; the checks and tenant keys hold."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0022")
    alpha, beta = ids["Alpha"]["company"], ids["Beta"]["company"]

    command.upgrade(_config(), "0023")
    inspector = inspect(pg)
    assert {"roi_baselines", "roi_monthly"} <= set(inspector.get_table_names())
    assert "roi_email_enabled" in {c["name"] for c in inspector.get_columns("company_settings")}

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM company_settings WHERE roi_email_enabled")).scalar() == 2
        assert c.execute(text("SELECT count(*) FROM roi_baselines")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM roi_monthly")).scalar() == 0

    baseline = (
        "INSERT INTO roi_baselines (company_id, captured_at, as_of, source, method_version, base_currency, inventory_value, "
        "excess_value, excess_cover_days, products, products_valued, products_with_demand) "
        "VALUES (:c, now(), current_date, :s, '1', 'USD', :v, :e, 30, 2, 2, 2)"
    )
    good = {"c": alpha, "s": "IMPORT", "v": 100, "e": 10}
    monthly = "INSERT INTO roi_monthly (company_id, month, metrics, computed_at) VALUES (:c, :m, '{}', now())"

    with pg.begin() as c:
        c.execute(text(baseline), good)
        c.execute(text(monthly), {"c": alpha, "m": date(2026, 9, 1)})

    for sql, params, constraint in (
        (baseline, good, "uq_roi_baselines_company"),
        (baseline, {**good, "c": beta, "s": "GUESS"}, "ck_roi_baselines_source"),
        (baseline, {**good, "c": beta, "v": -1}, "ck_roi_baselines_values"),
        (baseline, {**good, "c": 999999}, "roi_baselines_company_id_fkey"),
        (monthly, {"c": alpha, "m": date(2026, 9, 1)}, "uq_roi_monthly_company_month"),
        (monthly, {"c": 999999, "m": date(2026, 9, 1)}, "roi_monthly_company_id_fkey"),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(sql), params)

    command.downgrade(_config(), "0022")
    inspector = inspect(pg)
    assert not {"roi_baselines", "roi_monthly"} & set(inspector.get_table_names())
    assert "roi_email_enabled" not in {c["name"] for c in inspector.get_columns("company_settings")}

    command.upgrade(_config(), "head")
    command.check(_config())
    command.upgrade(_config(), "head")


def test_0024_po_statuses_workflow_tables_and_downgrade(pg):
    """OPEN becomes SENT, RECEIVED gets its received quantity; new checks and tenant keys hold; downgrade maps back."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0023")
    alpha, beta = ids["Alpha"]["company"], ids["Beta"]["company"]
    product, beta_product = ids["Alpha"]["products"][0], ids["Beta"]["products"][0]
    po = (
        "INSERT INTO purchase_orders (company_id, product_id, quantity, order_date, expected_date, status, created_at) "
        "VALUES (:c, :p, :q, current_date, current_date + 3, :s, now()) RETURNING id"
    )

    with pg.begin() as c:
        received = c.execute(text(po), {"c": alpha, "p": product, "q": 40, "s": "RECEIVED"}).scalar()
        cancelled = c.execute(text(po), {"c": alpha, "p": product, "q": 5, "s": "CANCELLED"}).scalar()
        messy = c.execute(text(po), {"c": alpha, "p": product, "q": 7, "s": " open "}).scalar()
        lost = c.execute(text(po), {"c": alpha, "p": product, "q": 1, "s": "LOST"}).scalar()

    # An unknown status stops the migration before anything changes.
    with pytest.raises(Exception, match="cannot map"):
        command.upgrade(_config(), "0024")

    with pg.begin() as c:
        assert c.execute(text("SELECT status FROM purchase_orders WHERE id = :i"), {"i": received}).scalar() == "RECEIVED"
        c.execute(text("UPDATE purchase_orders SET status = 'CANCELLED' WHERE id = :i"), {"i": lost})

    command.upgrade(_config(), "0024")
    inspector = inspect(pg)
    assert {"purchase_order_events", "po_approval_rules", "supplier_contacts", "supplier_portal_sessions"} <= set(inspector.get_table_names())

    with pg.connect() as c:
        rows = {r.id: (r.status, r.quantity_received) for r in c.execute(text("SELECT id, status, quantity_received FROM purchase_orders"))}
        assert rows[received] == ("RECEIVED", 40) and rows[cancelled] == ("CANCELLED", 0) and rows[messy] == ("SENT", 0)
        assert sum(1 for s, _ in rows.values() if s == "SENT") == 3  # both legacy OPEN orders and the messy one
        assert c.execute(text("SELECT count(*) FROM purchase_order_events")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM company_settings WHERE po_approval_segregation")).scalar() == 2
        supplier = c.execute(text("SELECT id FROM suppliers WHERE company_id = :c"), {"c": alpha}).scalar()
        beta_supplier = c.execute(text("SELECT id FROM suppliers WHERE company_id = :c"), {"c": beta}).scalar()
        beta_order = c.execute(text("SELECT id FROM purchase_orders WHERE company_id = :c"), {"c": beta}).scalar()

    contact = (
        "INSERT INTO supplier_contacts (company_id, supplier_id, email, is_active, failed_logins, session_version, created_at) "
        "VALUES (:c, :s, :e, true, 0, 0, now()) RETURNING id"
    )
    event = (
        "INSERT INTO purchase_order_events (company_id, purchase_order_id, action, to_status, actor_type, created_at) "
        "VALUES (:c, :o, 'CREATE', 'DRAFT', :t, now())"
    )

    with pg.begin() as c:
        c.execute(text(contact), {"c": alpha, "s": supplier, "e": "rep@s.example.com"})
        c.execute(text(event), {"c": alpha, "o": received, "t": "SYSTEM"})
        c.execute(text(
            "INSERT INTO users (company_id, email, password_hash, role, is_active, created_at) "
            "VALUES (:c, 'buyer@alpha.example.com', 'x', 'BUYER', true, now())"
        ), {"c": alpha})
        c.execute(text(po), {"c": alpha, "p": product, "q": 9, "s": "DRAFT"})
        partial = c.execute(text(po), {"c": alpha, "p": product, "q": 10, "s": "PARTIALLY_RECEIVED"}).scalar()
        c.execute(text("UPDATE purchase_orders SET quantity_received = 4 WHERE id = :i"), {"i": partial})

    for sql, params, constraint in (
        ("UPDATE purchase_orders SET status = 'OPEN' WHERE id = :i", {"i": received}, "ck_purchase_orders_status"),
        ("UPDATE purchase_orders SET quantity_received = 41 WHERE id = :i", {"i": received}, "ck_purchase_orders_quantity_received"),
        ("INSERT INTO po_approval_rules (company_id, min_amount, required_role, is_active, created_at, updated_at) "
         "VALUES (:c, 1, 'BUYER', true, now(), now())", {"c": alpha}, "ck_po_approval_rules_role"),
        (contact, {"c": alpha, "s": supplier, "e": "rep@s.example.com"}, "uq_supplier_contacts_company_email"),
        (contact, {"c": alpha, "s": beta_supplier, "e": "x@s.example.com"}, "fk_supplier_contacts_supplier"),
        (event, {"c": alpha, "o": beta_order, "t": "SYSTEM"}, "fk_purchase_order_events_order"),
        (event, {"c": alpha, "o": received, "t": "ROBOT"}, "ck_purchase_order_events_actor_type"),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(sql), params)

    assert beta_product

    command.downgrade(_config(), "0023")
    inspector = inspect(pg)
    assert not {"purchase_order_events", "po_approval_rules", "supplier_contacts", "supplier_portal_sessions"} & set(inspector.get_table_names())
    assert "quantity_received" not in {col["name"] for col in inspector.get_columns("purchase_orders")}

    with pg.connect() as c:
        statuses = {r.id: (r.status, r.quantity) for r in c.execute(text("SELECT id, status, quantity FROM purchase_orders"))}
        assert statuses[messy] == ("OPEN", 7) and statuses[received] == ("RECEIVED", 40) and statuses[partial] == ("OPEN", 6)
        assert {s for s, _ in statuses.values()} <= {"OPEN", "RECEIVED", "CANCELLED"}
        assert c.execute(text("SELECT role FROM users WHERE email = 'buyer@alpha.example.com'")).scalar() == "VIEWER"

    command.upgrade(_config(), "head")
    command.check(_config())
    command.upgrade(_config(), "head")


def test_0025_saved_scenarios_table_checks_tenant_keys_and_downgrade(pg):
    """The table starts empty; scope, status and progress checks and the composite tenant keys hold; downgrade drops it."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0024")
    alpha, beta = ids["Alpha"]["company"], ids["Beta"]["company"]
    alpha_product, beta_product = ids["Alpha"]["products"][0], ids["Beta"]["products"][0]
    assert "scenarios" not in inspect(pg).get_table_names()

    command.upgrade(_config(), "0025")
    assert "scenarios" in inspect(pg).get_table_names()

    with pg.connect() as c:
        assert c.execute(text("SELECT count(*) FROM scenarios")).scalar() == 0

    insert = (
        "INSERT INTO scenarios (company_id, name, scope, product_id, kind, parameters, status, visibility, progress, created_at, updated_at) "
        "VALUES (:c, 'S', :scope, :p, :kind, '{}', :status, 'PRIVATE', :progress, now(), now())"
    )
    good = {"c": alpha, "scope": "PRODUCT", "p": alpha_product, "kind": "SIMULATION", "status": "QUEUED", "progress": 10}

    with pg.begin() as c:
        c.execute(text(insert), good)

    for params, constraint in (
        ({**good, "scope": "GALAXY"}, "ck_scenarios_scope"),
        ({**good, "kind": "TARIFF"}, "ck_scenarios_kind"),
        ({**good, "status": "PAUSED"}, "ck_scenarios_status"),
        ({**good, "progress": 101}, "ck_scenarios_progress"),
        ({**good, "scope": "NETWORK"}, "ck_scenarios_scope_ids"),  # a network scenario has no product
        ({**good, "p": None}, "ck_scenarios_scope_ids"),  # a product scenario needs one
        ({**good, "p": beta_product}, "fk_scenarios_product"),  # another company's product
        ({**good, "c": 999999, "scope": "NETWORK", "p": None}, "scenarios_company_id_fkey"),
    ):
        with pytest.raises(Exception, match=constraint):
            with pg.begin() as c:
                c.execute(text(insert), params)

    assert beta

    command.downgrade(_config(), "0024")
    assert "scenarios" not in inspect(pg).get_table_names()

    command.upgrade(_config(), "head")
    command.check(_config())
    command.upgrade(_config(), "head")


def test_0027_existing_users_stay_verified_and_downgrade(pg):
    """Every user from before 0027 is verified (nobody locked out); the token hash is unique; downgrade drops the columns."""

    with pg.begin() as c:
        ids = _seed_legacy(c)

    command.upgrade(_config(), "0026")
    alpha = ids["Alpha"]["company"]

    with pg.begin() as c:
        c.execute(text(
            "INSERT INTO users (company_id, email, password_hash, role, is_active, created_at) "
            "VALUES (:c, 'old@alpha.example', 'x', 'OWNER', true, '2025-01-02 03:04:05')"
        ), {"c": alpha})

    command.upgrade(_config(), "0027")
    columns = {c["name"] for c in inspect(pg).get_columns("users")}
    assert {"email_verified_at", "email_verification_token_hash", "email_verification_sent_at"} <= columns

    with pg.connect() as c:
        row = c.execute(text(
            "SELECT email_verified_at, email_verification_token_hash, email_verification_sent_at FROM users "
            "WHERE email = 'old@alpha.example'"
        )).one()
        assert str(row[0]) == "2025-01-02 03:04:05" and row[1] is None and row[2] is None
        assert c.execute(text("SELECT count(*) FROM users WHERE email_verified_at IS NULL")).scalar() == 0

    with pg.begin() as c:
        c.execute(text("UPDATE users SET email_verification_token_hash = 'h' WHERE email = 'old@alpha.example'"))

    with pytest.raises(Exception, match="uq_users_email_verification_token"):
        with pg.begin() as c:
            c.execute(text(
                "INSERT INTO users (company_id, email, password_hash, role, is_active, created_at, email_verification_token_hash) "
                "VALUES (:c, 'new@alpha.example', 'x', 'OWNER', true, now(), 'h')"
            ), {"c": alpha})

    command.downgrade(_config(), "0026")
    columns = {c["name"] for c in inspect(pg).get_columns("users")}
    assert not {"email_verified_at", "email_verification_token_hash", "email_verification_sent_at"} & columns

    command.upgrade(_config(), "head")
    command.check(_config())
