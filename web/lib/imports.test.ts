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

describe("onboarding template headers", () => {
  const template: Record<string, string[]> = {
    suppliers: ["Supplier Name", "Lead Time (days)", "On-time Delivery %", "City", "Country"],
    products: ["Product Code", "Product Name", "Selling Price", "Currency", "Unit Cost", "Average Daily Sales", "Unit", "Main Supplier", "Product Type", "Track Batches", "Shelf Life (days)", "Category"],
    locations: ["Location Code", "Location Name", "Type", "City", "Country"],
    offers: ["Product Code", "Supplier Name", "Unit Cost", "Currency", "Lead Time (days)", "Minimum Order", "Order Multiple", "Preferred", "Supplier's Code"],
    stock: ["Product Code", "Location Code", "On Hand", "Reserved", "Minimum Stock", "Batch / Lot", "Expiry Date"],
    demand: ["Date", "Product Code", "Location Code", "Quantity"],
  };
  it.each(Object.entries(template))("maps every %s header", (id, headers) => {
    const m = mapColumns(kind(id), headers);
    expect(m.missingRequired).toEqual([]);
    expect(m.ignored).toEqual([]);
    expect(Object.values(m.matched).sort()).toEqual([...headers].sort());
  });
  it("maps the template fields to the right columns", () => {
    expect(mapColumns(kind("suppliers"), template.suppliers!).matched).toMatchObject({ lead_time: "Lead Time (days)", reliability: "On-time Delivery %" });
    expect(mapColumns(kind("products"), template.products!).matched).toMatchObject({ daily_demand: "Average Daily Sales", supplier_name: "Main Supplier", track_lots: "Track Batches" });
    expect(mapColumns(kind("stock"), template.stock!).matched).toMatchObject({ lot_code: "Batch / Lot", safety_stock_override: "Minimum Stock" });
    expect(mapColumns(kind("offers"), template.offers!).matched).toMatchObject({ supplier_sku: "Supplier's Code", moq: "Minimum Order", lead_time_days: "Lead Time (days)" });
  });
  it("reads a reliability of 95 as 95%", () => {
    expect(convertCell("95", "reliability")).toBe(0.95);
    expect(convertCell("0.95", "reliability")).toBe(0.95);
    expect(convertCell("95%", "reliability")).toBe(0.95);
  });
});
