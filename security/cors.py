"""
CORS (3.11). Off by default: the web frontend (web/) talks to the API from its own server (BFF), so the
browser never calls the API cross-origin. CORS_ALLOWED_ORIGINS is only for browser apps that call the API
directly. It is a comma-separated list of exact origins (scheme://host[:port], no path); "*" is refused
because credentials are allowed (the API itself uses bearer tokens, never cookies).
"""

import os
from typing import List
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware


ALLOWED_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
ALLOWED_HEADERS = ["Authorization", "Content-Type", "X-API-Key", "Accept"]
EXPOSED_HEADERS = ["X-Request-ID", "Retry-After"]
PREFLIGHT_MAX_AGE_SECONDS = 600


def parse_origins(raw) -> List[str]:
    """Validated, de-duplicated origins from the env value (RuntimeError on anything unsafe or malformed)."""

    origins: List[str] = []

    for item in (raw or "").split(","):
        origin = item.strip()

        if not origin:
            continue

        if "*" in origin:
            raise RuntimeError("CORS_ALLOWED_ORIGINS must list exact origins; wildcards are not allowed.")

        parts = urlsplit(origin)

        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise RuntimeError("CORS_ALLOWED_ORIGINS entries must look like https://app.example.com.")

        if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username or parts.password:
            raise RuntimeError("CORS_ALLOWED_ORIGINS entries are origins only (no path, query or credentials).")

        try:
            parts.port  # noqa: B018 - raises ValueError on a bad port
        except ValueError:
            raise RuntimeError("CORS_ALLOWED_ORIGINS has an invalid port.") from None

        normalized = f"{parts.scheme}://{parts.netloc}".lower()

        if normalized not in origins:
            origins.append(normalized)

    return origins


def allowed_origins() -> List[str]:
    return parse_origins(os.getenv("CORS_ALLOWED_ORIGINS"))


def install(app: FastAPI, origins: List[str] = None) -> List[str]:
    """Add the CORS middleware when origins are configured. Call last so it is outermost (answers preflights)."""

    origins = allowed_origins() if origins is None else origins

    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=ALLOWED_METHODS,
            allow_headers=ALLOWED_HEADERS,
            expose_headers=EXPOSED_HEADERS,
            max_age=PREFLIGHT_MAX_AGE_SECONDS,
        )

    return origins
