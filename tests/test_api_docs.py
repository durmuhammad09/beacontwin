"""The internal API docs are off in production unless switched on; the public /v1 docs stay available."""

import pytest

from main import api_docs_enabled


@pytest.mark.parametrize(
    ("app_env", "flag", "expected"),
    [
        ("production", "", False),
        ("prod", "", False),
        ("development", "", True),
        ("", "", True),
        ("production", "true", True),
        ("development", "false", False),
        ("production", "maybe", False),
    ],
)
def test_api_docs_default_off_in_production(monkeypatch, app_env, flag, expected):
    monkeypatch.setenv("APP_ENV", app_env)
    monkeypatch.setenv("API_DOCS_ENABLED", flag)
    assert api_docs_enabled() is expected


def test_public_api_docs_stay_on(client):
    assert client.get("/v1/openapi.json").status_code == 200
