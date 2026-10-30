"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Calculator, Coins, PiggyBank, ShoppingBasket, Trash2, Upload } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { SeriesBarChart, type SeriesDatum } from "@/components/charts/series-bar-chart";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { DataTable } from "@/components/data-table";
import { NumberField, SelectField } from "@/components/form-fields";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { ActionError, EmptyState, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useFilters } from "@/hooks/use-filters";
import { del, get, post, put } from "@/lib/api/client";
import type {
  DutyRate,
  DutyRateInput,
  LandedCostRow,
  TariffScenarioRequest,
  TariffScenarioResult,
  TariffScenarioRow,
  TaxSettings,
} from "@/lib/api/types";
import { usePermissions } from "@/lib/auth/user";
import { parseCsv } from "@/lib/csv";
import { formatNumber, num } from "@/lib/utils";

// ---------------------------------------------------------------------------------------------------------------------
// Pure logic (unit-tested)
// ---------------------------------------------------------------------------------------------------------------------

/** An ISO 3166 alpha-2 code in upper case, or null when the text is not two letters. */
export function normaliseCountry(value: string): string | null {
  const v = value.trim().toUpperCase();
  return /^[A-Z]{2}$/.test(v) ? v : null;
}

export type ChangeKind = "points" | "multiplier";

export interface ScenarioForm {
  origin: string;
  hs: string;
  kind: ChangeKind;
  value: number;
  effective: string;
  destination: string;
}

export function today(): string {
  return new Date().toISOString().slice(0, 10);
}

/** Why the scenario cannot be run, or null. Mirrors the limits of POST /tariff-scenarios/simulate. */
export function scenarioProblem(f: ScenarioForm): string | null {
  if (!normaliseCountry(f.origin)) return "Enter the country of origin as a 2-letter code, for example CN.";
  if (f.destination.trim() && !normaliseCountry(f.destination)) return "The destination country must be a 2-letter code, or empty.";
  if (f.hs.trim() && !/^\d{2,10}$/.test(f.hs.trim())) return "An HS code prefix is 2 to 10 digits.";
  if (!Number.isFinite(f.value)) return "Enter the size of the change.";
  if (f.kind === "points" && (f.value < -1000 || f.value > 1000)) return "Percentage points must be between -1000 and 1000.";
  if (f.kind === "multiplier" && (f.value < 0 || f.value > 1000)) return "The multiplier must be between 0 and 1000.";
  if (!/^\d{4}-\d{2}-\d{2}$/.test(f.effective)) return "Choose the date the change takes effect.";
  return null;
}

export function scenarioBody(f: ScenarioForm, locationId: number | null): TariffScenarioRequest {
  const body: TariffScenarioRequest = {
    origin_country: normaliseCountry(f.origin) ?? f.origin,
    effective_from: f.effective,
    limit: 200,
    ...(f.kind === "points" ? { increase_percent_points: f.value } : { rate_multiplier: f.value }),
  };
  if (locationId) body.location_id = locationId;
  if (f.hs.trim()) body.hs_code_prefix = f.hs.trim();
  const destination = normaliseCountry(f.destination);
  if (destination) body.destination_country = destination;
  return body;
}

/** The sentence shown when no SKU is affected (so the user knows what to fix). */
export function noEffectMessage(result: Pick<TariffScenarioResult, "origin_country" | "origin_country_name" | "summary">): string {
  const s = result.summary;
  const place = result.origin_country_name ?? result.origin_country;
  const gap = s.skus_incomplete ? ` (${s.skus_incomplete} lack a cost or exchange rate)` : "";
  return `No SKU is affected: none of the ${s.skus_considered} sourced product(s) is bought from ${place} with a known cost${gap}. Set the country of origin on products or supplier offers in Data Management.`;
}

/** A signed amount in words and symbols, e.g. "+1,200 USD". */
export function signedAmount(value: unknown, currency: string, decimals = 0): string {
  const n = num(value as number | string | null);
  if (n === null) return "—";
  const text = formatNumber(Math.abs(n), decimals);
  return `${n > 0 ? "+" : n < 0 ? "-" : ""}${text} ${currency}`;
}

export function flagsText(flags: string[] | undefined): string {
  return flags && flags.length > 0 ? flags.map((f) => f.replace(/_/g, " ")).join(", ") : "None";
}

export function percentText(value: unknown, decimals = 1): string {
  const n = num(value as number | string | null);
  return n === null ? "—" : `${formatNumber(n, decimals)}%`;
}

/** Rows whose SKU or supplier contains the text (case-insensitive). */
export function filterLanded(rows: LandedCostRow[], needle: string): LandedCostRow[] {
  const n = needle.trim().toLowerCase();
  if (!n) return rows;
  return rows.filter((r) => r.product_code.toLowerCase().includes(n) || r.supplier_name.toLowerCase().includes(n));
}

