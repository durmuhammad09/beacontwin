"""
External risk signals (3.5): the NWS, GDACS and RSS/Atom providers on recorded fixture feeds (no network: a fake
transport), safe XML (XXE refused), radius / country / whole-word-name matching, fetch caching (ETag, intervals,
back-off), idempotent re-runs (no duplicate matches or alerts), alerts resolved when events end, the external risk
component and its explanation, the SSRF guard for news feeds, tenant isolation, roles and the worker step.

Times are computed when a test runs, never at import (the fixtures hold @TOKEN@ placeholders).
"""

import email.utils
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import signals
from core import external_signals as es
from core import jobs, risk
from database.models import Alert, AlertRule, ExternalEvent, SignalFetchState, SignalMatch
from database.session import SessionLocal, utcnow
from integrations import http as connector_http
from integrations.base import ConnectorError
from integrations.http import Response
from signals import geo
from signals import rss as rss_provider
from signals.base import ProviderError, Transport
from signals.gdacs import GdacsProvider
from signals.nws import NwsProvider
from signals.rss import RssProvider
from signals.xmlsafe import parse_xml
from tests.conftest import PASSWORD, auth_header


FIXTURES = Path(__file__).parent / "fixtures" / "signals"
NWS_URL = "https://api.weather.gov/alerts/active?status=actual&message_type=alert&severity=Extreme,Severe"
GDACS_URL = "https://www.gdacs.org/xml/rss.xml"
NEWS_URL = "https://news.example.com/feed.xml"
ATOM_URL = "https://blog.example.com/atom.xml"


def fixture(name: str, **shift) -> bytes:
    """A fixture feed with its time placeholders filled in relative to now (hours; defaults: started 2 h ago, ends in 6 h)."""

    now = utcnow()
    start = now - timedelta(hours=shift.get("start", 2))
    end = now + timedelta(hours=shift.get("end", 6))
    pub = now - timedelta(hours=shift.get("pub", 1))
    rfc = lambda d: email.utils.format_datetime(d.replace(tzinfo=email.utils.parsedate_to_datetime("Mon, 01 Jan 2024 00:00:00 +0000").tzinfo))  # noqa: E731
    text = (FIXTURES / name).read_text(encoding="utf-8")

    for token, value in {
        "@START_ISO@": start.isoformat() + "+00:00", "@END_ISO@": end.isoformat() + "+00:00",
        "@START_RFC@": rfc(start), "@END_RFC@": rfc(end), "@PUB_RFC@": rfc(pub), "@PUB_ISO@": pub.isoformat() + "Z",
    }.items():
        text = text.replace(token, value)

    return text.encode("utf-8")


class FakeTransport(Transport):
    """Serves canned responses by URL and records every request (url, headers, allowed hosts)."""

    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.calls = []

    def get(self, url, *, headers, allowed_hosts, max_bytes):
        self.calls.append({"url": url, "headers": dict(headers), "hosts": tuple(allowed_hosts)})
        route = self.routes.get(url)

        if route is None:
            raise connector_http.HttpError("The host is not reachable in this test.")

        return route(headers) if callable(route) else route


def ok(body: bytes, etag=None) -> Response:
    return Response(200, {"etag": etag} if etag else {}, body)


