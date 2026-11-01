"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, FileUp } from "lucide-react";
import { useId, useMemo, useRef, useState } from "react";
import { DataTable, type Column } from "@/components/data-table";
import { SelectField } from "@/components/form-fields";
import { PageHeader } from "@/components/page-header";
import { ActionError, EmptyState, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { get, post } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import type { Location } from "@/lib/api/types";
import { usePermissions } from "@/lib/auth/user";
import { parseCsv, type ParsedCsv } from "@/lib/csv";
import { IMPORT_KINDS, buildItems, issuesToCsv, mapColumns, parseRowIssues, type ImportKind, type RowIssue } from "@/lib/imports";
import { formatNumber, formatPercent, num } from "@/lib/utils";
import { listSheets, parseXlsx } from "@/lib/xlsx";

const MAX_FILE_BYTES = 20 * 1024 * 1024;

/** Sheet names (lower case) that hold each import kind in the onboarding workbook or a similar file. */
const SHEET_NAMES: Record<string, string[]> = {
  suppliers: ["suppliers", "supplier"],
  products: ["products", "product", "items"],
  locations: ["locations", "location", "sites"],
  stock: ["stock levels", "stock", "inventory"],
  demand: ["demand history", "sales history", "sales", "demand"],
  offers: ["supplier offers", "offers", "supplier products"],
};

export function defaultSheet(kind: ImportKind, sheets: string[]): string {
  const wanted = [kind.label.toLowerCase(), ...(SHEET_NAMES[kind.id] ?? [])];
  for (const name of wanted) {
    const hit = sheets.find((s) => s.trim().toLowerCase() === name);
    if (hit) return hit;
  }
  return sheets[0] ?? "";
}

const isWorkbook = (file: File) => /\.xlsx$/i.test(file.name);

function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

const issueColumns: Column<RowIssue>[] = [
  { key: "row", header: "Row", align: "right", cell: (r) => (r.row ?? "\u2014"), sort: (r) => r.row },
  { key: "field", header: "Field", cell: (r) => r.field || "\u2014" },
  { key: "msg", header: "Problem", cell: (r) => r.message, className: "min-w-72" },
];

export function IssueTable({ issues, total }: { issues: RowIssue[]; total?: number }) {
  return (
    <div className="space-y-2">
      <DataTable caption="Rows with problems" columns={issueColumns} rows={issues} rowKey={(_, i) => i} pageSize={20} />
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
        <span>
          {total && total > issues.length ? `Showing the first ${issues.length} of ${total} problems.` : `${issues.length} problem(s).`} Row 1 is the first data row (the line below the header).
        </span>
        <Button variant="outline" size="sm" onClick={() => download("import-errors.csv", issuesToCsv(issues))}>
          <Download aria-hidden="true" />
          Download as CSV
        </Button>
      </div>
    </div>
  );
}

interface BulkResult {
  created: number;
  updated: number;
  errors?: string[];
}

function ImportPanel({ kind, canImport }: { kind: ImportKind; canImport: boolean }) {
  const queryClient = useQueryClient();
  const fileId = useId();
  const updateId = useId();
  const input = useRef<HTMLInputElement>(null);
  const [fileName, setFileName] = useState<string | null>(null);
  const [workbook, setWorkbook] = useState<{ file: File; sheets: string[] } | null>(null);
  const [sheet, setSheet] = useState("");
  const [csv, setCsv] = useState<ParsedCsv | null>(null);
  const [readError, setReadError] = useState<string | null>(null);
  const [update, setUpdate] = useState(true);

  const mapping = useMemo(() => (csv ? mapColumns(kind, csv.headers) : null), [csv, kind]);
  const built = useMemo(() => (csv && mapping && mapping.missingRequired.length === 0 ? buildItems(kind, csv, mapping) : null), [csv, mapping, kind]);
  const fileIssues: RowIssue[] = built ? built.problems.map((p) => ({ row: p.row, field: p.field, message: p.message })) : [];

  const run = useMutation({
    mutationFn: () => post<BulkResult>(kind.endpoint, { items: built?.items ?? [], ...(kind.updateFlag ? { [kind.updateFlag]: update } : {}) }),
    onSuccess: () => void queryClient.invalidateQueries(),
  });

  const reset = () => {
    setCsv(null);
    setWorkbook(null);
    setSheet("");
    setFileName(null);
    setReadError(null);
    run.reset();
    if (input.current) input.current.value = "";
  };

  const readSheetOf = async (file: File, name: string) => {
    try {
      const parsed = await parseXlsx(file, name);
      if (parsed.rows.length === 0) setReadError(`The sheet "${name}" has no data rows.`);
      else setCsv(parsed);
    } catch (cause) {
      setReadError(cause instanceof Error ? cause.message : "The file could not be read.");
    }
  };

  const onFile = async (file: File | undefined) => {
    run.reset();
    setReadError(null);
    setCsv(null);
    setWorkbook(null);
    setSheet("");
    if (!file) return;
    setFileName(file.name);
    if (isWorkbook(file)) {
      try {
        const sheets = await listSheets(file);
        const chosen = defaultSheet(kind, sheets);
        setWorkbook({ file, sheets });
        setSheet(chosen);
        await readSheetOf(file, chosen);
      } catch (cause) {
        setReadError(cause instanceof Error ? cause.message : "The file could not be read.");
      }
      return;
    }
    if (file.size > MAX_FILE_BYTES) {
      setReadError("The file is larger than 20 MB. Split it into smaller files.");
      return;
    }
    try {
      const parsed = parseCsv(await file.text());
      if (parsed.rows.length === 0) setReadError("The file has no data rows.");
      else setCsv(parsed);
    } catch (cause) {
      setReadError(cause instanceof Error ? cause.message : "The file could not be read.");
    }
  };

  const onSheet = async (name: string) => {
    if (!workbook) return;
    run.reset();
    setReadError(null);
    setCsv(null);
    setSheet(name);
    await readSheetOf(workbook.file, name);
  };

  const apiIssues: RowIssue[] = run.error instanceof ApiError ? parseRowIssues(run.error.errors) : [];
  const ready = !!built && fileIssues.length === 0 && canImport;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Import {kind.label.toLowerCase()}</CardTitle>
        <CardDescription>{kind.help} Imports are all-or-nothing: if any row has a problem, nothing is imported and every problem is listed.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-5">
        <div className="flex flex-wrap items-end gap-3">
          <div className="space-y-1.5">
            <Label htmlFor={fileId}>CSV or Excel file</Label>
            <Input id={fileId} ref={input} type="file" accept=".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" disabled={!canImport} onChange={(e) => void onFile(e.target.files?.[0])} className="h-auto py-1.5" />
          </div>
          <Button variant="outline" onClick={() => download(`${kind.id}-example.csv`, kind.example)}>
            <Download aria-hidden="true" />
            Example file
          </Button>
          {workbook && workbook.sheets.length > 1 && (
            <div className="min-w-48">
              <SelectField label="Sheet" value={sheet} onChange={(v) => void onSheet(v)} options={workbook.sheets.map((n) => [n, n])} hint="This workbook has several sheets: pick the one to import." />
            </div>
          )}
          {(csv || workbook) && (
            <Button variant="ghost" onClick={reset}>
              Clear
            </Button>
          )}
        </div>
        <p className="text-sm text-muted-foreground">
          Data in Excel?{" "}
          <a href="/downloads/BeaconTwin-data-template.xlsx" download className="font-medium text-primary underline-offset-4 hover:underline">
            Download the Excel template
          </a>{" "}
          (all sheets in one workbook), fill it in and import each sheet here (pick the sheet if the file has several), or send it to us to import for you. CSV files work too.
        </p>
        {!canImport && (
          <Alert variant="info">
            <AlertDescription className="mt-0">You have read-only access. Ask an owner or admin to import data.</AlertDescription>
          </Alert>
        )}

        {readError && (
          <Alert variant="destructive">
            <AlertDescription className="mt-0">{readError}</AlertDescription>
          </Alert>
        )}

        {csv && mapping && (
          <div className="space-y-4">
            <p className="text-sm" aria-live="polite">
              <strong>{fileName}</strong>: {csv.rows.length.toLocaleString("en-US")} row(s), {csv.headers.length} column(s).
            </p>
            {mapping.missingRequired.length > 0 ? (
              <Alert variant="destructive">
                <div>
                  <AlertTitle>Required columns are missing</AlertTitle>
                  <AlertDescription>
                    Add: {mapping.missingRequired.join(", ")}. Found columns: {csv.headers.join(", ")}.
                  </AlertDescription>
                </div>
              </Alert>
            ) : (
              <>
                <p className="text-sm text-muted-foreground">
                  Matched columns: {Object.entries(mapping.matched).map(([field, header]) => (header.toLowerCase() === field ? field : `${header} \u2192 ${field}`)).join(", ")}.
                  {mapping.ignored.length > 0 && ` Ignored: ${mapping.ignored.join(", ")}.`}
                </p>
                <DataTable
                  caption="Preview of the first rows"
                  rows={csv.rows.slice(0, 5)}
                  rowKey={(_, i) => i}
                  pageSize={5}
                  columns={Object.values(mapping.matched).map((header) => ({ key: header, header, cell: (r: Record<string, string>) => r[header] || "\u2014" }))}
                />
                {fileIssues.length > 0 && (
                  <Alert variant="destructive">
                    <div className="w-full">
                      <AlertTitle>Problems in the file ({fileIssues.length})</AlertTitle>
                      <div className="mt-3">
                        <IssueTable issues={fileIssues.slice(0, 200)} total={fileIssues.length} />
                      </div>
                    </div>
                  </Alert>
                )}
              </>
            )}
          </div>
        )}

        {kind.updateFlag && (
          <label htmlFor={updateId} className="flex items-center gap-2 text-sm">
            <input id={updateId} type="checkbox" className="size-4 accent-[var(--primary)]" checked={update} onChange={(e) => setUpdate(e.target.checked)} />
            Update existing records with the same key (otherwise they are refused)
          </label>
        )}

        <Button onClick={() => run.mutate()} disabled={!ready || run.isPending}>
          <FileUp aria-hidden="true" />
          {run.isPending ? "Importing..." : `Import ${built ? built.items.length.toLocaleString("en-US") : ""} ${kind.label.toLowerCase()}`}
        </Button>

        <div aria-live="polite" className="space-y-3">
          {run.data && (
            <Alert variant="success">
              <AlertDescription className="mt-0">
                Imported: {run.data.created.toLocaleString("en-US")} created, {run.data.updated.toLocaleString("en-US")} updated.
              </AlertDescription>
            </Alert>
          )}
          {run.data?.errors && run.data.errors.length > 0 && (
            <Alert variant="warning">
              <div className="w-full">
                <AlertTitle>Some rows were skipped</AlertTitle>
                <div className="mt-3">
                  <IssueTable issues={parseRowIssues(run.data.errors)} />
                </div>
              </div>
            </Alert>
          )}
          {run.error && apiIssues.length === 0 && <ActionError error={run.error} />}
          {run.error && apiIssues.length > 0 && (
            <Alert variant="destructive">
              <div className="w-full">
                <AlertTitle>{run.error instanceof ApiError ? run.error.message : "The import failed."}</AlertTitle>
                <div className="mt-3">
                  <IssueTable issues={apiIssues} />
                </div>
              </div>
            </Alert>
          )}
        </div>
      </CardContent>
    </Card>
  );
}

