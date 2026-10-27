"""
Outbound calls to LLM providers.

Every call: HTTPS only (plain http only for a local Ollama), a connect and a
read timeout, no redirects (a redirect could carry the API key elsewhere),
bounded retries with exponential backoff and jitter on 429 / 5xx / timeouts
only, a size cap, and a JSON-object check on the answer. Streams are retried
only before the first byte; a stream that breaks later is an error.

Logs carry the provider, HTTP status and attempt only, never bodies, prompts
or keys.
"""

import json
import logging
import random
import time
from typing import Iterator, Optional, Tuple
from urllib.parse import urlparse

import requests

from ai.providers.base import LLMError


logger = logging.getLogger("supply_chain_api")

CONNECT_TIMEOUT = 5
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_STREAM_BYTES = 2 * 1024 * 1024

# 408 request timeout, 429 rate limited, 5xx (529: Anthropic overloaded).
RETRY_STATUSES = {408, 429, 500, 502, 503, 504, 529}
BACKOFF_BASE = 0.5
BACKOFF_CAP = 8.0
RETRY_AFTER_CAP = 10.0

# Replaced in tests so retries do not wait.
_sleep = time.sleep


def backoff_delay(attempt: int, retry_after: Optional[str] = None) -> float:
    """Exponential backoff with full jitter; a provider's Retry-After (seconds) wins, capped."""

    if retry_after:
        try:
            return max(0.0, min(float(retry_after), RETRY_AFTER_CAP))
        except ValueError:
            pass

    # Jitter only spreads retries out; it needs no cryptographic randomness.
    return random.uniform(0, min(BACKOFF_CAP, BACKOFF_BASE * (2 ** attempt)))  # noqa: S311


def _check_url(url: str, allow_http: bool) -> None:
    parsed = urlparse(url)
    schemes = ("https", "http") if allow_http else ("https",)

    if parsed.scheme not in schemes or not parsed.netloc:
        raise LLMError("bad_url")


def _header(response, name: str) -> Optional[str]:
    headers = getattr(response, "headers", None) or {}
    return headers.get(name) or headers.get(name.lower())


def send(
    provider: str,
    url: str,
    headers: dict,
    payload: dict,
    *,
    timeout_seconds: int,
    max_retries: int,
    stream: bool = False,
    allow_http: bool = False,
):
    """POST with retries; returns the 2xx requests.Response (the caller reads or streams it)."""

    _check_url(url, allow_http)
    reason = "connection"

    for attempt in range(max_retries + 1):
        retry_after = None

        try:
            response = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=(CONNECT_TIMEOUT, timeout_seconds),
                allow_redirects=False,
                stream=stream,
            )
        except requests.Timeout:
            reason = "timeout"
        except requests.RequestException:
            reason = "connection"
        else:
            status = response.status_code

            if 200 <= status < 300:
                return response

            reason = "rate_limited" if status == 429 else f"http_{status}"
            retry_after = _header(response, "Retry-After")
            _close(response)

            if status not in RETRY_STATUSES:
                logger.warning("LLM provider %s returned HTTP %s", provider, status)
                raise LLMError(reason)

        if attempt >= max_retries:
            logger.warning("LLM provider %s failed after %d attempt(s): %s", provider, attempt + 1, reason)
            raise LLMError(reason)

        logger.info("LLM provider %s attempt %d failed (%s); retrying", provider, attempt + 1, reason)
        _sleep(backoff_delay(attempt, retry_after))

    raise LLMError(reason)  # pragma: no cover - the loop always returns or raises


def _close(response) -> None:
    close = getattr(response, "close", None)

    if close is not None:
        close()


def post_json(provider: str, url: str, headers: dict, payload: dict, **options) -> dict:
    response = send(provider, url, headers, payload, **options)

    try:
        content = response.content or b""
    except requests.RequestException:
        raise LLMError("connection") from None

    if len(content) > MAX_RESPONSE_BYTES:
        raise LLMError("too_large")

    try:
        body = json.loads(content)
    except ValueError:
        raise LLMError("malformed") from None

    if not isinstance(body, dict):
        raise LLMError("malformed")

    return body


def iter_lines(response) -> Iterator[str]:
    """Decoded lines of a streamed response, with a total size cap."""

    received = 0

    try:
        for raw in response.iter_lines(chunk_size=1024):
            received += len(raw or b"")

            if received > MAX_STREAM_BYTES:
                raise LLMError("too_large")

            yield raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw or "")
    except requests.Timeout:
        raise LLMError("timeout") from None
    except requests.RequestException:
        raise LLMError("connection") from None
    finally:
        _close(response)


def iter_sse(response) -> Iterator[Tuple[str, str]]:
    """
    (event, data) pairs of a text/event-stream (Anthropic, OpenAI). Both send
    every event's data as one JSON line, so each data line is dispatched at
    once (robust whether or not blank separator lines come through).
    """

    event = ""

    for line in iter_lines(response):
        if not line:
            event = ""
            continue

        if line.startswith(":"):
            continue  # comment / keep-alive

        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value

        if name == "event":
            event = value
        elif name == "data":
            yield event or "message", value
            event = ""


def iter_ndjson(response) -> Iterator[dict]:
    """One JSON object per line (Ollama)."""

    for line in iter_lines(response):
        if not line.strip():
            continue

        try:
            item = json.loads(line)
        except ValueError:
            raise LLMError("malformed") from None

        if not isinstance(item, dict):
            raise LLMError("malformed")

        yield item


def json_object(data: str) -> dict:
    try:
        item = json.loads(data)
    except ValueError:
        raise LLMError("malformed") from None

    if not isinstance(item, dict):
        raise LLMError("malformed")

    return item
