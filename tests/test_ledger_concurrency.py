"""
Inventory ledger under real concurrency, against PostgreSQL (SQLite cannot
lock rows). Needs the same DISPOSABLE database as the migration tests:
    MIGRATION_TEST_DATABASE_URL=postgresql://...      (skipped when not set)
"""

import threading

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from database.region import deployment_region
from tests.test_migrations import URL, _config

pytestmark = pytest.mark.skipif(not URL, reason="MIGRATION_TEST_DATABASE_URL not set")


@pytest.fixture
def pg_sessions():
    engine = create_engine(URL, pool_size=10)

    with engine.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE"))
        c.execute(text("CREATE SCHEMA public"))

    command.upgrade(_config(), "head")

    with engine.begin() as c:
        company = c.execute(
            text(
                "INSERT INTO companies (name, is_active, created_at, region) "
                "VALUES ('Race Co', true, now(), :r) RETURNING id"
            ),
            {"r": deployment_region()},
        ).scalar()
        c.execute(text("INSERT INTO company_settings (company_id) VALUES (:c)"), {"c": company})
        product = c.execute(
            text(
                "INSERT INTO products (company_id, product_code, name, inventory, daily_demand, price, base_uom, "
                "price_currency, cost_currency) VALUES (:c, 'P1', 'Part', 0, 1, 1, 'EA', 'USD', 'USD') RETURNING id"
            ),
            {"c": company},
        ).scalar()
        sites = [
            c.execute(
                text(
                    "INSERT INTO locations (company_id, code, name, type, is_active, created_at) "
                    "VALUES (:c, :code, :code, 'DC', true, now()) RETURNING id"
                ),
                {"c": company, "code": code},
            ).scalar()
            for code in ("A", "B")
        ]

    yield sessionmaker(bind=engine), company, product, sites
    engine.dispose()


def _race(workers):
    """Run the callables at the same moment; re-raise the first error."""

    barrier = threading.Barrier(len(workers))
    errors = []

    def run(work):
        try:
            barrier.wait(timeout=10)
            work()
        except Exception as exc:  # collected and re-raised in the test thread
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(w,)) for w in workers]

    for t in threads:
        t.start()

    for t in threads:
        t.join(timeout=60)

    if errors:
        raise errors[0]


def _on_hand(Session, product, location):
    with Session() as db:
        return db.execute(
            text("SELECT on_hand FROM inventory_levels WHERE product_id = :p AND location_id = :l"),
            {"p": product, "l": location},
        ).scalar()


def _balances(Session, product, location):
    with Session() as db:
        return [
            (row.quantity, row.balance_after)
            for row in db.execute(
                text(
                    "SELECT quantity, balance_after FROM inventory_transactions "
                    "WHERE product_id = :p AND location_id = :l ORDER BY id"
                ),
                {"p": product, "l": location},
            )
        ]


def test_two_first_receipts_at_once(pg_sessions):
    """Both race to create the (missing) stock row; neither is lost, neither fails."""

    from core import ledger

    Session, company, product, (site, _) = pg_sessions

    def receive(quantity):
        def work():
            with Session() as db:
                ledger.post(db, company, product, site, "RECEIPT", quantity, user_id=None, reference_type="TEST")
                db.commit()

        return work

    _race([receive(10), receive(5)])

    assert _on_hand(Session, product, site) == 15
    balances = _balances(Session, product, site)
    assert sorted(q for q, _ in balances) == [5, 10]
    # Applied one after the other: the second row's balance includes the first.
    assert balances[-1][1] == 15 and balances[0][1] in (5, 10)


def test_many_receipts_at_once_add_up(pg_sessions):
    from core import ledger

    Session, company, product, (site, _) = pg_sessions

    def receive():
        with Session() as db:
            ledger.post(db, company, product, site, "RECEIPT", 1, user_id=None)
            db.commit()

    _race([receive for _ in range(8)])

    assert _on_hand(Session, product, site) == 8
    assert [b for _, b in _balances(Session, product, site)] == [1, 2, 3, 4, 5, 6, 7, 8]

    with Session() as db:
        assert ledger.reconcile(db, company) == []


def test_opposite_transfers_do_not_deadlock(pg_sessions):
    from core import ledger

    Session, company, product, (a, b) = pg_sessions

    with Session() as db:
        ledger.post(db, company, product, a, "RECEIPT", 100, user_id=None)
        ledger.post(db, company, product, b, "RECEIPT", 100, user_id=None)
        db.commit()

    def move(source, target, quantity):
        def work():
            with Session() as db:
                ledger.transfer(db, company, product, source, target, quantity, user_id=None)
                db.commit()

        return work

    _race([move(a, b, 30), move(b, a, 20), move(a, b, 5), move(b, a, 1)])

    assert (_on_hand(Session, product, a), _on_hand(Session, product, b)) == (86, 114)

    with Session() as db:
        assert ledger.reconcile(db, company) == []
        pairs = db.execute(
            text(
                "SELECT reference_id, sum(quantity), count(*) FROM inventory_transactions "
                "WHERE reference_type = 'TRANSFER_ORDER' GROUP BY reference_id"
            )
        ).all()
        assert len(pairs) == 4 and all(total == 0 and n == 2 for _, total, n in pairs)


