import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { IntegrationType, LandedCostRow, RoiMetric, RoiMonth, TariffScenarioRow } from "@/lib/api/types";
import { NAV_ITEMS } from "@/lib/nav";
import {
  breakdownData,
  dutyRateProblem,
  filterLanded,
  flagsText,
  landedStats,
  noEffectMessage,
  normaliseCountry,
  parseDutyCsv,
  scenarioBody,
  scenarioCostData,
  scenarioMarginData,
  scenarioProblem,
  signedAmount,
  type ScenarioForm,
} from "./landed-cost";
import { defaultRange, emissionsProblem, exportPath, factorBody, factorProblem, laneBody, switchPoints, type FactorForm } from "./esg";
import { baselineText, cellText, detailColumns, labelText, metricValue, monthDelta, monthOptions, trendPoints } from "./roi";
import { createProblem, credentialsPayload, initSettingsForm, installLink, planLimitMessage, runTotals, secondsText, settingsPayload, settingsProblem, splitList } from "./integrations";

const form: ScenarioForm = { origin: "cn", hs: "8501", kind: "points", value: 25, effective: "2026-10-01", destination: "" };

describe("landed cost logic", () => {
  it("normalises country codes", () => {
    expect(normaliseCountry(" cn ")).toBe("CN");
    expect(normaliseCountry("CHN")).toBeNull();
    expect(normaliseCountry("")).toBeNull();
  });

  it("validates the scenario form", () => {
    expect(scenarioProblem(form)).toBeNull();
    expect(scenarioProblem({ ...form, origin: "" })).toMatch(/country of origin/);
    expect(scenarioProblem({ ...form, hs: "85a" })).toMatch(/HS code/);
    expect(scenarioProblem({ ...form, kind: "multiplier", value: -1 })).toMatch(/multiplier/);
    expect(scenarioProblem({ ...form, value: Number.NaN })).toMatch(/size of the change/);
    expect(scenarioProblem({ ...form, effective: "" })).toMatch(/date/);
    expect(scenarioProblem({ ...form, destination: "USA" })).toMatch(/destination/);
  });

  it("builds the request with exactly one change field", () => {
    expect(scenarioBody(form, 3)).toEqual({ origin_country: "CN", effective_from: "2026-10-01", limit: 200, increase_percent_points: 25, location_id: 3, hs_code_prefix: "8501" });
    const multiplier = scenarioBody({ ...form, kind: "multiplier", value: 1.25, hs: "", destination: "us" }, null);
    expect(multiplier.rate_multiplier).toBe(1.25);
    expect(multiplier.increase_percent_points).toBeUndefined();
    expect(multiplier.destination_country).toBe("US");
    expect(multiplier.location_id).toBeUndefined();
    expect(multiplier.hs_code_prefix).toBeUndefined();
  });

  it("explains an empty scenario", () => {
    const text = noEffectMessage({ origin_country: "CN", origin_country_name: "China", summary: { skus_considered: 12, skus_incomplete: 3 } as never });
    expect(text).toContain("none of the 12 sourced product(s) is bought from China");
    expect(text).toContain("3 lack a cost or exchange rate");
  });

  it("formats signed amounts with the API currency", () => {
    expect(signedAmount("1200", "EUR")).toBe("+1,200 EUR");
    expect(signedAmount("-35.5", "EUR", 1)).toBe("-35.5 EUR");
    expect(signedAmount(null, "EUR")).toBe("—");
  });

  const row = (over: Partial<LandedCostRow>): LandedCostRow => ({
    offer_id: 1, product_id: 1, product_code: "SKU-1", product_name: "Motor", supplier_id: 1, supplier_name: "Acme", origin_country: "CN", destination_country: "US", hs_code: "8501",
    currency: "USD", unit_cost: "10", freight: "1", insurance: "0.5", duty_rate_percent: "5", duty: "0.5", other_fees: "0", landed_cost: "12", flags: [], ...over,
  });

  it("filters and summarises landed cost rows", () => {
    const rows = [row({}), row({ offer_id: 2, product_code: "B-2", supplier_name: "Zed", landed_cost: null, flags: ["missing_fx_rate"] })];
    expect(filterLanded(rows, "zed")).toHaveLength(1);
    expect(filterLanded(rows, "  ")).toHaveLength(2);
    expect(landedStats(rows)).toEqual({ incomplete: 1, currency: "USD" });
    expect(flagsText(["missing_fx_rate", "no_hs_code"])).toBe("missing fx rate, no hs code");
    expect(flagsText([])).toBe("None");
    const data = breakdownData(rows);
    expect(data).toHaveLength(1);
    expect(data[0]).toMatchObject({ name: "SKU-1 - Acme", unit_cost: 10, duty: 0.5 });
  });

  it("builds scenario chart data and leaves out rows without a margin", () => {
    const r = (code: string, before: number | null): TariffScenarioRow => ({ product_code: code, landed_before: "1", landed_after: "2", margin_percent_before: before, margin_percent_after: before === null ? null : 5 }) as TariffScenarioRow;
    expect(scenarioCostData([r("A", 1), r("B", null)])).toEqual([{ name: "A", before: 1, after: 2 }, { name: "B", before: 1, after: 2 }]);
    expect(scenarioMarginData([r("A", 10), r("B", null)])).toEqual([{ name: "A", before: 10, after: 5 }]);
  });

  it("validates a duty rate", () => {
    const ok = { prefix: "8501", origin: "CN", destination: "US", rate: 7.5, from: "", to: "" };
    expect(dutyRateProblem(ok)).toBeNull();
    expect(dutyRateProblem({ ...ok, prefix: "8" })).toMatch(/HS/);
    expect(dutyRateProblem({ ...ok, rate: 1001 })).toMatch(/between 0 and 1000/);
    expect(dutyRateProblem({ ...ok, from: "2026-02-01", to: "2026-01-01" })).toMatch(/before/);
  });

  it("parses a duty-rate CSV with the old column aliases", () => {
    const csv = "HS Code,Origin,Import Country,Duty %,Valid From,Notes\n8501.10,cn,us,7.5%,2026-01-01,motors\n";
    const { items, problems } = parseDutyCsv(csv);
    expect(problems).toEqual([]);
    expect(items).toEqual([{ hs_code_prefix: "850110", origin_country: "CN", destination_country: "US", rate_percent: 7.5, effective_from: "2026-01-01", note: "motors" }]);
  });

  it("reports every problem of a bad CSV and missing columns", () => {
    expect(parseDutyCsv("a,b\n1,2").problems[0]).toMatch(/Columns not found/);
    const bad = parseDutyCsv("hs,origin,destination,rate,valid from\nx,CHN,US,abc,01/02/2026");
    expect(bad.problems.length).toBeGreaterThanOrEqual(4);
    expect(bad.problems.some((p) => p.includes("Row 2"))).toBe(true);
  });
});

