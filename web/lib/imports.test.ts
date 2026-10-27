import { describe, expect, it } from "vitest";
import { parseCsv } from "./csv";
import { IMPORT_KINDS, buildItems, convertCell, issuesToCsv, mapColumns, parseRowIssues } from "./imports";

const kind = (id: string) => IMPORT_KINDS.find((k) => k.id === id)!;

describe("column matching", () => {
  it("matches aliases and reports ignored and missing columns", () => {
    const csv = parseCsv("SKU,Item,Demand,Unit Price,Internal Note\nP1,Widget,5,9.5,hi\n");
    const mapping = mapColumns(kind("products"), csv.headers);
    expect(mapping.matched).toMatchObject({ product_code: "SKU", name: "Item", daily_demand: "Demand", price: "Unit Price" });
    expect(mapping.ignored).toEqual(["Internal Note"]);
    expect(mapping.missingRequired).toEqual([]);

    expect(mapColumns(kind("suppliers"), ["Supplier"]).missingRequired).toEqual(["lead_time", "reliability"]);
  });

  it("uses every file header only once (price vs unit cost on offers)", () => {
    const m = mapColumns(kind("offers"), ["Product Code", "Supplier", "Unit Price"]);
    expect(m.matched.unit_cost).toBe("Unit Price");
  });
});

describe("cell conversion", () => {
  it("treats empty as not given and invalid as null", () => {
    expect(convertCell("", "decimal")).toBeUndefined();
    expect(convertCell("abc", "number")).toBeNull();
    expect(convertCell("1,234", "decimal")).toBeNull();
    expect(convertCell("12.50", "decimal")).toBe("12.50");
    expect(convertCell("maybe", "boolean")).toBeNull();
  });
  it("normalises booleans, codes and reliability percentages", () => {
    expect(convertCell("Yes", "boolean")).toBe(true);
    expect(convertCell("n", "boolean")).toBe(false);
    expect(convertCell("usd", "upper")).toBe("USD");
    expect(convertCell("95%", "reliability")).toBeCloseTo(0.95);
    expect(convertCell("0.9", "reliability")).toBeCloseTo(0.9);
  });
});

describe("buildItems", () => {
  it("builds typed items and lists problems by 1-based data row", () => {
    const csv = parseCsv("Supplier Name,Lead Time,Reliability\nAcme,14,95%\nBad,soon,0.9\n");
    const mapping = mapColumns(kind("suppliers"), csv.headers);
    const { items, problems } = buildItems(kind("suppliers"), csv, mapping);
    expect(items[0]).toEqual({ name: "Acme", lead_time: 14, reliability: 0.95 });
    expect(problems).toEqual([expect.objectContaining({ row: 2, field: "lead_time" })]);
  });
});

describe("row issues from the API", () => {
  it("parses string errors and field errors, and exports a formula-safe CSV", () => {
    const issues = parseRowIssues(["Row 3: supplier 'X' does not exist.", "something else", { field: "Row 5: name", message: "Field required" }, { field: "", message: "Row 7: bad" }]);
    expect(issues).toEqual([
      { row: 3, field: "", message: "supplier 'X' does not exist." },
      { row: null, field: "", message: "something else" },
      { row: 5, field: "name", message: "Field required" },
      { row: 7, field: "", message: "bad" },
    ]);
    const csv = issuesToCsv([{ row: 1, field: "name", message: '=HYPERLINK("x")' }]);
    expect(csv.split("\n")[1]).toContain("\'=HYPERLINK");
  });
});