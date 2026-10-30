"""The audit log keeps which query parameters a request had, never credential or personal values."""

import json

from database.models import AuditLog
from database.session import SessionLocal
from security.middleware import REDACTED_VALUE, audit_query


def test_audit_query_redacts_credentials_and_personal_data():
    query = "code=abc123&state=st-9&hmac=f00&shop=x.myshopify.com&login_hint=jane%40corp.example&limit=50&Token=t"
    redacted = audit_query(query)

    for secret in ("abc123", "st-9", "f00", "jane", "corp.example", "=t"):
        assert secret not in redacted, secret

    assert "shop=x.myshopify.com" in redacted and "limit=50" in redacted
    assert redacted.count(REDACTED_VALUE) == 5
    assert audit_query("") == ""


def test_sso_start_query_is_stored_redacted(client):
    client.get(
        "/auth/sso/999/start",
        params={"login_hint": "jane@corp.example", "exchange_challenge": "c" * 43},
        follow_redirects=False,
    )

    with SessionLocal() as db:
        rows = db.query(AuditLog).filter(AuditLog.path == "/auth/sso/999/start").all()

    assert rows
    stored = " ".join(row.details or "" for row in rows)
    assert "jane" not in stored and "c" * 43 not in stored

    queries = [json.loads(row.details).get("query", "") for row in rows if row.details]
    assert any("login_hint=" in q and "exchange_challenge=" in q for q in queries)