describe("esg logic", () => {
  it("defaults to a 365 day window", () => {
    expect(defaultRange(new Date("2026-10-28T10:00:00Z"))).toEqual({ from: "2025-10-29", to: "2026-10-28" });
  });

  it("validates the filter and builds the export path", () => {
    const f = { from: "2026-01-01", to: "2026-03-31", period: "quarter" as const, detour: 1.25 };
    expect(emissionsProblem(f)).toBeNull();
    expect(emissionsProblem({ ...f, from: "2026-05-01" })).toMatch(/after the end/);
    expect(emissionsProblem({ ...f, detour: 4 })).toMatch(/detour/);
    expect(exportPath(f, "supplier")).toBe("/emissions/export.csv?from=2026-01-01&to=2026-03-31&period=quarter&detour_factor=1.25&group_by=supplier");
  });

  const base: FactorForm = { kind: "SPEND", category: "Metals", currency: "usd", year: 2022, mode: "ROAD", value: 0.5, country: "", source: "", from: "", to: "" };

  it("validates and builds emission factors for both kinds", () => {
    expect(factorProblem(base)).toBeNull();
    expect(factorProblem({ ...base, category: " " })).toMatch(/category/);
    expect(factorProblem({ ...base, currency: "US" })).toMatch(/currency/);
    expect(factorProblem({ ...base, kind: "TRANSPORT", mode: "BOAT" })).toMatch(/mode/);
    expect(factorBody(base)).toEqual({ kind: "SPEND", value: 0.5, category: "Metals", currency: "USD", factor_year: 2022 });
    expect(factorBody({ ...base, kind: "TRANSPORT", mode: "SEA", country: "cn", source: "Licensed" })).toEqual({ kind: "TRANSPORT", value: 0.5, mode: "SEA", country: "CN", source: "Licensed" });
  });

  it("builds a lane only when both ends are chosen", () => {
    expect(laneBody({ supplier: null, location: 2, mode: "ROAD", distance: 0 })).toBeNull();
    expect(laneBody({ supplier: 1, location: 2, mode: "AIR", distance: 0 })).toEqual({ supplier_id: 1, location_id: 2, mode: "AIR" });
    expect(laneBody({ supplier: 1, location: 2, mode: "AIR", distance: 120 })?.distance_km).toBe(120);
  });

  it("plots only options with both a cost and an emissions estimate", () => {
    const opts = [
      { supplier_name: "A", is_current: true, landed_cost: "5", total_kgco2e_per_unit: "2.5" },
      { supplier_name: "B", is_current: false, landed_cost: "4", total_kgco2e_per_unit: null },
    ] as never[];
    expect(switchPoints(opts)).toEqual([{ name: "A", cost: 5, kgco2e: 2.5, current: true }]);
  });
});

