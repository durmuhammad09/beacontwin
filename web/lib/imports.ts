// CSV import definitions: which columns each bulk endpoint takes, how file headers are matched (same aliases as the
// Streamlit Data Management page), and how a CSV row becomes an API item. The API validates everything again and
// reports row-level errors; nothing here is trusted by the server.
import type { ParsedCsv } from "./csv";

export type ColumnType = "string" | "number" | "integer" | "boolean" | "decimal" | "reliability" | "upper";

export interface ImportColumn {
  field: string;
  type: ColumnType;
  required?: boolean;
  aliases: string[];
}

export interface ImportKind {
  id: string;
  label: string;
  endpoint: string;
  help: string;
  /** Request option that lets existing rows be updated. */
  updateFlag?: string;
  columns: ImportColumn[];
  /** Example CSV for download. */
  example: string;
}

const PRODUCT_CODE = ["product code", "sku", "code", "item code", "item number", "part number"];
const LOCATION_CODE = ["location code", "location", "site", "site code", "warehouse", "store"];

export const IMPORT_KINDS: ImportKind[] = [
  {
    id: "suppliers",
    label: "Suppliers",
    endpoint: "/suppliers/bulk",
    updateFlag: "update_existing",
    help: "Supplier Name, Lead Time (days), Reliability (0-1 or %), optionally Location, City, Country. Existing suppliers with the same name are updated.",
    columns: [
      { field: "name", type: "string", required: true, aliases: ["name", "supplier name", "supplier", "vendor", "vendor name"] },
      { field: "lead_time", type: "number", required: true, aliases: ["lead time", "lead time days", "delivery time", "delivery days", "leadtime", "lead time (days)"] },
      { field: "reliability", type: "reliability", required: true, aliases: ["reliability", "reliability score", "on time rate", "otif", "supplier reliability", "on time delivery %", "on time delivery"] },
      { field: "location", type: "string", aliases: ["location", "supplier location"] },
      { field: "city", type: "string", aliases: ["city", "town"] },
      { field: "country", type: "string", aliases: ["country", "country code"] },
    ],
    example: "Supplier Name,Lead Time,Reliability,Location\nAcme Components,14,0.95,Shenzhen\n",
  },
  {
    id: "products",
    label: "Products",
    endpoint: "/products/bulk",
    updateFlag: "update_existing",
    help: "Product Code, Product Name, Daily Demand, Price, optionally Inventory, Supplier Name, Unit, Currency, Unit Cost, Cost Currency, Country of Origin, HS Code, Category, Weight. Existing products with the same code are updated; optional columns not in the file keep their values.",
    columns: [
      { field: "product_code", type: "string", required: true, aliases: PRODUCT_CODE },
      { field: "name", type: "string", required: true, aliases: ["product name", "product", "name", "item", "item name", "description"] },
      { field: "daily_demand", type: "decimal", required: true, aliases: ["daily demand", "demand", "avg daily demand", "average daily demand", "daily usage", "average daily sales", "daily sales"] },
      { field: "price", type: "decimal", required: true, aliases: ["price", "unit price", "selling price", "sales price", "list price"] },
      { field: "inventory", type: "decimal", aliases: ["inventory", "stock", "on hand", "quantity", "stock level", "qty on hand"] },
      { field: "supplier_name", type: "string", aliases: ["supplier name", "supplier", "vendor", "vendor name", "main supplier"] },
      { field: "supplier_id", type: "integer", aliases: ["supplier id", "vendor id"] },
      { field: "base_uom", type: "upper", aliases: ["base uom", "uom", "unit", "unit of measure", "base unit"] },
      { field: "price_currency", type: "upper", aliases: ["price currency", "currency", "sales currency"] },
      { field: "unit_cost", type: "decimal", aliases: ["unit cost", "cost", "standard cost", "cost price"] },
      { field: "cost_currency", type: "upper", aliases: ["cost currency", "purchase currency"] },
      { field: "track_lots", type: "boolean", aliases: ["track lots", "lot tracked", "lot tracking", "batch tracked", "track batches"] },
      { field: "shelf_life_days", type: "integer", aliases: ["shelf life", "shelf life days", "shelf life (days)"] },
      { field: "product_type", type: "upper", aliases: ["product type", "type", "item type", "make or buy"] },
      { field: "country_of_origin", type: "upper", aliases: ["country of origin", "origin country", "origin", "coo", "made in"] },
      { field: "hs_code", type: "string", aliases: ["hs code", "hs", "hts", "hts code", "tariff code", "commodity code"] },
      { field: "category", type: "string", aliases: ["category", "product category", "spend category", "commodity group", "material group"] },
      { field: "weight_kg", type: "decimal", aliases: ["weight kg", "weight", "unit weight", "weight per unit", "weight (kg)", "net weight"] },
    ],
    example: "Product Code,Product Name,Daily Demand,Price,Inventory,Supplier Name\nP001,Widget,25,9.90,400,Acme Components\n",
  },
  {
    id: "locations",
    label: "Locations",
    endpoint: "/locations/bulk",
    updateFlag: "update_existing",
    help: "Code, Name, optionally Type (WAREHOUSE / DC / STORE / FACTORY), Country (2-letter ISO), City, Latitude, Longitude, Timezone. Existing codes are updated.",
    columns: [
      { field: "code", type: "string", required: true, aliases: ["code", "location code", "site code", "warehouse code", "store code"] },
      { field: "name", type: "string", required: true, aliases: ["name", "location name", "site name", "warehouse", "store", "location"] },
      { field: "type", type: "upper", aliases: ["type", "location type", "site type"] },
      { field: "country", type: "upper", aliases: ["country", "country code"] },
      { field: "city", type: "string", aliases: ["city", "town"] },
      { field: "latitude", type: "number", aliases: ["latitude", "lat"] },
      { field: "longitude", type: "number", aliases: ["longitude", "lon", "lng", "long"] },
      { field: "timezone", type: "string", aliases: ["timezone", "time zone", "tz"] },
    ],
    example: "Code,Name,Type,Country,City\nTOR,Toronto DC,DC,CA,Toronto\n",
  },
  {
    id: "stock",
    label: "Stock levels",
    endpoint: "/inventory-levels/bulk",
    help: "A stock count: Product Code, Location Code, On Hand, optionally Reserved, Safety Stock (override), Lot, Expiry. One row per product per location; every change is recorded in the inventory ledger as a COUNT (reason CORRECTION).",
    columns: [
      { field: "product_code", type: "string", required: true, aliases: PRODUCT_CODE },
      { field: "location_code", type: "string", required: true, aliases: LOCATION_CODE },
      { field: "on_hand", type: "decimal", required: true, aliases: ["on hand", "stock", "inventory", "quantity", "qty on hand", "qty"] },
      { field: "reserved", type: "decimal", aliases: ["reserved", "allocated", "committed"] },
      { field: "safety_stock_override", type: "decimal", aliases: ["safety stock", "safety stock override", "min stock", "minimum stock"] },
      { field: "lot_code", type: "string", aliases: ["lot", "lot code", "lot number", "batch", "batch code", "batch number", "batch / lot", "batch lot"] },
      { field: "expiry_date", type: "string", aliases: ["expiry", "expiry date", "expires", "expiration date", "best before", "use by"] },
    ],
    example: "Product Code,Location Code,On Hand,Reserved\nP001,TOR,400,20\n",
  },
  {
    id: "demand",
    label: "Demand history",
    endpoint: "/demand-history/bulk",
    help: "One row per product per location per day: Product Code, Date (YYYY-MM-DD), Quantity, optionally Location Code (default location otherwise). Existing values for the same day and location are replaced and each product's daily demand is recalculated from its last 28 days.",
    columns: [
      { field: "product_code", type: "string", required: true, aliases: PRODUCT_CODE },
      { field: "date", type: "string", required: true, aliases: ["date", "day", "order date", "sales date"] },
      { field: "quantity", type: "decimal", required: true, aliases: ["quantity", "qty", "demand", "units", "units sold", "sales"] },
      { field: "location_code", type: "string", aliases: LOCATION_CODE },
    ],
    example: "Product Code,Date,Quantity,Location Code\nP001,2026-09-01,24,TOR\n",
  },
  {
    id: "offers",
    label: "Supplier offers",
    endpoint: "/supplier-products/bulk",
    updateFlag: "update_existing",
    help: "Who sells what: Product Code, Supplier Name, optionally Supplier SKU, Purchase Unit, Pack Size, Unit Cost, Currency, Lead Time, MOQ, Order Multiple, Preferred (yes/no), Valid From, Valid To, Freight, Insurance, Other Fees. An offer is matched by product, supplier and Valid From.",
    columns: [
      { field: "product_code", type: "string", required: true, aliases: [...PRODUCT_CODE, "our sku"] },
      { field: "supplier_name", type: "string", required: true, aliases: ["supplier name", "supplier", "vendor", "vendor name"] },
      { field: "supplier_sku", type: "string", aliases: ["supplier sku", "vendor sku", "supplier part number", "vendor part number", "mpn", "supplier's code", "supplier code", "vendor code"] },
      { field: "purchase_uom", type: "upper", aliases: ["purchase uom", "purchase unit", "order unit"] },
      { field: "uom_factor", type: "decimal", aliases: ["uom factor", "conversion factor", "conversion", "units per pack", "pack size", "case size", "case pack"] },
      { field: "unit_cost", type: "decimal", aliases: ["unit cost", "cost", "purchase price", "buy price", "unit price", "price"] },
      { field: "currency", type: "upper", aliases: ["currency", "ccy", "currency code"] },
      { field: "lead_time_days", type: "number", aliases: ["lead time", "lead time days", "delivery days", "leadtime", "lead time (days)"] },
      { field: "moq", type: "decimal", aliases: ["moq", "minimum order", "minimum order quantity", "min order qty", "min qty"] },
      { field: "order_multiple", type: "decimal", aliases: ["order multiple", "multiple", "lot size"] },
      { field: "is_preferred", type: "boolean", aliases: ["preferred", "is preferred", "preferred supplier", "primary"] },
      { field: "valid_from", type: "string", aliases: ["valid from", "start date", "from", "effective from"] },
      { field: "valid_to", type: "string", aliases: ["valid to", "end date", "to", "valid until"] },
      { field: "freight_per_unit", type: "decimal", aliases: ["freight", "freight per unit", "freight cost", "shipping", "shipping cost"] },
      { field: "insurance_percent", type: "decimal", aliases: ["insurance", "insurance %", "insurance percent", "insurance rate"] },
      { field: "other_fees_per_unit", type: "decimal", aliases: ["other fees", "other fees per unit", "fees", "handling", "handling fees", "other costs"] },
      { field: "country_of_origin", type: "upper", aliases: ["country of origin", "origin country", "origin", "coo", "made in"] },
      { field: "hs_code", type: "string", aliases: ["hs code", "hs", "hts", "hts code", "tariff code", "commodity code"] },
    ],
    example: "Product Code,Supplier Name,Unit Cost,Currency,Lead Time,Preferred\nP001,Acme Components,4.20,USD,14,yes\n",
  },
];

