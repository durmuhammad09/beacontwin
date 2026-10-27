"""
Outbound calls to payment providers.

Every call: HTTPS only, a connect/read timeout, no redirects (a redirect
could carry the API key elsewhere), a size cap and a JSON-object check on
the answer. Logs carry the provider and HTTP status only, never bodies,
keys or customer details.
"""

import logging
from typing import Any, Optional
from urllib.parse import urlparse

import requests

from billing.base import ProviderRequestError


logger = logging.getLogger("supply_chain_api")

TIMEOUT = (5, 20)  # seconds: connect, read
MAX_RESPONSE_BYTES = 1024 * 1024

UNAVAILABLE = "The billing provider could not be reached. Please try again in a moment."


def call(
    provider: str,
    method: str,
    url: str,
    api_key: str,
    *,
    json: Optional[dict] = None,
    data: Optional[Any] = None,
    extra_headers: Optional[dict] = None,
) -> dict:
    if urlparse(url).scheme != "https":
        raise ProviderRequestError(UNAVAILABLE)

    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json", **(extra_headers or {})}

    try:
        response = requests.request(
            method, url, headers=headers, json=json, data=data, timeout=TIMEOUT, allow_redirects=False,
        )
    except requests.RequestException as exc:
        logger.warning("Billing provider %s request failed: %s", provider, type(exc).__name__)
        raise ProviderRequestError(UNAVAILABLE) from None

    if not 200 <= response.status_code < 300:
        logger.warning("Billing provider %s returned HTTP %s", provider, response.status_code)
        raise ProviderRequestError(UNAVAILABLE)

    if len(response.content or b"") > MAX_RESPONSE_BYTES:
        logger.warning("Billing provider %s response too large", provider)
        raise ProviderRequestError(UNAVAILABLE)

    try:
        body = response.json()
    except ValueError:
        body = None

    if not isinstance(body, dict):
        logger.warning("Billing provider %s returned a response that is not a JSON object", provider)
        raise ProviderRequestError(UNAVAILABLE)

    return body


def checked_url(provider: str, value: Any) -> str:
    """A URL from a provider response that we send the customer to: https only."""

    parsed = urlparse(value) if isinstance(value, str) and len(value) <= 2000 else None

    if parsed is None or parsed.scheme != "https" or not parsed.netloc:
        logger.warning("Billing provider %s returned no usable URL", provider)
        raise ProviderRequestError(UNAVAILABLE)

    return value
