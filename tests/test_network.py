"""
Supply network map (3.4): the network builder, node details, geocoding (providers, cache, throttle),
disruption mode (multi-product aggregation, revenue at risk, truncation) and the roles around them.
"""

import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest

from core import geocoding, network
from database.models import GeocodeCache, Location, PurchaseOrder, Supplier
from database.session import SessionLocal
from integrations import http as connector_http
from tests.conftest import PASSWORD, auth_header, seed_company


@pytest.fixture(autouse=True)
def _fresh_geocoder(monkeypatch):
    monkeypatch.delenv("GEOCODER", raising=False)
    monkeypatch.delenv("GEOCODER_USER_AGENT", raising=False)
    monkeypatch.delenv("GEOCODER_NOMINATIM_URL", raising=False)
    geocoding.reset()
    yield
    geocoding.reset()


def company_id(client, headers) -> int:
    return client.get("/auth/me", headers=headers).json()["company_id"]


def by_id(items, key):
    return {i[key]: i for i in items}


def add_orders(cid, rows):
    """rows: (supplier_id, product_id, location_id, quantity, status, order_offset, promised_days, received_after)."""

    with SessionLocal() as db:
        for supplier_id, product_id, location_id, quantity, status, offset, promised, received_after in rows:
            order_date = date.today() - timedelta(days=offset)
            db.add(
                PurchaseOrder(
                    company_id=cid, supplier_id=supplier_id, product_id=product_id, location_id=location_id,
                    quantity=Decimal(quantity), unit_cost=Decimal("2"), currency="USD", order_date=order_date,
                    expected_date=order_date + timedelta(days=promised), status=status,
                    received_at=(
                        datetime.combine(order_date + timedelta(days=received_after), time(12, 0))
                        if received_after is not None else None
                    ),
                )
            )

        db.commit()


@pytest.fixture
def world(client, company_a):
    """
    Company A: suppliers Fast (placed, LOW risk) and Slow (no coordinates, HIGH risk), products 001 (Fast)
    and 002 (Slow), locations MAIN (no coordinates), DC (placed) and STORE (no coordinates), and some history.
    """

    a = seed_company(client, company_a, "ALPHA")
    cid = company_id(client, company_a)
    assert client.patch(f"/suppliers/{a['fast']['id']}", headers=company_a, json={"latitude": 24.86, "longitude": 67.0}).status_code == 200
    dc = client.post("/locations", headers=company_a, json={"code": "DC", "name": "Alpha DC", "type": "DC", "latitude": 43.65, "longitude": -79.38}).json()
    store = client.post("/locations", headers=company_a, json={"code": "STORE", "name": "Alpha store", "type": "STORE"}).json()
    main = next(loc for loc in client.get("/locations", headers=company_a).json() if loc["code"] == "MAIN")

    # Orders on the Fast -> MAIN lane: 3 received (4, 5 and 8 days after ordering, promised 5), 1 open and overdue,
    # 1 cancelled (ignored), 1 from before the default 90-day window.
    add_orders(cid, [
        (a["fast"]["id"], a["safe"]["id"], main["id"], 10, "RECEIVED", 30, 5, 4),
        (a["fast"]["id"], a["safe"]["id"], main["id"], 20, "RECEIVED", 29, 5, 5),
        (a["fast"]["id"], a["safe"]["id"], main["id"], 30, "RECEIVED", 28, 5, 8),
        (a["fast"]["id"], a["safe"]["id"], main["id"], 5, "SENT", 20, 5, None),
        (a["fast"]["id"], a["safe"]["id"], main["id"], 100, "CANCELLED", 20, 5, None),
        (a["fast"]["id"], a["safe"]["id"], main["id"], 1000, "RECEIVED", 200, 5, 5),
    ])

    moved = client.post("/transfers", headers=company_a, json={
        "product_id": a["safe"]["id"], "from_location_id": main["id"], "to_location_id": dc["id"], "quantity": 3,
    })
    assert moved.status_code == 201
    assert client.post("/transfers", headers=company_a, json={
        "product_id": a["risky"]["id"], "from_location_id": main["id"], "to_location_id": dc["id"], "quantity": 2,
    }).status_code == 201

    return {**a, "cid": cid, "dc": dc, "store": store, "main": main}


# ============================================================
# BUILDER
# ============================================================

