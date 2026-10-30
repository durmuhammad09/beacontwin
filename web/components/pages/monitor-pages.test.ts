import { describe, expect, it } from "vitest";
import type { components } from "@/lib/api/schema";
import type { DisruptionResult, ExpiryLotRow, ExternalEvent, NetworkEdge, NetworkNode, SignalSettings, SupplierRiskRow } from "@/lib/api/types";
import { actionableIds, alertCounts, parseRecipients, ruleBody, ruleFormFrom } from "./alerts";
import { balancesText, expiryChartData } from "./expiry-risk";
import { edgePeaks, edgeText, edgeWidth, filterNodes, impactedProducts, labelAttrs, layoutNetwork, MAP_HEIGHT, MAP_WIDTH, nodeRadius, placeLabels, riskGlyph, shortName } from "./network";
import { eventDate, parseFeeds, scoreExplanations, settingsBody, settingsFormFrom, sortEvents, touchesText } from "./signals";

type AlertRow = components["schemas"]["AlertOut"];

const alert = (id: number, status: AlertRow["status"], severity: AlertRow["severity"] = "WARNING"): AlertRow => ({
  id, status, severity, message: `m${id}`, created_at: "2026-01-01T00:00:00Z", last_seen_at: "2026-01-01T00:00:00Z", rule_id: 1, type: "X",
});

describe("alerts", () => {
  it("acknowledges only open alerts and resolves everything not yet resolved", () => {
    const rows = [alert(1, "OPEN"), alert(2, "ACKNOWLEDGED"), alert(3, "RESOLVED"), alert(4, "OPEN")];
    const selected = new Set([1, 2, 3]);
    expect(actionableIds(rows, selected, "acknowledge")).toEqual([1]);
    expect(actionableIds(rows, selected, "resolve")).toEqual([1, 2]);
  });

  it("counts by severity", () => {
    const counts = alertCounts([alert(1, "OPEN", "CRITICAL"), alert(2, "ACKNOWLEDGED", "INFO"), alert(3, "OPEN", "WARNING")]);
    expect(counts).toEqual({ total: 3, critical: 1, warning: 1, info: 1, open: 2 });
  });

  it("parses recipients", () => {
    expect(parseRecipients("a@x.com, b@x.com;\n c@x.com ,,")).toEqual(["a@x.com", "b@x.com", "c@x.com"]);
  });

  it("builds a create body with type, threshold and email recipients", () => {
    const form = { ...ruleFormFrom(null), channel: "EMAIL" as const, recipients: "a@x.com, b@x.com", digest: true };
    expect(ruleBody(form, "create")).toEqual({
      name: "Stockout within N days", threshold: 7, channel: "EMAIL", recipients: ["a@x.com", "b@x.com"], digest: true, type: "STOCKOUT_WITHIN_DAYS",
    });
  });

  it("sends no threshold for rules without one, keeps a stored webhook when none is typed, and adds is_active on edit", () => {
    const form = { ...ruleFormFrom(null), type: "BELOW_REORDER_POINT" as const, name: " Reorder ", channel: "SLACK" as const, isActive: false };
    expect(ruleBody(form, "edit")).toEqual({ name: "Reorder", threshold: null, channel: "SLACK", digest: false, is_active: false });
    expect(ruleBody({ ...form, webhookUrl: "https://hooks.example.com/x" }, "edit")).toMatchObject({ webhook_url: "https://hooks.example.com/x" });
    expect(ruleBody({ ...form, channel: "NONE" }, "edit")).not.toHaveProperty("digest");
  });
});

const lot = (over: Partial<ExpiryLotRow>): ExpiryLotRow => ({
  product_id: 1, product_code: "P1", product_name: "Milk", location_id: 1, location_code: "WH", lot_id: 1, lot_code: "L1",
  expiry_date: "2026-03-01", days_to_expiry: 5, status: "AT_RISK", on_hand: "10", expected_use: "4", at_risk_quantity: "6", at_risk_value: "12", daily_demand: "1", ...over,
});

describe("expiry risk", () => {
  it("sums at-risk units per expiry date, split by status, sorted by date", () => {
    const data = expiryChartData([
      lot({ lot_id: 1, expiry_date: "2026-03-05" }),
      lot({ lot_id: 2, expiry_date: "2026-02-01", status: "EXPIRED", at_risk_quantity: "3" }),
      lot({ lot_id: 3, expiry_date: "2026-03-05", at_risk_quantity: "4.5" }),
    ]);
    expect(data).toEqual([
      { date: "2026-02-01", expired: 3, atRisk: 0 },
      { date: "2026-03-05", expired: 0, atRisk: 10.5 },
    ]);
  });

  it("formats lot balances per location", () => {
    expect(balancesText({ balances: [{ location_code: "A", location_id: 1, on_hand: "1200" }, { location_code: "B", location_id: 2, on_hand: "5" }] })).toBe("A 1,200, B 5");
  });
});

