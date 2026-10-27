"""
Geocoding of supplier and location addresses (3.4, network map).

Coordinates normally come from the user (latitude / longitude, source "manual").
For rows that have an address but no coordinates, POST /network/geocode asks a
provider, chosen by the GEOCODER setting:

    none        (default) no provider: coordinates are entered by hand only,
                nothing ever leaves the server.
    nominatim   OpenStreetMap's public geocoder (or GEOCODER_NOMINATIM_URL, an
                https URL that resolves to a public address). Needs
                GEOCODER_USER_AGENT (its usage policy: identify the application
                with a contact), at most one request per second (throttled
                here, per process), results cached. Addresses are sent to that
                service; switch it on only if that is acceptable.

Other providers (paid APIs) plug in with register_provider(name, factory): a
factory returns an object with `name` and geocode(query, country) ->
(latitude, longitude) | None, raising GeocodingError on a provider failure.
Outbound calls go through integrations/http.py (https only, host allowlist,
public addresses only, size cap, bounded redirects).

Cache (geocode_cache): per company, keyed by the SHA-256 of the normalised
address text, so the address itself is not stored and one company's lookups
never serve another. "Not found" is cached too, for a week. Geocoding is
never done while serving GET /network.
"""

import hashlib
import os
import re
import threading
import time
from datetime import timedelta
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from database.models import GeocodeCache, Location, Supplier
from database.session import utcnow
from integrations import http
from integrations.base import ConnectorError


DEFAULT_NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
MIN_INTERVAL_SECONDS = 1.0  # Nominatim usage policy: an absolute maximum of one request per second
NOT_FOUND_RETRY_AFTER = timedelta(days=7)
MAX_BATCH = 25  # rows per POST /network/geocode: the throttle makes each lookup take about a second
ADDRESS_FIELDS = ("address", "city", "postal_code", "country")


class GeocodingError(Exception):
    """The provider failed. The message is safe to show (no address, no secrets)."""


class GeocodingDisabled(GeocodingError):
    """GEOCODER=none: there is no provider to ask."""


# ============================================================
# PROVIDERS
# ============================================================

class NoGeocoder:
    name = "none"

    def geocode(self, query: str, country: Optional[str] = None):
        raise GeocodingDisabled(
            "Geocoding is not enabled on this server (GEOCODER=none). Enter latitude and longitude by hand, "
            "or ask the operator to set GEOCODER."
        )


class NominatimGeocoder:
    name = "nominatim"

    def __init__(self, user_agent: str, url: str = DEFAULT_NOMINATIM_URL, request=None, clock=time.monotonic, sleep=time.sleep):
        self.user_agent = user_agent
        self.url = url
        self._host = (urlsplit(url).hostname or "").lower()
        self._request = request or http.request
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._last = None

    def _throttle(self) -> None:
        with self._lock:
            now = self._clock()

            if self._last is not None and now - self._last < MIN_INTERVAL_SECONDS:
                self._sleep(MIN_INTERVAL_SECONDS - (now - self._last))
                now = self._clock()

            self._last = now

    def geocode(self, query: str, country: Optional[str] = None):
        params = {"q": query, "format": "jsonv2", "limit": "1"}

        if country:
            params["countrycodes"] = country.lower()

        self._throttle()

        try:
            response = self._request(
                "GET", self.url, allowed_hosts=[self._host], params=params,
                headers={"User-Agent": self.user_agent}, retries=1,
            )
        except ConnectorError as exc:
            raise GeocodingError(f"The geocoder could not be reached ({exc}).") from None

        if not response.ok:
            raise GeocodingError(f"The geocoder answered with HTTP {response.status}.")

        rows = response.json()

        if not isinstance(rows, list) or not rows:
            return None

        try:
            return _valid(float(rows[0]["lat"]), float(rows[0]["lon"]))
        except (KeyError, TypeError, ValueError):
            raise GeocodingError("The geocoder's answer was not understood.") from None


def _valid(latitude: float, longitude: float):
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise GeocodingError("The geocoder returned coordinates out of range.")

    return round(latitude, 6), round(longitude, 6)


def _nominatim():
    agent = (os.getenv("GEOCODER_USER_AGENT") or "").strip()
    url = (os.getenv("GEOCODER_NOMINATIM_URL") or DEFAULT_NOMINATIM_URL).strip()

    if len(agent) < 8 or "\n" in agent or "\r" in agent:
        raise RuntimeError(
            "GEOCODER=nominatim requires GEOCODER_USER_AGENT: a name and contact for this installation "
            "(e.g. 'AcmeSupplyTwin/1.0 ops@acme.example'), as the Nominatim usage policy asks."
        )

    if urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
        raise RuntimeError("GEOCODER_NOMINATIM_URL must be an https:// URL.")

    return NominatimGeocoder(agent, url)


PROVIDERS: Dict[str, Callable[[], object]] = {"none": NoGeocoder, "nominatim": _nominatim}

_instances: Dict[str, object] = {}


def register_provider(name: str, factory: Callable[[], object]) -> None:
    """Plug in another provider (e.g. a paid API); select it with GEOCODER=<name>."""

    if not re.fullmatch(r"[a-z][a-z0-9_]{1,29}", name):
        raise ValueError("A provider name is 2-30 lower-case letters, digits or underscores.")

    PROVIDERS[name] = factory
    _instances.pop(name, None)


def provider_name() -> str:
    return (os.getenv("GEOCODER") or "none").strip().lower()