export function landedStats(rows: LandedCostRow[]) {
  return { incomplete: rows.filter((r) => num(r.landed_cost) === null).length, currency: rows[0]?.currency ?? "" };
}

/** The top rows as chart data for the stacked landed-cost breakdown (rows with a landed cost only). */
export function breakdownData(rows: LandedCostRow[], limit = 20): SeriesDatum[] {
  return rows
    .filter((r) => num(r.landed_cost) !== null)
    .slice(0, limit)
    .map((r) => ({
      name: `${r.product_code} - ${r.supplier_name}`,
      unit_cost: num(r.unit_cost),
      freight: num(r.freight),
      insurance: num(r.insurance),
      duty: num(r.duty),
      other_fees: num(r.other_fees),
    }));
}

export function scenarioCostData(rows: TariffScenarioRow[], limit = 15): SeriesDatum[] {
  return rows.slice(0, limit).map((r) => ({ name: r.product_code, before: num(r.landed_before), after: num(r.landed_after) }));
}

export function scenarioMarginData(rows: TariffScenarioRow[], limit = 15): SeriesDatum[] {
  return rows
    .slice(0, limit)
    .filter((r) => r.margin_percent_before !== null)
    .map((r) => ({ name: r.product_code, before: r.margin_percent_before, after: r.margin_percent_after }));
}

export function dutyRateProblem(f: { prefix: string; origin: string; destination: string; rate: number; from: string; to: string }): string | null {
  if (!/^\d{2,10}$/.test(f.prefix.trim())) return "The HS code prefix is 2 to 10 digits.";
  if (!normaliseCountry(f.origin)) return "Origin must be a 2-letter country code.";
  if (!normaliseCountry(f.destination)) return "Destination must be a 2-letter country code.";
  if (!Number.isFinite(f.rate) || f.rate < 0 || f.rate > 1000) return "The duty rate must be between 0 and 1000 percent.";
  if (f.from && f.to && f.to < f.from) return "The end date is before the start date.";
  return null;
}

const RATE_COLUMNS: Record<string, string[]> = {
  hs_code_prefix: ["hs code prefix", "hs code", "hs", "hs prefix", "tariff code", "commodity code"],
  origin_country: ["origin country", "origin", "country of origin", "from"],
  destination_country: ["destination country", "destination", "import country", "to"],
  rate_percent: ["rate percent", "rate", "duty rate", "duty", "rate %", "duty %"],
  effective_from: ["effective from", "valid from", "start date", "from date"],
  effective_to: ["effective to", "valid to", "end date", "to date"],
  note: ["note", "notes", "comment", "description"],
};

function normaliseHeader(name: string): string {
  return name.trim().toLowerCase().replace(/[_\-/]+/g, " ").replace(/\s+/g, " ");
}

/** Reads a duty-rate CSV (same column names as the old dashboard). Nothing is sent unless there are no problems. */
export function parseDutyCsv(text: string): { items: DutyRateInput[]; problems: string[] } {
  let parsed: ReturnType<typeof parseCsv>;
  try {
    parsed = parseCsv(text, 5000);
  } catch (error) {
    return { items: [], problems: [error instanceof Error ? error.message : "The file could not be read."] };
  }
  const mapping: Record<string, string | undefined> = {};
  for (const [field, aliases] of Object.entries(RATE_COLUMNS)) mapping[field] = parsed.headers.find((h) => aliases.includes(normaliseHeader(h)));
  const missing = ["hs_code_prefix", "origin_country", "destination_country", "rate_percent"].filter((f) => !mapping[f]);
  if (missing.length > 0) return { items: [], problems: [`Columns not found: ${missing.join(", ")}.`] };

  const items: DutyRateInput[] = [];
  const problems: string[] = [];
  parsed.rows.forEach((row, index) => {
    const at = (field: string) => (mapping[field] ? (row[mapping[field] as string] ?? "").trim() : "");
    const line = index + 2;
    const rate = Number(at("rate_percent").replace(/[%,]/g, ""));
    const origin = normaliseCountry(at("origin_country"));
    const destination = normaliseCountry(at("destination_country"));
    const prefix = at("hs_code_prefix").replace(/[.\s]/g, "");
    if (!/^\d{2,10}$/.test(prefix)) problems.push(`Row ${line}: the HS code prefix must be 2 to 10 digits.`);
    if (!origin) problems.push(`Row ${line}: the origin must be a 2-letter country code.`);
    if (!destination) problems.push(`Row ${line}: the destination must be a 2-letter country code.`);
    if (at("rate_percent") === "" || !Number.isFinite(rate) || rate < 0 || rate > 1000) problems.push(`Row ${line}: the rate must be a number from 0 to 1000.`);
    const item: DutyRateInput = { hs_code_prefix: prefix, origin_country: origin ?? "", destination_country: destination ?? "", rate_percent: rate };
    for (const field of ["effective_from", "effective_to"] as const) {
      const value = at(field);
      if (!value) continue;
      if (/^\d{4}-\d{2}-\d{2}$/.test(value)) item[field] = value;
      else problems.push(`Row ${line}: '${field}' is not a date (use YYYY-MM-DD).`);
    }
    if (at("note")) item.note = at("note");
    items.push(item);
  });
  return { items, problems };
}

