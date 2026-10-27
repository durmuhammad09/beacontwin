"""
HTTP client for connectors that talk to an external system (Business
Central, NetSuite, Shopify, ...). The framework ships it so every connector
gets the same safety properties:

  * https only, and only to the hosts the connector allows
    (allowed_hosts: "api.example.com" or "*.example.com"),
  * every resolved address must be public (no private, loopback, link-local
    or reserved ranges: a tenant-supplied account name cannot aim the
    server at its own network); the connection is made to that checked
    address and TLS still verifies the host name,
  * redirects are followed only within the same host (at most 3); a
    redirect to another host is an error, the Authorization header is
    never sent elsewhere,
  * timeouts (connect 5 s, read 30 s by default),
  * retries with exponential backoff and jitter on connection errors,
    HTTP 429 and 5xx (honouring Retry-After, at most 60 s per wait),
  * a response size cap (10 MB by default),
  * errors name the host and the status only: never the URL's query, the
    headers or the body.

No network call is made unless a connector calls request(); tests replace
_send.
"""

import email.utils
import json as jsonlib
import random
import socket
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Sequence, Tuple
from urllib.parse import urlencode, urljoin, urlsplit

import certifi
import urllib3

from core import webhooks
from integrations.base import ConnectorError


CONNECT_TIMEOUT, READ_TIMEOUT = 5, 30
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 3
RETRY_STATUSES = (429, 500, 502, 503, 504)
MAX_RETRY_WAIT = 60
BACKOFF_BASE, BACKOFF_CAP = 1.0, 30.0
REDIRECT_STATUSES = (301, 302, 303, 307, 308)
USER_AGENT = "SCDT-Integrations/1"


class HttpError(ConnectorError):
    """A request failed. The message is safe to show (host and status, no secrets)."""


class ResponseTooLarge(HttpError):
    """The response exceeded the size cap (not retried)."""


