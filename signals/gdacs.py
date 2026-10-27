"""
Natural disasters: GDACS (Global Disaster Alert and Coordination System, EC Joint Research Centre / UN OCHA),
RSS feed https://www.gdacs.org/xml/rss.xml.

Terms (checked 2026-10-19, gdacs.org/About/termofuse.aspx and feed_reference.aspx): free public feeds for the
humanitarian community and disaster-management professionals; information is "as is", not a substitute for the
official alerts of local authorities, and automated earthquake / cyclone alerts are not human-reviewed. The terms
publish no rate limit and do not address commercial reuse or attribution: the feeds refresh about every 6 minutes,
this provider polls every 15 minutes with conditional requests, shows "Source: GDACS" with a link, and the
operator should confirm that the use is acceptable (see README, External signals).

Alert levels: Red = CRITICAL, Orange = WARNING, Green = INFO. The feed gives a point; the footprint radius is a
simplification by event type and alert level (FOOTPRINT_KM).
"""

from typing import Dict, List

from signals.base import Event, FetchResult, Provider, ProviderError
from signals.xmlsafe import child_text, find_child, local, parse_date, parse_xml


URL = "https://www.gdacs.org/xml/rss.xml"
LEVEL = {"red": "CRITICAL", "orange": "WARNING", "green": "INFO"}
KIND = {"EQ": "earthquake", "TC": "tropical cyclone", "FL": "flood", "VO": "volcano", "DR": "drought", "WF": "wildfire", "TS": "tsunami"}
# Base footprint radius (km) of an Orange alert; Red x1.5, Green x0.5.
FOOTPRINT_KM = {"EQ": 60, "TC": 200, "FL": 60, "VO": 40, "DR": 100, "WF": 30, "TS": 150}
LEVEL_FACTOR = {"red": 1.5, "orange": 1.0, "green": 0.5}
MAX_ITEMS = 1000

# ISO 3166-1 alpha-3 -> alpha-2 for the countries a mid-market supply base is likely to touch; GDACS gives alpha-3.
ISO3 = {
    "USA": "US", "CAN": "CA", "MEX": "MX", "BRA": "BR", "ARG": "AR", "CHL": "CL", "COL": "CO", "PER": "PE",
    "GBR": "GB", "IRL": "IE", "FRA": "FR", "DEU": "DE", "ITA": "IT", "ESP": "ES", "PRT": "PT", "NLD": "NL",
    "BEL": "BE", "LUX": "LU", "CHE": "CH", "AUT": "AT", "DNK": "DK", "SWE": "SE", "NOR": "NO", "FIN": "FI",
    "POL": "PL", "CZE": "CZ", "SVK": "SK", "HUN": "HU", "ROU": "RO", "BGR": "BG", "GRC": "GR", "HRV": "HR",
    "SVN": "SI", "EST": "EE", "LVA": "LV", "LTU": "LT", "UKR": "UA", "TUR": "TR", "RUS": "RU", "ISR": "IL",
    "EGY": "EG", "MAR": "MA", "ZAF": "ZA", "NGA": "NG", "KEN": "KE", "ETH": "ET", "SAU": "SA", "ARE": "AE",
    "IRN": "IR", "IRQ": "IQ", "PAK": "PK", "IND": "IN", "BGD": "BD", "LKA": "LK", "CHN": "CN", "HKG": "HK",
    "TWN": "TW", "JPN": "JP", "KOR": "KR", "VNM": "VN", "THA": "TH", "MYS": "MY", "SGP": "SG", "IDN": "ID",
    "PHL": "PH", "AUS": "AU", "NZL": "NZ", "KHM": "KH", "MMR": "MM", "NPL": "NP", "AFG": "AF", "PRI": "PR",
}


class GdacsProvider(Provider):
    name = "gdacs"
    label = "GDACS"
    event_type = "DISASTER"
    hosts = ("www.gdacs.org",)
    min_interval_minutes = 15
    max_bytes = 5 * 1024 * 1024
    attribution = "Disaster alerts: GDACS (EC Joint Research Centre / UN OCHA), gdacs.org"

    def urls(self) -> List[str]:
        return [URL]

    def parse(self, body: bytes) -> FetchResult:
        root = parse_xml(body)
        channel = find_child(root, "channel") if local(root.tag) == "rss" else None

        if channel is None:
            raise ProviderError("The disaster feed is not an RSS feed.")

        result = FetchResult()

        for item in [c for c in channel if local(c.tag) == "item"][:MAX_ITEMS]:
            fields: Dict[str, str] = {}
            lat = lon = None

            for child in item:
                name = local(child.tag)
                fields[name] = (child.text or "").strip()

                if name == "Point":
                    lat, lon = child_text(child, "lat"), child_text(child, "long")

            kind = fields.get("eventtype", "").upper()
            level = fields.get("alertlevel", "").lower()

            lat, lon = lat or fields.get("lat"), lon or fields.get("long")  # the point is also given as item-level geo:lat / geo:long

            try:
                latitude, longitude = float(lat), float(lon)
            except (TypeError, ValueError):
                latitude = longitude = None

            if kind not in KIND or level not in LEVEL or not fields.get("eventid"):
                result.skipped += 1
                continue

            country = ISO3.get(fields.get("iso3", "").upper())

            if latitude is None and country is None:
                result.skipped += 1  # no point and no country: cannot be placed
                continue

            try:
                result.events.append(
                    Event(
                        provider=self.name, external_id=f"{kind}{fields['eventid']}", type="DISASTER", severity=LEVEL[level],
                        title=fields.get("title") or f"{level.title()} alert for {KIND[kind]}", category=KIND[kind],
                        severity_label=level.title(), latitude=latitude, longitude=longitude,
                        radius_km=FOOTPRINT_KM[kind] * LEVEL_FACTOR[level], country=country,
                        starts_at=parse_date(fields.get("fromdate")) or parse_date(fields.get("pubDate")),
                        ends_at=parse_date(fields.get("todate")), source_url=fields.get("link"),
                    )
                )
            except ProviderError:
                result.skipped += 1

        return result