@pytest.fixture(autouse=True)
def signals_env(monkeypatch):
    monkeypatch.setenv("SIGNALS_ENABLED", "true")
    monkeypatch.setenv("NWS_USER_AGENT", "TestSupplyTwin/1.0 ops@test.example")

    for name in ("SIGNALS_PROVIDERS", "SIGNALS_NWS_INTERVAL_MINUTES", "SIGNALS_GDACS_INTERVAL_MINUTES",
                 "SIGNALS_RSS_INTERVAL_MINUTES", "SIGNALS_EVENT_RETENTION_DAYS"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def transport(monkeypatch):
    fake = FakeTransport({GDACS_URL: ok(fixture("gdacs_rss.xml"), '"v1"'), NWS_URL: ok(fixture("nws_alerts.json"))})
    monkeypatch.setattr(es, "HttpTransport", lambda: fake)
    return fake


def company_id(client, headers) -> int:
    return client.get("/auth/me", headers=headers).json()["company_id"]


def add_supplier(client, headers, name, lat=None, lon=None, country=None, reliability=0.97, lead_time=4):
    body = {"name": name, "lead_time": lead_time, "reliability": reliability}

    if lat is not None:
        body.update(latitude=lat, longitude=lon)

    if country:
        body["country"] = country

    response = client.post("/suppliers", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def world(client, company_a):
    """Karachi Mills (placed, 20 km from the fixture flood), Lahore Works (far), Acme Components (no place), Max (short name)."""

    h = company_a
    data = {
        "h": h, "cid": company_id(client, h),
        "mills": add_supplier(client, h, "Karachi Mills", 24.86, 67.0, "PK"),
        "lahore": add_supplier(client, h, "Lahore Works", 31.55, 74.34, "PK"),
        "acme": add_supplier(client, h, "Acme Components", country="US"),
        "max": add_supplier(client, h, "Max"),
        "dc": client.post("/locations", headers=h, json={
            "code": "HOU", "name": "Houston DC", "type": "DC", "latitude": 29.76, "longitude": -95.37, "country": "US",
        }).json(),
    }
    return data


def set_settings(client, headers, **body):
    response = client.put("/signals/settings", headers=headers, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def risk_of(client, headers, supplier_id):
    return next(r for r in client.get("/supplier-risk", headers=headers).json() if r["supplier_id"] == supplier_id)


# ============================================================
# PROVIDERS: parsing fixture feeds
# ============================================================

def test_nws_parses_polygons_into_point_and_radius():
    result = NwsProvider("TestApp/1.0 test@example.com").parse(fixture("nws_alerts.json"))
    events = {e.external_id: e for e in result.events}

    # 4 features: the zone-only alert (no polygon) and the Unknown-severity one are skipped, not guessed.
    assert len(events) == 2 and result.skipped == 2
    flood = events["urn:oid:2.49.0.1.840.0.fixture.001"]
    assert (flood.type, flood.severity, flood.severity_label, flood.country) == ("WEATHER", "CRITICAL", "Extreme", "US")
    assert (flood.latitude, flood.longitude) == (29.75, -95.4)
    assert 20 < flood.radius_km < 30  # centre to the farthest corner of a 0.4 x 0.3 degree box
    assert flood.starts_at is not None and flood.ends_at > flood.starts_at and flood.starts_at.tzinfo is None
    assert "\x00" not in flood.title and flood.source_url.startswith("https://api.weather.gov/alerts/")

    tornado = events["urn:oid:2.49.0.1.840.0.fixture.002"]  # MultiPolygon: one circle around both parts
    assert tornado.severity == "WARNING" and tornado.ends_at is not None  # "ends" is null, "expires" is used
    assert 37.9 < tornado.latitude < 38.5 and -97.6 < tornado.longitude < -95.9


def test_nws_requires_a_user_agent_with_contact(monkeypatch):
    monkeypatch.delenv("NWS_USER_AGENT")

    with pytest.raises(ProviderError, match="NWS_USER_AGENT"):
        NwsProvider().fetch(FakeTransport(), NWS_URL)

    fake = FakeTransport({NWS_URL: ok(fixture("nws_alerts.json"))})
    NwsProvider("TestApp/1.0 test@example.com").fetch(fake, NWS_URL)
    assert fake.calls[0]["headers"]["User-Agent"] == "TestApp/1.0 test@example.com"
    assert fake.calls[0]["hosts"] == ("api.weather.gov",)


def test_gdacs_parses_levels_points_and_countries():
    result = GdacsProvider().parse(fixture("gdacs_rss.xml"))
    events = {e.external_id: e for e in result.events}

    # The cyclone with no point and an unknown country, and the item without an event id, are skipped.
    assert set(events) == {"FL1102", "EQ2201", "DR3301"} and result.skipped == 2
    flood = events["FL1102"]
    assert (flood.type, flood.severity, flood.severity_label, flood.category) == ("DISASTER", "CRITICAL", "Red", "flood")
    assert (flood.latitude, flood.longitude, flood.country) == (24.9, 67.2, "PK")
    assert flood.radius_km == 90.0  # 60 km base x 1.5 for Red
    assert flood.starts_at is not None and flood.ends_at > flood.starts_at
    assert flood.source_url.startswith("https://www.gdacs.org/") and events["EQ2201"].severity == "WARNING"
    assert (events["EQ2201"].latitude, events["EQ2201"].longitude) == (35.0, 139.0)  # item-level geo:lat / geo:long

    drought = events["DR3301"]  # no point: placed by country only
    assert (drought.latitude, drought.longitude, drought.country) == (None, None, "PK")


def test_rss_and_atom_items_parse():
    rss = RssProvider().parse(fixture("news_rss.xml"))
    assert len(rss.items) == 6 and rss.items[0].title.startswith("Acme Components warehouse fire")
    assert rss.items[0].published is not None and rss.items[0].link == "https://news.example.com/acme-fire"

    atom = RssProvider().parse(fixture("news_atom.xml"))
    assert [i.title for i in atom.items] == ["Strike at Globex Freight terminal", "Weekly roundup"]
    assert atom.items[0].link == "https://blog.example.com/globex-strike" and atom.items[0].published is not None


def test_malformed_feeds_are_handled():
    for provider, body in (
        (GdacsProvider(), (FIXTURES / "malformed.xml").read_bytes()),
        (RssProvider(), (FIXTURES / "malformed.xml").read_bytes()),
        (RssProvider(), b"<html><body>not a feed</body></html>"),
        (GdacsProvider(), b"<rss><nothing/></rss>"),
        (NwsProvider("TestApp/1.0 test@example.com"), b"{not json"),
        (NwsProvider("TestApp/1.0 test@example.com"), b'{"features": 3}'),
    ):
        with pytest.raises(ProviderError):
            provider.parse(body)

    # An HTTP error status is a ProviderError too (and carries no URL).
    with pytest.raises(ProviderError, match="HTTP 503"):
        GdacsProvider().fetch(FakeTransport({GDACS_URL: Response(503, {}, b"")}), GDACS_URL)


def test_xxe_and_entity_payloads_are_refused():
    body = (FIXTURES / "xxe.xml").read_bytes()

    with pytest.raises(ProviderError, match="DTD or entities"):
        parse_xml(body)

    for provider in (RssProvider(), GdacsProvider()):
        with pytest.raises(ProviderError):
            provider.parse(body)

    # A bare entity declaration is refused as well, whatever the case.
    with pytest.raises(ProviderError):
        parse_xml(b'<!doctype x [<!entity a "b">]><rss version="2.0"><channel/></rss>')


def test_conditional_request_headers_and_not_modified():
    fake = FakeTransport({GDACS_URL: lambda headers: Response(304, {}, b"") if headers.get("If-None-Match") == '"v1"' else ok(b"")})
    result = GdacsProvider().fetch(fake, GDACS_URL, etag='"v1"', last_modified="Mon, 19 Oct 2026 10:00:00 GMT")
    assert result.not_modified and fake.calls[0]["headers"]["If-Modified-Since"] == "Mon, 19 Oct 2026 10:00:00 GMT"


# ============================================================
# GEOMETRY AND MATCHING
# ============================================================

def test_haversine_and_antimeridian_circle():
    assert geo.haversine_km(51.5074, -0.1278, 48.8566, 2.3522) == pytest.approx(343.5, abs=1.5)
    assert geo.haversine_km(10, 20, 10, 20) == 0
    lat, lon, radius = geo.circle_from_points([(-17.0, 179.5), (-17.5, -179.5)])
    assert abs(abs(lon) - 180) < 0.6 and radius < 100  # Fiji box across the antimeridian stays small


def node(lat=None, lon=None, country=None):
    return {"latitude": lat, "longitude": lon, "country": country}


def event(lat=None, lon=None, radius=0.0, country=None, kind="DISASTER"):
    return SimpleNamespace(latitude=lat, longitude=lon, radius_km=radius, country=country, type=kind)


def test_radius_matching_inside_outside_and_edge():
    place = node(24.86, 67.0, "PK")
    quake = event(24.96, 67.0, radius=0.0)  # ~11.1 km north
    distance = geo.haversine_km(24.96, 67.0, 24.86, 67.0)

    def settings(radius):
        return SimpleNamespace(weather_radius_km=radius, disaster_radius_km=radius)

    assert es.match_event(quake, place, settings(distance + 5)) == ("RADIUS", round(distance, 1))  # inside
    assert es.match_event(quake, place, settings(distance)) is not None  # exactly on the edge counts as inside
    assert es.match_event(quake, place, settings(distance - 0.01)) is None  # just outside
    # The event's own footprint widens the reach.
    assert es.match_event(event(24.96, 67.0, radius=distance), place, settings(0)) is not None
    # Weather and disaster radii are separate settings.
    assert es.match_event(event(24.96, 67.0, kind="WEATHER"), place, SimpleNamespace(weather_radius_km=1, disaster_radius_km=500)) is None
    assert es.match_event(event(24.96, 67.0, kind="DISASTER"), place, SimpleNamespace(weather_radius_km=1, disaster_radius_km=500)) is not None
    # A node with no coordinates cannot be matched by distance.
    assert es.match_event(quake, node(None, None, "PK"), settings(1000)) is None


def test_country_fallback_only_for_events_without_a_point():
    s = SimpleNamespace(weather_radius_km=50, disaster_radius_km=100)
    drought = event(country="PK")
    assert es.match_event(drought, node(country="PK"), s) == ("COUNTRY", None)
    assert es.match_event(drought, node(24.0, 67.0, "pk"), s) == ("COUNTRY", None)  # case-insensitive
    assert es.match_event(drought, node(country="IN"), s) is None
    assert es.match_event(drought, node(), s) is None
    # An event with a point never falls back to the country: far away in the same country does not match.
    assert es.match_event(event(35.0, 139.0, country="PK"), node(24.86, 67.0, "PK"), s) is None


def test_supplier_names_match_whole_words_only():
    names = {i: rss_provider.name_pattern(n) for i, n in enumerate(["Acme Components", "Max", "Li", "O'Neil & Sons", "Globex  Freight"])}
    assert names[1] is None and names[2] is None  # shorter than 4 characters: never matched
    found = lambda text: rss_provider.match_names(text, {k: v for k, v in names.items() if v})  # noqa: E731

    assert found("Fire at ACME COMPONENTS plant") == [0]
    assert found("acme components, again") == [0]  # punctuation is a boundary
    assert found("Unacme Components shipped") == []  # inside a longer word
    assert found("Acme Componentsy Ltd") == []
    assert found("Acme   Components") == [0]  # whitespace is flexible
    assert found("Strike at Globex Freight") == [4]
    assert found("Max Mustermann and Li Wei") == []
    assert found("Acme Components and O'Neil & Sons") == [0, 3]
    assert rss_provider.news_severity(SimpleNamespace(title="Warehouse fire", summary="")) == "WARNING"
    assert rss_provider.news_severity(SimpleNamespace(title="Steady earnings", summary="")) == "INFO"


# ============================================================
# RISK COMPONENT (pure)
# ============================================================

def test_blend_external_raises_only_and_weight_zero_disables():
    low = {"risk": "LOW"}
    assert risk.blend_external(low, 0, 0.2)["risk"] == "LOW" and risk.blend_external(low, 0, 0.2)["score"] == 20
    assert risk.blend_external(low, 100, 0)["score"] == 20 and risk.blend_external(low, 100, 0)["risk"] == "LOW"

    strong = risk.blend_external(low, 100, 0.2)  # 20 + 0.2 x (100 - 20)
    assert (strong["score"], strong["risk"], strong["internal_score"]) == (36.0, "MEDIUM", 20.0)
    assert risk.blend_external(low, 60, 0.2)["risk"] == "LOW"  # a weak signal moves the score, not the label
    assert risk.blend_external({"risk": "HIGH"}, 50, 1.0)["score"] == 80  # external never lowers the score
    assert risk.blend_external({"risk": "MEDIUM"}, 100, 0.5)["risk"] == "HIGH"  # 50 + 25


# ============================================================
# FETCH: storing, caching, intervals, back-off
# ============================================================

def test_fetch_stores_events_and_respects_intervals_and_etag():
    now = utcnow()
    fake = FakeTransport({GDACS_URL: ok(fixture("gdacs_rss.xml"), '"v1"'), NWS_URL: ok(fixture("nws_alerts.json"))})

    with SessionLocal() as db:
        assert es.fetch_global(db, fake, now) == {"nws": "OK", "gdacs": "OK"}
        events = db.query(ExternalEvent).filter(ExternalEvent.company_id.is_(None)).all()
        assert {e.provider for e in events} == {"nws", "gdacs"} and len(events) == 5

        # Within the interval nothing is requested again (global, not per company).
        assert es.fetch_global(db, fake, now + timedelta(minutes=5)) == {"nws": "CACHED", "gdacs": "CACHED"}
        assert len(fake.calls) == 2

        # After the interval the stored ETag is sent; 304 keeps the events.
        fake.routes[GDACS_URL] = lambda headers: Response(304, {}, b"") if headers.get("If-None-Match") == '"v1"' else ok(b"")
        later = now + timedelta(minutes=20)
        assert es.fetch_global(db, fake, later)["gdacs"] == "NOT_MODIFIED"
        assert [c for c in fake.calls if c["url"] == GDACS_URL][-1]["headers"]["If-None-Match"] == '"v1"'
        assert db.query(ExternalEvent).filter(ExternalEvent.provider == "gdacs").count() == 3

        state = db.query(SignalFetchState).filter(SignalFetchState.provider == "gdacs").one()
        assert (state.last_status, state.etag, state.failures) == ("NOT_MODIFIED", '"v1"', 0)


def test_a_failing_feed_backs_off_and_does_not_stop_the_others():
    now = utcnow()
    fake = FakeTransport({GDACS_URL: Response(503, {}, b""), NWS_URL: ok(fixture("nws_alerts.json"))})

    with SessionLocal() as db:
        assert es.fetch_global(db, fake, now) == {"nws": "OK", "gdacs": "ERROR"}
        state = db.query(SignalFetchState).filter(SignalFetchState.provider == "gdacs").one()
        assert (state.last_status, state.failures, state.last_error) == ("ERROR", 1, "The feed answered with HTTP 503.")

        # One failure doubles the wait (15 -> 30 minutes).
        assert es.fetch_global(db, fake, now + timedelta(minutes=20))["gdacs"] == "CACHED"
        assert es.fetch_global(db, fake, now + timedelta(minutes=31))["gdacs"] == "ERROR"
        assert db.query(SignalFetchState).filter(SignalFetchState.provider == "gdacs").one().failures == 2


def test_intervals_are_configurable_but_never_below_the_provider_minimum(monkeypatch):
    monkeypatch.setenv("SIGNALS_GDACS_INTERVAL_MINUTES", "5")
    assert signals.interval_minutes(GdacsProvider()) == 15
    monkeypatch.setenv("SIGNALS_GDACS_INTERVAL_MINUTES", "60")
    assert signals.interval_minutes(GdacsProvider()) == 60


def test_nws_events_it_stops_listing_are_ended():
    now = utcnow()
    fake = FakeTransport({NWS_URL: ok(fixture("nws_alerts.json"))})

    with SessionLocal() as db:
        es.fetch_global(db, fake, now)
        row = db.query(ExternalEvent).filter(ExternalEvent.external_id == "urn:oid:2.49.0.1.840.0.fixture.001").one()
        assert row.ends_at > now

        fake.routes[NWS_URL] = ok(json.dumps({"features": []}).encode())  # the alert was cancelled
        es.fetch_global(db, fake, now + timedelta(minutes=20))
        db.refresh(row)
        assert row.ends_at == now + timedelta(minutes=20)


def test_validate_env():
    signals.validate_env()  # the fixture's valid setting

    for name, value, message in (
        ("SIGNALS_PROVIDERS", "gdacs,mystery", "unknown provider"),
        ("SIGNALS_GDACS_INTERVAL_MINUTES", "1", "between 5 and 1440"),
        ("SIGNALS_EVENT_RETENTION_DAYS", "0", "between 1 and 3650"),
    ):
        import os

        os.environ[name] = value

        try:
            with pytest.raises(RuntimeError, match=message):
                signals.validate_env()
        finally:
            del os.environ[name]

    import os

    del os.environ["NWS_USER_AGENT"]

    with pytest.raises(RuntimeError, match="NWS_USER_AGENT"):
        signals.validate_env()

    os.environ["SIGNALS_ENABLED"] = "false"
    signals.validate_env()  # nothing is checked while the feature is off
    assert signals.enabled_providers() == {}


# ============================================================
# END TO END: matches, idempotency, alerts, API
# ============================================================

def test_refresh_matches_suppliers_and_locations_and_raises_alerts(client, world, transport):
    h = world["h"]
    first = client.post("/signals/refresh", headers=h)
    assert first.status_code == 200, first.text
    assert first.json()["public"] == {"nws": "OK", "gdacs": "OK"}

    with SessionLocal() as db:
        matches = {
            (m.supplier_id, m.location_id, m.event_id): m for m in db.query(SignalMatch).filter(SignalMatch.company_id == world["cid"])
        }
        events = {e.id: e for e in db.query(ExternalEvent)}

    by_node = {}

    for (supplier_id, location_id, event_id), m in matches.items():
        by_node.setdefault(supplier_id or f"L{location_id}", []).append((events[event_id].external_id, m.match_kind, m.distance_km))

    mills = dict((ext, (kind, dist)) for ext, kind, dist in by_node[world["mills"]["id"]])
    assert mills["FL1102"][0] == "RADIUS" and 18 < mills["FL1102"][1] < 23  # the fixture flood, ~20 km away
    assert mills["DR3301"] == ("COUNTRY", None)  # the point-less drought, same country
    assert "EQ2201" not in mills
    assert {ext for ext, _, _ in by_node[world["lahore"]["id"]]} == {"DR3301"}  # ~1000 km from the flood: country only
    assert "L" + str(world["dc"]["id"]) in by_node  # the Houston DC sits inside the NWS flash flood circle
    assert world["acme"]["id"] not in by_node and world["max"]["id"] not in by_node  # no place, no country match

    # Alerts: Extreme flood at the DC (CRITICAL) and the Red flood at Karachi (CRITICAL), both in-app.
    open_alerts = client.get("/alerts", headers=h, params={"status": "OPEN"}).json()
    external = [a for a in open_alerts if a["type"] == "EXTERNAL_EVENT"]
    assert {(a["supplier_name"], a["location_code"]) for a in external} >= {("Karachi Mills", None), (None, "HOU")}
    mills_alert = next(a for a in external if a["supplier_name"] == "Karachi Mills" and a["severity"] == "CRITICAL")
    assert "GDACS red flood alert within" in mills_alert["message"] and mills_alert["details"]["source_url"].startswith("https://www.gdacs.org")
    # The orange drought is a WARNING (the default minimum), the unmatched earthquake raises nothing.
    assert not any("earthquake" in a["message"] for a in external)

    rule = next(r for r in client.get("/alert-rules", headers=h).json() if r["type"] == "EXTERNAL_EVENT")
    assert rule["channel"] == "NONE" and rule["is_active"]

    with SessionLocal() as db:
        linked = db.query(SignalMatch).filter(SignalMatch.company_id == world["cid"], SignalMatch.alert_id.isnot(None)).count()
        assert linked >= 3


def test_rerunning_never_duplicates_matches_or_alerts(client, world, transport):
    h = world["h"]
    client.post("/signals/refresh", headers=h)

    def snapshot():
        with SessionLocal() as db:
            return (
                db.query(SignalMatch).filter(SignalMatch.company_id == world["cid"]).count(),
                db.query(Alert).filter(Alert.company_id == world["cid"], Alert.type == "EXTERNAL_EVENT").count(),
                db.query(ExternalEvent).count(),
            )

    before = snapshot()
    assert before[0] >= 4 and before[1] >= 3

    for _ in range(3):
        again = client.post("/signals/refresh", headers=h).json()
        assert again["alerts"]["created"] == 0 and again["matches"]["created"] == 0

    # The nightly job evaluates the same rule: still one live alert per event and node.
    with SessionLocal() as db:
        run = jobs.run_company(db, world["cid"], force=True)
        assert run.status == "SUCCEEDED", run.error
        assert run.counts["alerts"]["rule_errors"] == 0

    # A forced re-fetch of unchanged feeds updates events in place (same ids, no duplicates).
    with SessionLocal() as db:
        es.fetch_global(db, transport, utcnow() + timedelta(hours=1), force=True)
        es.match_company(db, world["cid"])
        es.evaluate_alerts(db, world["cid"])

    assert snapshot() == before
    live = client.get("/alerts", headers=h, params={"status": "OPEN", "type": "EXTERNAL_EVENT"}).json()
    keys = [(a["supplier_id"], a["location_id"], a["details"]["event_id"]) for a in live]
    assert len(keys) == len(set(keys))


def test_alert_resolves_when_the_event_ends(client, world, transport):
    h = world["h"]
    client.post("/signals/refresh", headers=h)
    live = lambda: [a for a in client.get("/alerts", headers=h, params={"status": "OPEN"}).json() if a["type"] == "EXTERNAL_EVENT"]  # noqa: E731
    flood_alerts = [a for a in live() if "flood" in a["message"] and a["supplier_name"] == "Karachi Mills"]
    assert len(flood_alerts) == 1

    with SessionLocal() as db:
        db.query(ExternalEvent).filter(ExternalEvent.external_id == "FL1102").update({"ends_at": utcnow() - timedelta(minutes=1)})
        db.commit()
        es.evaluate_alerts(db, world["cid"])

    assert not [a for a in live() if "flood" in a["message"] and a["supplier_name"] == "Karachi Mills"]
    resolved = next(a for a in client.get("/alerts", headers=h, params={"status": "RESOLVED"}).json() if a["id"] == flood_alerts[0]["id"])
    assert resolved["resolution"] == "AUTO"


def test_a_user_who_switched_the_rule_off_keeps_it_off(client, world, transport):
    h = world["h"]
    client.post("/signals/refresh", headers=h)
    rule = next(r for r in client.get("/alert-rules", headers=h).json() if r["type"] == "EXTERNAL_EVENT")
    assert client.patch(f"/alert-rules/{rule['id']}", headers=h, json={"is_active": False}).status_code == 200
    client.post("/signals/refresh", headers=h)

    with SessionLocal() as db:
        assert db.query(AlertRule).filter(AlertRule.company_id == world["cid"], AlertRule.type == "EXTERNAL_EVENT").count() == 1

    assert not [a for a in client.get("/alerts", headers=h, params={"status": "OPEN"}).json() if a["type"] == "EXTERNAL_EVENT"]


def test_alert_minimum_severity_setting(client, world, transport):
    h = world["h"]
    set_settings(client, h, alert_min_severity="CRITICAL")
    client.post("/signals/refresh", headers=h)
    external = [a for a in client.get("/alerts", headers=h, params={"status": "OPEN"}).json() if a["type"] == "EXTERNAL_EVENT"]
    assert external and {a["severity"] for a in external} == {"CRITICAL"}


def test_external_risk_component_and_explanation(client, world, transport):
    h, mills = world["h"], world["mills"]["id"]
    before = risk_of(client, h, mills)
    assert before["risk"] == "LOW" and before["risk_score"] == 20 and before["explanation"] is None
    assert before["external_risk_score"] == 0 and before["external_events"] == []

    client.post("/signals/refresh", headers=h)
    after = risk_of(client, h, mills)
    since = (utcnow() - timedelta(hours=2)).date().isoformat()
    assert after["internal_risk"] == "LOW" and after["internal_risk_score"] == 20
    assert after["external_risk_score"] > 90 and after["external_risk_weight"] == 0.2
    assert after["risk_score"] == pytest.approx(20 + 0.2 * (after["external_risk_score"] - 20), abs=0.1)
    assert after["risk"] == "MEDIUM"  # a strong, close Red alert lifts a LOW supplier
    assert after["explanation"].startswith(f"Score rose from 20 to {round(after['risk_score'])} because of GDACS red flood alert within ")
    assert after["explanation"].endswith(f", since {since} (and 1 more event).")
    assert after["external_events"][0]["provider"] == "gdacs" and after["external_events"][0]["active"] is True
    assert after["explanation"] in after["reason"]

    # A supplier with no matched event is untouched.
    untouched = risk_of(client, h, world["acme"]["id"])
    assert untouched["risk_score"] == 20 and untouched["explanation"] is None

    # Weight 0 switches the component off: the old score and label, no explanation (events are still listed elsewhere).
    set_settings(client, h, external_risk_weight=0)
    off = risk_of(client, h, mills)
    assert (off["risk"], off["risk_score"], off["explanation"], off["external_risk_weight"]) == ("LOW", 20, None, 0)

    # A higher weight raises the score further.
    set_settings(client, h, external_risk_weight=0.5)
    assert risk_of(client, h, mills)["risk_score"] > after["risk_score"]


def test_external_risk_decays_after_the_event_ends(client, world, transport):
    h, mills = world["h"], world["mills"]["id"]
    client.post("/signals/refresh", headers=h)
    full = risk_of(client, h, mills)["external_risk_score"]

    with SessionLocal() as db:
        db.query(ExternalEvent).update({"ends_at": utcnow() - timedelta(days=3, hours=12)})
        db.commit()

    half = risk_of(client, h, mills)
    assert 0.3 * full < half["external_risk_score"] < 0.7 * full
    assert half["external_events"][0]["active"] is False and "ended, fading out" in half["explanation"]

    with SessionLocal() as db:
        db.query(ExternalEvent).update({"ends_at": utcnow() - timedelta(days=8)})
        db.commit()

    assert risk_of(client, h, mills)["external_risk_score"] == 0


def test_network_overlay_and_supplier_node_breakdown(client, world, transport):
    h = world["h"]
    client.post("/signals/refresh", headers=h)
    network = client.get("/network", headers=h).json()

    overlay = {e["title"]: e for e in network["events"]}
    flood = next(e for e in network["events"] if e["provider"] == "gdacs" and e["type"] == "DISASTER" and e["latitude"] == 24.9)
    assert flood["radius_km"] == 90.0 and flood["effective_radius_km"] == 190.0
    assert f"supplier:{world['mills']['id']}" in flood["node_ids"] and flood["severity"] == "CRITICAL"
    assert overlay and not any(e["latitude"] is None for e in network["events"] if e["provider"] == "nws")

    node = next(n for n in network["nodes"] if n["id"] == f"supplier:{world['mills']['id']}")
    assert node["risk"] == "MEDIUM" and node["external_risk"]["explanation"].startswith("Score rose from 20")
    assert node["external_risk"]["events"][0]["provider"] == "gdacs"
    plain = next(n for n in network["nodes"] if n["id"] == f"supplier:{world['acme']['id']}")
    assert plain["external_risk"]["explanation"] is None and plain["risk"] == "LOW"

    assert [e["id"] for e in client.get("/network/events", headers=h).json()] == [e["id"] for e in network["events"]]


def test_events_api_filters_and_detail(client, world, transport):
    h = world["h"]
    client.post("/signals/refresh", headers=h)
    events = client.get("/external-events", headers=h).json()
    assert {e["provider"] for e in events} == {"gdacs", "nws"}
    assert not any(e["title"].startswith("Orange earthquake") for e in events)  # unmatched events are not visible

    flood = next(e for e in events if e["category"] == "flood")
    assert flood["scope"] == "GLOBAL" and flood["active"] and flood["source_url"]
    assert {m["node_name"] for m in flood["matches"]} == {"Karachi Mills"} and flood["matches"][0]["alert_id"]
    assert client.get(f"/external-events/{flood['id']}", headers=h).json()["id"] == flood["id"]

    weather = client.get("/external-events", headers=h, params={"type": "WEATHER", "severity": "CRITICAL"}).json()
    assert weather and all(e["type"] == "WEATHER" and e["severity"] == "CRITICAL" for e in weather)
    assert client.get("/external-events", headers=h, params={"type": "BOGUS"}).status_code == 422

    with SessionLocal() as db:
        db.query(ExternalEvent).filter(ExternalEvent.external_id == "FL1102").update({"ends_at": utcnow() - timedelta(hours=1)})
        db.commit()

    assert all(e["category"] != "flood" for e in client.get("/external-events", headers=h).json())
    assert any(e["category"] == "flood" and not e["active"] for e in client.get("/external-events", headers=h, params={"active": False}).json())


def test_refresh_when_the_server_has_signals_off(client, world, monkeypatch):
    monkeypatch.setenv("SIGNALS_ENABLED", "false")
    assert client.post("/signals/refresh", headers=world["h"]).status_code == 409
    assert client.get("/external-events", headers=world["h"]).json() == []
    assert client.get("/signals/settings", headers=world["h"]).json()["server_enabled"] is False


def test_company_can_switch_signals_off(client, world, transport):
    set_settings(client, world["h"], enabled=False)
    assert client.post("/signals/refresh", headers=world["h"]).json() == {"status": "DISABLED"}
    assert transport.calls == []


def test_worker_step_fetches_once_for_all_companies(client, world, company_b, transport):
    add_supplier(client, company_b, "Beta Mills", 24.87, 67.01, "PK")
    now = utcnow()
    counts = es.run_due(SessionLocal, now=now, transport=transport)
    assert counts["public"] == {"nws": "OK", "gdacs": "OK"} and counts["companies"] == 2 and counts["updated"] == 2
    assert len(transport.calls) == 2  # one request per feed, not per company

    again = es.run_due(SessionLocal, now=now + timedelta(minutes=1), transport=transport)
    assert again["public"] == {"nws": "CACHED", "gdacs": "CACHED"} and again["updated"] == 0
    assert len(transport.calls) == 2

    for headers in (world["h"], company_b):
        assert any(e["category"] == "flood" for e in client.get("/external-events", headers=headers).json())


def test_old_events_are_purged_with_their_matches(client, world, transport):
    client.post("/signals/refresh", headers=world["h"])

    with SessionLocal() as db:
        db.query(ExternalEvent).filter(ExternalEvent.external_id == "FL1102").update({"ends_at": utcnow() - timedelta(days=40)})
        db.commit()
        assert es.purge(db) == 1
        assert db.query(ExternalEvent).filter(ExternalEvent.external_id == "FL1102").count() == 0
        assert db.query(SignalMatch).filter(SignalMatch.event_id.notin_(db.query(ExternalEvent.id))).count() == 0


# ============================================================
# NEWS FEEDS: tenant-supplied URLs
# ============================================================

@pytest.fixture
def news(monkeypatch, transport):
    transport.routes[NEWS_URL] = ok(fixture("news_rss.xml"), '"n1"')
    transport.routes[ATOM_URL] = ok(fixture("news_atom.xml"))
    return transport


def test_news_feed_matches_supplier_names(client, world, news):
    h = world["h"]
    add_supplier(client, h, "Globex Freight")
    set_settings(client, h, news_feeds=[NEWS_URL, ATOM_URL, NEWS_URL])  # duplicates collapse
    assert client.get("/signals/settings", headers=h).json()["news_feeds"] == [NEWS_URL, ATOM_URL]

    result = client.post("/signals/refresh", headers=h).json()
    assert result["news"] == {"feeds": 2, "fetched": 2, "errors": 0, "matched_items": 3}

    items = client.get("/external-events", headers=h, params={"type": "NEWS"}).json()
    titles = {e["title"]: e for e in items}
    assert set(titles) == {
        "Acme Components warehouse fire halts shipments", "quarterly results: acme components posts steady earnings",
        "Strike at Globex Freight terminal",
    }
    fire = titles["Acme Components warehouse fire halts shipments"]
    assert (fire["scope"], fire["severity"], fire["provider"]) == ("COMPANY", "WARNING", "rss")
    assert fire["matches"][0]["match_kind"] == "NAME" and fire["matches"][0]["node_name"] == "Acme Components"
    assert titles["quarterly results: acme components posts steady earnings"]["severity"] == "INFO"
    assert titles["Strike at Globex Freight terminal"]["severity"] == "WARNING"
    assert fire["source_url"] == "https://news.example.com/acme-fire"
    # No match for 'Unacme', 'Acmeville', the short supplier 'Max', or the 2024 story; the javascript: link is never kept.
    assert not any("Unacme" in t or "Acmeville" in t or "Max Mustermann" in t or "old story" in t for t in titles)

    # The news raises alerts (WARNING and above) and weighs on the supplier's risk.
    alerts_open = [a for a in client.get("/alerts", headers=h, params={"status": "OPEN"}).json() if a["type"] == "EXTERNAL_EVENT" and a["supplier_name"] == "Acme Components"]
    assert len(alerts_open) == 1 and "news: Acme Components warehouse fire" in alerts_open[0]["message"]
    acme = risk_of(client, h, world["acme"]["id"])
    assert acme["external_risk_score"] > 0 and acme["external_events"][0]["match_kind"] == "NAME"

    # Re-running: conditional request, no duplicates.
    again = client.post("/signals/refresh", headers=h).json()
    assert again["news"]["fetched"] == 0 and again["alerts"]["created"] == 0  # not due yet
    assert len(client.get("/external-events", headers=h, params={"type": "NEWS"}).json()) == 3

    with SessionLocal() as db:
        es.fetch_company_news(db, world["cid"], news, utcnow() + timedelta(hours=2))
        assert db.query(ExternalEvent).filter(ExternalEvent.company_id == world["cid"]).count() == 3
        assert news.calls[-2]["headers"].get("If-None-Match") == '"n1"' or news.calls[-1]["headers"].get("If-None-Match") == '"n1"'


def test_news_feed_urls_are_validated():
    good = rss_provider.validate_feed_url(" https://news.example.com/feed.xml?x=1 ")
    assert good == "https://news.example.com/feed.xml?x=1"

    for bad in (
        "http://news.example.com/feed", "ftp://news.example.com/f", "https://", "https://user:pw@news.example.com/f",
        "https://127.0.0.1/feed", "https://[::1]/feed", "https://10.0.0.5/feed", "https://169.254.169.254/latest/meta-data",
        "https://localhost/feed", "https://intranet/feed", "https://printer.local/feed", "https://news.example.com:8443/feed",
        "https://news.example.com:99999/feed", "javascript:alert(1)", "", "https://" + "a" * 600 + ".com/x",
    ):
        with pytest.raises(ValueError):
            rss_provider.validate_feed_url(bad)


def test_news_feed_settings_reject_unsafe_urls_with_422(client, world):
    for bad in ("http://news.example.com/feed", "https://127.0.0.1/feed", "https://user:pw@news.example.com/f"):
        response = client.put("/signals/settings", headers=world["h"], json={"news_feeds": [bad]})
        assert response.status_code == 422, bad
        assert bad not in response.text  # the URL is not echoed

    too_many = [f"https://news{i}.example.com/feed" for i in range(11)]
    assert client.put("/signals/settings", headers=world["h"], json={"news_feeds": too_many}).status_code == 422
    assert client.get("/signals/settings", headers=world["h"]).json()["news_feeds"] == []


def test_fetching_refuses_non_public_addresses_and_foreign_redirects(monkeypatch):
    """The real HTTP client (not the fake) is what protects a tenant-supplied URL at fetch time."""

    provider = RssProvider()
    transport = signals.HttpTransport()

    # A host name that resolves to a private address is refused before any connection.
    monkeypatch.setattr(connector_http.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("10.1.2.3", 443))])

    with pytest.raises(ProviderError, match="non-public"):
        provider.fetch(transport, "https://feeds.example.com/rss.xml")

    # A redirect to another host is not followed.
    monkeypatch.setattr(connector_http.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))])
    monkeypatch.setattr(connector_http, "_send", lambda *a, **k: (302, {"location": "https://evil.example.net/x"}, b""))

    with pytest.raises(ProviderError, match="not allowed"):
        provider.fetch(transport, "https://feeds.example.com/rss.xml")

    # Only the feed's own host is allowed for the request.
    monkeypatch.setattr(connector_http, "_send", lambda *a, **k: (200, {}, fixture("news_rss.xml")))
    assert len(provider.fetch(transport, "https://feeds.example.com/rss.xml").items) == 6
    assert provider.hosts_for("https://Feeds.Example.com/rss.xml") == ("feeds.example.com",)