@dataclass
class Response:
    status: int
    headers: Dict[str, str]
    body: bytes

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self) -> Any:
        try:
            return jsonlib.loads(self.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise HttpError("The response was not valid JSON.") from None


def host_allowed(host: str, allowed_hosts: Sequence[str]) -> bool:
    host = host.lower()

    for pattern in allowed_hosts:
        pattern = pattern.lower()

        if pattern.startswith("*.") and host.endswith(pattern[1:]) and len(host) > len(pattern) - 1:
            return True

        if host == pattern:
            return True

    return False


def retry_wait(attempt: int, retry_after: Optional[str], rng=random.random) -> float:
    """Seconds to wait before retry number `attempt` (1-based)."""

    if retry_after:
        value = retry_after.strip()

        if value.isdigit():
            return min(float(value), MAX_RETRY_WAIT)

        try:
            when = email.utils.parsedate_to_datetime(value)
            now = datetime.now(timezone.utc) if when.tzinfo else datetime.utcnow()
            return max(0.0, min((when - now).total_seconds(), MAX_RETRY_WAIT))
        except (TypeError, ValueError):
            pass

    wait = min(BACKOFF_CAP, BACKOFF_BASE * (2 ** (attempt - 1)))
    return wait * (0.9 + 0.2 * rng())


def _check_url(url: str, allowed_hosts: Sequence[str]):
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018  (raises ValueError on a bad port)
    except ValueError:
        raise HttpError("The URL is not valid.") from None

    host = (parts.hostname or "").lower()

    if parts.scheme != "https" or not host or parts.username is not None or parts.password is not None:
        raise HttpError("Only plain https:// URLs are allowed.")

    if not host_allowed(host, allowed_hosts):
        raise HttpError(f"The host {host} is not allowed for this connector.")

    return parts


def _resolve(host: str, port: int):
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise HttpError(f"Could not resolve {host}.") from None

    addresses = sorted({info[4][0] for info in infos}, key=lambda a: (":" in a, a))

    if not addresses:
        raise HttpError(f"Could not resolve {host}.")

    if not all(webhooks.address_allowed(a) for a in addresses):
        raise HttpError(f"{host} resolves to a blocked (non-public) address.")

    return addresses[0]


def _send(
    method: str, parts, address: str, headers: Dict[str, str], body: Optional[bytes],
    timeout: Tuple[float, float], max_bytes: int,
) -> Tuple[int, Dict[str, str], bytes]:
    """One request to the checked address; (status, headers, body up to max_bytes)."""

    host = parts.hostname
    port = parts.port or 443
    host_header = f"[{host}]" if ":" in host else host

    if port != 443:
        host_header = f"{host_header}:{port}"

    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")

    try:
        with urllib3.HTTPSConnectionPool(
            host=address, port=port, maxsize=1, retries=False, timeout=urllib3.Timeout(connect=timeout[0], read=timeout[1]),
            server_hostname=host, assert_hostname=host, cert_reqs="CERT_REQUIRED", ca_certs=certifi.where(),
        ) as pool:
            response = pool.urlopen(
                method, path, body=body, headers={**headers, "Host": host_header},
                redirect=False, retries=False, preload_content=False, assert_same_host=False,
            )
            received, chunks = 0, []

            try:
                for chunk in response.stream(64 * 1024):
                    received += len(chunk)

                    if received > max_bytes:
                        raise ResponseTooLarge("The response is too large.")

                    chunks.append(chunk)
            finally:
                response.release_conn()

            return response.status, {k.lower(): v for k, v in response.headers.items()}, b"".join(chunks)
    except (urllib3.exceptions.HTTPError, OSError) as exc:
        raise HttpError(f"Connection to {host} failed ({type(exc).__name__}).") from None


def request(
    method: str, url: str, *, allowed_hosts: Sequence[str], headers: Optional[Dict[str, str]] = None,
    params: Optional[Dict[str, Any]] = None, json: Any = None, form: Optional[Dict[str, str]] = None,
    timeout: Tuple[float, float] = (CONNECT_TIMEOUT, READ_TIMEOUT), max_bytes: int = MAX_RESPONSE_BYTES,
    retries: int = 3, sleep=time.sleep,
) -> Response:
    """
    Send the request; the final Response (check .ok). Raises HttpError when
    the URL or a redirect is not allowed, the connection keeps failing, or
    the response is too large. A 429 / 5xx that outlasts the retries is
    returned as a Response so the caller can report its status.
    """

    method = method.upper()
    parts = _check_url(url, allowed_hosts)

    if params:
        parts = urlsplit(url + ("&" if parts.query else "?") + urlencode(params))

    body = None
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}

    if json is not None:
        body = jsonlib.dumps(json).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    elif form is not None:
        body = urlencode(form).encode("utf-8")
        request_headers["Content-Type"] = "application/x-www-form-urlencoded"

    origin_host = parts.hostname.lower()
    redirects = 0
    attempt = 0

    while True:
        address = _resolve(parts.hostname, parts.port or 443)

        try:
            status, response_headers, content = _send(method, parts, address, request_headers, body, timeout, max_bytes)
        except ResponseTooLarge:
            raise
        except HttpError:
            attempt += 1

            if attempt > retries:
                raise

            sleep(retry_wait(attempt, None))
            continue

        if status in REDIRECT_STATUSES and response_headers.get("location"):
            redirects += 1
            target = urljoin(parts.geturl(), response_headers["location"])

            if redirects > MAX_REDIRECTS:
                raise HttpError("Too many redirects.")

            parts = _check_url(target, allowed_hosts)

            if parts.hostname.lower() != origin_host:
                raise HttpError("The server redirected to another host; not followed.")

            if status in (301, 302, 303) and method not in ("GET", "HEAD"):
                method, body = "GET", None
                request_headers.pop("Content-Type", None)

            continue

        if status in RETRY_STATUSES:
            attempt += 1

            if attempt <= retries:
                sleep(retry_wait(attempt, response_headers.get("retry-after")))
                continue

        return Response(status, response_headers, content)
