// Reads an Excel workbook (.xlsx) in the browser into the same shape parseCsv returns, so the import screens treat
// both alike. Nothing is uploaded: the file is parsed here and only the mapped rows are sent to the bulk endpoints.
import readXlsxFile, { readSheet } from "read-excel-file/browser";
import type { ParsedCsv } from "./csv";

export const MAX_XLSX_BYTES = 10 * 1024 * 1024;
const MAX_ROWS = 50_000;

/** The grey hint under the headers of docs/onboarding/BeaconTwin-data-template.xlsx (core/import_workbook.py). */
const TEMPLATE_HINTS = new Set(
  [
    "Required. Short code, e.g. KHI-WH",
    "Required. e.g. Karachi Warehouse",
    "WAREHOUSE, DC, STORE or FACTORY",
    "e.g. Karachi",
    "2 letters, e.g. PK",
    "Required. e.g. Karachi Components",
    "Required. Days from order to delivery",
    "Required. e.g. 95 (or 0.95)",
    "2 letters, e.g. PK, CN, AE",
    "Required. Your item code / SKU",
    "Required",
    "Required. Per unit",
    "e.g. PKR (blank: your base currency)",
    "Your cost per unit (optional)",
    "Units a day. Blank: 0, or worked out from Sales History",
    "e.g. EA (piece), KG, BOX, CASE, DOZEN (blank: EA)",
    "Exactly as on the Suppliers sheet",
    "RESALE, FINISHED, COMPONENT or RAW",
    "yes for batch / expiry tracking",
    "For batch-tracked products",
    "e.g. Beverages, Tablets, Yarn",
    "Required. As on the Products sheet",
    "Required. As on the Suppliers sheet",
    "Price per unit from this supplier",
    "e.g. PKR, USD, CNY",
    "If different from the supplier's usual",
    "MOQ in units",
    "e.g. 12 when sold in dozens",
    "yes for your usual supplier",
    "The supplier's own item code",
    "Required. As on the Locations sheet",
    "Required. Units in stock now",
    "Promised to customers, not yet shipped",
    "Leave blank to let BeaconTwin calculate it",
    "Batch-tracked products: one row per batch",
    "Batch-tracked products: YYYY-MM-DD",
    "Required. One row per product, location and day",
    "Blank: your main location",
    "Required. Units sold that day",
  ].map((h) => h.toLowerCase()),
);

type Cell = string | number | boolean | Date | null | undefined;

function pad(n: number, width = 2): string {
  return String(n).padStart(width, "0");
}

/** A cell as the text the CSV path expects. */
export function cellToString(value: Cell): string {
  if (value === null || value === undefined) return "";
  if (value instanceof Date) {
    if (Number.isNaN(value.getTime())) return "";
    return `${pad(value.getUTCFullYear(), 4)}-${pad(value.getUTCMonth() + 1)}-${pad(value.getUTCDate())}`;
  }
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return "";
    // 15 significant digits removes float noise (0.1 + 0.2 -> 0.3); never exponent notation.
    const rounded = Number(value.toPrecision(15));
    const text = String(rounded);
    return /e/i.test(text) ? rounded.toLocaleString("en-US", { useGrouping: false, maximumFractionDigits: 20 }) : text;
  }
  return String(value).trim();
}

function assertSize(file: Blob) {
  if (file.size > MAX_XLSX_BYTES) throw new Error("The Excel file is larger than 10 MB. Split it into smaller files.");
}

async function bytes(file: Blob): Promise<ArrayBuffer> {
  if (typeof file.arrayBuffer === "function") return file.arrayBuffer();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as ArrayBuffer);
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(file);
  });
}

function unreadable(cause: unknown): Error {
  const detail = cause instanceof Error && cause.message ? ` (${cause.message})` : "";
  return new Error(`The file could not be read as an Excel workbook${detail}. Save it as .xlsx and try again.`);
}

/** The sheet names of a workbook, in order. */
export async function listSheets(file: File | Blob): Promise<string[]> {
  assertSize(file);
  try {
    const sheets = await readXlsxFile(await bytes(file));
    return sheets.map((s) => s.sheet);
  } catch (cause) {
    throw unreadable(cause);
  }
}

/** One sheet (the first unless a name is given) as headers plus rows of text. */
export async function parseXlsx(file: File | Blob, sheet?: string): Promise<ParsedCsv> {
  assertSize(file);
  let data: Cell[][];
  try {
    data = (await readSheet(await bytes(file), sheet ?? 1)) as Cell[][];
  } catch (cause) {
    throw unreadable(cause);
  }

  const table = data.map((row) => row.map(cellToString)).filter((row) => row.some((v) => v !== ""));
  const [head, ...body] = table;
  if (!head) return { headers: [], rows: [] };
  const headers = head.map((h) => h.trim());

  // The onboarding template has a grey hint row under the headers: never data.
  const first = body[0]?.find((v) => v !== "");
  if (first !== undefined && TEMPLATE_HINTS.has(first.toLowerCase())) body.shift();

  if (body.length > MAX_ROWS) throw new Error(`The file has more than ${MAX_ROWS.toLocaleString("en-US")} rows.`);

  const rows = body.map((cells) => {
    const row: Record<string, string> = {};
    headers.forEach((h, idx) => {
      row[h] = (cells[idx] ?? "").trim();
    });
    return row;
  });
  return { headers, rows };
}