def test_a_stored_unsafe_feed_url_is_skipped_at_fetch_time(client, world, news):
    from database.models import SignalSettings

    with SessionLocal() as db:
        db.add(SignalSettings(company_id=world["cid"], news_feeds=["http://127.0.0.1/feed", NEWS_URL]))
        db.commit()

    result = client.post("/signals/refresh", headers=world["h"]).json()
    assert result["news"]["errors"] == 1 and result["news"]["fetched"] == 1
    assert [c["url"] for c in news.calls if "news.example.com" in c["url"] or "127.0.0.1" in c["url"]] == [NEWS_URL]


def test_a_feed_failure_is_recorded_without_the_url(client, world, news):
    set_settings(client, world["h"], news_feeds=["https://broken.example.com/feed?token=SECRET123"])
    result = client.post("/signals/refresh", headers=world["h"]).json()
    assert result["news"]["errors"] == 1

    with SessionLocal() as db:
        state = db.query(SignalFetchState).filter(SignalFetchState.company_id == world["cid"], SignalFetchState.provider == "rss").one()
        assert state.last_status == "ERROR" and "SECRET123" not in (state.last_error or "") and state.failures == 1


# ============================================================
# TENANT ISOLATION AND ROLES
# ============================================================

def test_signals_are_tenant_isolated(client, world, company_b, transport, news):
    """Company B sees no event, match, alert, setting or news item of company A, and cannot read A's ids."""

    h_a, h_b = world["h"], company_b
    cid_b = company_id(client, company_b)
    add_supplier(client, h_b, "Beta Supplier", 48.85, 2.35, "FR")
    add_supplier(client, h_b, "Acme Components", 40.0, 10.0, "IT")  # the same name as A's supplier
    set_settings(client, h_a, news_feeds=[NEWS_URL], external_risk_weight=0.9)
    client.post("/signals/refresh", headers=h_a)

    a_events = client.get("/external-events", headers=h_a, params={"active": False}).json()
    news_item = next(e for e in a_events if e["type"] == "NEWS")
    flood = next(e for e in a_events if e["category"] == "flood")

    # B has refreshed nothing near Karachi: no events, no news, defaults for its own settings.
    client.post("/signals/refresh", headers=h_b)
    assert client.get("/external-events", headers=h_b, params={"active": False}).json() == []
    assert client.get("/network/events", headers=h_b).json() == []
    assert client.get("/network", headers=h_b).json()["events"] == []
    settings_b = client.get("/signals/settings", headers=h_b).json()
    assert settings_b["news_feeds"] == [] and settings_b["external_risk_weight"] == 0.2

    # A's news item and A's matched global event are 404 for B (not 403: existence is not revealed).
    assert client.get(f"/external-events/{news_item['id']}", headers=h_b).status_code == 404
    assert client.get(f"/external-events/{flood['id']}", headers=h_b).status_code == 404
    assert client.get(f"/external-events/{flood['id']}", headers=h_a).status_code == 200

    # B's refresh did not give it A's news matches, and B's same-named supplier is unaffected.
    with SessionLocal() as db:
        assert db.query(SignalMatch).filter(SignalMatch.company_id == cid_b, SignalMatch.match_kind == "NAME").count() == 0
        assert db.query(ExternalEvent).filter(ExternalEvent.company_id == cid_b).count() == 0
        assert db.query(Alert).filter(Alert.company_id == cid_b, Alert.type == "EXTERNAL_EVENT").count() == 0

    assert all(r["external_risk_score"] == 0 for r in client.get("/supplier-risk", headers=h_b).json())

    # A's company_id in a body is ignored (the model forbids nothing, but the JWT decides).
    client.put("/signals/settings", headers=h_b, json={"external_risk_weight": 0.4, "company_id": world["cid"]})
    assert client.get("/signals/settings", headers=h_a).json()["external_risk_weight"] == 0.9

    # Once B has its own matched event it sees only that.
    add_supplier(client, h_b, "Tokyo Parts", 35.01, 139.01, "JP")
    client.post("/signals/refresh", headers=h_b)
    b_events = client.get("/external-events", headers=h_b).json()
    assert {e["title"] for e in b_events} == {"Orange earthquake alert in Japan"}


