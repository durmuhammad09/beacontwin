"""
Load GLOBAL FX rates (company_id NULL), readable by every company.

Operator tool: it writes straight to the database (DATABASE_URL) and is
never reachable through the API. A company's own rates always win over
these for the same currency pair.

Sources:
    --ecb daily   ECB euro reference rates, today's (about 30 currencies)
    --ecb 90d     the last 90 days
    --ecb hist    full history since 1999 (about 7 MB)
    --csv FILE    columns: from_currency,to_currency,rate,effective_date

ECB rates are published as 1 EUR = rate X and stored as EUR -> X; reports
reach other pairs through EUR (cross rates).

    py scripts\\load_fx_rates.py --ecb daily
    py scripts\\load_fx_rates.py --csv my_rates.csv
    py scripts\\load_fx_rates.py --ecb 90d --dry-run

Safety: HTTPS only, fixed URLs, size and time limits, XML with any DOCTYPE
or entity declaration refused, every row validated (ISO 4217 codes,
0 < rate <= 1e9, ISO dates) and the whole load written in one transaction.
"""

import argparse
import csv
import sys
import xml.etree.ElementTree as ET  # noqa: S405 (input is screened in parse_ecb_xml)
from datetime import date
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import fx  # noqa: E402

ECB_URLS = {
    "daily": "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml",
    "90d": "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml",
    "hist": "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.xml",
}

MAX_BYTES = 20 * 1024 * 1024
TIMEOUT_SECONDS = 60


def fetch(url: str) -> bytes:
    """Download with a size cap; only the fixed HTTPS ECB URLs are ever passed in."""

    if not url.startswith("https://www.ecb.europa.eu/"):
        raise ValueError("Only the ECB reference-rate URLs are allowed.")

    # No redirects: a redirect could lead away from the fixed HTTPS ECB address.
    with requests.get(url, timeout=TIMEOUT_SECONDS, stream=True, allow_redirects=False) as response:
        if response.is_redirect:
            raise ValueError("The ECB URL redirected; refusing to follow it. Check ECB_URLS.")

        response.raise_for_status()
        chunks, size = [], 0

        for chunk in response.iter_content(64 * 1024):
            size += len(chunk)

            if size > MAX_BYTES:
                raise ValueError(f"Response larger than {MAX_BYTES // (1024 * 1024)} MB; refusing it.")

            chunks.append(chunk)

    return b"".join(chunks)


def parse_ecb_xml(content: bytes) -> list:
    """
    ECB eurofxref XML -> [{from_currency: EUR, to_currency, rate, effective_date}].
    Refuses DOCTYPE / ENTITY declarations (entity-expansion attacks) and
    ignores anything that is not a <Cube time=..><Cube currency=.. rate=..>.
    """

    head = content[:4096].upper()

    if b"<!DOCTYPE" in head or b"<!ENTITY" in content.upper():
        raise ValueError("Unexpected DOCTYPE/ENTITY in the rate file; refusing to parse it.")

    root = ET.fromstring(content)  # noqa: S314 (screened above; no external entities in ElementTree)
    rows = []

    for day_cube in root.iter():
        if not day_cube.tag.endswith("Cube") or "time" not in day_cube.attrib:
            continue

        day = date.fromisoformat(day_cube.attrib["time"])

        for rate_cube in day_cube:
            currency, rate = rate_cube.attrib.get("currency"), rate_cube.attrib.get("rate")

            if currency and rate:
                rows.append({"from_currency": "EUR", "to_currency": currency, "rate": rate, "effective_date": day})

    if not rows:
        raise ValueError("No rates found in the file.")

    return rows


def parse_csv(path: Path) -> list:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = {"from_currency", "to_currency", "rate", "effective_date"} - set(reader.fieldnames or [])

        if missing:
            raise ValueError(f"CSV is missing columns: {', '.join(sorted(missing))}")

        rows = []

        for line, row in enumerate(reader, start=2):
            try:
                day = date.fromisoformat(row["effective_date"].strip())
            except ValueError:
                raise ValueError(f"Line {line}: effective_date must be YYYY-MM-DD.") from None

            rows.append({**row, "effective_date": day})

    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--ecb", choices=sorted(ECB_URLS))
    source.add_argument("--csv", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="Validate and count, write nothing.")
    args = parser.parse_args()

    rows = parse_ecb_xml(fetch(ECB_URLS[args.ecb])) if args.ecb else parse_csv(args.csv)

    from database.session import SessionLocal  # imported late: needs DATABASE_URL

    with SessionLocal() as db:
        created, updated, errors = fx.upsert_rates(db, None, rows, allow_global=True)

        if errors:
            db.rollback()
            print(f"{len(errors)} invalid row(s); nothing was written:")

            for error in errors[:20]:
                print(f"  {error}")

            return 1

        if args.dry_run:
            db.rollback()
            print(f"Dry run: {created} new and {updated} changed global rate(s) would be written.")
            return 0

        db.commit()

    days = sorted({r["effective_date"] for r in rows})
    print(f"Global FX rates: {created} created, {updated} updated ({days[0]} to {days[-1]}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
