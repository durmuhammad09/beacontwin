"""
Load a generated demo dataset into a company through the public API.

Everything goes through the normal bulk endpoints, so tenant isolation,
validation and the preferred-supplier sync apply exactly as for a customer
import. The company comes from the login, never from the files.

Run (API must be running):
    py scripts\\demo_data\\load_demo.py demo_data\\adventureworks --register "Adventure Works Cycles (demo)" --email demo-aw@example.com
    py scripts\\demo_data\\load_demo.py demo_data\\adventureworks --email existing-admin@example.com

The password is read from the DEMO_PASSWORD environment variable or asked
for interactively; it is never taken from the command line (shell history).
"""

import argparse
import getpass
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import requests


# Order matters: offers need products and suppliers; stock and demand need locations.
STEPS = [
    ("locations.json", "/locations/bulk"),
    ("suppliers.json", "/suppliers/bulk"),
    ("products.json", "/products/bulk"),
    ("supplier_offers.json", "/supplier-products/bulk"),
    ("stock_levels.json", "/inventory-levels/bulk"),
    ("demand_history*.json", "/demand-history/bulk"),
]


def _token(api: str, args, password: str) -> str:
    if args.register:
        response = requests.post(
            f"{api}/auth/register",
            json={"company_name": args.register, "email": args.email, "password": password, "accept_terms": True},
            timeout=60,
        )

        if response.status_code == 202:  # 3.12: REQUIRE_EMAIL_VERIFICATION=true
            sys.exit("Registered. Confirm the email address with the link that was sent, then run again without --register.")

        if response.status_code != 201:
            sys.exit(f"Registration failed ({response.status_code}): {response.json().get('detail')}")
    else:
        response = requests.post(f"{api}/auth/login", json={"email": args.email, "password": password}, timeout=60)

        if response.status_code != 200:
            sys.exit(f"Login failed ({response.status_code}).")

    return response.json()["access_token"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("dataset", help="Folder with a payloads/ subfolder, e.g. demo_data\\adventureworks")
    parser.add_argument("--api", default=os.getenv("API_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--email", required=True, help="Owner/admin login (created with --register)")
    parser.add_argument("--register", metavar="COMPANY", help="Create this company first (needs ALLOW_REGISTRATION=true)")
    args = parser.parse_args()

    payloads = Path(args.dataset) / "payloads"

    if not payloads.is_dir():
        sys.exit(f"No payloads folder in {args.dataset}. Generate the dataset first.")

    api = args.api.rstrip("/")
    parsed = urlparse(api)

    # The login password is sent to this URL: plain HTTP only to this machine.
    if parsed.scheme != "https" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        sys.exit(f"Refusing to send credentials to {api} over plain HTTP; use an https:// URL.")

    password = os.getenv("DEMO_PASSWORD") or getpass.getpass("Password: ")
    headers = {"Authorization": f"Bearer {_token(api, args, password)}"}

    for pattern, endpoint in STEPS:
        files = sorted(payloads.glob(pattern))

        if not files:
            print(f"skip   {pattern} (not in dataset)")
            continue

        for path in files:
            body = json.loads(path.read_text(encoding="utf-8"))
            response = requests.post(f"{api}{endpoint}", headers=headers, json=body, timeout=600)

            if response.status_code != 200:
                detail = response.json().get("detail")
                errors = detail.get("errors", detail) if isinstance(detail, dict) else detail
                print(f"FAILED {path.name} -> {endpoint} ({response.status_code}):")

                for line in (errors if isinstance(errors, list) else [errors])[:20]:
                    print(f"       {line}")

                return 1

            result = response.json()
            print(f"ok     {path.name:28s} {len(body['items']):>8,} rows  "
                  f"created {result['created']:,}, updated {result['updated']:,}")

    print("Done. Sign in to the dashboard with that login.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
