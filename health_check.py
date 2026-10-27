"""
Supply Chain Digital Twin — system health check.

Run:
    py health_check.py

Checks configuration, database connectivity, migrations, the
domain engine, the API (if running) and the optional LLM.
Exit code 0 when every required check passes.
"""

import os
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT))

PASS, FAIL, WARN = "[PASS]", "[FAIL]", "[WARN]"


def report(name: str, ok: bool, detail: str = "", required: bool = True) -> bool:
    status = PASS if ok else (FAIL if required else WARN)
    print(f"{status} {name}{': ' + detail if detail else ''}")
    return ok or not required


def check_environment() -> bool:
    from dotenv import load_dotenv

    if not (PROJECT_ROOT / ".env").exists():
        return report("Environment", False, ".env not found (copy .env.example)")

    load_dotenv(PROJECT_ROOT / ".env")
    missing = [k for k in ("DATABASE_URL", "JWT_SECRET_KEY") if not os.getenv(k)]

    if missing:
        return report("Environment", False, "missing " + ", ".join(missing))

    try:
        # Importing security.jwt runs validate_jwt_secret on the configured key.
        import security.jwt  # noqa: F401
    except RuntimeError as exc:
        return report("JWT secret", False, str(exc))

    if not os.getenv("BACKUP_ENCRYPTION_KEY"):
        report("Backups", False, "BACKUP_ENCRYPTION_KEY not set; scripts/backup_db.py will refuse to run", required=False)

    return report("Environment", True, ".env loaded")


def check_database() -> bool:
    try:
        from sqlalchemy import inspect, text

        from database.session import engine

        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))

        tables = set(inspect(engine).get_table_names())
        required = {"companies", "users", "suppliers", "products", "demand_history", "purchase_orders"}
        missing = required - tables

        if missing:
            return report("Database", False, f"missing tables {sorted(missing)}; run: py -m alembic upgrade head")

        columns = {c["name"] for c in inspect(engine).get_columns("products")}

        if "company_id" not in columns:
            return report("Database", False, "legacy schema; run: py -m alembic upgrade head")

        return report("Database", True, "connected, schema up to date")

    except Exception as exc:
        return report("Database", False, str(exc).splitlines()[0])


def check_migrations() -> bool:
    try:
        from alembic.config import Config
        from alembic.runtime.migration import MigrationContext
        from alembic.script import ScriptDirectory

        from database.session import engine

        head = ScriptDirectory.from_config(Config(str(PROJECT_ROOT / "alembic.ini"))).get_current_head()

        with engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_revision()

        return report("Migrations", current == head, f"database at {current}, code at {head}")

    except Exception as exc:
        return report("Migrations", False, str(exc).splitlines()[0])


def check_engine() -> bool:
    try:
        from core.forecasting import forecast_series
        from core.inventory_policy import replenishment_plan
        from core.simulation import SimulationInput, simulate

        forecast = forecast_series([80, 90, 100, 110, 120, 130, 140], 3)
        plan = replenishment_plan(500, 80, 5, 0.95)
        sim = simulate(SimulationInput(inventory=500, daily_demand=[80], lead_time=5, horizon_days=14), runs=10)

        ok = len(forecast["forecast"]) == 3 and plan["reorder_point"] > 0 and len(sim["daily"]) == 14
        return report("Domain engine", ok, "forecast, inventory policy and simulation OK")

    except Exception as exc:
        return report("Domain engine", False, str(exc))


def check_api() -> bool:
    try:
        import requests

        url = os.getenv("API_URL", "http://127.0.0.1:8000")
        response = requests.get(f"{url}/health", timeout=5)
        body = response.json()

        return report("API", response.status_code == 200, f"{url} {body.get('status')}", required=False)

    except Exception:
        return report("API", False, "not running (start with: uvicorn main:app)", required=False)


def check_llm() -> bool:
    provider = os.getenv("AI_PROVIDER", "none").lower()

    if provider in ("anthropic", "openai"):
        # No network call (it would cost tokens): the configuration check only.
        try:
            from ai import config as ai_config

            config = ai_config.load()
            return report("LLM narration", True, f"{provider} configured, model {config.model_for(provider)}", required=False)
        except RuntimeError as exc:
            return report("LLM narration", False, str(exc), required=False)

    if provider != "ollama":
        return report("LLM narration", True, "disabled (rule engine answers only)", required=False)

    try:
        import ollama

        client = ollama.Client(host=os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434"), timeout=5)
        models = [m.model for m in client.list().models]
        wanted = os.getenv("AI_MODEL", "qwen3.5:4b")

        return report("LLM narration", wanted in models, f"{wanted} {'available' if wanted in models else 'not pulled'}", required=False)

    except Exception as exc:
        return report("LLM narration", False, f"Ollama unreachable ({exc})", required=False)


def main() -> int:
    print("\n" + "=" * 60 + "\nSUPPLY CHAIN DIGITAL TWIN — HEALTH CHECK\n" + "=" * 60)

    if not check_environment():
        return 1

    results = [
        check_database(),
        check_migrations(),
        check_engine(),
        check_api(),
        check_llm(),
    ]

    print("=" * 60)

    if all(results):
        print("[OK] SYSTEM HEALTHY\n")
        return 0

    print("[FAIL] SOME REQUIRED CHECKS FAILED\n")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
