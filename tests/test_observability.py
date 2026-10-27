"""
3.3 observability: structured logs and redaction, request ids, metrics, health, Sentry scrubbing,
optional telemetry, and the backup -> restore round trip.
"""

import io
import json
import logging
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, func, select

from database.models import Base, Product, User
from database.session import SessionLocal, engine, utcnow
from observability import health, logs, metrics, telemetry
from scripts.backup_db import BackupError, run_backup
from scripts.restore_db import RestoreError, restore_backup, verify_backup
from security.password import verify_password
from tests.conftest import seed_company


@pytest.fixture
def log_lines():
    """Attach the real handler chain (context + redaction + JSON) to the root logger; yields a list of dicts."""

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(logs.ContextFilter())
    handler.addFilter(logs.RedactionFilter())
    handler.setFormatter(logs.JsonFormatter())
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)

    def lines():
        return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]

    yield lines
    root.removeHandler(handler)
    root.setLevel(old_level)


# ------------------------------------------------------------
# Logging and redaction
# ------------------------------------------------------------

def test_json_line_has_context_and_redacts_secrets(log_lines):
    logs.start_context("req-abcdef123456")
    logs.bind(company_id=7, user_id=42)
    logging.getLogger("t").info(
        "login for alice@example.com password=hunter2 Authorization: Bearer abc.def.ghi-123456 "
        "api_key=scdt_live_ABCDEF123456 postgresql://app:s3cret@db.internal/x token: eyJhbGciOi.eyJzdWIiOi.sig12345"
    )
    (line,) = log_lines()

    assert line["request_id"] == "req-abcdef123456" and line["company_id"] == 7 and line["user_id"] == 42
    assert line["level"] == "INFO" and line["ts"].endswith("+00:00")

    for secret in ("alice@example.com", "hunter2", "abc.def.ghi", "scdt_live_ABCDEF", "s3cret", "eyJhbGci"):
        assert secret not in line["message"]


def test_status_lines_stay_readable():
    for text in ("Public API keys: ENABLED", "SSO / MFA secrets: ENABLED", "Rate limiting: ENABLED", "Data region: eu"):
        assert logs.redact(text) == text


def test_exception_text_is_redacted(log_lines):
    try:
        raise ValueError("bad value for bob@example.com password=topsecret")
    except ValueError:
        logging.getLogger("t").exception("failed")

    (line,) = log_lines()
    assert "bob@example.com" not in line["exception"] and "topsecret" not in line["exception"]


