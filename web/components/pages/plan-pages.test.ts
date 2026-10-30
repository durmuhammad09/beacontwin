import { describe, expect, it } from "vitest";
import { trendData } from "@/components/charts/accuracy-trend-chart";
import type { AccuracyTrendPoint, ScenarioCompare } from "@/lib/api/types";
import { safeFilename } from "@/lib/download";
import { bomLineBody, bottleneckText, formatPaths, isMadeType, parseUnits, requirementStatus, treeIndent, validateBomLine, type BomLineForm } from "./bill-of-materials";
import { biasLabel, coverageNote, hasAccuracy, pct } from "./forecast-accuracy";
import { actorLabel, availableActions, contactState, eventText, filterOrders, openQuantity, statusLabel, summarizeOrders, validateReceipt } from "./purchasing";
import {
  DEFAULT_FORM,
  buildScenarioBody,
  canChangeScenario,
  compareChartData,
  compareTable,
  deltaText,
  formatMetric,
  isActive,
  parseScenarioId,
  pollInterval,
  progressText,
  scenarioPath,
  scopesFor,
  toggleCompare,
} from "./scenarios";

const buyer = { canPurchase: true, canAdmin: false };
const admin = { canPurchase: true, canAdmin: true };
const viewer = { canPurchase: false, canAdmin: false };

describe("purchase order actions (mirror the backend dependencies)", () => {
  it("lets a buyer submit a draft but not approve", () => {
    expect(availableActions({ status: "DRAFT" }, buyer)).toEqual(["submit", "cancel"]);
    expect(availableActions({ status: "PENDING_APPROVAL" }, buyer)).toEqual(["cancel"]);
  });

  it("lets only admins approve or reject", () => {
    expect(availableActions({ status: "PENDING_APPROVAL" }, admin)).toEqual(["approve", "reject", "cancel"]);
  });

  it("walks the approved, sent and receiving states", () => {
    expect(availableActions({ status: "APPROVED" }, buyer)).toEqual(["send", "cancel"]);
    expect(availableActions({ status: "SENT" }, buyer)).toEqual(["receive", "cancel"]);
    expect(availableActions({ status: "CONFIRMED" }, buyer)).toEqual(["receive", "cancel"]);
    expect(availableActions({ status: "PARTIALLY_RECEIVED" }, buyer)).toEqual(["receive", "close"]);
  });

  it("offers nothing on finished orders and nothing at all to a viewer", () => {
    expect(availableActions({ status: "RECEIVED" }, admin)).toEqual([]);
    expect(availableActions({ status: "CANCELLED" }, admin)).toEqual([]);
    for (const status of ["DRAFT", "PENDING_APPROVAL", "APPROVED", "SENT", "PARTIALLY_RECEIVED"]) {
      expect(availableActions({ status, proposed_at: "2026-01-01T00:00:00Z" }, viewer)).toEqual([]);
    }
  });

  it("offers proposal handling to buyers when the supplier proposed a change", () => {
    expect(availableActions({ status: "SENT", proposed_at: "2026-01-01T00:00:00Z" }, buyer)).toContain("accept_proposal");
    expect(availableActions({ status: "SENT", proposed_at: "2026-01-01T00:00:00Z" }, buyer)).toContain("reject_proposal");
    expect(availableActions({ status: "SENT", proposed_at: null }, buyer)).not.toContain("accept_proposal");
  });
});

