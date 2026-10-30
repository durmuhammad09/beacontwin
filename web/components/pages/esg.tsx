"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Factory, Leaf, Route, Trash2, Truck } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { CostEmissionsScatter, type CostEmissionPoint } from "@/components/charts/cost-emissions-scatter";
import { SeriesBarChart, type SeriesDatum } from "@/components/charts/series-bar-chart";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { DataTable } from "@/components/data-table";
import { NumberField, SelectField } from "@/components/form-fields";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { ProductPicker, useProducts } from "@/components/product-picker";
import { ActionError, EmptyState, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { del, get, getBlob, post } from "@/lib/api/client";
import type { EmissionEstimate, EmissionFactor, EmissionFactorInput, EmissionRow, Location, SupplierLane, SupplierLaneInput, SwitchOption, SwitchOptions } from "@/lib/api/types";
import { usePermissions } from "@/lib/auth/user";
import { saveBlob } from "@/lib/download";
import { formatNumber, num, titleCase } from "@/lib/utils";

// ---------------------------------------------------------------------------------------------------------------------
// Pure logic (unit-tested)
// ---------------------------------------------------------------------------------------------------------------------

export const MODES = ["ROAD", "RAIL", "SEA", "AIR"] as const;
export const PERIODS = ["month", "quarter", "year"] as const;
export type Period = (typeof PERIODS)[number];

export const METHOD_LINE =
  "Estimate, not an audited figure. Method: purchased goods are spend-based (EEIO-style: spend x the emission factor of the product category, using the factors you entered); inbound transport is distance-based (tonnes x km x the factor of the lane's mode; distance = the lane's distance, else great-circle distance x a detour factor). Orders without the needed data are left out and listed under data gaps.";

function isoDay(date: Date): string {
  return date.toISOString().slice(0, 10);
}

/** The default reporting window: the last 365 days. */
export function defaultRange(now = new Date()): { from: string; to: string } {
  const start = new Date(now);
  start.setUTCDate(start.getUTCDate() - 364);
  return { from: isoDay(start), to: isoDay(now) };
}

export interface EmissionsFilter {
  from: string;
  to: string;
  period: Period;
  detour: number;
}

export function emissionsProblem(f: EmissionsFilter): string | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(f.from) || !/^\d{4}-\d{2}-\d{2}$/.test(f.to)) return "Choose both dates.";
  if (f.from > f.to) return "The start date is after the end date.";
  if (!Number.isFinite(f.detour) || f.detour < 1 || f.detour > 3) return "The detour factor must be between 1 and 3.";
  return null;
}

export function emissionsQuery(f: EmissionsFilter, groupBy: "supplier" | "product" | "month", limit?: number) {
  return { from: f.from, to: f.to, period: f.period, detour_factor: f.detour, group_by: groupBy, ...(limit ? { limit } : {}) };
}

/** The export URL path (through the proxy; the session cookie authenticates it). */
export function exportPath(f: EmissionsFilter, groupBy: "supplier" | "product" | "month"): string {
  const q = new URLSearchParams({ from: f.from, to: f.to, period: f.period, detour_factor: String(f.detour), group_by: groupBy });
  return `/emissions/export.csv?${q}`;
}

export function tonnes(value: unknown, decimals = 2): string {
  const n = num(value as number | string | null);
  return n === null ? "—" : formatNumber(n, decimals);
}

export function coverageText(value: unknown): string {
  const n = num(value as number | string | null);
  return n === null ? "—" : `${n.toFixed(0)}%`;
}

export function flagsText(flags: string[] | undefined): string {
  return flags && flags.length > 0 ? flags.map((f) => f.replace(/_/g, " ")).join(", ") : "None";
}

/** Stacked chart data (goods + transport) for the biggest emitters. */
export function emitterData(rows: EmissionRow[], limit = 15): SeriesDatum[] {
  return rows.slice(0, limit).map((r) => ({ name: r.name, goods: num(r.spend_based_tco2e), transport: num(r.transport_tco2e) }));
}

export function trendData(rows: EmissionRow[]): SeriesDatum[] {
  return rows.map((r) => ({ name: r.key, goods: num(r.spend_based_tco2e), transport: num(r.transport_tco2e) }));
}

export function switchPoints(options: SwitchOption[]): CostEmissionPoint[] {
  const points: CostEmissionPoint[] = [];
  for (const o of options) {
    const cost = num(o.landed_cost);
    const kgco2e = num(o.total_kgco2e_per_unit);
    if (cost !== null && kgco2e !== null) points.push({ name: o.supplier_name, cost, kgco2e, current: o.is_current });
  }
  return points;
}