const node = (over: Partial<NetworkNode>): NetworkNode => ({
  id: "supplier:1", type: "supplier", ref_id: 1, name: "Acme", code: null, kind: "SUPPLIER", latitude: null, longitude: null, has_coordinates: false,
  city: null, country: null, is_active: true, risk: "LOW", risk_score: 10, risk_reason: "ok", metrics: {}, ...over,
});

describe("network layout", () => {
  it("projects nodes inside the viewbox, north up and east right", () => {
    const nodes = [
      node({ id: "supplier:1", latitude: 50, longitude: 0, has_coordinates: true }),
      node({ id: "location:1", type: "location", latitude: 40, longitude: 10, has_coordinates: true }),
    ];
    const layout = layoutNetwork(nodes);
    const a = layout.points.get("supplier:1");
    const b = layout.points.get("location:1");
    expect(layout.mode).toBe("geo");
    expect(a && b).toBeTruthy();
    if (!a || !b) return;
    expect(a.y).toBeLessThan(b.y); // higher latitude is higher on the page
    expect(a.x).toBeLessThan(b.x); // larger longitude is further right
    for (const p of [a, b]) {
      expect(p.x).toBeGreaterThanOrEqual(0);
      expect(p.x).toBeLessThanOrEqual(MAP_WIDTH);
      expect(p.y).toBeGreaterThanOrEqual(0);
      expect(p.y).toBeLessThanOrEqual(MAP_HEIGHT);
    }
    expect(layout.project?.(45, 5)).toBeTruthy();
    expect(layout.pxPerKm).toBeGreaterThan(0);
  });

  it("centres a single placed node and leaves unplaced nodes out", () => {
    const layout = layoutNetwork([node({ latitude: 10, longitude: 20, has_coordinates: true }), node({ id: "location:2", type: "location", ref_id: 2 })]);
    expect(layout.points.get("supplier:1")).toEqual({ x: MAP_WIDTH / 2, y: MAP_HEIGHT / 2 });
    expect(layout.points.has("location:2")).toBe(false);
  });

  it("falls back to suppliers left and locations right when no node has coordinates", () => {
    const layout = layoutNetwork([node({}), node({ id: "supplier:2", ref_id: 2 }), node({ id: "location:1", type: "location", ref_id: 1 })]);
    expect(layout.mode).toBe("layered");
    expect(layout.project).toBeNull();
    const s1 = layout.points.get("supplier:1");
    const s2 = layout.points.get("supplier:2");
    const l1 = layout.points.get("location:1");
    expect(s1 && s2 && l1).toBeTruthy();
    if (!s1 || !s2 || !l1) return;
    expect(s1.x).toBeLessThan(l1.x);
    expect(s1.x).toBe(s2.x);
    expect(s1.y).not.toBe(s2.y);
  });

  it("scales edge widths by the square root of the volume within a kind", () => {
    const lane = (id: string, quantity: string): NetworkEdge => ({ id, kind: "lane", source: "a", target: "b", orders: 1, quantity });
    const edges = [lane("1", "100"), lane("2", "25"), lane("3", "0"), { id: "p", kind: "potential", source: "a", target: "b" } as NetworkEdge];
    const peaks = edgePeaks(edges);
    expect(edgeWidth(edges[0] as NetworkEdge, peaks)).toBe(7);
    expect(edgeWidth(edges[1] as NetworkEdge, peaks)).toBe(4.25);
    expect(edgeWidth(edges[2] as NetworkEdge, peaks)).toBe(1.5);
    expect(edgeWidth(edges[3] as NetworkEdge, peaks)).toBe(1.5);
  });

  it("describes edges", () => {
    expect(edgeText({ id: "1", kind: "lane", source: "a", target: "b", orders: 3, quantity: "1200", on_time_pct: 90, lead_time_actual_days: 6, lead_time_promised_days: 5 })).toBe(
      "3 orders, 1,200 units, on time 90%, lead time 6 d (promised 5 d)",
    );
    expect(edgeText({ id: "2", kind: "potential", source: "a", target: "b", products: 2, lead_time_days: 4 })).toBe("Possible lane: 2 products on offer, lead time 4 d");
  });

  it("sizes nodes by open orders (capped), labels risk with a letter, and filters and sorts the table", () => {
    expect(nodeRadius(node({ metrics: { open_orders: 100 } }))).toBe(21);
    expect(nodeRadius(node({}))).toBe(9);
    expect(riskGlyph("critical")).toBe("C");
    expect(riskGlyph(null)).toBe("?");
    const nodes = [node({ id: "a", name: "Zeta", risk: "LOW" }), node({ id: "b", name: "Alpha", risk: "HIGH", city: "Lyon" }), node({ id: "c", name: "Depot", type: "location", risk: "LOW" })];
    expect(filterNodes(nodes, "", "all").map((n) => n.id)).toEqual(["b", "c", "a"]);
    expect(filterNodes(nodes, "lyon", "all").map((n) => n.id)).toEqual(["b"]);
    expect(filterNodes(nodes, "", "location").map((n) => n.id)).toEqual(["c"]);
  });

  it("keeps only impacted products of a disruption", () => {
    const result = { products: [{ product_id: 1, impacted: true }, { product_id: 2, impacted: false }] } as unknown as DisruptionResult;
    expect(impactedProducts(result).map((p) => p.product_id)).toEqual([1]);
  });
});

