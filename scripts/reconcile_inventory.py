"""
Check that every stock level equals the sum of its inventory-ledger rows,
and every lot balance the sum of that lot's rows (lot-tracked products).

    py scripts\\reconcile_inventory.py                 # every company, report only
    py scripts\\reconcile_inventory.py --company 7     # one company
    py scripts\\reconcile_inventory.py --fix           # also set on_hand to the ledger sum

The ledger is the source of truth: with --fix, on_hand is set to the sum of
the ledger and product totals are re-synced, in one transaction. Exit code 1
when differences were found (0 if clean), so it can run on a schedule as a
monitor. Operator tool: it reads DATABASE_URL and is not reachable through
the API. It prints ids and quantities only (no names or user data).
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import ledger  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--company", type=int, help="Only this company id.")
    parser.add_argument("--fix", action="store_true", help="Set on_hand to the ledger sum.")
    args = parser.parse_args()

    from database.session import SessionLocal  # imported late: needs DATABASE_URL

    with SessionLocal() as db:
        differences = ledger.reconcile(db, company_id=args.company, fix=args.fix)
        lot_differences = ledger.reconcile_lots(db, company_id=args.company, fix=args.fix)

        if args.fix:
            db.commit()

    if not differences and not lot_differences:
        print("Reconciled: every stock level and lot balance equals its ledger.")
        return 0

    if lot_differences:
        print(f"{len(lot_differences)} lot difference(s){' fixed' if args.fix else ''}:")
        print(f"{'company':>8} {'product':>8} {'location':>9} {'lot':>8} {'kind':>20} {'lots':>16} {'ledger/on_hand':>16}")

        for d in lot_differences[:500]:
            print(
                f"{d['company_id']:>8} {d['product_id']:>8} {d['location_id']:>9} {str(d['lot_id'] or '-'):>8} "
                f"{d['kind']:>20} {str(d['lot_on_hand']):>16} {str(d['ledger']):>16}"
            )

    if not differences:
        return 1

    print(f"{len(differences)} difference(s){' fixed' if args.fix else ''}:")
    print(f"{'company':>8} {'product':>8} {'location':>9} {'on_hand':>16} {'ledger':>16} {'difference':>16}")

    for d in differences[:500]:
        print(
            f"{d['company_id']:>8} {d['product_id']:>8} {d['location_id']:>9} "
            f"{str(d['on_hand']):>16} {str(d['ledger']):>16} {str(d['difference']):>16}"
        )

    if len(differences) > 500:
        print(f"... and {len(differences) - 500} more.")

    return 1


if __name__ == "__main__":
    sys.exit(main())
