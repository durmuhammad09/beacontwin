"""
External risk signals (3.5): the provider interface and the shared building blocks.

A provider turns one outside feed into normalised `Event`s: type, severity, location (latitude / longitude
with a footprint radius, or a country), start / end and the source URL. Providers never touch the database
and never open sockets themselves: they receive a `Transport` (production: integrations/http.py, which allows
https only, to the hosts the provider names, public addresses only, no cross-host redirects, size cap, retries
with backoff; tests: a fake). core/external_signals.py stores the events, caches by ETag / Last-Modified,
matches them to a company's suppliers and locations and raises alerts.

Adding a provider (for example a paid port-congestion or geopolitical-risk feed): subclass `Provider`, set
`name`, `event_type`, `hosts`, `min_interval_minutes` and implement `fetch()`; register it in signals/__init__.py.
Credentials, if any, come from the environment, never from the database or the logs.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Sequence

from integrations.http import Response


EVENT_TYPES = ("WEATHER", "DISASTER", "NEWS", "PORT_CONGESTION", "GEOPOLITICAL")
SEVERITIES = ("INFO", "WARNING", "CRITICAL")

MAX_TITLE = 300
MAX_CATEGORY = 100
MAX_URL = 500
MAX_EVENTS_PER_FETCH = 2000

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class ProviderError(Exception):
    """A feed could not be fetched or understood. The message is safe to store and show (no URLs with secrets)."""


def clean_text(value, limit: int) -> str:
    """Feed text is untrusted: control characters out, whitespace collapsed, length capped."""

    text = _CONTROL.sub(" ", str(value or ""))
    return " ".join(text.split())[:limit]


def clean_url(value) -> Optional[str]:
    """Only plain https links are kept (they are shown to users and must never be javascript: or similar)."""

    url = clean_text(value, MAX_URL).strip()
    return url if url.startswith("https://") and " " not in url else None


@dataclass
class Event:
    provider: str
    external_id: str
    type: str
    severity: str
    title: str
    category: str = ""
    severity_label: str = ""  # the feed's own wording ("Red", "Severe"), shown in explanations
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    radius_km: float = 0.0  # footprint of the event around its point
    country: Optional[str] = None  # ISO 3166-1 alpha-2
    starts_at: Optional[datetime] = None  # naive UTC
    ends_at: Optional[datetime] = None  # naive UTC; None: unknown (kept while the feed still lists it)
    source_url: Optional[str] = None

    def __post_init__(self):
        if self.type not in EVENT_TYPES:
            raise ProviderError("Unknown event type.")

        if self.severity not in SEVERITIES:
            raise ProviderError("Unknown severity.")

        self.title = clean_text(self.title, MAX_TITLE)
        self.category = clean_text(self.category, MAX_CATEGORY)
        self.severity_label = clean_text(self.severity_label, 40)
        self.external_id = clean_text(self.external_id, 300)
        self.source_url = clean_url(self.source_url)

        if self.latitude is not None and self.longitude is not None:
            if not (-90 <= self.latitude <= 90 and -180 <= self.longitude <= 180):
                self.latitude = self.longitude = None
        else:
            self.latitude = self.longitude = None

        self.radius_km = max(0.0, min(float(self.radius_km or 0.0), 2000.0))


@dataclass
class FeedItem:
    """One entry of a generic RSS / Atom feed (no severity or place yet: the news provider matches it to names)."""

    guid: str
    title: str
    summary: str = ""
    link: Optional[str] = None
    published: Optional[datetime] = None  # naive UTC


@dataclass
class FetchResult:
    events: List[Event] = field(default_factory=list)
    items: List[FeedItem] = field(default_factory=list)
    not_modified: bool = False
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    skipped: int = 0  # entries the provider could not use (no usable place, malformed)


class Transport:
    """How providers reach the network. `get` returns an integrations.http.Response (or raises HttpError)."""

    def get(self, url: str, *, headers: Dict[str, str], allowed_hosts: Sequence[str], max_bytes: int) -> Response:
        raise NotImplementedError


class HttpTransport(Transport):
    def get(self, url, *, headers, allowed_hosts, max_bytes):
        from integrations import http

        return http.request("GET", url, allowed_hosts=allowed_hosts, headers=headers, max_bytes=max_bytes, retries=2)


class Provider:
    name = ""
    event_type = "WEATHER"
    label = ""  # shown in explanations ("GDACS")
    hosts: Sequence[str] = ()
    min_interval_minutes = 15
    max_bytes = 5 * 1024 * 1024
    attribution = ""
    lists_active_only = False  # the feed lists every currently active event (an event it drops has ended)

    def urls(self) -> List[str]:
        raise NotImplementedError

    def headers(self) -> Dict[str, str]:
        return {}

    def parse(self, body: bytes) -> FetchResult:
        raise NotImplementedError

    def fetch(self, transport: Transport, url: str, etag: Optional[str] = None, last_modified: Optional[str] = None) -> FetchResult:
        """Conditional GET (ETag / If-Modified-Since); a 304 returns not_modified. ProviderError on any failure."""

        from integrations.base import ConnectorError

        headers = {"Accept": "application/xml, application/json, application/geo+json, */*;q=0.1", **self.headers()}

        if etag:
            headers["If-None-Match"] = etag

        if last_modified:
            headers["If-Modified-Since"] = last_modified

        try:
            response = transport.get(url, headers=headers, allowed_hosts=self.hosts_for(url), max_bytes=self.max_bytes)
        except ConnectorError as exc:
            raise ProviderError(str(exc)[:200]) from None

        if response.status == 304:
            return FetchResult(not_modified=True, etag=etag, last_modified=last_modified)

        if not response.ok:
            raise ProviderError(f"The feed answered with HTTP {response.status}.")

        result = self.parse(response.body)
        result.etag = response.headers.get("etag")
        result.last_modified = response.headers.get("last-modified")
        return result

    def hosts_for(self, url: str) -> Sequence[str]:
        return self.hosts