export function canon(header: string): string {
  return header.toLowerCase().replace(/[^a-z0-9%()]+/g, " ").trim();
}

export interface Mapping {
  /** field -> file header */
  matched: Record<string, string>;
  missingRequired: string[];
  /** File headers that matched no field (ignored). */
  ignored: string[];
}

export function mapColumns(kind: ImportKind, headers: string[]): Mapping {
  const matched: Record<string, string> = {};
  const used = new Set<string>();

  for (const column of kind.columns) {
    // The field's own name wins, then aliases in order; each file header is used once.
    const wanted = [canon(column.field), ...column.aliases.map(canon)];
    const header = wanted.map((w) => headers.find((h) => !used.has(h) && canon(h) === w)).find(Boolean);
    if (header) {
      matched[column.field] = header;
      used.add(header);
    }
  }

  return {
    matched,
    missingRequired: kind.columns.filter((c) => c.required && !matched[c.field]).map((c) => c.field),
    ignored: headers.filter((h) => !used.has(h) && h !== ""),
  };
}

const TRUE = new Set(["1", "true", "yes", "y", "t", "x"]);
const FALSE = new Set(["0", "false", "no", "n", "f"]);

export function convertCell(raw: string, type: ColumnType): string | number | boolean | undefined | null {
  const value = raw.trim();
  if (value === "") return undefined; // empty = not given (the API keeps current values / uses its defaults)
  switch (type) {
    case "string":
      return value;
    case "upper":
      return value.toUpperCase();
    case "boolean": {
      const v = value.toLowerCase();
      if (TRUE.has(v)) return true;
      if (FALSE.has(v)) return false;
      return null; // invalid: reported by the caller
    }
    case "integer": {
      const n = Number(value);
      return Number.isInteger(n) ? n : null;
    }
    case "number": {
      const n = Number(value.replace(/,/g, ""));
      return Number.isFinite(n) ? n : null;
    }
    case "reliability": {
      const n = Number(value.replace(/%$/, "").replace(/,/g, ""));
      if (!Number.isFinite(n)) return null;
      return n > 1 && n <= 100 ? n / 100 : n;
    }
    case "decimal": {
      // Sent as an exact decimal string; a thousands separator would be ambiguous, so it is refused.
      return /^-?\d+(\.\d+)?$/.test(value) ? value : null;
    }
  }
}