describe("purchase order helpers", () => {
  it("computes open quantity without going negative", () => {
    expect(openQuantity({ quantity: "100.0000", quantity_received: "40" })).toBe(60);
    expect(openQuantity({ quantity: "10", quantity_received: "12" })).toBe(0);
  });

  it("summarises and filters orders by status", () => {
    const orders = [{ status: "DRAFT" }, { status: "PENDING_APPROVAL" }, { status: "SENT" }, { status: "PARTIALLY_RECEIVED" }, { status: "APPROVED" }, { status: "RECEIVED" }];
    expect(summarizeOrders(orders)).toEqual({ drafts: 1, awaitingApproval: 1, onOrder: 3, awaitingReceipt: 2 });
    expect(filterOrders(orders, "ALL")).toHaveLength(6);
    expect(filterOrders(orders, "SENT")).toEqual([{ status: "SENT" }]);
  });

  it("words statuses, actors and events", () => {
    expect(statusLabel("PARTIALLY_RECEIVED")).toBe("Partially Received");
    expect(actorLabel({ actor_type: "SUPPLIER" })).toBe("supplier");
    expect(actorLabel({ actor_type: "USER" })).toBe("user");
    expect(eventText({ action: "submit", from_status: "DRAFT", to_status: "PENDING_APPROVAL", actor_type: "USER", note: "urgent" })).toBe("Submit: Draft to Pending Approval (user) - urgent");
    expect(eventText({ action: "create", from_status: null, to_status: "DRAFT", actor_type: "USER", note: null })).toBe("Create: New to Draft (user)");
  });

  it("classifies supplier contacts", () => {
    expect(contactState({ is_active: false, accepted_at: "2026-01-01" })).toBe("Deactivated");
    expect(contactState({ is_active: true, accepted_at: null })).toBe("Invited");
    expect(contactState({ is_active: true, accepted_at: "2026-01-01" })).toBe("Active");
  });

  it("validates a receipt against the open quantity", () => {
    expect(validateReceipt("", 10)).not.toBeNull();
    expect(validateReceipt("0", 10)).not.toBeNull();
    expect(validateReceipt("abc", 10)).not.toBeNull();
    expect(validateReceipt("11", 10)).toMatch(/At most 10/);
    expect(validateReceipt("10", 10)).toBeNull();
    expect(validateReceipt("2.5", 10)).toBeNull();
  });

  it("makes download names safe", () => {
    expect(safeFilename("purchase-order-5.pdf")).toBe("purchase-order-5.pdf");
    expect(safeFilename("../../etc/passwd")).toBe("etc-passwd");
    expect(safeFilename("")).toBe("download");
  });
});

describe("bill of materials display", () => {
  it("indents by level and joins paths", () => {
    expect(treeIndent(1)).toBe(0);
    expect(treeIndent(3)).toBe(2.5);
    expect(formatPaths([["A", "B", "C"], ["A", "C"]])).toBe("A → B → C | A → C");
    expect(formatPaths([])).toBe("");
  });

  it("states shortage and bottleneck in words", () => {
    expect(requirementStatus({ shortage: "0", is_bottleneck: false })).toBe("Covered");
    expect(requirementStatus({ shortage: "12.5", is_bottleneck: true })).toBe("Short by 12.50, bottleneck");
    expect(bottleneckText([])).toBe("—");
    expect(bottleneckText(["A", "B"])).toBe("A, B");
  });

  it("knows which products can have a bill of materials", () => {
    expect(isMadeType("FINISHED")).toBe(true);
    expect(isMadeType("COMPONENT")).toBe(true);
    expect(isMadeType("RAW")).toBe(false);
    expect(isMadeType(undefined)).toBe(false);
  });

  it("parses units", () => {
    expect(parseUnits("2.5")).toBe(2.5);
    expect(parseUnits("0")).toBeNull();
    expect(parseUnits("")).toBeNull();
    expect(parseUnits("-3")).toBeNull();
  });

  const good: BomLineForm = { parentId: 1, componentId: 2, quantity: "2", scrap: "0.05", validFrom: "2026-01-01", validTo: "2026-12-31" };
  it("validates a new line like the API", () => {
    expect(validateBomLine(good)).toBeNull();
    expect(validateBomLine({ ...good, parentId: null })).toMatch(/made/);
    expect(validateBomLine({ ...good, componentId: null })).toMatch(/component/i);
    expect(validateBomLine({ ...good, componentId: 1 })).toMatch(/itself/);
    expect(validateBomLine({ ...good, quantity: "0" })).toMatch(/above zero/);
    expect(validateBomLine({ ...good, scrap: "1" })).toMatch(/0.99/);
    expect(validateBomLine({ ...good, validTo: "2025-01-01" })).toMatch(/before/);
  });

  it("builds the request body with defaults", () => {
    expect(bomLineBody({ ...good, scrap: "", validFrom: "", validTo: "" })).toEqual({
      parent_product_id: 1,
      component_product_id: 2,
      quantity_per: "2",
      scrap_rate: "0",
      valid_from: null,
      valid_to: null,
    });
  });
});