export interface FactorForm {
  kind: "SPEND" | "TRANSPORT";
  category: string;
  currency: string;
  year: number;
  mode: string;
  value: number;
  country: string;
  source: string;
  from: string;
  to: string;
}

export function factorProblem(f: FactorForm): string | null {
  if (!Number.isFinite(f.value) || f.value < 0) return "Enter the factor value (0 or more).";
  if (f.kind === "SPEND") {
    if (!f.category.trim()) return "Enter the product category the factor applies to.";
    if (!/^[A-Za-z]{3}$/.test(f.currency.trim())) return "The currency must be a 3-letter code, for example USD.";
    if (f.year && (f.year < 1900 || f.year > 2100)) return "The factor year must be between 1900 and 2100.";
  } else if (!(MODES as readonly string[]).includes(f.mode)) {
    return "Choose a transport mode.";
  }
  if (f.country.trim() && !/^[A-Za-z]{2}$/.test(f.country.trim())) return "The country must be a 2-letter code, or empty for any.";
  if (f.from && f.to && f.to < f.from) return "The end date is before the start date.";
  return null;
}

export function factorBody(f: FactorForm): EmissionFactorInput {
  const body: EmissionFactorInput = { kind: f.kind, value: f.value };
  if (f.kind === "SPEND") {
    body.category = f.category.trim();
    body.currency = f.currency.trim().toUpperCase();
    if (f.year) body.factor_year = Math.trunc(f.year);
  } else body.mode = f.mode;
  if (f.country.trim()) body.country = f.country.trim().toUpperCase();
  if (f.source.trim()) body.source = f.source.trim();
  if (f.from) body.valid_from = f.from;
  if (f.to) body.valid_to = f.to;
  return body;
}

export function laneBody(f: { supplier: number | null; location: number | null; mode: string; distance: number }): SupplierLaneInput | null {
  if (f.supplier === null || f.location === null) return null;
  const body: SupplierLaneInput = { supplier_id: f.supplier, location_id: f.location, mode: f.mode };
  if (Number.isFinite(f.distance) && f.distance > 0) body.distance_km = f.distance;
  return body;
}

export function factorLabel(f: Pick<EmissionFactor, "kind" | "category" | "mode" | "country" | "value">): string {
  return `${titleCase(f.kind.toLowerCase())} ${f.category ?? f.mode ?? ""}${f.country ? ` (${f.country})` : ""}: ${f.value}`.replace(/\s+/g, " ");
}

interface NamedOption {
  id: number;
  name: string;
}

async function getAll<T>(path: string): Promise<T[]> {
  const all: T[] = [];
  for (let offset = 0; offset < 50_000; offset += 5000) {
    const page = await get<T[]>(path, { limit: 5000, offset });
    all.push(...page);
    if (page.length < 5000) break;
  }
  return all;
}

const EMITTER_SERIES = [
  { key: "goods", label: "Purchased goods", color: "var(--chart-1)" },
  { key: "transport", label: "Transport", color: "var(--chart-medium)" },
];

function TextField({ label, value, onChange, hint, placeholder, maxLength, type = "text" }: { label: string; value: string; onChange: (v: string) => void; hint?: string; placeholder?: string; maxLength?: number; type?: "text" | "date" }) {
  const id = useId();
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Input id={id} type={type} value={value} placeholder={placeholder} maxLength={maxLength} aria-describedby={hint ? `${id}-hint` : undefined} onChange={(e) => onChange(e.target.value)} />
      {hint && (
        <p id={`${id}-hint`} className="text-xs text-muted-foreground">
          {hint}
        </p>
      )}
    </div>
  );
}

function MethodBanner() {
  return (
    <Alert variant="info">
      <AlertDescription className="mt-0">
        <strong>Estimate, not an audited figure.</strong> {METHOD_LINE.replace("Estimate, not an audited figure. ", "")}
      </AlertDescription>
    </Alert>
  );
}

// ---------------------------------------------------------------------------------------------------------------------
// Emissions
// ---------------------------------------------------------------------------------------------------------------------

