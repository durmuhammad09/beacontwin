"""
The API must refuse to start with a weak or placeholder JWT secret.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from security.jwt import (
    MIN_SECRET_BYTES,
    PLACEHOLDER_SECRETS,
    validate_int_setting,
    validate_jwt_algorithm,
    validate_jwt_secret,
)


ROOT = Path(__file__).resolve().parent.parent
STRONG = "q8V1mZ0pX3rT7bY2nK6cW9eH4jL5sD0fG1aU8iO2" * 2


@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_secret_rejected(value):
    with pytest.raises(RuntimeError, match="not set"):
        validate_jwt_secret(value)


def test_short_secret_rejected():
    with pytest.raises(RuntimeError, match=f"at least {MIN_SECRET_BYTES} bytes"):
        validate_jwt_secret("x" * (MIN_SECRET_BYTES - 1))


@pytest.mark.parametrize("value", sorted(PLACEHOLDER_SECRETS) + ["change_me_please_this_is_long_enough_0123456789"])
def test_placeholders_rejected(value):
    with pytest.raises(RuntimeError, match="placeholder|bytes"):
        validate_jwt_secret(value)


def test_length_is_measured_in_bytes():
    # 11 three-byte characters = 33 bytes.
    assert validate_jwt_secret("€" * 11) == "€" * 11


def test_strong_secret_accepted():
    assert validate_jwt_secret(STRONG) == STRONG


def test_env_example_placeholder_is_always_rejected():
    line = next(
        line for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
        if line.startswith("JWT_SECRET_KEY=")
    )
    value = line.split("=", 1)[1].strip()

    with pytest.raises(RuntimeError):
        validate_jwt_secret(value)


@pytest.mark.parametrize("value", ["none", "None", "RS256", "ES256", "HS1", "hs256"])
def test_unsafe_algorithms_rejected(value):
    # "none" would make PyJWT accept unsigned tokens.
    with pytest.raises(RuntimeError, match="JWT_ALGORITHM"):
        validate_jwt_algorithm(value)


@pytest.mark.parametrize("value, expected", [(None, "HS256"), ("", "HS256"), ("HS512", "HS512")])
def test_hmac_algorithms_accepted(value, expected):
    assert validate_jwt_algorithm(value) == expected


@pytest.mark.parametrize("value", ["0", "-5", "1441", "abc", "1.5"])
def test_token_lifetime_bounds(value):
    with pytest.raises(RuntimeError, match="JWT_ACCESS_TOKEN_EXPIRE_MINUTES"):
        validate_int_setting("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", value, 30, 1, 1440)


def test_token_lifetime_default():
    assert validate_int_setting("X", None, 30, 1, 1440) == 30
    assert validate_int_setting("X", " 60 ", 30, 1, 1440) == 60


def _start_app(secret: str, tmp_path, **extra) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "JWT_SECRET_KEY": secret,
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'startup.db').as_posix()}",
        "JWT_ALGORITHM": "HS256",
        **extra,
    }

    # Set explicitly so the developer's real .env (loaded with
    # override=False) cannot supply a different value.
    return subprocess.run(
        [sys.executable, "-c", "import main"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.parametrize(
    "secret, message",
    [
        ("", "not set"),
        ("too-short", "at least 32 bytes"),
        ("CHANGE_ME_TO_A_LONG_RANDOM_STRING", "placeholder"),
    ],
)
def test_app_fails_fast_on_bad_secret(tmp_path, secret, message):
    result = _start_app(secret, tmp_path)

    assert result.returncode != 0
    assert message in result.stderr


def test_app_fails_fast_on_alg_none(tmp_path):
    result = _start_app(STRONG, tmp_path, JWT_ALGORITHM="none")

    assert result.returncode != 0
    assert "JWT_ALGORITHM must be one of" in result.stderr


def test_app_starts_with_strong_secret(tmp_path):
    result = _start_app(STRONG, tmp_path)

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("value", ["0", "-5", "lots"])
def test_app_fails_fast_on_bad_body_limit(tmp_path, value):
    result = _start_app(STRONG, tmp_path, MAX_REQUEST_BODY_MB=value)

    assert result.returncode != 0
    assert "MAX_REQUEST_BODY_MB" in result.stderr


# ------------------------------------------------------------
# Request body size limit
# ------------------------------------------------------------

def _tiny_limit_app(max_bytes):
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    from security.middleware import BodySizeLimitMiddleware

    app = FastAPI()
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=max_bytes)

    @app.post("/echo")
    async def echo(request: Request):
        return {"size": len(await request.body())}

    return TestClient(app)


def test_body_over_limit_rejected_by_content_length():
    client = _tiny_limit_app(100)

    assert client.post("/echo", content=b"x" * 100).json() == {"size": 100}

    response = client.post("/echo", content=b"x" * 101)
    assert response.status_code == 413


def test_chunked_body_over_limit_rejected_while_streaming():
    client = _tiny_limit_app(100)

    def chunks():
        for _ in range(10):
            yield b"x" * 50

    # A generator body is sent chunked, without Content-Length.
    response = client.post("/echo", content=chunks())
    assert response.status_code == 413


def test_invalid_content_length_rejected():
    client = _tiny_limit_app(100)

    response = client.post("/echo", content=b"x", headers={"Content-Length": "abc"})
    assert response.status_code == 400


def test_api_rejects_oversized_body_before_authentication(client):
    # No token: the limit applies before authentication and body parsing.
    from security.middleware import MAX_REQUEST_BODY_BYTES

    response = client.post(
        "/inventory-levels/bulk",
        content=b" " * (MAX_REQUEST_BODY_BYTES + 1),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 413
    assert response.headers["X-Content-Type-Options"] == "nosniff"