describe("forecast accuracy display", () => {
  it("formats ratios and explains bias in words", () => {
    expect(pct(0.1234)).toBe("12.3%");
    expect(pct(null)).toBe("n/a");
    expect(biasLabel(0.001)).toBe("Balanced");
    expect(biasLabel(0.12)).toBe("Over-forecasting (12.0%)");
    expect(biasLabel(-0.2)).toBe("Under-forecasting (-20.0%)");
    expect(biasLabel(null)).toBe("n/a");
  });

  it("compares coverage with the 95% target", () => {
    expect(coverageNote(0.95)).toBe("Close to the 95% target");
    expect(coverageNote(0.6)).toBe("Ranges are too narrow");
    expect(coverageNote(1)).toBe("Ranges are wider than needed");
    expect(coverageNote(null)).toBe("No data");
  });

  it("detects an empty report and shapes the trend", () => {
    expect(hasAccuracy({ summary: null })).toBe(false);
    expect(hasAccuracy({ summary: { window_days: 30, products: 0, n_points: 0, wmape: null, mape: null, bias: null, coverage: null } })).toBe(false);
    expect(hasAccuracy({ summary: { window_days: 30, products: 2, n_points: 10, wmape: 0.2, mape: 0.2, bias: 0, coverage: 0.9 } })).toBe(true);
    const points: AccuracyTrendPoint[] = [
      { as_of: "2026-01-01", window_days: 30, products: 1, n_points: 3, wmape: 0.1234, mape: null, bias: null, coverage: null },
      { as_of: "2026-01-02", window_days: 30, products: 1, n_points: 3, wmape: null, mape: null, bias: null, coverage: null },
    ];
    expect(trendData(points)).toEqual([{ as_of: "2026-01-01", wmape: 12.3 }]);
  });
});

describe("scenario runs", () => {
  it("polls only while something is queued or running", () => {
    expect(pollInterval(undefined)).toBe(false);
    expect(pollInterval([{ status: "SUCCEEDED" }, { status: "FAILED" }])).toBe(false);
    expect(pollInterval([{ status: "SUCCEEDED" }, { status: "RUNNING" }])).toBe(3000);
    expect(pollInterval([{ status: "QUEUED" }])).toBe(3000);
    expect(isActive("CANCELLED")).toBe(false);
  });

  it("describes progress in words", () => {
    expect(progressText({ status: "QUEUED", progress: 0, processed_items: 0, total_items: 0 })).toMatch(/Queued/);
    expect(progressText({ status: "RUNNING", progress: 40.2, processed_items: 12, total_items: 30 })).toBe("Running: 40% (12 of 30 products).");
    expect(progressText({ status: "SUCCEEDED", progress: 100, processed_items: 30, total_items: 30 })).toBe("Succeeded");
  });

  it("lets the creator, admins and owners change a scenario, never a viewer", () => {
    expect(canChangeScenario({ created_by: 7 }, 7, { canWrite: true, canAdmin: false })).toBe(true);
    expect(canChangeScenario({ created_by: 8 }, 7, { canWrite: true, canAdmin: false })).toBe(false);
    expect(canChangeScenario({ created_by: 8 }, 7, { canWrite: true, canAdmin: true })).toBe(true);
    expect(canChangeScenario({ created_by: 7 }, 7, { canWrite: false, canAdmin: false })).toBe(false);
  });

  it("only accepts a plain positive id and builds a same-origin path", () => {
    expect(parseScenarioId("12")).toBe(12);
    expect(parseScenarioId("0")).toBeNull();
    expect(parseScenarioId("1;drop")).toBeNull();
    expect(parseScenarioId("https://evil.example")).toBeNull();
    expect(parseScenarioId(null)).toBeNull();
    expect(scenarioPath(12)).toBe("/scenarios?scenario=12");
    expect(scenarioPath(12).startsWith("/")).toBe(true);
    expect(scenarioPath(12).startsWith("//")).toBe(false);
  });
});