def validate_env() -> None:
    """Refuses to start with an unknown GEOCODER or an incomplete nominatim setting (RuntimeError)."""

    name = provider_name()

    if name not in PROVIDERS:
        raise RuntimeError(f"GEOCODER must be one of: {', '.join(sorted(PROVIDERS))}.")

    get_geocoder()


def get_geocoder():
    name = provider_name()

    if name not in PROVIDERS:
        raise RuntimeError(f"GEOCODER must be one of: {', '.join(sorted(PROVIDERS))}.")

    # One instance per provider: the 1 request/second throttle is shared by every request.
    if name not in _instances:
        _instances[name] = PROVIDERS[name]()

    return _instances[name]


def reset() -> None:
    """Forget the provider instances (tests, after changing GEOCODER)."""

    _instances.clear()


# ============================================================
# ADDRESSES
# ============================================================

def _text(value) -> str:
    return " ".join(str(value or "").replace(",", " ").split())


def address_query(entity) -> Optional[Tuple[str, Optional[str]]]:
    """
    (query text, country code) for a supplier or location, or None when it has no usable address:
    at least a street, city or postal code is needed (a country alone does not locate anything).
    """

    street, city, postal = (_text(getattr(entity, f, None)) for f in ("address", "city", "postal_code"))
    country = _text(getattr(entity, "country", None)) or None
    free = _text(getattr(entity, "location", None)) if isinstance(entity, Supplier) else ""

    if not (street or city or postal):
        # Older suppliers only have the free-text "location" ("Karachi").
        if not free:
            return None

        return ", ".join(p for p in (free, country) if p), country

    return ", ".join(p for p in (street, city, postal, country) if p), country


def normalise(query: str) -> str:
    return re.sub(r"[^\w]+", " ", query.casefold()).strip()


def lookup_key(query: str) -> str:
    return hashlib.sha256(normalise(query).encode("utf-8")).hexdigest()


def stamp(entity, changes) -> None:
    """
    Keep the position bookkeeping right after a create / update (call after the fields are set).
    Coordinates given by the user are "manual"; clearing them clears the stamp; changing the address
    of a geocoded row forgets its (now doubtful) coordinates so it is geocoded again.
    """

    changes = set(changes)

    if changes & {"latitude", "longitude"}:
        if entity.latitude is None:
            entity.geocode_source = None
            entity.geocoded_at = None
        else:
            entity.geocode_source = "manual"
            entity.geocoded_at = utcnow()
    elif changes & set(ADDRESS_FIELDS + ("location",)) and entity.geocode_source not in (None, "manual"):
        entity.latitude = entity.longitude = None
        entity.geocode_source = None
        entity.geocoded_at = None


# ============================================================
# BATCH GEOCODING
# ============================================================

def _cached(db: Session, company_id: int, provider: str, key: str):
    row = (
        db.query(GeocodeCache)
        .filter(GeocodeCache.company_id == company_id, GeocodeCache.provider == provider, GeocodeCache.lookup_key == key)
        .first()
    )

    if row is not None and row.latitude is None and utcnow() - row.created_at > NOT_FOUND_RETRY_AFTER:
        db.delete(row)
        db.flush()
        return None

    return row


def _missing(db: Session, company_id: int, kind: str, ids: Optional[List[int]]):
    model = Supplier if kind == "supplier" else Location
    query = db.query(model).filter(
        model.company_id == company_id, model.latitude.is_(None), model.longitude.is_(None)
    )

    if ids:
        query = query.filter(model.id.in_(ids))

    return query.order_by(model.id).all()


def geocode_missing(
    db: Session, company_id: int, kinds=("supplier", "location"), ids: Optional[Dict[str, List[int]]] = None,
    limit: int = MAX_BATCH, geocoder=None,
) -> dict:
    """
    Look up coordinates for suppliers / locations that have an address but none yet: at most `limit`
    provider calls (cache hits are free). Does not commit. Returns counts and what is left to do.
    A provider failure stops the batch (rows done so far keep their result).
    """

    geocoder = geocoder or get_geocoder()
    limit = max(1, min(int(limit), MAX_BATCH))
    result = {
        "provider": geocoder.name, "geocoded": 0, "from_cache": 0, "not_found": 0, "no_address": 0,
        "remaining": 0, "error": None,
    }
    lookups = 0
    stopped = False

    for kind in kinds:
        for entity in _missing(db, company_id, kind, (ids or {}).get(kind)):
            wanted = address_query(entity)

            if wanted is None:
                result["no_address"] += 1
                continue

            if stopped:
                result["remaining"] += 1
                continue

            query, country = wanted
            key = lookup_key(query)
            hit = _cached(db, company_id, geocoder.name, key)

            if hit is None:
                if lookups >= limit:
                    result["remaining"] += 1
                    continue

                lookups += 1

                try:
                    found = geocoder.geocode(query, country)
                except GeocodingError as exc:
                    result["error"] = str(exc)
                    result["remaining"] += 1
                    stopped = True
                    continue

                hit = GeocodeCache(
                    company_id=company_id, provider=geocoder.name, lookup_key=key,
                    latitude=found[0] if found else None, longitude=found[1] if found else None,
                )
                db.add(hit)
                db.flush()
                cached = False
            else:
                cached = True

            if hit.latitude is None:
                result["not_found"] += 1
                continue

            entity.latitude, entity.longitude = hit.latitude, hit.longitude
            entity.geocode_source = geocoder.name
            entity.geocoded_at = utcnow()
            result["from_cache" if cached else "geocoded"] += 1

    return result