function EmissionsTab() {
  const range = useMemo(() => defaultRange(), []);
  const [filter, setFilter] = useState<EmissionsFilter>({ ...range, period: "month", detour: 1.25 });
  const problem = emissionsProblem(filter);
  const set = <K extends keyof EmissionsFilter>(key: K, value: EmissionsFilter[K]) => setFilter((f) => ({ ...f, [key]: value }));
  const bySupplier = useQuery({
    queryKey: ["emissions", "supplier", filter],
    queryFn: () => get<EmissionEstimate>("/emissions", emissionsQuery(filter, "supplier", 5000)),
    enabled: !problem,
  });
  const byProduct = useQuery({
    queryKey: ["emissions", "product", filter],
    queryFn: () => get<EmissionEstimate>("/emissions", emissionsQuery(filter, "product", 50)),
    enabled: !problem,
  });
  const download = useMutation({
    mutationFn: async (group: "supplier" | "product" | "month") => saveBlob(await getBlob(exportPath(filter, group)), `emissions-estimate-${group}-${filter.from}-${filter.to}.csv`),
  });

  return (
    <div className="space-y-5">
      <Card>
        <CardContent className="grid gap-4 p-5 sm:grid-cols-2 xl:grid-cols-4">
          <TextField label="From (order date)" type="date" value={filter.from} onChange={(v) => set("from", v)} />
          <TextField label="To" type="date" value={filter.to} onChange={(v) => set("to", v)} />
          <SelectField label="Trend by" value={filter.period} onChange={(v) => set("period", (PERIODS as readonly string[]).includes(v) ? (v as Period) : "month")} options={PERIODS.map((p) => [p, titleCase(p)])} />
          <NumberField label="Detour factor" value={filter.detour} onChange={(v) => set("detour", v)} min={1} max={3} step={0.05} hint="Road, sea and rail distance is longer than the straight line. Used where a lane has no distance of its own." />
        </CardContent>
      </Card>
      {problem && (
        <p role="alert" className="text-sm text-destructive">
          {problem}
        </p>
      )}
      {!problem && (
        <QueryBoundary query={bySupplier}>
          {(s) => (
            <QueryBoundary query={byProduct}>
              {(p) => <EmissionsBody estimate={s} products={p} filter={filter} onDownload={(g) => download.mutate(g)} downloading={download.isPending} downloadError={download.error} />}
            </QueryBoundary>
          )}
        </QueryBoundary>
      )}
    </div>
  );
}