interface SupplierRow { id: number; name: string; location: string | null; city: string | null; country: string | null; lead_time: number; reliability: number }
interface ProductRow { id: number; product_code: string; name: string; inventory: string; daily_demand: string; price: string; price_currency: string; base_uom: string; supplier_id: number | null }

function RecordsTable<T extends { id: number }>({ queryKey, path, columns, caption, empty, searchable }: { queryKey: string; path: string; columns: Column<T>[]; caption: string; empty: string; searchable: boolean }) {
  const searchId = useId();
  const [search, setSearch] = useState("");
  const query = useQuery({
    queryKey: [queryKey, search],
    queryFn: () => get<T[]>(path, { limit: 1000, ...(search ? { search } : {}) }),
  });
  return (
    <Card>
      <CardHeader>
        <CardTitle>{caption}</CardTitle>
        <CardDescription>Up to 1,000 records are shown; use search to narrow the list.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {searchable && (
          <div className="max-w-sm space-y-1.5">
            <Label htmlFor={searchId}>Search</Label>
            <Input id={searchId} type="search" value={search} onChange={(e) => setSearch(e.target.value)} />
          </div>
        )}
        <QueryBoundary query={query}>
          {(rows) => (rows.length === 0 ? <EmptyState title={empty} description="Import a CSV or Excel file on the Import tab." /> : <DataTable caption={caption} columns={columns} rows={rows} rowKey={(r) => r.id} />)}
        </QueryBoundary>
      </CardContent>
    </Card>
  );
}