describe("roi logic", () => {
  const metric = (over: Partial<RoiMetric>): RoiMetric => ({ metric: "m", title: "t", value: 5, unit: "count", currency: null, label: "estimate", method: "how", available: true, note: null, ...over });

  it("formats values by unit and never invents a missing one", () => {
    expect(metricValue(metric({ value: 1234.4 }))).toBe("1,234");
    expect(metricValue(metric({ value: "5000", unit: "money", currency: "EUR" }))).toBe("EUR 5,000");
    expect(metricValue(metric({ value: 1.26, unit: "percentage_points" }))).toBe("+1.3 pts");
    expect(metricValue(metric({ value: -2, unit: "percentage_points" }))).toBe("-2.0 pts");
    expect(metricValue(metric({ value: null }))).toBe("n/a");
  });

  it("names the label and the month-on-month change in words", () => {
    expect(labelText("estimate")).toBe("Estimated");
    expect(labelText("measured")).toBe("Measured");
    expect(monthDelta("stockouts_avoided", metric({ value: 7 }), metric({ value: 4 }))).toBe("Up 3 vs previous month");
    expect(monthDelta("revenue_protected", metric({ value: 100, unit: "money", currency: "USD" }), metric({ value: 150, unit: "money", currency: "USD" }))).toBe("Down USD 50 vs previous month");
    expect(monthDelta("stockouts_avoided", metric({ value: 4 }), metric({ value: 4 }))).toBe("No change vs previous month");
    expect(monthDelta("working_capital_freed", metric({ value: 4 }), metric({ value: 1 }))).toBeNull();
    expect(monthDelta("stockouts_avoided", metric({ value: null }), metric({ value: 1 }))).toBeNull();
  });

  const months: RoiMonth[] = [
    { month: "2026-08", currency: "USD", snapshot_days: 30, metrics: { a: metric({ value: 1 }) } },
    { month: "2026-09", currency: "USD", snapshot_days: 30, metrics: { a: metric({ value: null }) } },
    { month: "2026-10", currency: "USD", snapshot_days: 3, metrics: { a: metric({ value: 3 }) } },
  ];

  it("lists months newest first and trends only months with a value", () => {
    expect(monthOptions(months)).toEqual(["2026-10", "2026-09", "2026-08"]);
    expect(trendPoints(months, "a")).toEqual([{ month: "2026-08", value: 1 }, { month: "2026-10", value: 3 }]);
  });

  it("describes the baseline and detail cells", () => {
    expect(baselineText({ as_of: "2026-01-05", source: "FIRST_IMPORT", currency: "USD", inventory_value: "1000", excess_value: "200", forecast_wmape: 0.25 })).toBe(
      "Baseline captured 2026-01-05 (first import): inventory USD 1,000, excess USD 200, forecast WMAPE 25.0%.",
    );
    expect(cellText(null)).toBe("—");
    expect(cellText({ a: 1 })).toBe('{"a":1}');
    expect(detailColumns([{ a: 1 }, { b: 2, a: 3 }])).toEqual(["a", "b"]);
  });
});