const event = (over: Partial<ExternalEvent>): ExternalEvent => ({
  id: 1, provider: "nws", scope: "GLOBAL", type: "WEATHER", severity: "INFO", title: "Storm", starts_at: "2026-02-01T10:00:00Z", ends_at: null, source_url: null, active: true, matches: [], ...over,
});

describe("external signals", () => {
  it("lists the nodes an event touches with rounded distances", () => {
    expect(touchesText(event({ matches: [{ match_kind: "RADIUS", distance_km: 119.6, supplier_id: 1, location_id: null, node_name: "Acme" }, { match_kind: "NAME", distance_km: null, supplier_id: null, location_id: 2, node_name: null }] }))).toBe(
      "Acme (120 km), Unknown node",
    );
  });

  it("sorts the most severe first, then the newest", () => {
    const sorted = sortEvents([event({ id: 1, severity: "INFO" }), event({ id: 2, severity: "CRITICAL", starts_at: "2026-01-01T00:00:00Z" }), event({ id: 3, severity: "CRITICAL", starts_at: "2026-03-01T00:00:00Z" })]);
    expect(sorted.map((e) => e.id)).toEqual([3, 2, 1]);
    expect(eventDate("2026-02-01T10:00:00Z")).toBe("2026-02-01");
    expect(eventDate(null)).toBe("—");
  });

  it("parses news feeds and builds the settings body", () => {
    expect(parseFeeds("https://a.example/rss\n\n  https://b.example/atom \r\nhttps://a.example/rss")).toEqual(["https://a.example/rss", "https://b.example/atom"]);
    const settings: SignalSettings = {
      enabled: true, external_risk_weight: 0.25, weather_radius_km: 50, disaster_radius_km: 150, news_feeds: ["https://a.example/rss"], alert_min_severity: "WARNING",
      server_enabled: true, server_providers: [], attribution: [], min_name_length: 4, max_news_feeds: 5,
    };
    const form = { ...settingsFormFrom(settings), weight: 0.5, feeds: "https://x.example/rss\n" };
    expect(settingsBody(form)).toEqual({
      external_risk_weight: 0.5, weather_radius_km: 50, disaster_radius_km: 150, alert_min_severity: "WARNING", enabled: true, news_feeds: ["https://x.example/rss"],
    });
  });

  it("keeps suppliers with an explanation, highest score first", () => {
    const row = (name: string, score: number, explanation: string | null): SupplierRiskRow => ({
      supplier_name: name, location: null, lead_time: 1, reliability: 1, products_supplied: 1, risk: "HIGH", risk_score: score, reason: null, explanation,
    });
    expect(scoreExplanations([row("A", 10, "x"), row("B", 50, null), row("C", 40, "y")]).map((r) => r.supplier_name)).toEqual(["C", "A"]);
  });
});

describe("network map labels", () => {
  it("keeps names of nearby nodes apart", () => {
    const sides = placeLabels([
      { id: "a", x: 100, y: 100, r: 10, text: "Main warehouse" },
      { id: "b", x: 104, y: 118, r: 10, text: "Toronto DC" },
      { id: "c", x: 600, y: 300, r: 10, text: "Frankfurt DC" },
    ]);
    // Below "a" would cover node "b", so "a" goes above; "b" and the far-away "c" keep the default.
    expect(Object.fromEntries(sides)).toEqual({ a: "above", b: "below", c: "below" });
  });

  it("positions the text for each side and shortens long names", () => {
    expect(labelAttrs("below", { x: 10, y: 20 }, 9)).toEqual({ x: 10, y: 43, textAnchor: "middle" });
    expect(labelAttrs("above", { x: 10, y: 20 }, 9)).toEqual({ x: 10, y: 5, textAnchor: "middle" });
    expect(labelAttrs("right", { x: 10, y: 20 }, 9)).toEqual({ x: 23, y: 24, textAnchor: "start" });
    expect(shortName("A very long supplier name indeed")).toBe("A very long supplier …");
  });
});