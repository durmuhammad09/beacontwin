"""
JWT creation and validation.

Two token types:
    access   short-lived, sent on every request
    refresh  long-lived, only accepted by /auth/refresh; its jti is
             stored server-side so it can be rotated and revoked
"""

import logging
import os
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from dotenv import load_dotenv


load_dotenv()

logger = logging.getLogger("supply_chain_api")


MIN_SECRET_BYTES = 32

# Values that appear in documentation or examples. tests/test_startup_config.py
# checks that the JWT_SECRET_KEY value in .env.example is always in this set.
PLACEHOLDER_SECRETS = frozenset(
    {
        "CHANGE_ME_TO_A_LONG_RANDOM_STRING",
        "CHANGE_ME",
        "changeme",
        "secret",
        "your-secret-key",
    }
)

GENERATE_HINT = 'generate one with: py -c "import secrets; print(secrets.token_urlsafe(64))"'


def validate_jwt_secret(secret) -> str:
    """
    Refuse to run with a missing, short or placeholder signing key.
    Anyone who knows the key can mint tokens for any company.
    """

    if not secret or not secret.strip():
        raise RuntimeError(f"JWT_SECRET_KEY is not set; {GENERATE_HINT}")

    if secret.strip() in PLACEHOLDER_SECRETS or secret.strip().upper().startswith("CHANGE_ME"):
        raise RuntimeError(f"JWT_SECRET_KEY is still the example placeholder; {GENERATE_HINT}")

    if len(secret.encode("utf-8")) < MIN_SECRET_BYTES:
        raise RuntimeError(
            f"JWT_SECRET_KEY must be at least {MIN_SECRET_BYTES} bytes; {GENERATE_HINT}"
        )

    return secret


JWT_SECRET_KEY = validate_jwt_secret(os.getenv("JWT_SECRET_KEY"))

# Only HMAC algorithms work with a shared secret. "none" would accept
# unsigned tokens, so anything outside this list stops the app.
ALLOWED_ALGORITHMS = frozenset({"HS256", "HS384", "HS512"})


def validate_jwt_algorithm(value) -> str:
    value = (value or "HS256").strip()

    if value not in ALLOWED_ALGORITHMS:
        raise RuntimeError(
            f"JWT_ALGORITHM must be one of {', '.join(sorted(ALLOWED_ALGORITHMS))}."
        )

    return value


def validate_int_setting(name: str, value, default: int, minimum: int, maximum: int) -> int:
    raw = default if value is None or str(value).strip() == "" else value

    try:
        number = int(str(raw).strip())
    except ValueError:
        raise RuntimeError(f"{name} must be a whole number.") from None

    if not minimum <= number <= maximum:
        raise RuntimeError(f"{name} must be between {minimum} and {maximum}.")

    return number


JWT_ALGORITHM = validate_jwt_algorithm(os.getenv("JWT_ALGORITHM"))

# At most an hour (3.12; was 24 hours): an access token is checked against the user's token version on every
# request, but a short life still limits what a stolen token is worth.
JWT_ACCESS_TOKEN_EXPIRE_MINUTES = validate_int_setting(
    "JWT_ACCESS_TOKEN_EXPIRE_MINUTES", os.getenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES"), 30, 1, 60
)
JWT_REFRESH_TOKEN_EXPIRE_DAYS = validate_int_setting(
    "JWT_REFRESH_TOKEN_EXPIRE_DAYS", os.getenv("JWT_REFRESH_TOKEN_EXPIRE_DAYS"), 7, 1, 90
)


class TokenError(Exception):
    """Raised for any invalid, expired or wrong-type token."""


def token_version(payload: dict) -> int:
    """The user's token version a token was issued under (tokens from before 3.12 carry none: version 0)."""

    value = payload.get("ver", 0)
    return value if isinstance(value, int) and not isinstance(value, bool) else -1


def create_access_token(user_id: int, company_id: int, role: str, version: int = 0) -> str:
    now = datetime.now(timezone.utc)

    payload = {
        "sub": str(user_id),
        "company_id": company_id,
        "role": role,
        "ver": version,
        "type": "access",
        "iat": now,
        "exp": now + timedelta(minutes=JWT_ACCESS_TOKEN_EXPIRE_MINUTES),
    }

    return jwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)


def create_refresh_token(user_id: int, company_id: int, version: int = 0) -> tuple:
    """
    Returns (token, jti, expires_at) so the caller can persist jti.
    """

    now = datetime.now(timezone.utc)
    jti = uuid.uuid4().hex
    expires_at = now + timedelta(days=JWT_REFRESH_TOKEN_EXPIRE_DAYS)

    payload = {
        "sub": str(user_id),
        "company_id": company_id,
        "ver": version,
        "type": "refresh",
        "jti": jti,
        "iat": now,
        "exp": expires_at,
    }

    token = jwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)

    return token, jti, expires_at


def decode_token(token: str, expected_type: str) -> dict:
    try:
        payload = jwt.decode(
            token,
            JWT_SECRET_KEY,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "sub", "type"]},
        )
    except jwt.PyJWTError as exc:
        raise TokenError("Invalid or expired token") from exc

    if payload.get("type") != expected_type:
        raise TokenError("Wrong token type")

    if payload.get("company_id") is None:
        raise TokenError("Token has no company scope")

    return payload


def decode_access_token(token: str) -> dict:
    return decode_token(token, "access")