describe("scenario form", () => {
  const named = { ...DEFAULT_FORM, name: "  Port strike  " };

  it("builds a network simulation", () => {
    const built = buildScenarioBody(named);
    expect(built).toEqual({
      ok: true,
      body: {
        scope: "NETWORK",
        kind: "SIMULATION",
        name: "Port strike",
        description: null,
        parameters: { scenario: "supplier_delay", disruption_days: 7, demand_multiplier: 1, horizon_days: 30, monte_carlo_runs: 50 },
        visibility: "PRIVATE",
        run: true,
      },
    });
  });

  it("requires a name and the scope's target", () => {
    expect(buildScenarioBody(DEFAULT_FORM)).toEqual({ ok: false, error: "Give the scenario a name." });
    expect(buildScenarioBody({ ...named, scope: "PRODUCT" })).toEqual({ ok: false, error: "Choose a product." });
    expect(buildScenarioBody({ ...named, scope: "SUPPLIER" })).toEqual({ ok: false, error: "Choose a supplier." });
    const ok = buildScenarioBody({ ...named, scope: "LOCATION", locationId: 4, shared: true, runNow: false });
    expect(ok.ok && ok.body).toMatchObject({ scope: "LOCATION", location_id: 4, visibility: "COMPANY", run: false });
  });

  it("builds a disruption with its own parameters and scopes", () => {
    expect(scopesFor("DISRUPTION").map(([s]) => s)).toEqual(["SUPPLIER", "LOCATION"]);
    const built = buildScenarioBody({ ...named, kind: "DISRUPTION", scope: "SUPPLIER", supplierId: 3 });
    expect(built.ok && built.body).toMatchObject({ kind: "DISRUPTION", supplier_id: 3, parameters: { days: 14, max_products: 200, monte_carlo_runs: 50 } });
    expect(buildScenarioBody({ ...named, kind: "DISRUPTION", scope: "NETWORK" }).ok).toBe(false);
  });

  it("enforces the API's numeric limits", () => {
    expect(buildScenarioBody({ ...named, horizonDays: 3 }).ok).toBe(false);
    expect(buildScenarioBody({ ...named, multiplier: 11 }).ok).toBe(false);
    expect(buildScenarioBody({ ...named, runs: 201 }).ok).toBe(false);
    expect(buildScenarioBody({ ...named, disruptionDays: Number.NaN }).ok).toBe(false);
    expect(buildScenarioBody({ ...named, name: "x".repeat(121) }).ok).toBe(false);
  });
});

describe("scenario comparison maths", () => {
  const result: ScenarioCompare = {
    baseline_id: 1,
    base_currency: "USD",
    scenarios: [
      { id: 1, name: "Baseline", kind: "SIMULATION", scope: "NETWORK", status: "SUCCEEDED", finished_at: null, products_simulated: 5 },
      { id: 2, name: "Strike", kind: "SIMULATION", scope: "NETWORK", status: "SUCCEEDED", finished_at: null, products_simulated: 5 },
    ],
    metrics: [
      { key: "stockout_probability_avg", label: "Stockout probability (average)", unit: "ratio", lower_is_better: true, values: [0.1, 0.25], delta: [null, 0.15], delta_percent: [null, 150] },
      { key: "lost_value", label: "Lost sales (value)", unit: "money", lower_is_better: true, values: ["1000.0000", "400"], delta: [null, "-600"], delta_percent: [null, -60] },
      { key: "inventory_value_avg", label: "Inventory value (average)", unit: "money", lower_is_better: null, values: ["5000", null], delta: [null, null], delta_percent: [null, null] },
    ],
    notes: [],
  };

  it("formats values by unit", () => {
    expect(formatMetric(0.256, "ratio", "USD")).toBe("25.6%");
    expect(formatMetric("1234.5", "money", "USD")).toBe("USD 1,235");
    expect(formatMetric("1.2345", "tco2e", "USD")).toBe("1.23 tCO2e");
    expect(formatMetric(null, "money", "USD")).toBe("n/a");
  });

  it("says whether a change is better or worse, not just its sign", () => {
    expect(deltaText(150, true)).toBe(" (+150.0%, worse)");
    expect(deltaText(-60, true)).toBe(" (-60.0%, better)");
    expect(deltaText(10, null)).toBe(" (+10.0%)");
    expect(deltaText(0, true)).toBe(" (no change)");
    expect(deltaText(null, true)).toBe("");
  });

  it("builds the table against the first scenario", () => {
    const table = compareTable(result);
    expect(table.header).toEqual(["Metric", "Baseline", "Strike"]);
    expect(table.rows[0]?.cells).toEqual(["10.0%", "25.0% (+150.0%, worse)"]);
    expect(table.rows[1]?.cells).toEqual(["USD 1,000", "USD 400 (-60.0%, better)"]);
    expect(table.rows[2]?.cells).toEqual(["USD 5,000", "n/a"]);
  });

  it("scales chart values and keeps gaps", () => {
    expect(compareChartData(result, "stockout_probability_avg", 100)).toEqual([
      { name: "Baseline", value: 10 },
      { name: "Strike", value: 25 },
    ]);
    expect(compareChartData(result, "inventory_value_avg")[1]).toEqual({ name: "Strike", value: null });
  });

  it("keeps tick order and caps the selection at four", () => {
    expect(toggleCompare([], 3)).toEqual([3]);
    expect(toggleCompare([3, 5], 5)).toEqual([3]);
    expect(toggleCompare([1, 2, 3, 4], 9)).toEqual([1, 2, 3, 4]);
  });
});