function Records() {
  return (
    <div className="space-y-6">
      <RecordsTable<SupplierRow>
        queryKey="suppliers"
        path="/suppliers"
        caption="Suppliers"
        empty="No suppliers yet"
        searchable
        columns={[
          { key: "n", header: "Supplier", cell: (r) => r.name, sort: (r) => r.name },
          { key: "l", header: "Location", cell: (r) => [r.city, r.country].filter(Boolean).join(", ") || r.location || "\u2014" },
          { key: "lt", header: "Lead time (days)", align: "right", cell: (r) => formatNumber(r.lead_time, 1), sort: (r) => r.lead_time },
          { key: "rel", header: "Reliability", align: "right", cell: (r) => formatPercent(r.reliability), sort: (r) => r.reliability },
        ]}
      />
      <RecordsTable<ProductRow>
        queryKey="products"
        path="/products"
        caption="Products"
        empty="No products yet"
        searchable
        columns={[
          { key: "c", header: "Code", cell: (r) => r.product_code, sort: (r) => r.product_code },
          { key: "n", header: "Product", cell: (r) => r.name, sort: (r) => r.name },
          { key: "i", header: "Inventory", align: "right", cell: (r) => `${formatNumber(r.inventory)} ${r.base_uom}`, sort: (r) => num(r.inventory) },
          { key: "d", header: "Daily demand", align: "right", cell: (r) => formatNumber(r.daily_demand, 1), sort: (r) => num(r.daily_demand) },
          { key: "p", header: "Price", align: "right", cell: (r) => `${formatNumber(r.price, 2)} ${r.price_currency}`, sort: (r) => num(r.price) },
        ]}
      />
      <RecordsTable<Location>
        queryKey="locations-list"
        path="/locations"
        caption="Locations"
        empty="No locations yet"
        searchable={false}
        columns={[
          { key: "c", header: "Code", cell: (r) => r.code + (r.is_default ? " (default)" : ""), sort: (r) => r.code },
          { key: "n", header: "Name", cell: (r) => r.name, sort: (r) => r.name },
          { key: "t", header: "Type", cell: (r) => r.type },
          { key: "w", header: "City", cell: (r) => [r.city, r.country].filter(Boolean).join(", ") || "\u2014" },
          { key: "a", header: "Active", cell: (r) => (r.is_active ? "Yes" : "No") },
        ]}
      />
    </div>
  );
}