describe("integrations logic", () => {
  const kind: IntegrationType = {
    type: "csv", label: "CSV", description: "", available: true, unavailable_reason: "", supports_push: false,
    credential_fields: [{ name: "token", label: "Token", description: "", required: true, secret: true }],
    option_fields: [{ name: "folder", label: "Folder", description: "", required: true, secret: false }],
    entities: { products: [{ name: "sku", label: "SKU", description: "", required: true, secret: false }], suppliers: [] },
  };

  it("sends only typed credentials and removals", () => {
    expect(credentialsPayload({ token: "", key: "abc" }, ["old"])).toEqual({ key: "abc", old: null });
    expect(credentialsPayload({ token: "" }, [])).toEqual({});
  });

  it("builds the settings payload, defaulting to all entities and dropping empty mappings", () => {
    const form = initSettingsForm({}, kind);
    expect(form.entities).toEqual(["products", "suppliers"]);
    const payload = settingsPayload({ ...form, entities: [], interval: 60.7, locations: " A, ,B ", options: { folder: " /in ", empty: " " }, mappings: { products: { sku: "ITEM", x: " " }, suppliers: { y: "" } } }, kind);
    expect(payload).toEqual({ entities: ["products", "suppliers"], sync_interval_minutes: 60, locations: ["A", "B"], options: { folder: " /in " }, mappings: { products: { sku: "ITEM" } } });
    expect(settingsProblem({ ...form, interval: 20000 })).toMatch(/10080/);
    expect(splitList("a, b ,,c")).toEqual(["a", "b", "c"]);
  });

  it("sums run counts across entities", () => {
    expect(runTotals({ counts: { products: { created: 2, failed: 1 }, suppliers: { created: 1, updated: 4, unchanged: 9 } } })).toEqual({ created: 3, updated: 4, unchanged: 9, failed: 1 });
    expect(runTotals({ counts: null })).toEqual({ created: 0, updated: 0, unchanged: 0, failed: 0 });
    expect(secondsText(1500)).toBe("1.5 s");
    expect(secondsText(null)).toBe("—");
  });

  it("says clearly when the plan blocks integrations", () => {
    expect(planLimitMessage(new ApiError(402, "x"))).toMatch(/not part of your current plan/);
    expect(planLimitMessage(new ApiError(500, "x"))).toBeNull();
    expect(planLimitMessage(new Error("x"))).toBeNull();
  });

  it("only follows https install links", () => {
    expect(installLink({ authorize_url: "https://shop.myshopify.com/admin/oauth/authorize?x=1", expires_in: 600 })).toEqual({ url: "https://shop.myshopify.com/admin/oauth/authorize?x=1", minutes: 10 });
    expect(installLink({ authorize_url: "http://shop.example/authorize", expires_in: 600 })).toBeNull();
    expect(installLink({ authorize_url: "javascript:alert(1)", expires_in: 600 })).toBeNull();
    expect(installLink({ authorize_url: "", expires_in: 600 })).toBeNull();
  });

  it("requires a name and the required options to create", () => {
    expect(createProblem("", kind, {})).toMatch(/name/);
    expect(createProblem("Main", kind, {})).toMatch(/Folder is required/);
    expect(createProblem("Main", kind, { folder: "/in" })).toBeNull();
    expect(createProblem("Main", undefined, {})).toMatch(/connector/);
  });
});

describe("navigation", () => {
  it("lists the new pages in the agreed order", () => {
    const labels = (group: string) => NAV_ITEMS.filter((i) => i.group === group).map((i) => i.label);
    expect(labels("Analyze")).toEqual(["AI Analyst", "Landed Cost & Tariffs", "ESG & Emissions", "Executive ROI"]);
    expect(labels("Settings")).toEqual(["Data Management", "Integrations", "Administration", "Billing", "My account"]);
    for (const href of ["/landed-cost", "/esg", "/roi", "/integrations"]) expect(NAV_ITEMS.some((i) => i.href === href)).toBe(true);
  });
});
