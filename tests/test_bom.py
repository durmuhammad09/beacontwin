"""
Bills of materials: scrap maths, multi-level explosion into dependent
demand, cycle / depth / validity rules (also under real concurrency on
PostgreSQL), the bottleneck in the simulation, where-used by component and by
supplier, the tree, the atomic import, product guards, the assistant, and
products without a BOM behaving exactly as before.

The bike used throughout (daily demand 10):

    BIKE (FINISHED)
    ├── FRAME x1 (COMPONENT)
    │   ├── TUBE x2, 20% scrap -> gross 2.5 (RAW)
    │   └── BOLT x6 (RAW)
    ├── WHEEL x2 (COMPONENT; also sold as a spare, own demand 2)
    └── BOLT x4

Dependent demand: FRAME 10, WHEEL 20 (+2 own), TUBE 25, BOLT 4x10 + 6x10 = 100.
"""

import threading
from datetime import date, timedelta
from decimal import Decimal

import pytest

from core import bom
from core.simulation import ComponentSupply, SimulationInput, simulate
from tests.conftest import PASSWORD, auth_header, seed_company


def _day(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


def _product(client, h, code, product_type, demand=0, inventory=0, supplier=None):
    body = {"product_code": code, "name": code.title(), "daily_demand": demand, "price": 10, "unit_cost": 4,
            "inventory": inventory, "product_type": product_type}

    if supplier:
        body["supplier_id"] = supplier

    response = client.post("/products", headers=h, json=body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _line(client, h, parent, component, qty, scrap=0, **extra):
    return client.post("/boms", headers=h, json={
        "parent_product_id": parent, "component_product_id": component, "quantity_per": qty, "scrap_rate": scrap,
        **extra,
    })


@pytest.fixture
def plant(client, company_a):
    h = company_a
    data = seed_company(client, h, "A")
    factory = client.post("/suppliers", headers=h, json={"name": "Own Factory", "lead_time": 2, "reliability": 1}).json()
    p = {
        "BIKE": _product(client, h, "BIKE", "FINISHED", demand=10, supplier=factory["id"]),
        "FRAME": _product(client, h, "FRAME", "COMPONENT", inventory=30, supplier=data["fast"]["id"]),
        "WHEEL": _product(client, h, "WHEEL", "COMPONENT", demand=2, inventory=1000, supplier=data["slow"]["id"]),
        "TUBE": _product(client, h, "TUBE", "RAW", inventory=100, supplier=data["fast"]["id"]),
        "BOLT": _product(client, h, "BOLT", "RAW", inventory=1000, supplier=data["slow"]["id"]),
    }
    lines = {}

    for parent, component, qty, scrap in (
        ("BIKE", "FRAME", 1, 0), ("BIKE", "WHEEL", 2, 0), ("BIKE", "BOLT", 4, 0),
        ("FRAME", "TUBE", 2, "0.2"), ("FRAME", "BOLT", 6, 0),
    ):
        made = _line(client, h, p[parent], p[component], qty, scrap)
        assert made.status_code == 201, made.text
        lines[(parent, component)] = made.json()

    return {**data, "h": h, "p": p, "lines": lines, "factory": factory}


def _risk_rows(client, h, **params):
    return {r["product_code"]: r for r in client.get("/inventory-risk", headers=h, params=params).json()}


# ------------------------------------------------------------
# Maths (pure)
# ------------------------------------------------------------

def test_gross_quantity_includes_scrap():
    assert bom.gross_quantity(Decimal("2"), Decimal("0.2")) == Decimal("2.5")
    assert bom.gross_quantity(Decimal("3"), Decimal("0")) == Decimal("3")
    assert round(bom.gross_quantity(Decimal("1"), Decimal("0.03")), 6) == Decimal("1.030928")


def _edge(i, parent, component, qty, scrap="0"):
    q, s = Decimal(str(qty)), Decimal(scrap)
    return bom.Edge(i, parent, component, q, s, bom.gross_quantity(q, s), None, None)


def test_multi_level_explosion_into_dependent_demand():
    # 1 = bike, 2 = frame, 3 = wheel, 4 = tube, 5 = bolt (see the module docstring).
    graph = bom.Graph([
        _edge(1, 1, 2, 1), _edge(2, 1, 3, 2), _edge(3, 1, 5, 4), _edge(4, 2, 4, 2, "0.2"), _edge(5, 2, 5, 6),
    ])
    dependent = bom.dependent_demand(graph, {1: 10.0, 3: 2.0})

    assert dependent == {2: 10.0, 3: 20.0, 4: 25.0, 5: 100.0}
    assert graph.ancestors(4) == {1, 2} and graph.descendants(1) == {2, 3, 4, 5}
    order = graph.topological()
    assert order.index(1) < order.index(2) < order.index(4)

    # A sub-assembly that is also demanded on its own passes that on too.
    assert bom.dependent_demand(graph, {1: 10.0, 2: 4.0})[4] == pytest.approx(35.0)


def test_cycles_and_depth_are_found_in_the_graph():
    graph = bom.Graph([_edge(1, 1, 2, 1), _edge(2, 2, 3, 1)])
    codes = {1: "A", 2: "B", 3: "C"}

    assert "cycle: C -> A -> B -> C" in bom.structure_problem(graph, codes, 3, 1)
    assert "cycle" in bom.structure_problem(graph, codes, 2, 1)
    assert "itself" in bom.structure_problem(graph, codes, 2, 2)
    assert bom.structure_problem(graph, codes, 1, 3) is None  # a shortcut is not a cycle

    chain = bom.Graph([_edge(i, i, i + 1, 1) for i in range(bom.MAX_DEPTH)])  # 20 levels
    assert "levels deep" in bom.structure_problem(chain, {}, bom.MAX_DEPTH, 999)
    assert "levels deep" in bom.structure_problem(chain, {}, 999, 0)

    # Planning never breaks on a cycle written with raw SQL: those nodes are skipped.
    looped = bom.Graph([_edge(1, 1, 2, 1), _edge(2, 2, 1, 1), _edge(3, 3, 4, 2)])
    assert bom.dependent_demand(looped, {1: 5.0, 3: 1.0}) == {4: 2.0}


def test_simulation_production_is_limited_by_components():
    base = dict(inventory=0, daily_demand=[10], lead_time=2, reorder_point=30, order_up_to=60, horizon_days=20)
    free = simulate(SimulationInput(**base), runs=0)
    limited = simulate(SimulationInput(**base, components=[
        ComponentSupply("FRAME", 1, 30), ComponentSupply("BOLT", 10, 5000),
    ]), runs=0)

    assert free["production"] is None
    assert limited["production"]["binding_component"] == "FRAME"
    assert limited["production"]["produced"] == 30
    assert limited["lost_sales"] > free["lost_sales"]

    # Component receipts allow more production later.
    topped_up = simulate(SimulationInput(**base, components=[ComponentSupply("FRAME", 1, 30, inbound=[(5, 100)])]), runs=0)
    assert topped_up["production"]["produced"] > 30
    assert topped_up["lost_sales"] < limited["lost_sales"]


def test_products_without_components_simulate_exactly_as_before():
    base = dict(inventory=60, daily_demand=[8, 12, 9], lead_time=4, reliability=0.8, inbound=[(3, 40)],
                reorder_point=30, order_up_to=90, horizon_days=20, demand_std=2.0)
    old = simulate(SimulationInput(**base), runs=50, seed=7)
    new = simulate(SimulationInput(**base, components=[]), runs=50, seed=7)

    for key in ("daily", "bands", "stockout_day", "lost_sales", "fill_rate", "stockout_probability", "risk"):
        assert old[key] == new[key], key


# ------------------------------------------------------------
# Dependent demand in reports
# ------------------------------------------------------------

def test_dependent_demand_in_risk_replenishment_and_stockout(client, plant):
    h, p = plant["h"], plant["p"]
    rows = _risk_rows(client, h)

    expected = {"BIKE": (10, 0), "FRAME": (0, 10), "WHEEL": (2, 20), "TUBE": (0, 25), "BOLT": (0, 100)}

    for code, (own, dependent) in expected.items():
        row = rows[code]
        assert (row["independent_demand"], row["dependent_demand"], row["daily_demand"]) == (own, dependent, own + dependent), code

    # TUBE: 100 on hand at 25 a day = 4 days of cover, below its 3-day lead time + buffer.
    assert rows["TUBE"]["coverage_days"] == 4
    assert rows["TUBE"]["stockout_risk"] in ("HIGH", "MEDIUM")

    # Location rows carry it too (the component is stocked at MAIN only).
    main = next(loc["id"] for loc in client.get("/locations", headers=h).json() if loc["code"] == "MAIN")
    at_main = _risk_rows(client, h, location_id=main)
    assert (at_main["TUBE"]["dependent_demand"], at_main["TUBE"]["daily_demand"]) == (25, 25)

    plan = {r["product_code"]: r for r in client.get("/replenishment", headers=h).json()}
    assert (plan["BOLT"]["dependent_demand"], plan["BOLT"]["daily_demand"]) == (100, 100)
    # TUBE plans for 25 a day over its 3-day lead time.
    assert plan["TUBE"]["reorder_point"] > 75

    stockout = client.get(f"/predict-stockout/{p['TUBE']}", headers=h).json()
    assert (stockout["daily_demand"], stockout["dependent_demand"], stockout["stockout_days"]) == (25, 25, 4)

    # Products outside any BOM: independent = total, dependent 0, as before.
    plain = rows["A-001"]
    assert (plain["daily_demand"], plain["independent_demand"], plain["dependent_demand"]) == (20, 20, 0)


def test_only_lines_valid_today_drive_planning(client, plant):
    h, p, lines = plant["h"], plant["p"], plant["lines"]

    # The wheel line ended yesterday; a new one (3 wheels) starts in a week.
    ended = client.patch(f"/boms/{lines[('BIKE', 'WHEEL')]['id']}", headers=h, json={"valid_to": _day(-1)})
    assert ended.status_code == 200 and ended.json()["is_active"] is False
    future = _line(client, h, p["BIKE"], p["WHEEL"], 3, valid_from=_day(7))
    assert future.status_code == 201, future.text

    assert _risk_rows(client, h)["WHEEL"]["dependent_demand"] == 0

    # Overlapping windows for the same parent and component are refused.
    clash = _line(client, h, p["BIKE"], p["WHEEL"], 1, valid_from=_day(10), valid_to=_day(20))
    assert clash.status_code == 409 and "overlapping" in clash.text
    open_ended = _line(client, h, p["BIKE"], p["WHEEL"], 1)
    assert open_ended.status_code == 409
    moved = client.patch(f"/boms/{future.json()['id']}", headers=h, json={"valid_from": _day(-3)})
    assert moved.status_code == 409  # would overlap the ended line

    assert client.get("/boms", headers=h, params={"parent_id": p["BIKE"], "active_only": True}).headers["X-Total-Count"] == "2"


# ------------------------------------------------------------
# Structure rules
# ------------------------------------------------------------

def test_cycles_are_refused_directly_and_through_levels(client, plant):
    h, p = plant["h"], plant["p"]

    direct = _line(client, h, p["FRAME"], p["BIKE"], 1)
    assert direct.status_code == 409 and "cycle: FRAME -> BIKE -> FRAME" in direct.text

    client.patch(f"/products/{p['TUBE']}", headers=h, json={"product_type": "COMPONENT"})
    indirect = _line(client, h, p["TUBE"], p["BIKE"], 1)
    assert indirect.status_code == 409 and "TUBE -> BIKE -> FRAME -> TUBE" in indirect.text

    # A line that is not valid today still counts: cycles are checked over every line.
    old = _line(client, h, p["TUBE"], p["WHEEL"], 1, valid_from=_day(-30), valid_to=_day(-20))
    assert old.status_code == 201
    client.patch(f"/products/{p['WHEEL']}", headers=h, json={"product_type": "COMPONENT"})
    assert _line(client, h, p["WHEEL"], p["TUBE"], 1, valid_from=_day(5)).status_code == 409

    assert client.post("/boms", headers=h, json={
        "parent_product_id": p["BIKE"], "component_product_id": p["BIKE"], "quantity_per": 1,
    }).status_code == 422
    assert _line(client, h, p["BIKE"], p["TUBE"], 0).status_code == 422
    assert _line(client, h, p["BIKE"], p["TUBE"], 1, scrap=1).status_code == 422
    assert _line(client, h, p["BIKE"], p["TUBE"], 1, valid_from=_day(5), valid_to=_day(1)).status_code == 422

    # Only FINISHED and COMPONENT products have a BOM.
    raw_parent = _line(client, h, p["BOLT"], p["TUBE"], 1)
    assert raw_parent.status_code == 409 and "only FINISHED and COMPONENT" in raw_parent.text


def test_depth_is_limited(client, company_a):
    h = company_a
    codes = [f"L{i:02d}" for i in range(bom.MAX_DEPTH + 2)]
    client.post("/products/bulk", headers=h, json={"items": [
        {"product_code": c, "name": c, "daily_demand": 0, "price": 1, "product_type": "component"} for c in codes
    ]})
    chain = [{"parent_code": a, "component_code": b, "quantity_per": 1} for a, b in zip(codes[:-1], codes[1:], strict=True)]

    refused = client.post("/boms/bulk", headers=h, json={"items": chain})
    assert refused.status_code == 422
    assert f"Row {bom.MAX_DEPTH + 1}: This line would make the bill of materials 21 levels deep" in str(refused.json())

    assert client.post("/boms/bulk", headers=h, json={"items": chain[:-1]}).json()["created"] == bom.MAX_DEPTH
    tree = client.get(f"/products/{client.get('/products', headers=h, params={'search': 'L00'}).json()[0]['id']}/bom",
                      headers=h).json()
    assert tree["depth"] == bom.MAX_DEPTH and not tree["truncated"]


# ------------------------------------------------------------
# Simulation bottleneck
# ------------------------------------------------------------

def test_simulation_shows_the_bottleneck_component(client, plant):
    h, p = plant["h"], plant["p"]

    result = client.post("/simulate-scenario", headers=h, json={
        "product_id": p["BIKE"], "horizon_days": 20, "monte_carlo_runs": 20,
    })
    assert result.status_code == 200, result.text
    sim = result.json()
    b = sim["bom"]
    components = {c["product_code"]: c for c in b["components"]}

    # FRAME: 30 frames, all for bikes -> 30 bikes. WHEEL: 1000 wheels, 20 of 22 a day
    # are for bikes -> 909 allocated / 2 -> 454. BOLT: 40 of 100 a day for bikes -> 400 / 4 = 100.
    assert components["FRAME"]["buildable_units"] == 30 and components["FRAME"]["allocated_share"] == 1
    assert components["WHEEL"]["allocated_share"] == pytest.approx(0.9091, abs=1e-4)
    assert components["BOLT"]["buildable_units"] == 100
    assert b["buildable_units"] == 30 and b["bottlenecks"] == ["FRAME"]
    assert b["bottleneck"]["product_code"] == "FRAME" and components["FRAME"]["is_bottleneck"]

    # 10 bikes a day for 20 days, nothing on hand: production stops after 30 bikes.
    assert b["production_capped"] and b["binding_component"] == "FRAME"
    assert b["produced"] == 30
    assert b["lost_sales_from_components"] > 0
    assert sim["stockout_expected"] and sim["fill_rate"] < 0.5

    # Existing fields are all still there.
    for key in ("daily", "bands", "lost_sales", "impact", "baseline_comparison", "reorder_point", "supplier_name"):
        assert key in sim

    # A component's simulation adds its dependent demand to its own.
    tube = client.post("/simulate-scenario", headers=h, json={
        "product_id": p["TUBE"], "monte_carlo_runs": 0, "replenish": False,
    }).json()
    assert (tube["daily_demand"], tube["dependent_demand"], tube["bom"]) == (25, 25, None)
    assert tube["stockout_day"] == 5  # 100 tubes at 25 a day


def test_component_purchase_orders_relieve_the_bottleneck(client, plant):
    h, p = plant["h"], plant["p"]
    client.post("/purchase-orders", headers=h, json={
        "product_id": p["FRAME"], "quantity": 500, "expected_date": _day(3),
    })
    sim = client.post("/simulate-scenario", headers=h, json={
        "product_id": p["BIKE"], "horizon_days": 20, "monte_carlo_runs": 0,
    }).json()

    frame = next(c for c in sim["bom"]["components"] if c["product_code"] == "FRAME")
    assert frame["inbound"] == 500 and frame["buildable_with_inbound"] == 530
    assert sim["bom"]["produced"] > 30


# ------------------------------------------------------------
# Where used and the tree
# ------------------------------------------------------------

def test_where_used_by_component_multi_level(client, plant):
    h, p = plant["h"], plant["p"]

    tube = client.get("/boms/where-used", headers=h, params={"component_id": p["TUBE"]}).json()
    used = {r["product_code"]: r for r in tube["used_in"]}
    assert set(used) == {"FRAME", "BIKE"}
    assert (used["BIKE"]["level"], used["BIKE"]["quantity_per_unit"], used["BIKE"]["paths"]) == (2, 2.5, [["BIKE", "FRAME", "TUBE"]])
    assert used["FRAME"]["level"] == 1
    assert used["BIKE"]["component_buildable_units"] == 40  # 100 tubes / 2.5 per bike
    assert tube["component"]["dependent_demand"] == 25
    assert used["BIKE"]["at_risk"] and tube["at_risk_count"] == 2

    bolt = client.get("/boms/where-used", headers=h, params={"component_id": p["BOLT"], "finished_only": True}).json()
    assert [r["product_code"] for r in bolt["used_in"]] == ["BIKE"]
    # 4 direct + 6 per frame: two paths.
    assert bolt["used_in"][0]["quantity_per_unit"] == 10
    assert sorted(bolt["used_in"][0]["paths"]) == [["BIKE", "BOLT"], ["BIKE", "FRAME", "BOLT"]]

    unused = client.get("/boms/where-used", headers=h, params={"component_id": plant["safe"]["id"]}).json()
    assert unused["used_in"] == [] and "not used" in unused["summary"]

    assert client.get("/boms/where-used", headers=h).status_code == 422
    assert client.get("/boms/where-used", headers=h, params={"component_id": 1, "supplier_id": 1}).status_code == 422


def test_where_used_by_supplier(client, plant):
    h = plant["h"]
    slow = client.get("/boms/where-used", headers=h, params={"supplier_id": plant["slow"]["id"]}).json()

    components = {c["product_code"]: c for c in slow["components"]}
    assert set(components) == {"WHEEL", "BOLT"}
    assert components["BOLT"]["single_source"] and components["BOLT"]["exposure_risk"] == "HIGH"  # slow is HIGH risk
    products = {r["product_code"]: r for r in slow["products"]}
    assert set(products) == {"BIKE", "FRAME"}
    assert sorted(products["BIKE"]["via"]) == ["BOLT", "WHEEL"] and products["FRAME"]["via"] == ["BOLT"]
    assert products["BIKE"]["at_risk"]

    factory = client.get("/boms/where-used", headers=h, params={"supplier_id": plant["factory"]["id"]}).json()
    assert factory["components"] == [] and "No component" in factory["summary"]


def test_tree_explosion(client, plant):
    h, p = plant["h"], plant["p"]
    tree = client.get(f"/products/{p['BIKE']}/bom", headers=h, params={"quantity": 2}).json()

    assert [(line["level"], line["product_code"]) for line in tree["lines"]] == [
        (1, "BOLT"), (1, "FRAME"), (2, "BOLT"), (2, "TUBE"), (1, "WHEEL"),
    ]
    tube = next(line for line in tree["lines"] if line["product_code"] == "TUBE")
    assert (tube["gross_quantity"], tube["extended_quantity"], tube["path"]) == (2.5, 5, ["BIKE", "FRAME", "TUBE"])

    needs = {r["product_code"]: r for r in tree["requirements"]}
    assert needs["BOLT"]["total_quantity"] == 20 and needs["BOLT"]["levels"] == [1, 2]
    assert needs["TUBE"]["shortage"] == 0 and needs["FRAME"]["is_direct"] and not needs["TUBE"]["is_direct"]
    assert tree["buildable_units"] == 30 and tree["bottlenecks"] == ["FRAME"]

    # Lines valid on another day; a product without a BOM.
    past = client.get(f"/products/{p['BIKE']}/bom", headers=h, params={"on": "2000-01-01"}).json()
    assert past["lines"] == [] or past["has_bom"]
    leaf = client.get(f"/products/{p['TUBE']}/bom", headers=h).json()
    assert (leaf["has_bom"], leaf["lines"], leaf["buildable_units"]) == (False, [], None)


# ------------------------------------------------------------
# Import, CRUD, guards, roles
# ------------------------------------------------------------

def test_bom_import_is_atomic_with_row_errors(client, plant):
    h, p = plant["h"], plant["p"]
    client.post("/products", headers=h, json={"product_code": "KIT", "name": "Kit", "daily_demand": 1, "price": 1,
                                              "product_type": "FINISHED"})

    bad = client.post("/boms/bulk", headers=h, json={"items": [
        {"parent_code": "KIT", "component_code": "NOPE", "quantity_per": 1},                 # unknown code
        {"parent_code": "A-001", "component_code": "TUBE", "quantity_per": 1},               # RESALE parent
        {"parent_code": "FRAME", "component_code": "BIKE", "quantity_per": 1},               # cycle
        {"parent_code": "KIT", "component_code": "BOLT", "quantity_per": 1, "valid_to": _day(30)},
        {"parent_code": "KIT", "component_code": "BOLT", "quantity_per": 2, "valid_from": _day(10)},  # overlaps row 4
        {"parent_code": "KIT", "component_code": "TUBE", "quantity_per": 1, "scrap_rate": "1.5"},     # schema
    ]})
    assert bad.status_code == 422
    assert {e["field"] for e in bad.json()["errors"]} == {"Row 6: scrap_rate"}

    bad = client.post("/boms/bulk", headers=h, json={"items": bad_items()})
    assert bad.status_code == 422
    errors = " ".join(bad.json()["detail"]["errors"])
    assert "Row 1: component product 'NOPE' does not exist" in errors
    assert "Row 2: A-001 is RESALE" in errors
    assert "Row 3: This line would create a cycle" in errors
    assert "Row 5: validity overlaps row 4" in errors
    assert client.get("/boms", headers=h, params={"parent_id": next(
        x["id"] for x in client.get("/products", headers=h, params={"search": "KIT"}).json())}).json() == []

    good = client.post("/boms/bulk", headers=h, json={"items": [
        {"parent_code": "KIT", "component_code": "BOLT", "quantity_per": 3, "scrap_rate": "0.05"},
        {"parent_code": "BIKE", "component_code": "WHEEL", "quantity_per": 2.5},   # updates the existing line
    ]})
    assert good.status_code == 200, good.text
    assert good.json() == {"created": 1, "updated": 1, "errors": []}
    wheel = client.get(f"/boms/{plant['lines'][('BIKE', 'WHEEL')]['id']}", headers=h).json()
    assert wheel["quantity_per"] == Decimal("2.5")

    no_update = client.post("/boms/bulk", headers=h, json={"update_existing": False, "items": [
        {"parent_code": "BIKE", "component_code": "WHEEL", "quantity_per": 1},
    ]})
    assert no_update.status_code == 422 and "already has WHEEL" in str(no_update.json())
    assert p  # fixture used


def bad_items():
    return [
        {"parent_code": "KIT", "component_code": "NOPE", "quantity_per": 1},
        {"parent_code": "A-001", "component_code": "TUBE", "quantity_per": 1},
        {"parent_code": "FRAME", "component_code": "BIKE", "quantity_per": 1},
        {"parent_code": "KIT", "component_code": "BOLT", "quantity_per": 1, "valid_to": _day(30)},
        {"parent_code": "KIT", "component_code": "BOLT", "quantity_per": 2, "valid_from": _day(10)},
    ]


def test_line_crud_and_listing(client, plant):
    h, p, lines = plant["h"], plant["p"], plant["lines"]
    line = lines[("FRAME", "TUBE")]
    assert (line["gross_quantity"], line["scrap_rate"], line["component_code"]) == (Decimal("2.5"), Decimal("0.2"), "TUBE")

    updated = client.patch(f"/boms/{line['id']}", headers=h, json={"quantity_per": 3, "scrap_rate": 0})
    assert (updated.json()["quantity_per"], updated.json()["gross_quantity"]) == (3, 3)
    assert client.patch(f"/boms/{line['id']}", headers=h, json={"quantity_per": None}).status_code == 422
    assert _risk_rows(client, h)["TUBE"]["dependent_demand"] == 30

    listed = client.get("/boms", headers=h, params={"component_id": p["BOLT"]})
    assert listed.headers["X-Total-Count"] == "2"
    assert {r["parent_code"] for r in listed.json()} == {"BIKE", "FRAME"}

    assert client.delete(f"/boms/{line['id']}", headers=h).status_code == 204
    assert client.get(f"/boms/{line['id']}", headers=h).status_code == 404
    assert _risk_rows(client, h)["TUBE"]["dependent_demand"] == 0


def test_product_guards(client, plant):
    h, p = plant["h"], plant["p"]

    # A component in use cannot be deleted; a product with a BOM keeps a make type.
    assert client.delete(f"/products/{p['WHEEL']}", headers=h).status_code in (409,)
    retyped = client.patch(f"/products/{p['BIKE']}", headers=h, json={"product_type": "RESALE"})
    assert retyped.status_code == 409 and "has a bill of materials" in retyped.text
    bulk = client.post("/products/bulk", headers=h, json={"items": [
        {"product_code": "BIKE", "name": "Bike", "daily_demand": 10, "price": 10, "product_type": "RAW"},
    ]})
    assert bulk.status_code == 422 and "Row 1: BIKE has a bill of materials" in str(bulk.json())

    # Base unit: BOM quantities are in it, so it is locked like stock and demand.
    assert client.patch(f"/products/{p['BIKE']}", headers=h, json={"base_uom": "KG"}).status_code == 409

    # Deleting the finished product takes its own BOM with it.
    assert client.delete(f"/products/{p['BIKE']}", headers=h).status_code == 204
    assert client.get("/boms", headers=h, params={"component_id": p["WHEEL"]}).json() == []

    types = {x["product_code"]: x["product_type"] for x in client.get("/products", headers=h).json()}
    assert types["FRAME"] == "COMPONENT" and types["A-001"] == "RESALE"
    assert [x["product_code"] for x in client.get("/products", headers=h, params={"product_type": "RAW"}).json()] == [
        "TUBE", "BOLT"]


def test_viewer_reads_but_cannot_change_boms(client, plant):
    h, p = plant["h"], plant["p"]
    client.post("/users", headers=h, json={"email": "viewer@a.example.com", "password": PASSWORD, "role": "VIEWER"})
    viewer = auth_header(client.post("/auth/login", json={"email": "viewer@a.example.com", "password": PASSWORD}).json())
    line = plant["lines"][("BIKE", "WHEEL")]["id"]

    assert client.get("/boms", headers=viewer).status_code == 200
    assert client.get(f"/products/{p['BIKE']}/bom", headers=viewer).status_code == 200
    assert client.get("/boms/where-used", headers=viewer, params={"component_id": p["BOLT"]}).status_code == 200
    assert _line(client, viewer, p["BIKE"], p["TUBE"], 1).status_code == 403
    assert client.patch(f"/boms/{line}", headers=viewer, json={"quantity_per": 9}).status_code == 403
    assert client.delete(f"/boms/{line}", headers=viewer).status_code == 403
    assert client.post("/boms/bulk", headers=viewer, json={"items": []}).status_code == 403


# ------------------------------------------------------------
# Assistant
# ------------------------------------------------------------

@pytest.mark.parametrize("query, mode, needle", [
    ("Where is TUBE used?", "component", "used in 2 product(s)"),
    ("What is affected if BOLT is short?", "component", "BOLT is used in"),
    ("Bill of materials for BIKE", "tree", "FRAME"),
    ("Which products are affected by A Slow?", "supplier", "bought from A Slow"),
])
def test_assistant_bom_questions(client, plant, query, mode, needle):
    result = client.post("/multi-agent", headers=plant["h"], json={"query": query}).json()["result"]

    assert result["intent"] == "bom"
    assert result["results"]["bom"]["mode"] == mode
    assert needle in result["response"]


# ------------------------------------------------------------
# Concurrency (PostgreSQL)
# ------------------------------------------------------------

def test_concurrent_lines_cannot_create_a_cycle():
    """A -> B and B -> A at the same moment: the company lock lets exactly one through."""

    from tests.test_migrations import URL

    if not URL:
        pytest.skip("MIGRATION_TEST_DATABASE_URL not set")

    from alembic import command
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    from core.errors import ConflictError
    from database.region import deployment_region
    from tests.test_ledger_concurrency import _race
    from tests.test_migrations import _config

    engine = create_engine(URL, pool_size=5)

    with engine.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE"))
        c.execute(text("CREATE SCHEMA public"))

    command.upgrade(_config(), "head")

    with engine.begin() as c:
        company = c.execute(text(
            "INSERT INTO companies (name, is_active, created_at, region) "
            "VALUES ('Cycle Co', true, now(), :r) RETURNING id"
        ), {"r": deployment_region()}).scalar()
        a, b = (
            c.execute(text(
                "INSERT INTO products (company_id, product_code, name, inventory, daily_demand, price, base_uom, "
                "price_currency, cost_currency, product_type) "
                "VALUES (:c, :code, :code, 0, 1, 1, 'EA', 'USD', 'USD', 'COMPONENT') RETURNING id"
            ), {"c": company, "code": code}).scalar()
            for code in ("A", "B")
        )

    Session = sessionmaker(bind=engine)
    refused = []

    def add(parent, component):
        def work():
            with Session() as db:
                try:
                    bom.create_line(db, company, {"parent_product_id": parent, "component_product_id": component,
                                                  "quantity_per": 1})
                    db.commit()
                except ConflictError:
                    db.rollback()
                    refused.append((parent, component))

        return work

    try:
        # Both at the same moment: exactly one gets through.
        _race([add(a, b), add(b, a)])

        with engine.connect() as c:
            assert c.execute(text("SELECT count(*) FROM boms")).scalar() == 1
            c.execute(text("DELETE FROM boms"))
            c.commit()

        assert len(refused) == 1

        # Deterministic: the first write is still open when the second starts.
        # Without the lock the second would not see it and both would commit.
        refused.clear()
        first = Session()
        bom.create_line(first, company, {"parent_product_id": a, "component_product_id": b, "quantity_per": 1})
        second = threading.Thread(target=add(b, a))
        second.start()
        second.join(timeout=1.5)
        assert second.is_alive()  # waiting for the company lock
        first.commit()
        first.close()
        second.join(timeout=30)

        assert refused == [(b, a)]

        with engine.connect() as c:
            assert c.execute(text("SELECT count(*) FROM boms")).scalar() == 1
    finally:
        engine.dispose()
