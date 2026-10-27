"""
CORS (3.11): off by default, exact origins only, never a wildcard with credentials.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from security import cors


@pytest.mark.parametrize("raw", [None, "", "  ", " , ,"])
def test_empty_means_disabled(raw):
    assert cors.parse_origins(raw) == []


def test_parses_trims_lowercases_and_dedupes():
    raw = " https://App.Example.com , http://localhost:3000/, https://app.example.com "
    assert cors.parse_origins(raw) == ["https://app.example.com", "http://localhost:3000"]


@pytest.mark.parametrize(
    "raw",
    [
        "*",
        "https://*.example.com",
        "app.example.com",
        "ftp://example.com",
        "https://example.com/path",
        "https://example.com?x=1",
        "https://user:pw@example.com",  # pragma: allowlist secret
        "https://example.com:notaport",
        "null",
    ],
)
def test_unsafe_or_malformed_origins_refused(raw):
    with pytest.raises(RuntimeError, match="CORS_ALLOWED_ORIGINS"):
        cors.parse_origins(raw)


def _app(origins):
    app = FastAPI()

    @app.get("/ping")
    def ping():
        return {"ok": True}

    cors.install(app, origins)
    return TestClient(app)


def test_no_origins_adds_no_cors_headers():
    response = _app([]).get("/ping", headers={"Origin": "https://evil.example"})
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


def test_allowed_origin_gets_headers_and_preflight():
    client = _app(["https://app.example.com"])
    ok = client.get("/ping", headers={"Origin": "https://app.example.com"})
    assert ok.headers["access-control-allow-origin"] == "https://app.example.com"
    assert ok.headers["access-control-allow-credentials"] == "true"

    pre = client.options(
        "/ping",
        headers={
            "Origin": "https://app.example.com",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert pre.status_code == 200
    assert pre.headers["access-control-allow-origin"] == "https://app.example.com"
    assert "POST" in pre.headers["access-control-allow-methods"]


def test_other_origin_is_not_allowed():
    client = _app(["https://app.example.com"])
    response = client.get("/ping", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in response.headers

    pre = client.options(
        "/ping",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert pre.status_code == 400


def test_never_a_wildcard_origin():
    client = _app(["https://app.example.com"])
    response = client.get("/ping", headers={"Origin": "https://app.example.com"})
    assert response.headers["access-control-allow-origin"] != "*"


def test_env_is_read(monkeypatch):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://a.example.com,https://b.example.com")
    assert cors.allowed_origins() == ["https://a.example.com", "https://b.example.com"]
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "*")
    with pytest.raises(RuntimeError):
        cors.allowed_origins()