def test_nodes_with_coordinates_and_risk(client, company_a, world):
    body = client.get("/network", headers=company_a).json()
    nodes = by_id(body["nodes"], "id")

    fast, slow = nodes[f"supplier:{world['fast']['id']}"], nodes[f"supplier:{world['slow']['id']}"]
    assert (fast["latitude"], fast["longitude"], fast["has_coordinates"]) == (24.86, 67.0, True)
    assert fast["geocode_source"] == "manual" and fast["risk"] == "LOW"
    assert slow["risk"] == "HIGH" and slow["has_coordinates"] is False and slow["latitude"] is None
    assert fast["metrics"]["products"] == 1 and fast["metrics"]["open_orders"] == 1

    # MAIN holds 001 (plenty of stock) and 002 (2 days of stock): half of its products are at high risk.
    main = nodes[f"location:{world['main']['id']}"]
    assert main["risk"] == "HIGH" and main["metrics"]["products"] == 2 and main["metrics"]["products_high_risk"] == 1
    assert main["metrics"]["open_orders"] == 1

    # Nodes without coordinates are returned (null coordinates) and listed apart for the UI.
    store = nodes[f"location:{world['store']['id']}"]
    assert (store["latitude"], store["longitude"], store["risk"]) == (None, None, "UNKNOWN")
    assert set(body["unplaced_node_ids"]) == {slow["id"], main["id"], store["id"]}
    assert body["summary"]["nodes_without_coordinates"] == 3
    assert nodes[f"location:{world['dc']['id']}"]["has_coordinates"] is True


def test_lane_edge_volume_lead_time_and_on_time(client, company_a, world):
    edges = client.get("/network", headers=company_a).json()["edges"]
    lane = next(e for e in edges if e["kind"] == "lane")

    assert lane["source"] == f"supplier:{world['fast']['id']}" and lane["target"] == f"location:{world['main']['id']}"
    # Cancelled and out-of-window orders are left out: 10 + 20 + 30 + 5 units at 2.00.
    assert (lane["orders"], lane["quantity"], lane["value"], lane["currency"]) == (4, 65, 130, "USD")
    assert (lane["received_orders"], lane["open_orders"], lane["overdue_open_orders"]) == (3, 1, 1)
    assert lane["on_time_pct"] == 66.7
    assert lane["lead_time_actual_days"] == 5.7 and lane["lead_time_promised_days"] == 5.0

    wider = next(e for e in client.get("/network", headers=company_a, params={"days": 365}).json()["edges"] if e["kind"] == "lane")
    assert (wider["orders"], wider["quantity"]) == (5, 1065)


