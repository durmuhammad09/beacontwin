"""
Write the API's OpenAPI document to web/openapi.json (3.11), the input of the typed web client
(`npm run gen:api` in web/). No server, no database: the schema is built from the route definitions.

    py scripts/export_openapi.py            # write web/openapi.json
    py scripts/export_openapi.py --check    # exit 1 if web/openapi.json lacks an endpoint or field the API has (CI)
"""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "web" / "openapi.json"


SAFE_ENV = {
    # Safe dummy settings so importing the app never needs (or touches) a real .env or database.
    "DATABASE_URL": "sqlite:///" + (Path(tempfile.gettempdir()) / "scdt_openapi_export.db").as_posix(),
    "JWT_SECRET_KEY": "openapi-export-only-secret-key-that-is-long-enough-0123456789",  # pragma: allowlist secret
    "RATE_LIMIT_ENABLED": "false",
    "AI_PROVIDER": "none",
}


def build() -> str:
    saved = {key: os.environ.get(key) for key in (*SAFE_ENV, "CORS_ALLOWED_ORIGINS")}
    os.environ.update(SAFE_ENV)
    os.environ.pop("CORS_ALLOWED_ORIGINS", None)

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    try:
        from main import app

        return json.dumps(app.openapi(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    finally:
        for key, value in saved.items():  # leave the caller (e.g. the test suite) exactly as it was
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def fingerprint(document: dict) -> dict:
    """
    What the web client depends on: operations (path, method, parameter names), and each schema's property names and
    required fields. Comparing this (not the raw text) keeps the CI check from failing on harmless serializer changes
    of a newer FastAPI / pydantic release, while any added, removed or renamed endpoint or field is reported.
    """

    operations = {}

    for path, item in document.get("paths", {}).items():
        for method, operation in item.items():
            if isinstance(operation, dict):
                operations[f"{method.upper()} {path}"] = sorted(
                    f"{p.get('in')}:{p.get('name')}" for p in operation.get("parameters", [])
                )

    schemas = {
        name: {"properties": sorted(schema.get("properties", {})), "required": sorted(schema.get("required", []))}
        for name, schema in document.get("components", {}).get("schemas", {}).items()
    }

    return {"operations": operations, "schemas": schemas}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if web/openapi.json is not up to date")
    args = parser.parse_args()

    document = build()

    if args.check:
        current = json.loads(OUTPUT.read_text(encoding="utf-8")) if OUTPUT.exists() else {}

        # 3.12: compare what the web client depends on, not the text: Python 3.12 and 3.14 serialise the same
        # decimal fields differently (a "pattern"), which made the check fail on an up-to-date file.
        if fingerprint(current) != fingerprint(json.loads(document)):
            print("web/openapi.json is out of date. Run: py scripts/export_openapi.py && (cd web && npm run gen:api)")
            return 1

        print("web/openapi.json is up to date.")
        return 0

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(document, encoding="utf-8", newline="\n")
    print(f"Wrote {OUTPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