/** Pages through a list endpoint (5000 rows per request). */
async function getAll<T>(path: string, query: Record<string, string | number | null | undefined> = {}): Promise<T[]> {
  const all: T[] = [];
  for (let offset = 0; offset < 50_000; offset += 5000) {
    const page = await get<T[]>(path, { ...query, limit: 5000, offset });
    all.push(...page);
    if (page.length < 5000) break;
  }
  return all;
}

const COST_SERIES = [
  { key: "before", label: "Baseline", color: "var(--chart-1)" },
  { key: "after", label: "Scenario", color: "var(--chart-medium)" },
];
const BREAKDOWN_SERIES = [
  { key: "unit_cost", label: "Unit cost", color: "var(--chart-1)" },
  { key: "freight", label: "Freight", color: "var(--chart-3)" },
  { key: "insurance", label: "Insurance", color: "var(--chart-2)" },
  { key: "duty", label: "Duty", color: "var(--chart-high)" },
  { key: "other_fees", label: "Other fees", color: "var(--chart-medium)" },
];

// ---------------------------------------------------------------------------------------------------------------------
// Shared bits
// ---------------------------------------------------------------------------------------------------------------------

function TextField({
  label, value, onChange, hint, placeholder, maxLength, disabled, type = "text",
}: {
  label: string; value: string; onChange: (v: string) => void; hint?: string; placeholder?: string; maxLength?: number; disabled?: boolean; type?: "text" | "date";
}) {
  const id = useId();
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Input id={id} type={type} value={value} placeholder={placeholder} maxLength={maxLength} disabled={disabled} aria-describedby={hint ? `${id}-hint` : undefined} onChange={(e) => onChange(e.target.value)} />
      {hint && (
        <p id={`${id}-hint`} className="text-xs text-muted-foreground">
          {hint}
        </p>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------------------
// Tariff scenario
// ---------------------------------------------------------------------------------------------------------------------

function ScenarioTab() {
  const { filters } = useFilters();
  const [form, setForm] = useState<ScenarioForm>({ origin: "", hs: "", kind: "points", value: 25, effective: today(), destination: "" });
  const [shown, setShown] = useState(false);
  const set = <K extends keyof ScenarioForm>(key: K, value: ScenarioForm[K]) => setForm((f) => ({ ...f, [key]: value }));
  const problem = scenarioProblem(form);
  const run = useMutation({ mutationFn: () => post<TariffScenarioResult>("/tariff-scenarios/simulate", scenarioBody(form, filters.locationId)) });

  return (
    <div className="space-y-5">
      <p className="text-sm text-muted-foreground">
        What if the duty on goods from one country changes? Landed costs, margins and annual cost are recomputed per SKU, and alternative suppliers that become cheaper are suggested. Nothing is saved.
      </p>
      <Card>
        <CardContent className="p-5">
          <form
            className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3"
            onSubmit={(e) => {
              e.preventDefault();
              setShown(true);
              if (!problem) run.mutate();
            }}
          >
            <TextField label="Country of origin" value={form.origin} onChange={(v) => set("origin", v.toUpperCase())} maxLength={2} placeholder="e.g. CN" hint="2-letter ISO code." />
            <TextField label="Only HS codes starting with (optional)" value={form.hs} onChange={(v) => set("hs", v)} placeholder="e.g. 8501" />
            <SelectField
              label="Change"
              value={form.kind}
              onChange={(v) => set("kind", v === "multiplier" ? "multiplier" : "points")}
              options={[["points", "Add percentage points"], ["multiplier", "Multiply the rate"]]}
              hint="+25 points turns a 10% duty into 35% (and 0% into 25%). x1.25 turns 10% into 12.5% and leaves 0% at 0%."
            />
            <NumberField label={form.kind === "points" ? "Percentage points" : "Multiplier"} value={form.value} onChange={(v) => set("value", v)} step={form.kind === "points" ? 1 : 0.05} min={form.kind === "points" ? -1000 : 0} max={1000} />
            <TextField label="Effective from" type="date" value={form.effective} onChange={(v) => set("effective", v)} />
            <TextField label="Destination country (optional)" value={form.destination} onChange={(v) => set("destination", v.toUpperCase())} maxLength={2} hint="Empty: the receiving location or company default." />
            <div className="sm:col-span-2 xl:col-span-3">
              <Button type="submit" disabled={run.isPending}>
                <Calculator aria-hidden="true" />
                {run.isPending ? "Recomputing..." : "Run scenario"}
              </Button>
              {shown && problem && (
                <p role="alert" className="mt-2 text-sm text-destructive">
                  {problem}
                </p>
              )}
            </div>
          </form>
        </CardContent>
      </Card>
      <ActionError error={run.error} />
      <div aria-live="polite">{run.isPending && <p className="text-sm text-muted-foreground">Recomputing landed costs...</p>}</div>
      {run.data && <ScenarioResultView result={run.data} />}
    </div>
  );
}

function ScenarioResultView({ result }: { result: TariffScenarioResult }) {
  const base = result.base_currency;
  const s = result.summary;
  const switches = result.rows.filter((r) => r.switch !== null);
  return (
    <div className="space-y-5">
      {result.warnings.map((w) => (
        <Alert key={w} variant="warning">
          <AlertDescription className="mt-0">{w}</AlertDescription>
        </Alert>
      ))}
      {result.rows.length === 0 ? (
        <EmptyState title="No SKU is affected" description={noEffectMessage(result)} icon={<ShoppingBasket className="size-8" />} />
      ) : (
        <>
          <section aria-label="Scenario key figures" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <KpiCard label="SKUs affected" value={formatNumber(s.skus_affected)} hint={`of ${formatNumber(s.skus_considered)} sourced SKUs`} icon={<ShoppingBasket />} />
            <KpiCard label="Annual landed cost" value={`${formatNumber(s.annual_cost_after)} ${base}`} hint={`${signedAmount(s.annual_cost_delta, base)} vs baseline`} icon={<Coins />} />
            <KpiCard label="Annual margin" value={`${formatNumber(s.annual_margin_after)} ${base}`} hint={`${signedAmount(s.annual_margin_delta, base)} vs baseline`} icon={<PiggyBank />} />
            <KpiCard
              label="Cheaper alternatives"
              value={formatNumber(s.skus_with_cheaper_alternative)}
              hint={`SKUs with a supplier cheaper than today after the change. Annual saving if switched: ${formatNumber(s.annual_saving_if_switched)} ${base}.`}
              icon={<Calculator />}
            />
          </section>
          {result.truncated && <p className="text-sm text-muted-foreground">Showing the {result.rows.length} SKUs with the largest annual impact; the totals cover all {formatNumber(s.skus_affected)}.</p>}
          {s.skus_without_price > 0 && (
            <p className="text-sm text-muted-foreground">{s.skus_without_price} affected SKU(s) have no selling price in a convertible currency and are left out of the margin totals.</p>
          )}
          <div className="grid gap-4 lg:grid-cols-2">
            <SeriesBarChart title="Landed cost per unit: baseline vs scenario" data={scenarioCostData(result.rows)} series={COST_SERIES} unit={base} format={(v) => formatNumber(v, 2)} />
            {scenarioMarginData(result.rows).length === 0 ? (
              <EmptyState title="No selling prices" description="Margins need a selling price on the product." />
            ) : (
              <SeriesBarChart title="Margin: baseline vs scenario" data={scenarioMarginData(result.rows)} series={COST_SERIES} unit="% of price" format={(v) => `${v.toFixed(1)}%`} />
            )}
          </div>
          <section className="space-y-2">
            <h2 className="text-lg font-bold">SKU comparison</h2>
            <DataTable
              caption="SKU comparison, baseline and scenario"
              rows={result.rows}
              rowKey={(r) => r.product_id}
              columns={[
                { key: "sku", header: "SKU", cell: (r) => r.product_code, sort: (r) => r.product_code },
                { key: "name", header: "Product", cell: (r) => r.product_name },
                { key: "sup", header: "Current supplier", cell: (r) => r.supplier_name },
                { key: "org", header: "Origin", cell: (r) => r.origin_country ?? "—" },
                { key: "hs", header: "HS code", cell: (r) => r.hs_code ?? "—" },
                { key: "db", header: "Duty before", align: "right", cell: (r) => percentText(r.duty_rate_before) },
                { key: "da", header: "Duty after", align: "right", cell: (r) => percentText(r.duty_rate_after) },
                { key: "lb", header: `Landed before (${base})`, align: "right", cell: (r) => formatNumber(r.landed_before, 2), sort: (r) => num(r.landed_before) },
                { key: "la", header: `Landed after (${base})`, align: "right", cell: (r) => formatNumber(r.landed_after, 2), sort: (r) => num(r.landed_after) },
                { key: "dp", header: "Change / unit", align: "right", cell: (r) => signedAmount(r.delta_per_unit, base, 2), sort: (r) => num(r.delta_per_unit) },
                { key: "mb", header: "Margin before", align: "right", cell: (r) => percentText(r.margin_percent_before) },
                { key: "ma", header: "Margin after", align: "right", cell: (r) => percentText(r.margin_percent_after) },
                { key: "ac", header: `Annual cost change (${base})`, align: "right", cell: (r) => signedAmount(r.annual_cost_delta, base), sort: (r) => num(r.annual_cost_delta) },
                { key: "am", header: `Annual margin change (${base})`, align: "right", cell: (r) => signedAmount(r.annual_margin_delta, base), sort: (r) => num(r.annual_margin_delta) },
              ]}
            />
          </section>
          <section className="space-y-2">
            <h2 className="text-lg font-bold">Suggested supplier switches</h2>
            {switches.length === 0 ? (
              <p className="text-sm text-muted-foreground">No alternative supplier is cheaper than the current one after this change.</p>
            ) : (
              <>
                <DataTable
                  caption="Suggested supplier switches"
                  rows={switches}
                  rowKey={(r) => r.product_id}
                  columns={[
                    { key: "sku", header: "SKU", cell: (r) => r.product_code },
                    { key: "cur", header: "Current supplier", cell: (r) => r.supplier_name },
                    { key: "sug", header: "Suggested supplier", cell: (r) => r.switch?.supplier_name ?? "—" },
                    { key: "org", header: "Origin", cell: (r) => r.switch?.origin_country ?? "—" },
                    { key: "now", header: `Landed now (${base})`, align: "right", cell: (r) => formatNumber(r.landed_after, 2) },
                    { key: "new", header: `Landed suggested (${base})`, align: "right", cell: (r) => formatNumber(r.switch?.landed_after, 2) },
                    { key: "sv", header: "Saving / unit", align: "right", cell: (r) => formatNumber(r.switch?.saving_per_unit, 2) },
                    { key: "an", header: "Annual saving", align: "right", cell: (r) => formatNumber(r.switch?.annual_saving), sort: (r) => num(r.switch?.annual_saving) },
                    { key: "lt", header: "Lead time (d)", align: "right", cell: (r) => r.switch?.lead_time ?? "—" },
                    { key: "nc", header: "Only cheaper because of the change", cell: (r) => (r.switch?.newly_cheaper ? "Yes" : "No") },
                  ]}
                />
                <p className="text-xs text-muted-foreground">Check lead time, reliability and order terms before switching: only landed cost is compared here.</p>
              </>
            )}
          </section>
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------------------
// Landed cost
// ---------------------------------------------------------------------------------------------------------------------

function LandedTab() {
  const { filters } = useFilters();
  const [on, setOn] = useState(today());
  const [search, setSearch] = useState("");
  const rowsQuery = useQuery({
    queryKey: ["landed-cost", on, filters.locationId],
    queryFn: () => getAll<LandedCostRow>("/landed-cost", { on, location_id: filters.locationId }),
    enabled: /^\d{4}-\d{2}-\d{2}$/.test(on),
  });

  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">
        Landed cost per base unit = unit cost + freight + insurance + duty + other fees, in the base currency, with the exchange rate and duty rate in force on the chosen date.
      </p>
      <div className="grid gap-4 sm:grid-cols-2">
        <TextField label="As of" type="date" value={on} onChange={setOn} />
        <TextField label="Filter by SKU or supplier" value={search} onChange={setSearch} />
      </div>
      <QueryBoundary query={rowsQuery}>
        {(rows) => {
          if (rows.length === 0) {
            return <EmptyState title="No supplier offers on this date" description="Landed cost needs supplier offers that are valid on the chosen date. Add offers in Data Management." icon={<Calculator className="size-8" />} />;
          }
          const shown = filterLanded(rows, search);
          const { incomplete, currency } = landedStats(shown);
          const chart = breakdownData(shown);
          return (
            <div className="space-y-4">
              {incomplete > 0 && (
                <Alert variant="warning">
                  <AlertDescription className="mt-0">{incomplete} offer(s) have no landed cost (missing unit cost or exchange rate).</AlertDescription>
                </Alert>
              )}
              {chart.length > 0 && <SeriesBarChart title={`Landed cost breakdown per unit (${currency})`} data={chart} series={BREAKDOWN_SERIES} stacked unit={currency} format={(v) => formatNumber(v, 2)} height={380} />}
              <DataTable
                caption="Landed cost per supplier offer"
                rows={shown}
                rowKey={(r) => r.offer_id}
                emptyMessage="No offer matches the filter."
                columns={[
                  { key: "sku", header: "SKU", cell: (r) => r.product_code, sort: (r) => r.product_code },
                  { key: "name", header: "Product", cell: (r) => r.product_name },
                  { key: "sup", header: "Supplier", cell: (r) => r.supplier_name, sort: (r) => r.supplier_name },
                  { key: "org", header: "Origin", cell: (r) => r.origin_country ?? "—" },
                  { key: "dst", header: "Destination", cell: (r) => r.destination_country ?? "—" },
                  { key: "hs", header: "HS code", cell: (r) => r.hs_code ?? "—" },
                  { key: "uc", header: `Unit cost (${currency})`, align: "right", cell: (r) => formatNumber(r.unit_cost, 2), sort: (r) => num(r.unit_cost) },
                  { key: "fr", header: "Freight", align: "right", cell: (r) => formatNumber(r.freight, 2) },
                  { key: "in", header: "Insurance", align: "right", cell: (r) => formatNumber(r.insurance, 2) },
                  { key: "dr", header: "Duty %", align: "right", cell: (r) => percentText(r.duty_rate_percent) },
                  { key: "du", header: "Duty", align: "right", cell: (r) => formatNumber(r.duty, 2) },
                  { key: "of", header: "Other fees", align: "right", cell: (r) => formatNumber(r.other_fees, 2) },
                  { key: "lc", header: `Landed cost (${currency})`, align: "right", cell: (r) => formatNumber(r.landed_cost, 2), sort: (r) => num(r.landed_cost) },
                  { key: "fl", header: "Data gaps", cell: (r) => flagsText(r.flags), className: "min-w-40" },
                ]}
              />
              <p className="text-xs text-muted-foreground">Supplier selection with the rule &quot;Cheapest&quot; (Administration) compares landed cost.</p>
            </div>
          );
        }}
      </QueryBoundary>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------------------
// Duty rates
// ---------------------------------------------------------------------------------------------------------------------

function DestinationSettings({ settings }: { settings: TaxSettings }) {
  const queryClient = useQueryClient();
  const [destination, setDestination] = useState(settings.default_destination_country ?? "");
  const [basis, setBasis] = useState(settings.duty_basis === "FOB" ? "FOB" : "CIF");
  const invalid = destination.trim() !== "" && !normaliseCountry(destination);
  const save = useMutation({
    mutationFn: () => put<TaxSettings>("/settings", { default_destination_country: normaliseCountry(destination) ?? "", duty_basis: basis }),
    onSuccess: (saved) => queryClient.setQueryData(["settings", "tax"], saved),
  });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Destination country and customs value</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="grid gap-4 sm:grid-cols-2">
          <TextField label="Default destination country" value={destination} onChange={(v) => setDestination(v.toUpperCase())} maxLength={2} hint="Used when the receiving location has no country. 2-letter code, or empty for none." />
          <SelectField label="Duty is charged on" value={basis} onChange={setBasis} options={[["CIF", "CIF (unit cost + freight + insurance)"], ["FOB", "FOB (unit cost only)"]]} />
        </div>
        <Button onClick={() => save.mutate()} disabled={invalid || save.isPending}>
          {save.isPending ? "Saving..." : "Save"}
        </Button>
        {invalid && <p className="text-sm text-destructive">Use a 2-letter country code, for example US.</p>}
        <ActionError error={save.error} />
        <div aria-live="polite">{save.isSuccess && <p className="text-sm text-muted-foreground">Saved.</p>}</div>
      </CardContent>
    </Card>
  );
}

function AddRate() {
  const queryClient = useQueryClient();
  const empty = { prefix: "", origin: "", destination: "", rate: 0, from: "", to: "", note: "" };
  const [f, setF] = useState(empty);
  const [attempted, setAttempted] = useState(false);
  const set = <K extends keyof typeof empty>(key: K, value: (typeof empty)[K]) => setF((x) => ({ ...x, [key]: value }));
  const problem = dutyRateProblem(f);
  const add = useMutation({
    mutationFn: () => {
      const body: DutyRateInput = { hs_code_prefix: f.prefix.trim(), origin_country: normaliseCountry(f.origin) ?? "", destination_country: normaliseCountry(f.destination) ?? "", rate_percent: f.rate };
      if (f.from) body.effective_from = f.from;
      if (f.to) body.effective_to = f.to;
      if (f.note.trim()) body.note = f.note.trim();
      return post<DutyRate>("/duty-rates", body);
    },
    onSuccess: () => {
      setF(empty);
      setAttempted(false);
      void queryClient.invalidateQueries({ queryKey: ["duty-rates"] });
      void queryClient.invalidateQueries({ queryKey: ["landed-cost"] });
    },
  });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Add a duty rate</CardTitle>
      </CardHeader>
      <CardContent>
        <form
          className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3"
          onSubmit={(e) => {
            e.preventDefault();
            setAttempted(true);
            if (!problem) add.mutate();
          }}
        >
          <TextField label="HS code prefix" value={f.prefix} onChange={(v) => set("prefix", v)} placeholder="8501" />
          <TextField label="Origin" value={f.origin} onChange={(v) => set("origin", v.toUpperCase())} maxLength={2} placeholder="CN" />
          <TextField label="Destination" value={f.destination} onChange={(v) => set("destination", v.toUpperCase())} maxLength={2} placeholder="US" />
          <NumberField label="Duty %" value={f.rate} onChange={(v) => set("rate", v)} min={0} max={1000} step={0.5} />
          <TextField label="Effective from (optional)" type="date" value={f.from} onChange={(v) => set("from", v)} />
          <TextField label="Effective to (optional)" type="date" value={f.to} onChange={(v) => set("to", v)} />
          <div className="sm:col-span-2 xl:col-span-3">
            <TextField label="Note (optional)" value={f.note} onChange={(v) => set("note", v)} />
          </div>
          <div className="sm:col-span-2 xl:col-span-3">
            <Button type="submit" disabled={add.isPending}>
              {add.isPending ? "Adding..." : "Add duty rate"}
            </Button>
            {attempted && problem && (
              <p role="alert" className="mt-2 text-sm text-destructive">
                {problem}
              </p>
            )}
          </div>
        </form>
        <div className="mt-3 space-y-2" aria-live="polite">
          <ActionError error={add.error} />
          {add.isSuccess && <p className="text-sm text-muted-foreground">Added.</p>}
        </div>
      </CardContent>
    </Card>
  );
}

function ImportRates() {
  const queryClient = useQueryClient();
  const fileId = useId();
  const [parsed, setParsed] = useState<{ items: DutyRateInput[]; problems: string[] } | null>(null);
  const [readError, setReadError] = useState<string | null>(null);
  const send = useMutation({
    mutationFn: (items: DutyRateInput[]) => post<{ created: number; updated: number }>("/duty-rates/bulk", { items }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["duty-rates"] });
      void queryClient.invalidateQueries({ queryKey: ["landed-cost"] });
    },
  });
  const onFile = async (file: File | undefined) => {
    send.reset();
    setReadError(null);
    setParsed(null);
    if (!file) return;
    if (file.size > 5_000_000) return setReadError("The file is larger than 5 MB.");
    try {
      setParsed(parseDutyCsv(await file.text()));
    } catch {
      setReadError("The file could not be read.");
    }
  };
  return (
    <Card>
      <CardHeader>
        <CardTitle>Import from CSV</CardTitle>
        <CardDescription>
          Columns: HS Code Prefix, Origin Country, Destination Country (2-letter ISO), Rate Percent, and optionally Effective From, Effective To (YYYY-MM-DD), Note. Rows with the same prefix, origin, destination and start date are updated. Periods for the same prefix, origin and destination must not overlap. Nothing is saved unless every row is valid. Excel files: save them as CSV first.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="space-y-1.5">
          <Label htmlFor={fileId}>CSV file</Label>
          <Input id={fileId} type="file" accept=".csv,text/csv" className="h-auto py-2" onChange={(e) => void onFile(e.target.files?.[0])} />
        </div>
        <div aria-live="polite" className="space-y-2">
          {readError && <p className="text-sm text-destructive">{readError}</p>}
          {parsed && <p className="text-sm text-muted-foreground">{parsed.items.length.toLocaleString("en-US")} row(s) read</p>}
          {parsed && parsed.problems.length > 0 && (
            <Alert variant="destructive">
              <div>
                <AlertDescription className="mt-0">{parsed.problems.length} problem(s). Fix the file and choose it again.</AlertDescription>
                <ul className="mt-2 list-disc pl-5">
                  {parsed.problems.slice(0, 20).map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                </ul>
              </div>
            </Alert>
          )}
          <ActionError error={send.error} />
          {send.data && (
            <p className="text-sm">
              Imported: {send.data.created.toLocaleString("en-US")} created, {send.data.updated.toLocaleString("en-US")} updated.
            </p>
          )}
        </div>
        {parsed && parsed.problems.length === 0 && parsed.items.length > 0 && (
          <Button onClick={() => send.mutate(parsed.items)} disabled={send.isPending}>
            <Upload aria-hidden="true" />
            {send.isPending ? "Importing..." : "Import duty rates"}
          </Button>
        )}
      </CardContent>
    </Card>
  );
}

function RatesTab() {
  const { canAdmin } = usePermissions();
  const queryClient = useQueryClient();
  const settings = useQuery({ queryKey: ["settings", "tax"], queryFn: () => get<TaxSettings>("/settings") });
  const rates = useQuery({ queryKey: ["duty-rates"], queryFn: () => getAll<DutyRate>("/duty-rates") });
  const [toDelete, setToDelete] = useState<DutyRate | null>(null);
  const remove = useMutation({
    mutationFn: (id: number) => del<void>(`/duty-rates/${id}`),
    onSuccess: () => {
      setToDelete(null);
      void queryClient.invalidateQueries({ queryKey: ["duty-rates"] });
      void queryClient.invalidateQueries({ queryKey: ["landed-cost"] });
    },
  });
  const columns = useMemo(
    () => [
      { key: "hs", header: "HS prefix", cell: (r: DutyRate) => r.hs_code_prefix, sort: (r: DutyRate) => r.hs_code_prefix },
      { key: "org", header: "Origin", cell: (r: DutyRate) => r.origin_country, sort: (r: DutyRate) => r.origin_country },
      { key: "dst", header: "Destination", cell: (r: DutyRate) => r.destination_country, sort: (r: DutyRate) => r.destination_country },
      { key: "rate", header: "Duty %", align: "right" as const, cell: (r: DutyRate) => percentText(r.rate_percent, 2), sort: (r: DutyRate) => num(r.rate_percent) },
      { key: "from", header: "From", cell: (r: DutyRate) => r.effective_from ?? "Always" },
      { key: "to", header: "To", cell: (r: DutyRate) => r.effective_to ?? "No end" },
      { key: "note", header: "Note", cell: (r: DutyRate) => r.note ?? "—" },
      ...(canAdmin
        ? [
            {
              key: "act",
              header: "Actions",
              cell: (r: DutyRate) => (
                <Button variant="ghost" size="sm" aria-label={`Delete duty rate ${r.hs_code_prefix} ${r.origin_country} to ${r.destination_country}`} onClick={() => setToDelete(r)}>
                  <Trash2 aria-hidden="true" />
                  Delete
                </Button>
              ),
            },
          ]
        : []),
    ],
    [canAdmin],
  );

  return (
    <div className="space-y-5">
      <p className="text-sm text-muted-foreground">
        Duty you pay, in percent of the customs value. The longest matching HS code prefix wins; a rate applies for its dates. <strong>No rates are built in: enter the rates that apply to you.</strong>
      </p>
      <QueryBoundary query={settings} skeleton={<p className="text-sm text-muted-foreground">Loading settings...</p>}>
        {(s) =>
          canAdmin ? (
            <DestinationSettings key={`${s.default_destination_country}-${s.duty_basis}`} settings={s} />
          ) : (
            <p className="text-sm text-muted-foreground">
              Destination country: {s.default_destination_country || "not set"} · duty basis: {s.duty_basis}. Only an owner or admin can change these.
            </p>
          )
        }
      </QueryBoundary>
      <QueryBoundary query={rates}>
        {(list) =>
          list.length === 0 ? (
            <EmptyState title="No duty rates yet" description={canAdmin ? "Add a rate below or import a CSV file." : "An owner or admin can add duty rates or import them from a file."} icon={<Calculator className="size-8" />} />
          ) : (
            <DataTable caption="Duty rates" rows={list} rowKey={(r) => r.id} columns={columns} />
          )
        }
      </QueryBoundary>
      <ActionError error={remove.error} />
      {canAdmin && (
        <>
          <AddRate />
          <ImportRates />
        </>
      )}
      <ConfirmDialog
        open={toDelete !== null}
        onOpenChange={(open) => !open && setToDelete(null)}
        title="Delete this duty rate?"
        description={toDelete ? `${toDelete.hs_code_prefix} from ${toDelete.origin_country} to ${toDelete.destination_country} at ${percentText(toDelete.rate_percent, 2)}. Landed costs will be recomputed without it.` : ""}
        confirmLabel="Delete rate"
        pending={remove.isPending}
        onConfirm={() => toDelete && remove.mutate(toDelete.id)}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------------------------------------------------

export function LandedCostPage() {
  return (
    <>
      <PageHeader title="Landed Cost & Tariffs" description="What goods really cost once freight, insurance, duty and fees are added, and what a change in tariffs would do." />
      <Tabs defaultValue="scenario">
        <TabsList>
          <TabsTrigger value="scenario">Tariff scenario</TabsTrigger>
          <TabsTrigger value="landed">Landed cost</TabsTrigger>
          <TabsTrigger value="rates">Duty rates</TabsTrigger>
        </TabsList>
        <TabsContent value="scenario">
          <ScenarioTab />
        </TabsContent>
        <TabsContent value="landed">
          <LandedTab />
        </TabsContent>
        <TabsContent value="rates">
          <RatesTab />
        </TabsContent>
      </Tabs>
    </>
  );
}
