"""
Severe weather: US National Weather Service alerts (api.weather.gov, GeoJSON).

Terms (checked 2026-10-19, weather.gov/documentation/services-web-api): open data, free for any purpose, no key;
every request must carry a User-Agent identifying the application with a contact (NWS_USER_AGENT); the rate limit
is not published ("generous for typical use", retry after ~5 s), so this provider polls one national request
every 15 minutes at most and uses conditional requests. Coverage: United States and territories only.

Only Extreme / Severe alerts are requested. NWS alerts that carry no polygon (they name forecast zones instead)
cannot be placed without a zone lookup, so they are skipped and counted; asking NWS per supplier location would
send customer coordinates to a third party, which this design avoids.
"""

import json
import os
from typing import Dict, List

from signals.base import Event, FetchResult, Provider, ProviderError, clean_text
from signals.geo import circle_from_points


URL = "https://api.weather.gov/alerts/active?status=actual&message_type=alert&severity=Extreme,Severe"
SEVERITY = {"Extreme": "CRITICAL", "Severe": "WARNING", "Moderate": "INFO", "Minor": "INFO"}
MAX_FEATURES = 5000


def _points(geometry) -> List[tuple]:
    """(lat, lon) of every vertex of a Polygon / MultiPolygon (GeoJSON order is lon, lat)."""

    if not isinstance(geometry, dict):
        return []

    kind, coordinates = geometry.get("type"), geometry.get("coordinates")
    rings = []

    if kind == "Polygon" and isinstance(coordinates, list):
        rings = coordinates
    elif kind == "MultiPolygon" and isinstance(coordinates, list):
        rings = [ring for polygon in coordinates if isinstance(polygon, list) for ring in polygon]

    points = []

    for ring in rings:
        for position in ring if isinstance(ring, list) else []:
            try:
                points.append((float(position[1]), float(position[0])))
            except (TypeError, ValueError, IndexError):
                continue

    return points


class NwsProvider(Provider):
    name = "nws"
    label = "NWS"
    event_type = "WEATHER"
    hosts = ("api.weather.gov",)
    min_interval_minutes = 15
    max_bytes = 12 * 1024 * 1024
    lists_active_only = True
    attribution = "Weather alerts: U.S. National Weather Service (weather.gov)"

    def __init__(self, user_agent: str = ""):
        self.user_agent = user_agent or os.getenv("NWS_USER_AGENT", "")

    def urls(self) -> List[str]:
        return [URL]

    def headers(self) -> Dict[str, str]:
        if len(self.user_agent.strip()) < 8:
            raise ProviderError("NWS_USER_AGENT is not set (NWS requires an application name and contact).")

        return {"User-Agent": self.user_agent.strip(), "Accept": "application/geo+json"}

    def parse(self, body: bytes) -> FetchResult:
        from signals.xmlsafe import parse_date

        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ProviderError("The weather feed is not valid JSON.") from None

        features = data.get("features") if isinstance(data, dict) else None

        if not isinstance(features, list):
            raise ProviderError("The weather feed has no features.")

        result = FetchResult()

        for feature in features[:MAX_FEATURES]:
            try:
                props = feature["properties"]
                circle = circle_from_points(_points(feature.get("geometry")))
                severity = SEVERITY.get(props.get("severity"))

                if circle is None or severity is None:
                    result.skipped += 1
                    continue

                lat, lon, radius = circle
                result.events.append(
                    Event(
                        provider=self.name, external_id=props["id"], type="WEATHER", severity=severity,
                        title=clean_text(props.get("headline") or props.get("event"), 300),
                        category=clean_text(props.get("event"), 100), severity_label=props.get("severity") or "",
                        latitude=lat, longitude=lon, radius_km=radius, country="US",
                        starts_at=parse_date(props.get("onset") or props.get("effective")),
                        ends_at=parse_date(props.get("ends") or props.get("expires")),
                        source_url=props.get("@id") or feature.get("id"),
                    )
                )
            except (KeyError, TypeError, AttributeError, ProviderError):
                result.skipped += 1

        return result
