"""
Put a company on a paid plan that it pays outside the payment provider, for example by bank transfer against an
invoice (3.12). The plan runs up to and including the given day (UTC); after it the workspace is read-only until you
extend it again or the owner buys a plan online. Needs billing on (BILLING_PROVIDER=paddle or stripe).

    py scripts/set_plan.py --company "Acme Traders" --show
    py scripts/set_plan.py --company "Acme Traders" --plan GROWTH --until 2027-01-31 --note "Invoice 2026-014, paid"
    py scripts/set_plan.py --company 12 --plan STARTER --until 2027-10-31 --seats 5

--company takes the company id or its exact name. Every change is written to the audit log (BILLING_MANUAL_PLAN).
"""

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from core import billing  # noqa: E402
from core.errors import ConflictError, NotFoundError  # noqa: E402
from database.session import SessionLocal  # noqa: E402


def describe(db, company) -> str:
    rights = billing.entitlements(db, company.id)
    subscription = billing.get_subscription(db, company.id)
    lines = [
        f"Company:  {company.name} (id {company.id})",
        f"Plan:     {rights.plan_name} ({rights.plan_code})",
        f"Status:   {rights.status}{' (read-only)' if rights.read_only else ''}",
    ]

    if subscription is not None:
        if subscription.trial_ends_at and subscription.status == "trialing":
            lines.append(f"Trial ends:  {subscription.trial_ends_at:%Y-%m-%d %H:%M} UTC")
        if subscription.current_period_end:
            lines.append(f"Paid until:  {subscription.current_period_end:%Y-%m-%d %H:%M} UTC (exclusive)")
        lines.append(f"Billed by:   {'this installation (manual)' if subscription.provider == 'none' else subscription.provider}")

    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--company", required=True, help="company id or exact name")
    parser.add_argument("--show", action="store_true", help="only show the current plan")
    parser.add_argument("--plan", help="STARTER, GROWTH or ENTERPRISE")
    parser.add_argument("--until", type=date.fromisoformat, help="last paid day, YYYY-MM-DD (UTC)")
    parser.add_argument("--seats", type=int, help="paid users, when more than the plan includes")
    parser.add_argument("--note", help="for the audit log, for example the invoice number")
    args = parser.parse_args(argv)

    if not args.show and (not args.plan or not args.until):
        parser.error("--plan and --until are required (or use --show)")

    with SessionLocal() as db:
        try:
            company = billing.find_company(db, args.company)

            if not args.show:
                billing.set_manual_plan(db, company.id, args.plan.upper(), args.until, seats=args.seats, note=args.note)
                print("Plan set.\n")

            print(describe(db, company))
        except (NotFoundError, ConflictError) as exc:
            print(f"Nothing changed: {exc}")
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