export function DataManagementPage() {
  const { canAdmin } = usePermissions();
  const [kindId, setKindId] = useState(IMPORT_KINDS[0]?.id ?? "suppliers");
  const kind = IMPORT_KINDS.find((k) => k.id === kindId) ?? (IMPORT_KINDS[0] as ImportKind);

  return (
    <>
      <PageHeader title="Data management" description="Import suppliers, products, locations, stock, demand history and supplier offers from CSV or Excel files, and review what is in your workspace." />
      <Tabs defaultValue="import">
        <TabsList aria-label="Data management sections">
          <TabsTrigger value="import">Import</TabsTrigger>
          <TabsTrigger value="records">Current data</TabsTrigger>
        </TabsList>
        <TabsContent value="import" className="space-y-5">
          <fieldset>
            <legend className="mb-2 text-sm font-medium">What are you importing?</legend>
            <div className="flex flex-wrap gap-x-5 gap-y-2" role="radiogroup" aria-label="Import type">
              {IMPORT_KINDS.map((k) => (
                <label key={k.id} className="flex items-center gap-2 text-sm">
                  <input type="radio" name="import-kind" className="size-4 accent-[var(--primary)]" checked={k.id === kindId} onChange={() => setKindId(k.id)} />
                  {k.label}
                </label>
              ))}
            </div>
          </fieldset>
          <ImportPanel key={kind.id} kind={kind} canImport={canAdmin} />
        </TabsContent>
        <TabsContent value="records">
          <Records />
        </TabsContent>
      </Tabs>
    </>
  );
}