def test_log_format_selection(monkeypatch):
    monkeypatch.delenv("LOG_FORMAT", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    assert logs.log_format() == "text"
    monkeypatch.setenv("APP_ENV", "production")
    assert logs.log_format() == "json"
    monkeypatch.setenv("LOG_FORMAT", "text")
    assert logs.log_format() == "text"
    monkeypatch.setenv("LOG_FORMAT", "xml")

    with pytest.raises(RuntimeError):
        logs.log_format()


def test_authenticated_request_logs_ids_and_no_query_string(client, company_a, log_lines):
    me = client.get("/suppliers?search=secret-term", headers=company_a)
    assert me.status_code == 200
    request_lines = [line for line in log_lines() if line.get("event") == "request"]
    (line,) = request_lines

    assert line["route"] == "/suppliers" and line["status"] == 200
    assert line["request_id"] == me.headers["X-Request-ID"]
    assert line["company_id"] is not None and line["user_id"] is not None
    assert "secret-term" not in json.dumps(line)


# ------------------------------------------------------------
# Request id
# ------------------------------------------------------------

def test_request_id_echoed_when_safe(client):
    response = client.get("/health/live", headers={"X-Request-ID": "abc-123_DEF.456"})
    assert response.headers["X-Request-ID"] == "abc-123_DEF.456"


@pytest.mark.parametrize("bad", ["short", "has space in it 12345", "x" * 100, "<script>alert(1)</script>", "a\tb12345678"])
def test_unsafe_request_id_replaced(client, bad):
    response = client.get("/health/live", headers={"X-Request-ID": bad})
    returned = response.headers["X-Request-ID"]

    assert returned != bad and logs.SAFE_REQUEST_ID.match(returned)


def test_request_id_generated_and_on_errors(client):
    assert len(client.get("/health/live").headers["X-Request-ID"]) == 32
    assert "X-Request-ID" in client.get("/nope").headers


# ------------------------------------------------------------
# Metrics
# ------------------------------------------------------------

def test_metrics_disabled_by_default(client):
    assert client.get("/metrics").status_code == 404
    assert client.get("/metrics", headers={"Authorization": "Bearer whatever"}).status_code == 404


def test_metrics_need_a_strong_token_to_start(monkeypatch):
    monkeypatch.setenv("METRICS_ENABLED", "true")
    monkeypatch.setenv("METRICS_TOKEN", "short")

    with pytest.raises(RuntimeError):
        metrics.validate_env()


def test_metrics_token_protected_and_route_templates(client, company_a, monkeypatch):
    token = "t" * 32
    monkeypatch.setenv("METRICS_ENABLED", "true")
    monkeypatch.setenv("METRICS_TOKEN", token)

    client.get("/products/987654", headers=company_a)

    assert client.get("/metrics").status_code == 404
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong" + "x" * 30}).status_code == 404

    body = client.get("/metrics", headers={"Authorization": f"Bearer {token}"})
    assert body.status_code == 200
    text = body.text

    assert "scdt_http_request_duration_seconds_bucket" in text and "scdt_http_errors_total" in text
    assert 'route="/products/{product_id}"' in text
    assert "987654" not in text and "company" not in text.replace("company_", "x")
    assert "scdt_job_duration_seconds" in text and "scdt_integration_sync_failures_total" in text
    assert "scdt_webhook_delivery_failures_total" in text


def test_domain_metrics_recorded():
    before = metrics.REGISTRY.get_sample_value("scdt_integration_sync_failures_total", {"integration_type": "csv", "status": "FAILED"}) or 0
    metrics.record_sync("csv", "FAILED")
    metrics.record_sync("csv", "SUCCEEDED")  # not a failure
    after = metrics.REGISTRY.get_sample_value("scdt_integration_sync_failures_total", {"integration_type": "csv", "status": "FAILED"})
    assert after == before + 1

    with pytest.raises(ZeroDivisionError):
        with metrics.job_timer("unit-test"):
            _ = 1 / 0

    assert metrics.REGISTRY.get_sample_value("scdt_job_duration_seconds_count", {"job": "unit-test", "outcome": "failed"}) == 1
    metrics.record_webhook("FAILED")
    assert metrics.REGISTRY.get_sample_value("scdt_webhook_delivery_failures_total", {"outcome": "FAILED"}) >= 1


# ------------------------------------------------------------
# Health
# ------------------------------------------------------------

def test_liveness_touches_nothing(client, monkeypatch):
    monkeypatch.setattr(health, "SessionLocal", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    assert client.get("/health/live").json() == {"status": "alive"}


def test_readiness_ok_without_redis_or_worker(client, monkeypatch):
    monkeypatch.delenv("HEALTH_REQUIRE_WORKER", raising=False)
    response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json()["components"] == {"database": "ok", "redis": "not_configured", "worker": "unknown"}


def test_readiness_503_when_database_down_and_no_details(client, monkeypatch):
    def broken():
        raise RuntimeError("could not connect to postgres://user:pw@10.0.0.5/db")

    monkeypatch.setattr(health, "SessionLocal", broken)
    response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["components"]["database"] == "unavailable"
    assert "10.0.0.5" not in response.text and "postgres" not in response.text


def test_readiness_redis_down_is_503(client, monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")  # nothing listens here
    response = client.get("/health/ready")

    assert response.status_code == 503 and response.json()["components"]["redis"] == "unavailable"
    assert "127.0.0.1" not in response.text


def test_worker_heartbeat_fresh_and_stale(client, monkeypatch):
    monkeypatch.setenv("HEALTH_REQUIRE_WORKER", "true")
    assert client.get("/health/ready").status_code == 503  # no worker has reported

    health.beat()
    health.beat()  # upsert: still one row
    ready = client.get("/health/ready")
    assert ready.status_code == 200 and ready.json()["components"]["worker"] == "ok"

    health.beat(now=utcnow() - timedelta(hours=1))
    stale = client.get("/health/ready")
    assert stale.status_code == 503 and stale.json()["components"]["worker"] == "stale"

    monkeypatch.setenv("HEALTH_REQUIRE_WORKER", "false")  # reported, not blocking
    assert client.get("/health/ready").status_code == 200


def test_probes_are_not_audited(client):
    from database.models import AuditLog

    client.get("/health/live")
    client.get("/health/ready")

    with SessionLocal() as db:
        assert db.query(AuditLog).count() == 0


# ------------------------------------------------------------
# Sentry / OpenTelemetry
# ------------------------------------------------------------

def test_sentry_scrubber_removes_pii():
    event = {
        "message": "failed for carol@example.com token=abc123",
        "user": {"email": "carol@example.com", "ip_address": "1.2.3.4"},
        "server_name": "host-1",
        "request": {
            "url": "https://x.test/sso?code=zzz", "data": {"password": "pw"}, "cookies": {"s": "1"},
            "headers": {"Authorization": "Bearer abcdefgh"}, "query_string": "code=zzz",
        },
        "exception": {"values": [{"value": "bad bob@example.com", "stacktrace": {"frames": [{"vars": {"password": "pw"}}]}}]},
        "breadcrumbs": {"values": [{"message": "api_key=sekret", "data": {"email": "x@y.zz"}}]},
        "extra": {"payload": "x"},
    }
    cleaned = telemetry.scrub_event(event)
    dumped = json.dumps(cleaned)

    for leaked in ("carol@example.com", "abc123", "1.2.3.4", "host-1", "zzz", "bob@example.com", "sekret", "x@y.zz", "pw"):
        assert leaked not in dumped

    assert "user" not in cleaned and "data" not in cleaned["request"] and "extra" not in cleaned


def test_app_starts_without_otel_or_sentry(client, monkeypatch):
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    monkeypatch.delenv("OTEL_ENABLED", raising=False)
    assert telemetry.init_sentry("t") is False and telemetry.init_tracing(None, "t") is False
    assert client.get("/health").status_code == 200


def test_missing_optional_packages_do_not_break_startup(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def no_telemetry(name, *args, **kwargs):
        if name.split(".")[0] in ("sentry_sdk", "opentelemetry"):
            raise ImportError(name)

        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_telemetry)
    monkeypatch.setenv("SENTRY_DSN", "https://key@example.invalid/1")
    monkeypatch.setenv("OTEL_ENABLED", "true")
    monkeypatch.setitem(telemetry._initialised, "sentry", False)
    monkeypatch.setitem(telemetry._initialised, "otel", False)

    assert telemetry.init_sentry("t") is False and telemetry.init_tracing(None, "t") is False


# ------------------------------------------------------------
# Backup -> restore round trip
# ------------------------------------------------------------

def test_restore_round_trip(client, company_a, tmp_path):
    seed_company(client, company_a, "RT")
    key = Fernet.generate_key()
    path = run_backup(engine, Fernet(key), tmp_path)
    info = verify_backup(path, Fernet(key))
    assert info["row_counts"]["products"] == 2 and info["row_counts"]["users"] == 1

    target = create_engine(f"sqlite:///{(tmp_path / 'restored.db').as_posix()}")
    Base.metadata.create_all(target)
    restored = restore_backup(path, Fernet(key), target)

    assert restored == {name: count for name, count in info["row_counts"].items()}

    with target.connect() as connection:
        assert connection.execute(select(func.count()).select_from(Product.__table__)).scalar() == 2
        hashes = [row[0] for row in connection.execute(select(User.__table__.c.password_hash))]

    assert hashes and not any(verify_password("Str0ngPassword!", h) for h in hashes)  # no usable password

    # A second restore into the now non-empty database is refused.
    with pytest.raises(RestoreError):
        restore_backup(path, Fernet(key), target)


def test_restore_refuses_wrong_key_and_leaves_target_empty(client, company_a, tmp_path):
    seed_company(client, company_a, "RT")
    path = run_backup(engine, Fernet(Fernet.generate_key()), tmp_path)
    target = create_engine(f"sqlite:///{(tmp_path / 'restored.db').as_posix()}")
    Base.metadata.create_all(target)

    with pytest.raises(BackupError):
        restore_backup(path, Fernet(Fernet.generate_key()), target)

    with target.connect() as connection:
        assert connection.execute(select(func.count()).select_from(Product.__table__)).scalar() == 0


def test_restore_rolls_back_on_failure(client, company_a, tmp_path):
    seed_company(client, company_a, "RT")
    key = Fernet.generate_key()
    path = run_backup(engine, Fernet(key), tmp_path)
    target = create_engine(f"sqlite:///{(tmp_path / 'restored.db').as_posix()}")
    Base.metadata.create_all(target)

    with target.begin() as connection:
        connection.exec_driver_sql("DROP TABLE audit_logs")  # the backup has rows for it: fails after other tables loaded

    with pytest.raises(RestoreError):
        restore_backup(path, Fernet(key), target)

    with target.connect() as connection:
        assert connection.execute(select(func.count()).select_from(User.__table__)).scalar() == 0