function EmissionsBody({
  estimate, products, filter, onDownload, downloading, downloadError,
}: {
  estimate: EmissionEstimate; products: EmissionEstimate; filter: EmissionsFilter; onDownload: (group: "supplier" | "product" | "month") => void; downloading: boolean; downloadError: unknown;
}) {
  const t = estimate.totals;
  return (
    <div className="space-y-5">
      {estimate.factors_defined === 0 && (
        <Alert variant="warning">
          <AlertDescription className="mt-0">No emission factors are entered yet, so nothing can be estimated. Add factors under Factors &amp; lanes (or Data Management).</AlertDescription>
        </Alert>
      )}
      {estimate.truncated && (
        <Alert variant="warning">
          <AlertDescription className="mt-0">There are more purchase orders in this period than can be processed at once; narrow the period.</AlertDescription>
        </Alert>
      )}
      <section aria-label="Estimated emissions, key figures" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard label="Estimated total (tCO2e)" value={tonnes(t.total_tco2e)} hint="Estimate - see the method below." icon={<Leaf />} />
        <KpiCard label="Purchased goods (tCO2e)" value={tonnes(t.spend_based_tco2e)} hint="Estimate" icon={<Factory />} />
        <KpiCard label="Transport (tCO2e)" value={tonnes(t.transport_tco2e)} hint="Estimate" icon={<Truck />} />
        <KpiCard label="Spend with a factor" value={coverageText(t.coverage_spend_percent)} hint="Share of purchase spend for which the goods part could be computed." icon={<Route />} />
      </section>
      <p className="text-sm text-muted-foreground">
        Estimate. Spend in the period: {formatNumber(t.spend, 0)} {estimate.base_currency}. {formatNumber(estimate.orders_considered)} purchase order group(s) considered.
      </p>
      <MethodBanner />

      {estimate.data_gaps.length > 0 && (
        <section className="space-y-2">
          <h2 className="text-lg font-bold">Data gaps ({estimate.data_gaps.length})</h2>
          <p className="text-sm text-muted-foreground">The estimate is lower than reality by what is missing.</p>
          <DataTable
            caption="Data gaps in the emissions estimate"
            rows={estimate.data_gaps}
            rowKey={(g) => g.flag}
            columns={[
              { key: "flag", header: "Gap", cell: (g) => titleCase(g.flag) },
              { key: "desc", header: "What is missing", cell: (g) => g.description, className: "min-w-64" },
              { key: "og", header: "Order groups", align: "right", cell: (g) => g.order_groups },
              { key: "sp", header: `Spend affected (${estimate.base_currency})`, align: "right", cell: (g) => formatNumber(g.spend, 0) },
            ]}
          />
        </section>
      )}

      {estimate.rows.length === 0 ? (
        <EmptyState title="No purchase orders in this period" description="Emissions are estimated from purchase orders. Choose a wider period or create orders under Purchasing." icon={<Leaf className="size-8" />} />
      ) : (
        <>
          <div className="grid gap-4 lg:grid-cols-2">
            <SeriesBarChart title="Estimated emissions by supplier" data={emitterData(estimate.rows)} series={EMITTER_SERIES} stacked unit="tCO2e (estimate)" format={(v) => formatNumber(v, 2)} />
            {estimate.trend.length === 0 ? (
              <EmptyState title="No trend" description="There is nothing to plot for this period." />
            ) : (
              <SeriesBarChart title={`Estimated emissions by ${filter.period}`} data={trendData(estimate.trend)} series={EMITTER_SERIES} stacked unit="tCO2e (estimate)" format={(v) => formatNumber(v, 2)} />
            )}
          </div>
          <section className="space-y-2">
            <h2 className="text-lg font-bold">Hotspot products (estimate)</h2>
            <DataTable
              caption="Hotspot products by estimated emissions"
              rows={products.rows}
              rowKey={(r) => r.key}
              columns={[
                { key: "code", header: "SKU", cell: (r) => r.code ?? "—", sort: (r) => r.code },
                { key: "name", header: "Product", cell: (r) => r.name },
                { key: "tot", header: "Total tCO2e", align: "right", cell: (r) => tonnes(r.total_tco2e), sort: (r) => num(r.total_tco2e) },
                { key: "goods", header: "Goods tCO2e", align: "right", cell: (r) => tonnes(r.spend_based_tco2e) },
                { key: "tr", header: "Transport tCO2e", align: "right", cell: (r) => tonnes(r.transport_tco2e) },
                { key: "sh", header: "Share", align: "right", cell: (r) => coverageText(r.share_percent), sort: (r) => num(r.share_percent) },
                { key: "sp", header: `Spend (${estimate.base_currency})`, align: "right", cell: (r) => formatNumber(r.spend, 0) },
                { key: "cov", header: "Goods coverage", align: "right", cell: (r) => coverageText(r.coverage_spend_percent) },
                { key: "fl", header: "Data gaps", cell: (r) => flagsText(r.flags), className: "min-w-40" },
              ]}
            />
          </section>
          <section className="space-y-2">
            <h2 className="text-lg font-bold">Suppliers (estimate)</h2>
            <DataTable
              caption="Suppliers by estimated emissions"
              rows={estimate.rows}
              rowKey={(r) => r.key}
              columns={[
                { key: "name", header: "Supplier", cell: (r) => r.name, sort: (r) => r.name },
                { key: "tot", header: "Total tCO2e", align: "right", cell: (r) => tonnes(r.total_tco2e), sort: (r) => num(r.total_tco2e) },
                { key: "goods", header: "Goods tCO2e", align: "right", cell: (r) => tonnes(r.spend_based_tco2e) },
                { key: "tr", header: "Transport tCO2e", align: "right", cell: (r) => tonnes(r.transport_tco2e) },
                { key: "sh", header: "Share", align: "right", cell: (r) => coverageText(r.share_percent), sort: (r) => num(r.share_percent) },
                { key: "sp", header: `Spend (${estimate.base_currency})`, align: "right", cell: (r) => formatNumber(r.spend, 0) },
                { key: "gc", header: "Goods coverage", align: "right", cell: (r) => coverageText(r.coverage_spend_percent) },
                { key: "tc", header: "Transport coverage", align: "right", cell: (r) => coverageText(r.coverage_transport_percent) },
              ]}
            />
          </section>
          <section className="space-y-2" aria-labelledby="esg-download">
            <h2 id="esg-download" className="text-lg font-bold">
              Download for reporting
            </h2>
            <div className="flex flex-wrap gap-2">
              {(
                [
                  ["supplier", "CSV by supplier"],
                  ["product", "CSV by product"],
                  ["month", `CSV by ${filter.period}`],
                ] as const
              ).map(([group, label]) => (
                <Button key={group} variant="outline" disabled={downloading} onClick={() => onDownload(group)}>
                  <Download aria-hidden="true" />
                  {label}
                </Button>
              ))}
            </div>
            <ActionError error={downloadError} />
            <p className="text-xs text-muted-foreground">Every line of the file is labelled as an estimate with its method.</p>
          </section>
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------------------
// Switch supplier
// ---------------------------------------------------------------------------------------------------------------------

function SwitchTab() {
  const products = useProducts();
  const locations = useQuery({ queryKey: ["locations"], queryFn: () => get<Location[]>("/locations") });
  const [productId, setProductId] = useState<number | null>(null);
  const [locationId, setLocationId] = useState("");
  const [on, setOn] = useState(() => defaultRange().to);
  const options = useQuery({
    queryKey: ["emissions", "switch", productId, locationId, on],
    queryFn: () => get<SwitchOptions>(`/emissions/products/${productId}/switch-options`, { on, location_id: locationId || null }),
    enabled: productId !== null && /^\d{4}-\d{2}-\d{2}$/.test(on),
  });

  return (
    <div className="space-y-5">
      <p className="text-sm text-muted-foreground">
        For one product: the landed cost of each supplier with a valid offer against its estimated emissions per unit delivered to a location, and what the extra cost per tonne of CO2e avoided would be. Estimate.
      </p>
      {products.isError ? (
        <ActionError error={products.error} />
      ) : (
        <ProductPicker value={productId} onChange={setProductId} products={products.data ?? []} />
      )}
      <div className="grid gap-4 sm:grid-cols-2">
        <SelectField
          label="Receiving location"
          value={locationId}
          onChange={setLocationId}
          options={[["", "Default location"], ...(locations.data ?? []).map((l): [string, string] => [String(l.id), `${l.code} - ${l.name}`])]}
        />
        <TextField label="As of" type="date" value={on} onChange={setOn} />
      </div>
      {productId === null ? (
        <EmptyState title="Choose a product" description="Pick a product to compare the cost and estimated emissions of its suppliers." icon={<Leaf className="size-8" />} />
      ) : (
        <QueryBoundary query={options}>
          {(result) => {
            if (result.options.length === 0) {
              return <EmptyState title="No supplier offer on this date" description="No supplier has a valid offer for this product on this date. Add offers in Data Management." />;
            }
            const points = switchPoints(result.options);
            const base = result.base_currency;
            return (
              <div className="space-y-4">
                {points.length === 0 ? (
                  <EmptyState title="Not enough data to plot" description="No option has both a landed cost and an emissions estimate yet. Add emission factors and supplier lanes under Factors & lanes." />
                ) : (
                  <CostEmissionsScatter title={`Cost vs estimated emissions per ${result.product_code} unit`} points={points} currency={base} />
                )}
                <DataTable
                  caption={`Supplier options for ${result.product_code}`}
                  rows={result.options}
                  rowKey={(o) => o.supplier_id}
                  columns={[
                    { key: "sup", header: "Supplier", cell: (o) => o.supplier_name, sort: (o) => o.supplier_name },
                    { key: "cty", header: "Country", cell: (o) => o.supplier_country ?? "—" },
                    { key: "cur", header: "Current", cell: (o) => (o.is_current ? "Yes" : "No") },
                    { key: "lc", header: `Landed cost (${base})`, align: "right", cell: (o) => formatNumber(o.landed_cost, 2), sort: (o) => num(o.landed_cost) },
                    { key: "kg", header: "kgCO2e / unit (est.)", align: "right", cell: (o) => formatNumber(o.total_kgco2e_per_unit, 3), sort: (o) => num(o.total_kgco2e_per_unit) },
                    { key: "mode", header: "Mode", cell: (o) => o.transport_mode ?? "—" },
                    { key: "dist", header: "Distance km", align: "right", cell: (o) => formatNumber(o.distance_km, 0) },
                    { key: "dc", header: "Cost vs current", align: "right", cell: (o) => formatNumber(o.delta_landed_cost, 2) },
                    { key: "dk", header: "kgCO2e vs current", align: "right", cell: (o) => formatNumber(o.delta_kgco2e_per_unit, 3) },
                    { key: "ct", header: `Extra cost per tCO2e avoided (${base})`, align: "right", cell: (o) => formatNumber(o.cost_per_tco2e_avoided, 0) },
                    { key: "v", header: "Trade-off", cell: (o) => o.verdict_text, className: "min-w-56" },
                    { key: "fl", header: "Data gaps", cell: (o) => flagsText(o.flags), className: "min-w-40" },
                  ]}
                />
                <p className="text-xs text-muted-foreground">Only landed cost and estimated emissions are compared. Check lead time, reliability and order terms before switching.</p>
                <MethodBanner />
              </div>
            );
          }}
        </QueryBoundary>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------------------
// Factors and lanes
// ---------------------------------------------------------------------------------------------------------------------

const EMPTY_FACTOR: FactorForm = { kind: "SPEND", category: "", currency: "USD", year: 0, mode: "ROAD", value: 0, country: "", source: "", from: "", to: "" };

function AddFactor() {
  const queryClient = useQueryClient();
  const [f, setF] = useState<FactorForm>(EMPTY_FACTOR);
  const [attempted, setAttempted] = useState(false);
  const set = <K extends keyof FactorForm>(key: K, value: FactorForm[K]) => setF((x) => ({ ...x, [key]: value }));
  const problem = factorProblem(f);
  const add = useMutation({
    mutationFn: () => post<EmissionFactor>("/emission-factors", factorBody(f)),
    onSuccess: () => {
      setF(EMPTY_FACTOR);
      setAttempted(false);
      void queryClient.invalidateQueries({ queryKey: ["emission-factors"] });
      void queryClient.invalidateQueries({ queryKey: ["emissions"] });
    },
  });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Add an emission factor</CardTitle>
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
          <SelectField label="Kind" value={f.kind} onChange={(v) => set("kind", v === "TRANSPORT" ? "TRANSPORT" : "SPEND")} options={[["SPEND", "Spend (per currency unit)"], ["TRANSPORT", "Transport (per tonne-km)"]]} />
          {f.kind === "SPEND" ? (
            <>
              <TextField label="Product category" value={f.category} onChange={(v) => set("category", v)} />
              <TextField label="Currency of the factor" value={f.currency} onChange={(v) => set("currency", v.toUpperCase())} maxLength={3} />
              <NumberField label="Factor year (optional, 0 = none)" value={f.year} onChange={(v) => set("year", v)} min={0} max={2100} />
            </>
          ) : (
            <SelectField label="Mode" value={f.mode} onChange={(v) => set("mode", v)} options={MODES.map((m) => [m, titleCase(m.toLowerCase())])} />
          )}
          <NumberField label="Value (kgCO2e per currency unit or per tonne-km)" value={f.value} onChange={(v) => set("value", v)} min={0} step={0.000001} />
          <TextField label="Supplier country (optional)" value={f.country} onChange={(v) => set("country", v.toUpperCase())} maxLength={2} hint="Empty: any country." />
          <TextField label="Source" value={f.source} onChange={(v) => set("source", v)} placeholder="Customer licensed: <name>" />
          <TextField label="Valid from (optional)" type="date" value={f.from} onChange={(v) => set("from", v)} />
          <TextField label="Valid to (optional)" type="date" value={f.to} onChange={(v) => set("to", v)} />
          <div className="sm:col-span-2 xl:col-span-3">
            <Button type="submit" disabled={add.isPending}>
              {add.isPending ? "Adding..." : "Add factor"}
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

function FactorsSection() {
  const { canAdmin } = usePermissions();
  const queryClient = useQueryClient();
  const factors = useQuery({ queryKey: ["emission-factors"], queryFn: () => getAll<EmissionFactor>("/emission-factors") });
  const [toDelete, setToDelete] = useState<EmissionFactor | null>(null);
  const remove = useMutation({
    mutationFn: (id: number) => del<void>(`/emission-factors/${id}`),
    onSuccess: () => {
      setToDelete(null);
      void queryClient.invalidateQueries({ queryKey: ["emission-factors"] });
      void queryClient.invalidateQueries({ queryKey: ["emissions"] });
    },
  });
  const columns = [
    { key: "kind", header: "Kind", cell: (f: EmissionFactor) => titleCase(f.kind.toLowerCase()) },
    { key: "cat", header: "Category / mode", cell: (f: EmissionFactor) => f.category ?? f.mode ?? "—" },
    { key: "cty", header: "Country", cell: (f: EmissionFactor) => f.country ?? "Any" },
    { key: "val", header: "Value", align: "right" as const, cell: (f: EmissionFactor) => `${formatNumber(f.value, 6)} ${f.unit}` },
    { key: "cur", header: "Currency", cell: (f: EmissionFactor) => f.currency ?? "—" },
    { key: "yr", header: "Year", cell: (f: EmissionFactor) => f.factor_year ?? "—" },
    { key: "src", header: "Source", cell: (f: EmissionFactor) => f.source ?? "—" },
    { key: "vf", header: "From", cell: (f: EmissionFactor) => f.valid_from ?? "Always" },
    { key: "vt", header: "To", cell: (f: EmissionFactor) => f.valid_to ?? "No end" },
    ...(canAdmin
      ? [
          {
            key: "act",
            header: "Actions",
            cell: (f: EmissionFactor) => (
              <Button variant="ghost" size="sm" aria-label={`Delete emission factor ${factorLabel(f)}`} onClick={() => setToDelete(f)}>
                <Trash2 aria-hidden="true" />
                Delete
              </Button>
            ),
          },
        ]
      : []),
  ];
  return (
    <section className="space-y-3">
      <h2 className="text-lg font-bold">Emission factors</h2>
      <p className="text-sm text-muted-foreground">
        Factors you are licensed to use. None are built in. Spend factors are kgCO2e per unit of a currency for a product category; transport factors are kgCO2e per tonne-km for a mode. The most specific factor (country given) wins; a factor applies only for its dates. Import many at once under Data Management.
      </p>
      <QueryBoundary query={factors}>
        {(list) =>
          list.length === 0 ? (
            <EmptyState title="No emission factors yet" description={canAdmin ? "Add a factor below, or import many under Data Management." : "An owner or admin can add emission factors."} icon={<Leaf className="size-8" />} />
          ) : (
            <DataTable caption="Emission factors" rows={list} rowKey={(f) => f.id} columns={columns} />
          )
        }
      </QueryBoundary>
      <ActionError error={remove.error} />
      {canAdmin && <AddFactor />}
      <ConfirmDialog
        open={toDelete !== null}
        onOpenChange={(open) => !open && setToDelete(null)}
        title="Delete this emission factor?"
        description={toDelete ? `${factorLabel(toDelete)}. Emission estimates will be recomputed without it.` : ""}
        confirmLabel="Delete factor"
        pending={remove.isPending}
        onConfirm={() => toDelete && remove.mutate(toDelete.id)}
      />
    </section>
  );
}

function AddLane({ suppliers, locations }: { suppliers: NamedOption[]; locations: Location[] }) {
  const queryClient = useQueryClient();
  const [supplier, setSupplier] = useState("");
  const [location, setLocation] = useState("");
  const [mode, setMode] = useState<string>("ROAD");
  const [distance, setDistance] = useState(0);
  const body = laneBody({ supplier: supplier ? Number(supplier) : null, location: location ? Number(location) : null, mode, distance });
  const add = useMutation({
    mutationFn: (payload: SupplierLaneInput) => post<SupplierLane>("/supplier-lanes", payload),
    onSuccess: () => {
      setDistance(0);
      void queryClient.invalidateQueries({ queryKey: ["supplier-lanes"] });
      void queryClient.invalidateQueries({ queryKey: ["emissions"] });
    },
  });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Add a supplier lane</CardTitle>
      </CardHeader>
      <CardContent>
        <form
          className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (body) add.mutate(body);
          }}
        >
          <SelectField label="Supplier" value={supplier} onChange={setSupplier} options={[["", "Select a supplier..."], ...suppliers.map((s): [string, string] => [String(s.id), s.name])]} />
          <SelectField label="Receiving location" value={location} onChange={setLocation} options={[["", "Select a location..."], ...locations.map((l): [string, string] => [String(l.id), `${l.code} - ${l.name}`])]} />
          <SelectField label="Mode" value={mode} onChange={setMode} options={MODES.map((m) => [m, titleCase(m.toLowerCase())])} />
          <NumberField label="Distance km (0 = compute)" value={distance} onChange={setDistance} min={0} />
          <div className="sm:col-span-2 xl:col-span-4">
            <Button type="submit" disabled={!body || add.isPending}>
              {add.isPending ? "Adding..." : "Add lane"}
            </Button>
            {!body && <p className="mt-2 text-sm text-muted-foreground">Choose a supplier and a receiving location.</p>}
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

function LanesSection() {
  const { canAdmin } = usePermissions();
  const queryClient = useQueryClient();
  const lanes = useQuery({ queryKey: ["supplier-lanes"], queryFn: () => getAll<SupplierLane>("/supplier-lanes") });
  const suppliers = useQuery({ queryKey: ["suppliers", "options"], queryFn: () => getAll<NamedOption>("/suppliers") });
  const locations = useQuery({ queryKey: ["locations"], queryFn: () => get<Location[]>("/locations") });
  const [toDelete, setToDelete] = useState<SupplierLane | null>(null);
  const supplierName = useMemo(() => new Map((suppliers.data ?? []).map((s) => [s.id, s.name])), [suppliers.data]);
  const locationName = useMemo(() => new Map((locations.data ?? []).map((l) => [l.id, `${l.code} - ${l.name}`])), [locations.data]);
  const remove = useMutation({
    mutationFn: (id: number) => del<void>(`/supplier-lanes/${id}`),
    onSuccess: () => {
      setToDelete(null);
      void queryClient.invalidateQueries({ queryKey: ["supplier-lanes"] });
      void queryClient.invalidateQueries({ queryKey: ["emissions"] });
    },
  });
  const laneText = (l: SupplierLane) => `${supplierName.get(l.supplier_id) ?? `Supplier #${l.supplier_id}`} to ${locationName.get(l.location_id) ?? `location #${l.location_id}`} (${l.mode})`;
  const columns = [
    { key: "sup", header: "Supplier", cell: (l: SupplierLane) => supplierName.get(l.supplier_id) ?? `Supplier #${l.supplier_id}` },
    { key: "loc", header: "Receiving location", cell: (l: SupplierLane) => locationName.get(l.location_id) ?? `Location #${l.location_id}` },
    { key: "mode", header: "Mode", cell: (l: SupplierLane) => titleCase(l.mode.toLowerCase()) },
    { key: "dist", header: "Distance km", align: "right" as const, cell: (l: SupplierLane) => (num(l.distance_km) === null ? "Computed" : formatNumber(l.distance_km, 0)) },
    { key: "notes", header: "Notes", cell: (l: SupplierLane) => l.notes ?? "—" },
    ...(canAdmin
      ? [
          {
            key: "act",
            header: "Actions",
            cell: (l: SupplierLane) => (
              <Button variant="ghost" size="sm" aria-label={`Delete supplier lane ${laneText(l)}`} onClick={() => setToDelete(l)}>
                <Trash2 aria-hidden="true" />
                Delete
              </Button>
            ),
          },
        ]
      : []),
  ];
  return (
    <section className="space-y-3">
      <h2 className="text-lg font-bold">Supplier lanes</h2>
      <p className="text-sm text-muted-foreground">
        A lane says how goods travel from a supplier to a receiving location. Without a distance, the straight-line distance between the two coordinates times the detour factor is used (suppliers and locations need coordinates; see Supply Network).
      </p>
      <QueryBoundary query={lanes}>
        {(list) =>
          list.length === 0 ? (
            <EmptyState title="No supplier lanes yet" description={canAdmin ? "Add a lane below so transport emissions can be estimated." : "An owner or admin can add supplier lanes."} icon={<Route className="size-8" />} />
          ) : (
            <DataTable caption="Supplier lanes" rows={list} rowKey={(l) => l.id} columns={columns} />
          )
        }
      </QueryBoundary>
      <ActionError error={remove.error} />
      {canAdmin && suppliers.data && locations.data && <AddLane suppliers={suppliers.data} locations={locations.data} />}
      <ConfirmDialog
        open={toDelete !== null}
        onOpenChange={(open) => !open && setToDelete(null)}
        title="Delete this supplier lane?"
        description={toDelete ? `${laneText(toDelete)}. Transport emissions for this route will no longer be estimated.` : ""}
        confirmLabel="Delete lane"
        pending={remove.isPending}
        onConfirm={() => toDelete && remove.mutate(toDelete.id)}
      />
    </section>
  );
}

// ---------------------------------------------------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------------------------------------------------

export function EsgPage() {
  return (
    <>
      <PageHeader
        title="ESG & Emissions"
        description="Estimated Scope 3 emissions of purchased goods and inbound transport, hotspots, and the cost-versus-emissions trade-off of switching supplier."
      />
      <Tabs defaultValue="emissions">
        <TabsList>
          <TabsTrigger value="emissions">Emissions</TabsTrigger>
          <TabsTrigger value="switch">Switch supplier</TabsTrigger>
          <TabsTrigger value="inputs">Factors &amp; lanes</TabsTrigger>
        </TabsList>
        <TabsContent value="emissions">
          <EmissionsTab />
        </TabsContent>
        <TabsContent value="switch">
          <SwitchTab />
        </TabsContent>
        <TabsContent value="inputs">
          <div className="space-y-8">
            <FactorsSection />
            <LanesSection />
            <p className="text-xs text-muted-foreground">Product categories and weights are set on products (Data Management, Products).</p>
          </div>
        </TabsContent>
      </Tabs>
    </>
  );
}
