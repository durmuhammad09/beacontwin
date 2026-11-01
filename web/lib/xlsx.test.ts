import writeXlsxFile from "write-excel-file/browser";
import { describe, expect, it } from "vitest";
import { buildItems, IMPORT_KINDS, mapColumns } from "./imports";
import { cellToString, listSheets, MAX_XLSX_BYTES, parseXlsx } from "./xlsx";

type Row = Array<string | number | boolean | Date | null | { value: unknown; format?: string; type?: unknown }>;

async function workbook(sheets: Array<{ sheet: string; data: Row[] }>): Promise<File> {
  const dated = sheets.map((s) => ({ ...s, data: s.data.map((row) => row.map((c) => (c instanceof Date ? { value: c, format: "yyyy-mm-dd" } : c))) }));
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const blob = await writeXlsxFile(dated as any).toBlob();
  return new File([blob], "test.xlsx");
}

const day = (y: number, m: number, d: number) => new Date(Date.UTC(y, m - 1, d));

describe("cellToString", () => {
  it("removes float noise and exponent notation", () => {
    expect(cellToString(0.1 + 0.2)).toBe("0.3");
    expect(cellToString(1e21)).toBe("1000000000000000000000");
    expect(cellToString(0.0000001)).toBe("0.0000001");
    expect(cellToString(25)).toBe("25");
    expect(cellToString(-4.5)).toBe("-4.5");
  });
  it("converts dates, booleans and empties", () => {
    expect(cellToString(day(2026, 9, 1))).toBe("2026-09-01");
    expect(cellToString(true)).toBe("yes");
    expect(cellToString(false)).toBe("no");
    expect(cellToString(null)).toBe("");
    expect(cellToString("  x ")).toBe("x");
  });
});

describe("parseXlsx", () => {
  it("reads headers and rows as text, trims headers, skips empty rows", async () => {
    const file = await workbook([
      {
        sheet: "Products",
        data: [
          [" Product Code ", "Price", "Track Batches", "Added"],
          ["P1", 9.9, true, day(2026, 9, 1)],
          [null, null, null, null],
          ["P2", 0.1 + 0.2, false, null],
        ],
      },
    ]);
    const parsed = await parseXlsx(file);
    expect(parsed.headers).toEqual(["Product Code", "Price", "Track Batches", "Added"]);
    expect(parsed.rows).toEqual([
      { "Product Code": "P1", Price: "9.9", "Track Batches": "yes", Added: "2026-09-01" },
      { "Product Code": "P2", Price: "0.3", "Track Batches": "no", Added: "" },
    ]);
  });

  it("lists sheets and reads the first unless one is named", async () => {
    const file = await workbook([
      { sheet: "Instructions", data: [["Read me"], ["hello"]] },
      { sheet: "Suppliers", data: [["Supplier Name"], ["Acme"]] },
    ]);
    expect(await listSheets(file)).toEqual(["Instructions", "Suppliers"]);
    expect((await parseXlsx(file)).headers).toEqual(["Read me"]);
    expect((await parseXlsx(file, "Suppliers")).rows).toEqual([{ "Supplier Name": "Acme" }]);
  });

  it("drops the grey hint row of the onboarding template and maps its headers", async () => {
    const file = await workbook([
      {
        sheet: "Suppliers",
        data: [
          ["Supplier Name", "Lead Time (days)", "On-time Delivery %", "City", "Country"],
          ["Required. e.g. Karachi Components", "Required. Days from order to delivery", "Required. e.g. 95 (or 0.95)", "e.g. Karachi", "2 letters, e.g. PK, CN, AE"],
          ["Karachi Components", 4, 97, "Karachi", "PK"],
        ],
      },
      {
        sheet: "Stock",
        data: [
          ["Product Code", "Location Code", "On Hand", "Minimum Stock", "Batch / Lot", "Expiry Date"],
          ["Required", "Required. As on the Locations sheet", "Required. Units in stock now", "Leave blank to let BeaconTwin calculate it", "Batch-tracked products: one row per batch", "Batch-tracked products: YYYY-MM-DD"],
          ["SKU-2", "KHI-WH", 300, null, "B2611", day(2027, 6, 30)],
        ],
      },
    ]);

    const suppliers = await parseXlsx(file, "Suppliers");
    expect(suppliers.rows).toHaveLength(1);
    const kind = IMPORT_KINDS.find((k) => k.id === "suppliers")!;
    const mapping = mapColumns(kind, suppliers.headers);
    expect(mapping.missingRequired).toEqual([]);
    expect(buildItems(kind, suppliers, mapping).items).toEqual([{ name: "Karachi Components", lead_time: 4, reliability: 0.97, city: "Karachi", country: "PK" }]);

    const stock = await parseXlsx(file, "Stock");
    expect(stock.rows).toHaveLength(1);
    const stockKind = IMPORT_KINDS.find((k) => k.id === "stock")!;
    const built = buildItems(stockKind, stock, mapColumns(stockKind, stock.headers));
    expect(built.problems).toEqual([]);
    expect(built.items).toEqual([{ product_code: "SKU-2", location_code: "KHI-WH", on_hand: "300", lot_code: "B2611", expiry_date: "2027-06-30" }]);
  });

  it("keeps a second row that is real data", async () => {
    const file = await workbook([{ sheet: "S", data: [["Supplier Name", "City"], ["Acme", "Lahore"]] }]);
    expect((await parseXlsx(file)).rows).toHaveLength(1);
  });

  it("refuses files over 10 MB and files that are not workbooks", async () => {
    const big = new File([new Uint8Array(MAX_XLSX_BYTES + 1)], "big.xlsx");
    await expect(parseXlsx(big)).rejects.toThrow(/larger than 10 MB/);
    await expect(listSheets(big)).rejects.toThrow(/larger than 10 MB/);
    await expect(parseXlsx(new File(["not a zip"], "x.xlsx"))).rejects.toThrow(/could not be read/);
  });
});