def test_roles(client, world, company_a, transport):
    owner = company_a
    created = client.post(
        "/users", headers=owner, json={"email": "viewer@alpha.example.com", "password": PASSWORD, "role": "VIEWER"}
    )
    assert created.status_code == 201, created.text
    viewer = auth_header(client.post("/auth/login", json={"email": "viewer@alpha.example.com", "password": PASSWORD}).json())

    assert client.get("/external-events", headers=viewer).status_code == 200
    assert client.get("/signals/settings", headers=viewer).status_code == 200
    assert client.get("/network/events", headers=viewer).status_code == 200
    assert client.put("/signals/settings", headers=viewer, json={"external_risk_weight": 0}).status_code == 403
    assert client.post("/signals/refresh", headers=viewer).status_code == 403
    assert transport.calls == []
    assert client.post("/signals/refresh", headers=owner).status_code == 200


def test_unauthenticated_requests_are_refused(client):
    for method, path in (("GET", "/external-events"), ("GET", "/external-events/1"), ("GET", "/signals/settings"),
                         ("PUT", "/signals/settings"), ("POST", "/signals/refresh"), ("GET", "/network/events")):
        assert client.request(method, path).status_code in (401, 403), path


def test_connector_errors_are_provider_errors():
    class Boom(Transport):
        def get(self, url, **kwargs):
            raise ConnectorError("down")

    with pytest.raises(ProviderError, match="down"):
        GdacsProvider().fetch(Boom(), GDACS_URL)


def test_signal_tables_are_in_the_privacy_export_and_deletion_and_backup():
    from core import privacy
    from scripts.backup_db import TABLES

    tables = {t.name for t, _ in privacy.company_tables()}
    assert {"external_events", "signal_matches", "signal_fetch_state", "signal_settings"} <= tables
    assert {"external_events", "signal_matches", "signal_fetch_state", "signal_settings"} <= set(TABLES)
