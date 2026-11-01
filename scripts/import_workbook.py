"""
Import a customer's filled-in onboarding workbook (3.12, see core/import_workbook.py) into their company, through the
public API: the company comes from the login, and every sheet goes through its normal bulk endpoint, so validation and
tenant isolation apply exactly as for any other import. Each sheet is all-or-nothing; running it again updates rows
instead of duplicating them.

    py scripts/import_workbook.py customer.xlsx --check                              # read and check only, no login
    py scripts/import_workbook.py customer.xlsx --email admin@customer.example.com    # import (API must be running)
    py scripts/import_workbook.py customer.xlsx --email admin@customer.example.com --base-currency PKR

Sign in as an ADMIN or OWNER of the customer's company (for example a user they invited for you). The password is read
from IMPORT_PASSWORD or asked for, never taken from the command line.
"""

import argparse
import getpass
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.import_workbook import WorkbookError, blocking_errors, read_workbook  # noqa: E402


def problem_lines(body: dict) -> list:
    """The API's errors as lines: {"detail": ..., "errors": [{"field": "Row 3: price", "message": ...}]} or a detail."""

    detail = body.get("detail")
    errors = body.get("errors") or (detail.get("errors") if isinstance(detail, dict) else None)

    if isinstance(errors, list) and errors:
        return [f"{e.get('field', '')}: {e.get('message', '')}" if isinstance(e, dict) else str(e) for e in errors]

    return [str(detail)]


def report(results) -> None:
    for result in results:
        print(f"{result.sheet.name:16s} {result.rows:>8,} rows")

    for line in [e for r in results for e in r.errors][:50]:
        print(f"  - {line}")


def main(argv=None, session=requests) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("--check", action="store_true", help="only read and check the file")
    parser.add_argument("--email", help="ADMIN / OWNER login of the customer's company")
    parser.add_argument("--api", default=os.getenv("API_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--base-currency", metavar="CODE", help="set the company's base currency first, e.g. PKR")
    args = parser.parse_args(argv)

    try:
        results = read_workbook(args.workbook)
    except (WorkbookError, FileNotFoundError) as exc:
        print(f"Nothing imported: {exc}")
        return 1

    report(results)
    errors = blocking_errors(results)

    if errors:
        print(f"Nothing imported: fix the {len(errors)} problem(s) above first.")
        return 1

    if args.check:
        print("The file looks good.")
        return 0

    if not args.email:
        parser.error("--email is required to import (or use --check)")

    api = args.api.rstrip("/")
    parsed = urlparse(api)

    # The password is sent to this URL: plain HTTP only to this machine.
    if parsed.scheme != "https" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        print(f"Refusing to send credentials to {api} over plain HTTP; use an https:// URL.")
        return 1

    password = os.getenv("IMPORT_PASSWORD") or getpass.getpass("Password: ")
    login = session.post(f"{api}/auth/login", json={"email": args.email, "password": password}, timeout=60)

    if login.status_code != 200:
        print(f"Login failed ({login.status_code}).")
        return 1

    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    if args.base_currency:
        # Before the products: a price without a currency is stored in the base currency.
        response = session.put(f"{api}/settings", headers=headers, json={"base_currency": args.base_currency.upper()}, timeout=60)
        if response.status_code != 200:
            print(f"FAILED base currency ({response.status_code}): {'; '.join(problem_lines(response.json()))}")
            return 1
        print(f"ok     base currency {args.base_currency.upper()}")

    for result in results:
        if result.body is None:
            continue

        response = session.post(f"{api}{result.sheet.endpoint}", headers=headers, json=result.body, timeout=600)

        if response.status_code != 200:
            print(f"FAILED {result.sheet.name} ({response.status_code}); this sheet and the ones after it were not imported:")
            for line in problem_lines(response.json())[:20]:
                print(f"       {line}")
            return 1

        done = response.json()
        created, updated = done.get("created"), done.get("updated")
        counts = f"created {created:,}, updated {updated:,}" if created is not None else "ok"
        print(f"ok     {result.sheet.name:16s} {result.rows:>8,} rows  {counts}")

    print("Done. The customer can sign in and see their data; the nightly job adds forecasts and alerts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
