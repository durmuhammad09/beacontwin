import { describe, expect, it } from "vitest";
import { binCoverage } from "@/components/charts/coverage-histogram";
import { buildForecastData, parseSeries } from "./forecast";
import { ordersToPlace } from "./replenishment";
import { simulationData } from "./simulator";
import { safeExternalUrl } from "./billing";
import type { ReplenishmentRow, SimulationResult } from "@/lib/api/types";

describe("coverage histogram", () => {
  it("bins values and groups everything past the cap", () => {
    const bins = binCoverage([0, 1, 1.9, 2, 59, 200], 60, 2);
    expect(bins).toHaveLength(30);
    expect(bins[0]?.products).toBe(3);
    expect(bins[1]?.products).toBe(1);
    expect(bins[29]?.products).toBe(2);
    expect(bins[29]?.range).toBe("58+");
  });
});

describe("forecast data", () => {
  it("puts forecast days after the last history date and filters history by the date range", () => {
    const data = buildForecastData(
      { product_name: "P", method: "mean", history_points: 2, forecast: [{ day: 1, predicted_demand: 5, lower: 3, upper: 8 }], history: [{ date: "2026-01-01", quantity: 4 }, { date: "2026-01-02", quantity: 6 }] },
      "2026-02-01",
      (d) => d >= "2026-01-02",
    );
    expect(data).toEqual([
      { x: "2026-01-02", actual: 6 },
      { x: "2026-01-03", forecast: 5, lower: 3, band: 5 },
    ]);
  });
  it("parses pasted series", () => {
    expect(parseSeries("1, 2\n3")).toEqual([1, 2, 3]);
    expect(parseSeries("1")).toBeNull();
    expect(parseSeries("1, x")).toBeNull();
  });
});

describe("replenishment orders", () => {
  const row = (extra: Partial<ReplenishmentRow>): ReplenishmentRow => ({ product_id: 1, product_code: "P1", product_name: "P", action: "OK", recommended_order_qty: 10, estimated_order_cost: 1, available: 1, on_order: 0, daily_demand: 1, lead_time: 1, safety_stock: 1, reorder_point: 1, ...extra });
  it("lists one order per site at reorder point in the network view", () => {
    const rows = [row({ locations: [{ location_id: 1, location_code: "A", action: "REORDER_NOW", recommended_order_qty: 5, estimated_order_cost: 1 }, { location_id: 2, location_code: "B", action: "OK", recommended_order_qty: 0, estimated_order_cost: 0 }] })];
    expect(ordersToPlace(rows, false).map((o) => o.key)).toEqual(["1-1"]);
  });
  it("uses the row itself when a location is selected", () => {
    const rows = [row({ action: "REORDER_NOW", location_id: 3, location_code: "C" }), row({ product_id: 2, action: "OK", location_id: 3 })];
    expect(ordersToPlace(rows, true).map((o) => o.key)).toEqual(["1-3"]);
  });
});

describe("simulation data", () => {
  it("merges the Monte Carlo band into a stacked-area shape", () => {
    const result = { daily: [{ day: 1, demand: 1, received: 0, ordered: 0, inventory: "10", lost_sales: 0 }], bands: [{ day: 1, p10: 4, p90: 12 }] } as unknown as SimulationResult;
    expect(simulationData(result)).toEqual([{ day: 1, inventory: 10, received: 0, lost: 0, p10: 4, band: 8 }]);
  });
});

describe("safeExternalUrl", () => {
  it("only allows https links to the payment provider", () => {
    expect(safeExternalUrl("https://checkout.example.com/x")).toBe("https://checkout.example.com/x");
    expect(safeExternalUrl("javascript:alert(1)")).toBeNull();
    expect(safeExternalUrl("http://insecure.example.com")).toBeNull();
    expect(safeExternalUrl(null)).toBeNull();
  });
});