export interface BuildResult {
  items: Record<string, unknown>[];
  /** Problems found in the file itself (1-based data row numbers, as the API counts them). */
  problems: Array<{ row: number; field: string; message: string }>;
}

export function buildItems(kind: ImportKind, csv: ParsedCsv, mapping: Mapping): BuildResult {
  const items: Record<string, unknown>[] = [];
  const problems: BuildResult["problems"] = [];

  csv.rows.forEach((source, index) => {
    const item: Record<string, unknown> = {};
    for (const column of kind.columns) {
      const header = mapping.matched[column.field];
      if (!header) continue;
      const converted = convertCell(source[header] ?? "", column.type);
      if (converted === null) {
        problems.push({ row: index + 1, field: column.field, message: `"${(source[header] ?? "").slice(0, 40)}" is not a valid ${column.type === "decimal" ? "number" : column.type}.` });
      } else if (converted !== undefined) {
        item[column.field] = converted;
      }
    }
    items.push(item);
  });

  return { items, problems };
}

export interface RowIssue {
  row: number | null;
  field: string;
  message: string;
}

/** Turns the API's errors ("Row 3: message" strings, or {field: "Row 3: name", message}) into table rows. */
export function parseRowIssues(errors: Array<string | { field?: string; message?: string }>): RowIssue[] {
  return errors.map((entry) => {
    if (typeof entry === "string") {
      const m = /^Row\s+(\d+)\s*[:\-]\s*(.*)$/is.exec(entry.trim());
      return m ? { row: Number(m[1]), field: "", message: m[2] ?? "" } : { row: null, field: "", message: entry };
    }
    const field = entry.field ?? "";
    if (!field && entry.message) return parseRowIssues([entry.message])[0] as RowIssue;
    const m = /^Row\s+(\d+)(?::\s*(.*))?$/i.exec(field);
    return m ? { row: Number(m[1]), field: m[2] ?? "", message: entry.message ?? "" } : { row: null, field, message: entry.message ?? "" };
  });
}

export function issuesToCsv(issues: RowIssue[]): string {
  const esc = (raw: string) => {
    const v = /^[=+\-@\t\r]/.test(raw) ? `'${raw}` : raw; // never let a spreadsheet read a message as a formula
    return /[",\n]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v;
  };
  return ["row,field,message", ...issues.map((i) => [i.row ?? "", esc(i.field), esc(i.message)].join(","))].join("\n") + "\n";
}