def test_reconcile_fix_does_not_overwrite_a_movement_posted_meanwhile(pg_sessions):
    """
    Drift exists (on_hand 130, ledger 100). While reconcile --fix runs, a
    receipt of 5 commits. The result must be 105 (ledger incl. the receipt),
    never the 100 that reconcile computed before the receipt.
    """

    import time

    from core import ledger

    Session, company, product, (site, _) = pg_sessions

    with Session() as db:
        ledger.post(db, company, product, site, "RECEIPT", 100, user_id=None)
        db.commit()
        db.execute(text("UPDATE inventory_levels SET on_hand = 130 WHERE product_id = :p AND location_id = :l"),
                   {"p": product, "l": site})
        db.commit()

    receiving = Session()
    ledger.post(receiving, company, product, site, "RECEIPT", 5, user_id=None)  # holds the row lock, not committed
    found = []

    def fix():
        with Session() as db:
            found.extend(ledger.reconcile(db, company, fix=True))
            db.commit()

    worker = threading.Thread(target=fix)
    worker.start()
    time.sleep(1)  # reconcile has found the drift and waits for the row lock
    receiving.commit()
    receiving.close()
    worker.join(timeout=30)

    assert [(d["on_hand"], d["ledger"]) for d in found] == [(130, 100)]
    assert _on_hand(Session, product, site) == 105

    with Session() as db:
        assert ledger.reconcile(db, company) == []


def test_imports_and_transfers_lock_in_the_same_order(pg_sessions):
    """
    The stock row ids run opposite to the location ids here (B's row is
    older). Imports and transfers touching both rows must not deadlock.
    """

    from core import ledger

    Session, company, product, (a, b) = pg_sessions

    with Session() as db:
        ledger.post(db, company, product, b, "RECEIPT", 500, user_id=None)
        ledger.post(db, company, product, a, "RECEIPT", 500, user_id=None)
        db.commit()

    def transfer(source, target):
        def work():
            with Session() as db:
                ledger.transfer(db, company, product, source, target, 1, user_id=None)
                db.commit()

        return work

    def count(on_a, on_b):
        def work():
            with Session() as db:
                ledger.set_many(db, company, [(product, b, on_b), (product, a, on_a)],
                                type_="COUNT", reason_code="CORRECTION", user_id=None)
                db.commit()

        return work

    for _ in range(5):
        _race([transfer(a, b), count(400, 600), transfer(b, a), count(450, 550)])

    with Session() as db:
        assert ledger.reconcile(db, company) == []


def test_concurrent_fefo_shipments_cannot_oversell_a_lot(pg_sessions):
    """Two FEFO shipments of a lot-tracked product race: lot balances stay exact, never negative."""

    from datetime import date, timedelta

    from core import ledger
    from core.errors import ConflictError

    Session, company, product, (site, _) = pg_sessions

    with Session() as db:
        db.execute(text("UPDATE products SET track_lots = true WHERE id = :p"), {"p": product})
        ledger.post(db, company, product, site, "RECEIPT", 30, user_id=None, lot_code="SOON",
                    expiry_date=date.today() + timedelta(days=3))
        ledger.post(db, company, product, site, "RECEIPT", 30, user_id=None, lot_code="LATER",
                    expiry_date=date.today() + timedelta(days=9))
        db.commit()

    outcomes = []

    def ship(quantity):
        def work():
            with Session() as db:
                try:
                    ledger.remove(db, company, product, site, "SHIPMENT", quantity, user_id=None)
                    db.commit()
                    outcomes.append(quantity)
                except ConflictError:
                    db.rollback()
                    outcomes.append("refused")

        return work

    _race([ship(40), ship(15), ship(10)])

    shipped = sum(q for q in outcomes if q != "refused")
    assert shipped <= 60
    assert _on_hand(Session, product, site) == 60 - shipped

    with Session() as db:
        assert ledger.reconcile(db, company) == [] and ledger.reconcile_lots(db, company) == []
        soon = db.execute(text(
            "SELECT ll.on_hand FROM lot_levels ll JOIN lots l ON l.id = ll.lot_id WHERE l.lot_code = 'SOON'"
        )).scalar()

    # FEFO: the earlier lot is used before the later one.
    assert soon == max(30 - shipped, 0)


def test_concurrent_shipments_cannot_oversell(pg_sessions):
    """Two shipments of 60 against 100 in stock: exactly one succeeds."""

    from core import ledger
    from core.errors import ConflictError

    Session, company, product, (site, _) = pg_sessions

    with Session() as db:
        ledger.post(db, company, product, site, "RECEIPT", 100, user_id=None)
        db.commit()

    outcomes = []

    def ship():
        with Session() as db:
            try:
                ledger.post(db, company, product, site, "SHIPMENT", -60, user_id=None)
                db.commit()
                outcomes.append("shipped")
            except ConflictError:
                db.rollback()
                outcomes.append("refused")

    _race([ship, ship])

    assert sorted(outcomes) == ["refused", "shipped"]
    assert _on_hand(Session, product, site) == 40