def test_potential_and_transfer_edges(client, company_a, world):
    edges = client.get("/network", headers=company_a).json()["edges"]
    kinds = by_id([{**e, "k": e["id"]} for e in edges], "k")

    # Slow has an offer for 002 (stocked at MAIN and DC) but no orders: dashed lanes to both.
    slow = world["slow"]["id"]
    assert f"potential:{slow}:{world['main']['id']}" in kinds and f"potential:{slow}:{world['dc']['id']}" in kinds
    assert kinds[f"potential:{slow}:{world['main']['id']}"]["products"] == 1
    # Fast has real orders to MAIN; DC (stocked via transfer) is only potential.
    fast = world["fast"]["id"]
    assert f"potential:{fast}:{world['main']['id']}" not in kinds and f"potential:{fast}:{world['dc']['id']}" in kinds

    transfer = kinds[f"transfer:{world['main']['id']}:{world['dc']['id']}"]
    assert (transfer["source"], transfer["target"]) == (f"location:{world['main']['id']}", f"location:{world['dc']['id']}")
    assert (transfer["orders"], transfer["quantity"], transfer["products"]) == (2, 5, 2)

    # Every edge joins two returned nodes.
    ids = {n["id"] for n in client.get("/network", headers=company_a).json()["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids for e in edges)


def test_empty_company_has_only_its_default_location(client, company_a):
    body = client.get("/network", headers=company_a).json()
    assert [n["type"] for n in body["nodes"]] == ["location"] and body["edges"] == []
    assert body["nodes"][0]["risk"] == "UNKNOWN"


def test_builder_runs_a_fixed_number_of_queries(client, company_a, world):
    """No query per node or edge: adding suppliers and locations does not add queries."""

    from sqlalchemy import event

    from database.session import engine

    def count():
        statements = []

        def record(conn, cursor, statement, *args):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", record)

        try:
            with SessionLocal() as db:
                network.build_network(db, world["cid"])
        finally:
            event.remove(engine, "before_cursor_execute", record)

        return len(statements)

    before = count()

    for n in range(6):
        client.post("/suppliers", headers=company_a, json={"name": f"Extra {n}", "lead_time": 2, "reliability": 0.95})
        client.post("/locations", headers=company_a, json={"code": f"X{n}", "name": f"Extra {n}"})

    assert count() == before


def test_supplier_position_validation_and_bookkeeping(client, company_a, world):
    fast = world["fast"]["id"]

    assert client.patch(f"/suppliers/{fast}", headers=company_a, json={"latitude": 95, "longitude": 0}).status_code == 422
    assert client.patch(f"/suppliers/{world['slow']['id']}", headers=company_a, json={"latitude": 10}).status_code == 422
    assert client.post("/suppliers", headers=company_a, json={
        "name": "Half", "lead_time": 1, "reliability": 0.9, "latitude": 10,
    }).status_code == 422

    created = client.post("/suppliers", headers=company_a, json={
        "name": "Placed", "lead_time": 1, "reliability": 0.9, "address": " 1  Main St ", "city": "Lahore",
        "country": "pk", "latitude": 31.5, "longitude": 74.3,
    }).json()
    assert (created["address"], created["country"], created["geocode_source"]) == ("1 Main St", "PK", "manual")

    # Clearing the coordinates clears the stamp.
    cleared = client.patch(f"/suppliers/{created['id']}", headers=company_a, json={"latitude": None, "longitude": None}).json()
    assert (cleared["latitude"], cleared["geocode_source"], cleared["geocoded_at"]) == (None, None, None)

    # Locations take an address too.
    loc = client.patch(f"/locations/{world['store']['id']}", headers=company_a, json={"address": "5 Dock Rd", "postal_code": "M5V"}).json()
    assert (loc["address"], loc["postal_code"], loc["geocode_source"]) == ("5 Dock Rd", "M5V", None)


# ============================================================
# NODE DETAILS
# ============================================================

def test_supplier_node_details(client, company_a, world):
    body = client.get(f"/network/nodes/supplier/{world['fast']['id']}", headers=company_a).json()

    assert body["name"] == "ALPHA Fast" and body["products_total"] == 1
    assert [p["product_code"] for p in body["products"]] == ["ALPHA-001"] and body["products"][0]["is_preferred"] is True
    assert body["open_orders_total"] == 1
    order = body["open_orders"][0]
    assert (order["product_code"], order["quantity"], order["overdue"], order["location_code"]) == ("ALPHA-001", 5, True, "MAIN")


def test_location_node_details(client, company_a, world):
    body = client.get(f"/network/nodes/location/{world['main']['id']}", headers=company_a).json()

    assert body["products_total"] == 2
    # Riskiest first.
    assert [p["product_code"] for p in body["products"]] == ["ALPHA-002", "ALPHA-001"]
    assert body["products"][0]["risk"] == "HIGH" and body["open_orders"][0]["product_code"] == "ALPHA-001"
    assert client.get(f"/network/nodes/location/{world['store']['id']}", headers=company_a).json()["products"] == []


def test_node_details_reject_bad_type_and_unknown_ids(client, company_a, world):
    assert client.get("/network/nodes/customer/1", headers=company_a).status_code == 422
    assert client.get("/network/nodes/supplier/99999", headers=company_a).status_code == 404
    assert client.get("/network/nodes/location/99999", headers=company_a).status_code == 404


# ============================================================
# GEOCODING
# ============================================================

class FakeResponse:
    def __init__(self, rows, status=200):
        self.status, self._rows = status, rows

    @property
    def ok(self):
        return 200 <= self.status < 300

    def json(self):
        return self._rows


class FakeProvider:
    """A provider plugged in with register_provider: answers from a table and counts its calls."""

    name = "fake"

    def __init__(self, table):
        self.table, self.calls = table, []

    def geocode(self, query, country=None):
        self.calls.append((query, country))

        if query == "boom":
            raise geocoding.GeocodingError("The geocoder could not be reached (test).")

        return self.table.get(geocoding.normalise(query))


def use_provider(monkeypatch, table):
    provider = FakeProvider(table)
    geocoding.register_provider("fake", lambda: provider)
    monkeypatch.setenv("GEOCODER", "fake")
    return provider


def test_geocoding_is_off_by_default(client, company_a, world):
    response = client.post("/network/geocode", headers=company_a, json={})
    assert response.status_code == 409 and "GEOCODER" in response.json()["detail"]

    with pytest.raises(geocoding.GeocodingDisabled):
        geocoding.NoGeocoder().geocode("anything")

    # GET /network never geocodes: nothing changed and nothing cached.
    client.patch(f"/suppliers/{world['slow']['id']}", headers=company_a, json={"address": "1 Dock Road", "city": "Lahore"})
    client.get("/network", headers=company_a)

    with SessionLocal() as db:
        assert db.query(GeocodeCache).count() == 0
        assert db.get(Supplier, world["slow"]["id"]).latitude is None


def test_geocode_fills_missing_coordinates_and_caches(client, company_a, world, monkeypatch):
    provider = use_provider(monkeypatch, {"1 dock road lahore pk": (31.52, 74.35)})
    client.patch(f"/suppliers/{world['slow']['id']}", headers=company_a, json={"address": "1 Dock Road", "city": "Lahore", "country": "pk"})
    twin = client.post("/suppliers", headers=company_a, json={
        "name": "Twin", "lead_time": 2, "reliability": 0.95, "address": "1 DOCK  road", "city": "lahore", "country": "PK",
    }).json()
    client.patch(f"/locations/{world['store']['id']}", headers=company_a, json={"city": "Nowhere", "country": "ca"})

    result = client.post("/network/geocode", headers=company_a, json={}).json()

    # The twin's address normalises to the same text: one provider call serves both; unknown places are cached as not found.
    assert (result["provider"], result["geocoded"], result["from_cache"], result["not_found"]) == ("fake", 1, 1, 1)
    assert len(provider.calls) == 2 and provider.calls[0][1] == "PK"
    slow = client.get(f"/suppliers/{world['slow']['id']}", headers=company_a).json()
    assert (slow["latitude"], slow["longitude"], slow["geocode_source"]) == (31.52, 74.35, "fake") and slow["geocoded_at"]
    assert client.get(f"/suppliers/{twin['id']}", headers=company_a).json()["latitude"] == 31.52

    # Second run: only the not-found place is still missing; it comes from the cache (no provider call).
    again = client.post("/network/geocode", headers=company_a, json={}).json()
    assert (again["geocoded"], again["not_found"], len(provider.calls)) == (0, 1, 2)

    # The map shows the geocoded supplier; manual coordinates were never overwritten.
    nodes = by_id(client.get("/network", headers=company_a).json()["nodes"], "id")
    assert nodes[f"supplier:{world['slow']['id']}"]["latitude"] == 31.52
    assert nodes[f"supplier:{world['fast']['id']}"]["geocode_source"] == "manual"

    with SessionLocal() as db:
        rows = db.query(GeocodeCache).all()
        # The address text is not stored, only its hash.
        assert len(rows) == 2 and all(len(r.lookup_key) == 64 and "dock" not in r.lookup_key for r in rows)


def test_geocode_cache_is_per_company(client, company_a, company_b, world, monkeypatch):
    provider = use_provider(monkeypatch, {"2 main street karachi": (24.9, 67.1)})

    for headers in (company_a, company_b):
        client.post("/suppliers", headers=headers, json={"name": "Same", "lead_time": 2, "reliability": 0.9, "address": "2 Main Street", "city": "Karachi"})
        assert client.post("/network/geocode", headers=headers, json={"kinds": ["supplier"]}).json()["geocoded"] == 1

    # B did not get A's cached lookup: the provider was asked twice (A's Slow supplier also has the free-text place "Lahore").
    assert [c[0] for c in provider.calls].count("2 Main Street, Karachi") == 2

    with SessionLocal() as db:
        main_street = db.query(GeocodeCache).filter(GeocodeCache.lookup_key == geocoding.lookup_key("2 Main Street, Karachi"))
        assert sorted(r.company_id for r in main_street) == sorted([world["cid"], company_id(client, company_b)])


def test_geocode_limit_provider_error_and_no_address(client, company_a, world, monkeypatch):
    provider = use_provider(monkeypatch, {f"{n} road": (10 + n, 20 + n) for n in range(4)})

    for n in range(4):
        client.post("/suppliers", headers=company_a, json={"name": f"Geo {n}", "lead_time": 2, "reliability": 0.9, "address": f"{n} Road"})

    # ALPHA Slow (free-text place "Lahore", unknown to the provider) uses the first of 3 lookups.
    first = client.post("/network/geocode", headers=company_a, json={"kinds": ["supplier"], "limit": 3}).json()
    assert (first["geocoded"], first["not_found"], first["remaining"], len(provider.calls)) == (2, 1, 2, 3)

    # MAIN and STORE have no address at all (DC has coordinates).
    assert client.post("/network/geocode", headers=company_a, json={"kinds": ["location"]}).json()["no_address"] == 2

    client.post("/suppliers", headers=company_a, json={"name": "Broken", "lead_time": 2, "reliability": 0.9, "address": "boom"})
    failed = client.post("/network/geocode", headers=company_a, json={"kinds": ["supplier"]}).json()
    assert failed["geocoded"] == 2 and failed["error"] and "boom" not in failed["error"] and failed["remaining"] == 1


def test_changing_the_address_forgets_geocoded_coordinates_but_not_manual_ones(client, company_a, world, monkeypatch):
    use_provider(monkeypatch, {"1 dock road": (1.5, 2.5)})
    slow = world["slow"]["id"]
    client.patch(f"/suppliers/{slow}", headers=company_a, json={"address": "1 Dock Road"})
    client.post("/network/geocode", headers=company_a, json={})
    assert client.get(f"/suppliers/{slow}", headers=company_a).json()["latitude"] == 1.5

    moved = client.patch(f"/suppliers/{slow}", headers=company_a, json={"address": "9 Other Road"}).json()
    assert (moved["latitude"], moved["geocode_source"]) == (None, None)

    fast = client.patch(f"/suppliers/{world['fast']['id']}", headers=company_a, json={"address": "7 New Road"}).json()
    assert (fast["latitude"], fast["geocode_source"]) == (24.86, "manual")


def test_geocode_validates_ids_and_roles(client, company_a, company_b, world, monkeypatch):
    use_provider(monkeypatch, {})
    other = client.post("/suppliers", headers=company_b, json={"name": "Other", "lead_time": 1, "reliability": 0.9}).json()

    assert client.post("/network/geocode", headers=company_a, json={"supplier_ids": [other["id"]]}).status_code == 404
    assert client.post("/network/geocode", headers=company_a, json={"location_ids": [99999]}).status_code == 404
    assert client.post("/network/geocode", headers=company_a, json={"limit": 26}).status_code == 422
    assert client.post("/network/geocode", headers=company_a, json={"kinds": []}).status_code == 422

    viewer = _viewer(client, company_a)
    assert client.post("/network/geocode", headers=viewer, json={}).status_code == 403


def _viewer(client, owner_headers, email="viewer@alpha.example.com"):
    made = client.post("/users", headers=owner_headers, json={"email": email, "password": PASSWORD, "role": "VIEWER"})
    assert made.status_code == 201, made.text
    tokens = client.post("/auth/login", json={"email": email, "password": PASSWORD}).json()
    return auth_header(tokens)


def test_nominatim_provider_request_throttle_and_parsing():
    seen, now, slept = [], [100.0], []

    def request(method, url, **kwargs):
        seen.append((method, url, kwargs))
        return FakeResponse([{"lat": "31.5204", "lon": "74.3587", "display_name": "x"}])

    provider = geocoding.NominatimGeocoder(
        "AcmeTwin/1.0 ops@acme.example", request=request, clock=lambda: now[0],
        sleep=lambda s: slept.append(s) or now.__setitem__(0, now[0] + s),
    )

    assert provider.geocode("1 Dock Road, Lahore", "PK") == (31.5204, 74.3587)
    method, url, kwargs = seen[0]
    assert (method, url) == ("GET", "https://nominatim.openstreetmap.org/search")
    assert kwargs["allowed_hosts"] == ["nominatim.openstreetmap.org"]
    assert kwargs["headers"] == {"User-Agent": "AcmeTwin/1.0 ops@acme.example"}
    assert kwargs["params"] == {"q": "1 Dock Road, Lahore", "format": "jsonv2", "limit": "1", "countrycodes": "pk"}
    assert slept == []

    # The next call comes 0.25 s later: it waits the rest of the second. A call after 2 s does not wait.
    now[0] += 0.25
    provider.geocode("2 Dock Road")
    assert slept == [pytest.approx(0.75)]
    now[0] += 2
    provider.geocode("3 Dock Road")
    assert len(slept) == 1


@pytest.mark.parametrize("answer, expected", [
    (FakeResponse([]), None),
    (FakeResponse({"error": "x"}), None),
])
def test_nominatim_no_result(answer, expected):
    provider = geocoding.NominatimGeocoder("AcmeTwin/1.0 ops@acme.example", request=lambda *a, **k: answer, sleep=lambda s: None)
    assert provider.geocode("nowhere") is expected


@pytest.mark.parametrize("answer", [
    FakeResponse([], status=503),
    FakeResponse([{"lat": "abc", "lon": "1"}]),
    FakeResponse([{"lat": "95", "lon": "1"}]),
    FakeResponse([{"lon": "1"}]),
])
def test_nominatim_bad_answers_are_provider_errors(answer):
    provider = geocoding.NominatimGeocoder("AcmeTwin/1.0 ops@acme.example", request=lambda *a, **k: answer, sleep=lambda s: None)

    with pytest.raises(geocoding.GeocodingError):
        provider.geocode("x")


def test_nominatim_goes_through_the_safe_http_client(monkeypatch):
    """https only, host allowlist (the configured service), public addresses: the client's own checks apply."""

    sent = []
    monkeypatch.setattr(connector_http, "_resolve", lambda host, port: "93.184.216.34")
    monkeypatch.setattr(
        connector_http, "_send",
        lambda method, parts, address, headers, body, timeout, max_bytes: sent.append((parts.hostname, parts.query, headers["User-Agent"]))
        or (200, {}, json.dumps([{"lat": "1", "lon": "2"}]).encode()),
    )
    provider = geocoding.NominatimGeocoder("AcmeTwin/1.0 ops@acme.example", sleep=lambda s: None)

    assert provider.geocode("1 Dock Road") == (1.0, 2.0)
    assert sent[0][0] == "nominatim.openstreetmap.org" and sent[0][2] == "AcmeTwin/1.0 ops@acme.example"
    assert "q=1+Dock+Road" in sent[0][1]

    http_only = geocoding.NominatimGeocoder("AcmeTwin/1.0 ops@acme.example", url="http://nominatim.example.com/search", sleep=lambda s: None)

    with pytest.raises(geocoding.GeocodingError, match="https"):
        http_only.geocode("x")

    monkeypatch.setattr(connector_http, "_resolve", lambda host, port: (_ for _ in ()).throw(connector_http.HttpError("blocked")))

    with pytest.raises(geocoding.GeocodingError):
        provider.geocode("y")


def test_provider_settings_are_validated(monkeypatch):
    monkeypatch.setenv("GEOCODER", "googlemaps")

    with pytest.raises(RuntimeError, match="GEOCODER must be one of"):
        geocoding.validate_env()

    monkeypatch.setenv("GEOCODER", "nominatim")

    with pytest.raises(RuntimeError, match="GEOCODER_USER_AGENT"):
        geocoding.validate_env()

    monkeypatch.setenv("GEOCODER_USER_AGENT", "AcmeTwin/1.0 ops@acme.example")
    geocoding.validate_env()
    assert geocoding.get_geocoder().name == "nominatim" and geocoding.get_geocoder() is geocoding.get_geocoder()

    monkeypatch.setenv("GEOCODER_NOMINATIM_URL", "http://insecure.example.com")
    geocoding.reset()

    with pytest.raises(RuntimeError, match="https"):
        geocoding.validate_env()

    monkeypatch.setenv("GEOCODER", "none")
    geocoding.validate_env()

    with pytest.raises(ValueError):
        geocoding.register_provider("Bad Name", lambda: None)


def test_address_query_needs_a_street_city_or_postal_code():
    assert geocoding.address_query(Location(country="CA")) is None
    assert geocoding.address_query(Location(city="Toronto", country="CA")) == ("Toronto, CA", "CA")
    assert geocoding.address_query(Location(address="1 King St", city="Toronto", postal_code="M5H", country="CA")) == (
        "1 King St, Toronto, M5H, CA", "CA",
    )
    assert geocoding.address_query(Supplier(location="Karachi")) == ("Karachi", None)
    assert geocoding.lookup_key("1 King St,  Toronto") == geocoding.lookup_key("1 KING st toronto")


# ============================================================
# DISRUPTION
# ============================================================

@pytest.fixture
def supply(client, company_a, world):
    """Fast now also supplies 003 (small stock, exposed) and 004 (huge stock, never short)."""

    for code, stock_, demand, price in (("ALPHA-003", 30, 10, 5), ("ALPHA-004", 1000, 1, 100)):
        assert client.post("/products", headers=company_a, json={
            "product_code": code, "name": code, "inventory": stock_, "daily_demand": demand, "price": price,
            "supplier_id": world["fast"]["id"],
        }).status_code == 201

    return world


def simulate_directly(cid, product_id, **kwargs):
    from core import services

    with SessionLocal() as db:
        return services.simulate_product(db, cid, product_id, **kwargs)


def test_supplier_disruption_aggregates_every_affected_product(client, company_a, supply):
    body = client.post("/network/disruption", headers=company_a, json={
        "node_type": "supplier", "node_id": supply["fast"]["id"], "days": 20, "monte_carlo_runs": 20,
    }).json()
    rows = by_id(body["products"], "product_code")

    # 001, 003 and 004 are bought from Fast; 002 is Slow's and untouched.
    assert set(rows) == {"ALPHA-001", "ALPHA-003", "ALPHA-004"}
    assert body["summary"]["affected_products"] == 3 and body["summary"]["simulated_products"] == 3
    assert body["summary"]["truncated"] is False and body["scenario"]["name"] == "supplier_failure"
    assert body["node"] == {"type": "supplier", "id": supply["fast"]["id"], "name": "ALPHA Fast"}

    # 004 has 1000 days of stock and 001 has 50 days: no extra lost sales. 003 runs dry on day 4.
    assert not rows["ALPHA-004"]["impacted"] and rows["ALPHA-004"]["revenue_at_risk"] == 0
    assert not rows["ALPHA-001"]["impacted"]
    hit = rows["ALPHA-003"]
    assert hit["impacted"] and hit["stockout_day"] == 4 and 100 <= hit["additional_lost_units"] <= 300
    assert hit["stockout_probability"] is not None and hit["has_alternative"] is False

    # Revenue at risk = additional lost units x price (5), per product, and the total is their exact sum.
    assert abs(hit["revenue_at_risk"] - Decimal(str(hit["additional_lost_units"])) * 5) <= Decimal("0.05")
    assert body["summary"]["revenue_at_risk"] == sum((r["revenue_at_risk"] for r in body["products"]), Decimal(0))
    assert body["summary"]["revenue_at_risk"] == hit["revenue_at_risk"]
    assert (body["summary"]["impacted_products"], body["summary"]["stockout_products"]) == (1, 1)
    assert body["summary"]["lost_units"] == hit["additional_lost_units"] and body["summary"]["base_currency"] == "USD"

    # It is the existing simulation, product by product.
    direct = simulate_directly(supply["cid"], hit["product_id"], scenario="supplier_failure", disruption_days=20, horizon_days=34, runs=0)
    assert direct["impact"]["lost_revenue"] == hit["revenue_at_risk"]
    assert direct["impact"]["additional_lost_sales"] == hit["additional_lost_units"]

    # The impacted product is stocked at MAIN (and nowhere else), whose open order from Fast is blocked.
    assert [loc["code"] for loc in body["locations"]] == ["MAIN"] and body["locations"][0]["impacted_products"] == 1
    assert body["summary"]["blocked_open_orders"] == 1 and body["summary"]["blocked_open_quantity"] == 5


def test_two_suppliers_sum_to_the_whole_network_loss(client, company_a, supply):
    """Closing Slow hits 002 only; the revenue figures of different closures are independent and exact."""

    slow = client.post("/network/disruption", headers=company_a, json={
        "node_type": "supplier", "node_id": supply["slow"]["id"], "days": 10, "monte_carlo_runs": 0,
    }).json()

    assert [r["product_code"] for r in slow["products"]] == ["ALPHA-002"]
    row = slow["products"][0]
    assert row["impacted"] and row["stockout_probability"] is None  # no Monte Carlo runs
    assert row["revenue_at_risk"] == slow["summary"]["revenue_at_risk"] > 0
    assert abs(row["revenue_at_risk"] - Decimal(str(row["additional_lost_units"])) * 40) <= Decimal("0.2")


def test_disruption_truncates_to_the_most_exposed_products(client, company_a, supply):
    body = client.post("/network/disruption", headers=company_a, json={
        "node_type": "supplier", "node_id": supply["fast"]["id"], "days": 20, "max_products": 1, "monte_carlo_runs": 0,
    }).json()

    # Exposure = daily demand x price: 001 (20 x 10) > 004 (1 x 100)... 200 vs 100 vs 50.
    assert body["summary"]["affected_products"] == 3 and body["summary"]["simulated_products"] == 1
    assert body["summary"]["truncated"] is True and body["summary"]["max_products"] == 1
    assert [r["product_code"] for r in body["products"]] == ["ALPHA-001"]

    assert client.post("/network/disruption", headers=company_a, json={
        "node_type": "supplier", "node_id": 1, "days": 5, "max_products": 501,
    }).status_code == 422


def test_location_disruption_loses_all_demand_for_the_closure(client, company_a, world):
    """A closed site serves nothing: 3 days x 10 units x 7.50 = 225.00 exactly (no replenishment, plenty of stock)."""

    made = client.post("/products", headers=company_a, json={
        "product_code": "ALPHA-LC", "name": "Closure test", "inventory": 0, "daily_demand": 10, "price": "7.5",
    }).json()
    assert client.put("/inventory-levels", headers=company_a, json={
        "product_id": made["id"], "location_id": world["dc"]["id"], "on_hand": 1000, "reason_code": "OPENING",
    }).status_code == 200

    body = client.post("/network/disruption", headers=company_a, json={
        "node_type": "location", "node_id": world["dc"]["id"], "days": 3, "monte_carlo_runs": 10,
    }).json()

    assert body["scenario"]["name"] == "location_closed"
    # DC stocks 001 and 002 (one transfer each) as well as the new product.
    rows = by_id(body["products"], "product_code")
    assert set(rows) == {"ALPHA-001", "ALPHA-002", "ALPHA-LC"}
    lc = rows["ALPHA-LC"]
    assert lc["additional_lost_units"] == 30 and lc["revenue_at_risk"] == Decimal("225.0000")
    assert lc["stockout_day"] == 1 and lc["stockout_probability"] == 1.0 and lc["impacted"]
    assert body["summary"]["revenue_at_risk"] == sum((r["revenue_at_risk"] for r in body["products"]), Decimal(0))
    assert body["summary"]["revenue_at_risk"] >= Decimal("225")
    assert body["locations"][0]["code"] == "DC" and body["locations"][0]["reason"] == "closed"


def test_location_disruption_reports_downstream_locations_and_blocked_orders(client, company_a, world):
    body = client.post("/network/disruption", headers=company_a, json={
        "node_type": "location", "node_id": world["main"]["id"], "days": 5, "monte_carlo_runs": 0,
    }).json()

    assert body["locations"][0]["code"] == "MAIN"
    downstream = [loc for loc in body["locations"] if loc["reason"] == "supplied by transfers"]
    assert [(d["code"], d["transferred_quantity"]) for d in downstream] == [("DC", 5)]
    assert (body["summary"]["blocked_open_orders"], body["summary"]["blocked_open_quantity"]) == (1, 5)

    # A site with nothing in it affects nothing.
    empty = client.post("/network/disruption", headers=company_a, json={
        "node_type": "location", "node_id": world["store"]["id"], "days": 5,
    }).json()
    assert empty["products"] == [] and empty["summary"]["revenue_at_risk"] == 0 and empty["summary"]["affected_products"] == 0


def test_closed_location_scenario_in_the_simulation_engine():
    from core.simulation import SimulationInput, simulate

    inp = SimulationInput(
        inventory=100, daily_demand=[10], lead_time=2, reliability=1.0, inbound=[(2, 50)], reorder_point=20,
        order_up_to=60, horizon_days=10, scenario="location_closed", disruption_days=4,
    )
    closed = simulate(inp, runs=0)
    days = {d["day"]: d for d in closed["daily"]}

    # Nothing is served and nothing ordered for 4 days; the shipment due on day 2 arrives on day 5.
    assert all(days[d]["lost_sales"] == 10 and days[d]["ordered"] == 0 and days[d]["received"] == 0 for d in (1, 2, 3, 4))
    assert days[5]["received"] == 50 and days[5]["lost_sales"] == 0
    assert closed["lost_sales"] == 40
    assert simulate(SimulationInput(**{**inp.__dict__, "scenario": "baseline"}), runs=0)["lost_sales"] == 0


# ============================================================
# ROLES AND TENANT ISOLATION
# ============================================================

def test_viewer_can_read_the_map_and_run_a_disruption(client, company_a, world):
    viewer = _viewer(client, company_a)

    assert client.get("/network", headers=viewer).status_code == 200
    assert client.get(f"/network/nodes/supplier/{world['fast']['id']}", headers=viewer).status_code == 200
    ran = client.post("/network/disruption", headers=viewer, json={
        "node_type": "supplier", "node_id": world["slow"]["id"], "days": 5, "monte_carlo_runs": 0,
    })
    assert ran.status_code == 200


def test_network_is_isolated(client, company_a, company_b, world):
    b = seed_company(client, company_b, "BETA")
    b_loc = client.post("/locations", headers=company_b, json={"code": "BETA-DC", "name": "BETA site", "latitude": 1, "longitude": 2}).json()
    add_orders(company_id(client, company_b), [(b["fast"]["id"], b["safe"]["id"], b_loc["id"], 7, "SENT", 1, 5, None)])

    # A's map holds none of B's nodes or lanes, and B's none of A's.
    mine = client.get("/network", headers=company_a, params={"days": 365})
    assert mine.status_code == 200 and "BETA" not in mine.text
    theirs = client.get("/network", headers=company_b).json()
    assert {n["name"] for n in theirs["nodes"]}.isdisjoint({"ALPHA Fast", "ALPHA Slow", "Alpha DC"})
    assert all("ALPHA" not in json.dumps(e, default=str) for e in theirs["edges"])

    # Node details, disruption and geocoding refuse another company's ids.
    for kind, ref in (("supplier", b["fast"]["id"]), ("location", b_loc["id"])):
        assert client.get(f"/network/nodes/{kind}/{ref}", headers=company_a).status_code == 404
        assert client.post("/network/disruption", headers=company_a, json={"node_type": kind, "node_id": ref, "days": 3}).status_code == 404

    # company_id in a body is ignored (and not a field).
    own = client.post("/network/disruption", headers=company_a, json={
        "node_type": "supplier", "node_id": world["fast"]["id"], "days": 3, "monte_carlo_runs": 0, "company_id": company_id(client, company_b),
    })
    assert own.status_code == 200 and "BETA" not in own.text


def test_geocode_cache_is_covered_by_privacy_export_and_deletion():
    """The geocode cache holds company_id, so account deletion (core.privacy) and the export find it."""

    from core import privacy

    assert "geocode_cache" in {t.name for t, _ in privacy.company_tables()}


# ============================================================
# DASHBOARD MAP DATA
# ============================================================

def test_map_layers_from_the_network_response(client, company_a, world):
    """The Streamlit page draws placed nodes only; line width grows with volume; the deck builds."""

    from dashboard.pages import network_map

    body = client.get("/network", headers=company_a).json()
    for e in body["edges"]:
        if e.get("quantity") is not None:
            e["quantity"] = float(e["quantity"])

    points = network_map.node_rows(body["nodes"])
    assert {p["name"] for p in points} == {"ALPHA Fast", "Alpha DC"}
    assert all(len(p["color"]) == 4 for p in points)
    assert next(p for p in points if p["name"] == "ALPHA Fast")["color"][:3] == network_map.hex_to_rgb("#22c55e")

    # Lines need both ends on the map: Fast -> MAIN has no coordinates (MAIN), Fast -> DC is only a possible lane.
    lines = network_map.edge_rows(body["edges"], body["nodes"])
    assert [(line["kind"], line["width"]) for line in lines] == [("potential", network_map.MIN_WIDTH)]

    wide = [
        {"id": "a", "kind": "lane", "source": "x", "target": "y", "quantity": 100.0, "orders": 1, "on_time_pct": None,
         "lead_time_actual_days": None},
        {"id": "b", "kind": "lane", "source": "x", "target": "y", "quantity": 1.0, "orders": 1, "on_time_pct": 90.0,
         "lead_time_actual_days": 3.0, "lead_time_promised_days": 3.0},
    ]
    placed = [{"id": i, "has_coordinates": True, "longitude": 1.0, "latitude": 2.0} for i in ("x", "y")]
    widths = {line["id"]: line["width"] for line in network_map.edge_rows(wide, placed)}
    assert widths["a"] == network_map.MAX_WIDTH and network_map.MIN_WIDTH < widths["b"] < widths["a"]

    assert network_map.build_deck(body["nodes"], body["edges"]).to_json()
    assert network_map.view_center([]) == (20.0, 0.0, 1.0)
    lat, lon, zoom = network_map.view_center([{"lat": 40.0, "lon": -80.0}, {"lat": 50.0, "lon": -70.0}])
    assert (lat, lon) == (45.0, -75.0) and 3 < zoom < 7
