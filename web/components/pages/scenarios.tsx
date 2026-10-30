"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Banknote, Copy, FileDown, FileSpreadsheet, GitCompareArrows, Leaf, Package, Percent } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useEffect, useId, useMemo, useState } from "react";
import { CompareBarChart } from "@/components/charts/compare-bar-chart";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { DataTable, type Column } from "@/components/data-table";
import { CheckField, NumberField, SelectField } from "@/components/form-fields";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { ProductPicker, useProducts } from "@/components/product-picker";
import { RiskBadge } from "@/components/risk-badge";
import { ActionError, EmptyState, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Textarea } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import { del, get, getBlob, patch, post } from "@/lib/api/client";
import type { Location, Scenario, ScenarioCompare, ScenarioKind, ScenarioScope, ScenarioStatus } from "@/lib/api/types";
import { usePermissions, useUser } from "@/lib/auth/user";
import { saveBlob } from "@/lib/download";
import { formatDateTime, formatNumber, formatPercent, num, titleCase } from "@/lib/utils";

export const POLL_MS = 3000;
const ACTIVE: ScenarioStatus[] = ["QUEUED", "RUNNING"];

// ------------------------------------------------------------------ pure logic

export function isActive(status: string | null | undefined): boolean {
  return status === "QUEUED" || status === "RUNNING";
}

/** TanStack Query refetchInterval: poll while any run is queued or running, stop when all are finished. */
export function pollInterval(rows: Array<{ status: string }> | undefined): number | false {
  return rows?.some((r) => isActive(r.status)) ? POLL_MS : false;
}

export function statusLabel(status: string): string {
  return titleCase(status.toLowerCase());
}

/** Backend: change/run/cancel/delete need OWNER, ADMIN or BUYER and then the creator or an OWNER/ADMIN. */
export function canChangeScenario(scenario: { created_by: number | null }, userId: number, who: { canWrite: boolean; canAdmin: boolean }): boolean {
  return who.canWrite && (scenario.created_by === userId || who.canAdmin);
}

export function parseScenarioId(raw: string | null | undefined): number | null {
  if (!raw || !/^[1-9]\d{0,9}$/.test(raw)) return null;
  return Number(raw);
}

/** A same-origin path to a scenario; the page opens it from the `scenario` search parameter. */
export function scenarioPath(id: number): string {
  return `/scenarios?scenario=${Math.trunc(id)}`;
}

export function progressText(s: Pick<Scenario, "status" | "progress" | "processed_items" | "total_items">): string {
  if (s.status === "QUEUED") return "Queued - waiting for the background worker.";
  if (s.status === "RUNNING") return `Running: ${Math.round(s.progress)}% (${s.processed_items} of ${s.total_items} products).`;
  return statusLabel(s.status);
}

export const KIND_LABELS: Record<ScenarioKind, string> = { SIMULATION: "Demand / supply what-if", DISRUPTION: "Supplier or location closure" };
export const WHAT_IFS: Array<[string, string]> = [
  ["supplier_delay", "Supplier delay"],
  ["transport_delay", "Transport delay"],
  ["supplier_failure", "Supplier failure"],
  ["demand_spike", "Demand spike"],
  ["location_closed", "Location closed"],
  ["baseline", "Baseline (no disruption)"],
];

export function scopesFor(kind: ScenarioKind): Array<[ScenarioScope, string]> {
  return kind === "DISRUPTION"
    ? [
        ["SUPPLIER", "Supplier"],
        ["LOCATION", "Location"],
      ]
    : [
        ["NETWORK", "Whole network"],
        ["PRODUCT", "Product"],
        ["LOCATION", "Location"],
        ["SUPPLIER", "Supplier"],
      ];
}

export interface ScenarioForm {
  kind: ScenarioKind;
  name: string;
  description: string;
  scope: ScenarioScope;
  productId: number | null;
  locationId: number | null;
  supplierId: number | null;
  whatIf: string;
  disruptionDays: number;
  multiplier: number;
  horizonDays: number;
  closedDays: number;
  maxProducts: number;
  runs: number;
  shared: boolean;
  runNow: boolean;
}

export const DEFAULT_FORM: ScenarioForm = {
  kind: "SIMULATION",
  name: "",
  description: "",
  scope: "NETWORK",
  productId: null,
  locationId: null,
  supplierId: null,
  whatIf: "supplier_delay",
  disruptionDays: 7,
  multiplier: 1,
  horizonDays: 30,
  closedDays: 14,
  maxProducts: 200,
  runs: 50,
  shared: false,
  runNow: true,
};

const inRange = (n: number, min: number, max: number) => Number.isFinite(n) && n >= min && n <= max;

/** The POST /scenarios body, or the first problem to show the user. Limits mirror the API. */
export function buildScenarioBody(form: ScenarioForm): { ok: true; body: Record<string, unknown> } | { ok: false; error: string } {
  const name = form.name.trim();
  if (!name) return { ok: false, error: "Give the scenario a name." };
  if (name.length > 120) return { ok: false, error: "The name can have at most 120 characters." };
  if (form.description.length > 2000) return { ok: false, error: "The description can have at most 2000 characters." };
  if (!scopesFor(form.kind).some(([scope]) => scope === form.scope)) return { ok: false, error: "That scope does not fit this kind of scenario." };
  if (form.scope === "PRODUCT" && form.productId === null) return { ok: false, error: "Choose a product." };
  if (form.scope === "LOCATION" && form.locationId === null) return { ok: false, error: "Choose a location." };
  if (form.scope === "SUPPLIER" && form.supplierId === null) return { ok: false, error: "Choose a supplier." };
  if (!inRange(form.runs, 0, 200)) return { ok: false, error: "Monte Carlo runs must be between 0 and 200." };

  let parameters: Record<string, unknown>;
  if (form.kind === "SIMULATION") {
    if (!inRange(form.disruptionDays, 0, 365)) return { ok: false, error: "Disruption length must be between 0 and 365 days." };
    if (!inRange(form.multiplier, 0.1, 10)) return { ok: false, error: "The demand multiplier must be between 0.1 and 10." };
    if (!inRange(form.horizonDays, 7, 365)) return { ok: false, error: "The horizon must be between 7 and 365 days." };
    parameters = { scenario: form.whatIf, disruption_days: form.disruptionDays, demand_multiplier: form.multiplier, horizon_days: form.horizonDays, monte_carlo_runs: form.runs };
  } else {
    if (!inRange(form.closedDays, 1, 365)) return { ok: false, error: "Closed for must be between 1 and 365 days." };
    if (!inRange(form.maxProducts, 1, 500)) return { ok: false, error: "Products to simulate must be between 1 and 500." };
    parameters = { days: form.closedDays, max_products: form.maxProducts, monte_carlo_runs: form.runs };
  }

  return {
    ok: true,
    body: {
      scope: form.scope,
      kind: form.kind,
      ...(form.scope === "PRODUCT" ? { product_id: form.productId } : {}),
      ...(form.scope === "LOCATION" ? { location_id: form.locationId } : {}),
      ...(form.scope === "SUPPLIER" ? { supplier_id: form.supplierId } : {}),
      name,
      description: form.description.trim() || null,
      parameters,
      visibility: form.shared ? "COMPANY" : "PRIVATE",
      run: form.runNow,
    },
  };
}

type MetricUnit = "ratio" | "money" | "units" | "tco2e" | string;

export function formatMetric(value: unknown, unit: MetricUnit, currency: string): string {
  const n = num(value as number | string | null | undefined);
  if (n === null) return "n/a";
  if (unit === "ratio") return formatPercent(n, 1);
  if (unit === "money") return `${currency} ${formatNumber(n, 0)}`.trim();
  if (unit === "tco2e") return `${formatNumber(n, 2)} tCO2e`;
  return formatNumber(n, 2);
}

/** Change against the baseline, with a word for whether it is an improvement (never colour alone). */
export function deltaText(percent: number | null | undefined, lowerIsBetter: boolean | null): string {
  if (percent === null || percent === undefined) return "";
  if (percent === 0) return " (no change)";
  const sign = percent > 0 ? "+" : "";
  const verdict = lowerIsBetter === null ? "" : (percent < 0) === lowerIsBetter ? ", better" : ", worse";
  return ` (${sign}${percent.toFixed(1)}%${verdict})`;
}

export function compareTable(result: ScenarioCompare): { header: string[]; rows: Array<{ key: string; label: string; cells: string[] }> } {
  return {
    header: ["Metric", ...result.scenarios.map((s) => s.name)],
    rows: result.metrics.map((m) => ({
      key: m.key,
      label: m.label,
      cells: m.values.map((v, i) => formatMetric(v, m.unit, result.base_currency) + deltaText(i === 0 ? null : m.delta_percent[i], m.lower_is_better)),
    })),
  };
}

export function compareChartData(result: ScenarioCompare, key: string, scale = 1) {
  const metric = result.metrics.find((m) => m.key === key);
  return result.scenarios.map((s, i) => {
    const v = num(metric?.values[i]);
    return { name: s.name, value: v === null ? null : v * scale };
  });
}

/** Checkbox order is kept: the first chosen scenario is the baseline; at most four. */
export function toggleCompare(chosen: number[], id: number): number[] {
  if (chosen.includes(id)) return chosen.filter((c) => c !== id);
  return chosen.length >= 4 ? chosen : [...chosen, id];
}

function StatusBadge({ status }: { status: string }) {
  const variant = status === "SUCCEEDED" ? "low" : status === "FAILED" ? "high" : isActive(status) ? "medium" : "default";
  return <Badge variant={variant}>{statusLabel(status)}</Badge>;
}

// ------------------------------------------------------------------ create form

function CreateForm({ onCreated }: { onCreated: (scenario: Scenario) => void }) {
  const queryClient = useQueryClient();
  const nameId = useId();
  const descId = useId();
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState<ScenarioForm>(DEFAULT_FORM);
  const [problem, setProblem] = useState<string | null>(null);
  const set = (patchValues: Partial<ScenarioForm>) => setForm((f) => ({ ...f, ...patchValues }));

  const products = useProducts();
  const locations = useQuery({ queryKey: ["locations", "options"], queryFn: () => get<Location[]>("/locations"), enabled: open && form.scope === "LOCATION", staleTime: 60_000 });
  const suppliers = useQuery({ queryKey: ["suppliers", "options"], queryFn: () => get<Array<{ id: number; name: string }>>("/suppliers", { limit: 5000 }), enabled: open && form.scope === "SUPPLIER", staleTime: 60_000 });

  const create = useMutation({
    mutationFn: (body: Record<string, unknown>) => post<Scenario>("/scenarios", body),
    onSuccess: (scenario) => {
      void queryClient.invalidateQueries({ queryKey: ["scenarios"] });
      setForm(DEFAULT_FORM);
      setOpen(false);
      onCreated(scenario);
    },
  });

  if (!open) {
    return (
      <div className="mb-6">
        <Button onClick={() => setOpen(true)}>
          <GitCompareArrows aria-hidden="true" />
          New scenario
        </Button>
      </div>
    );
  }

  return (
    <Card className="mb-6">
      <CardHeader>
        <CardTitle>New scenario</CardTitle>
        <CardDescription>Save a what-if and run it. Large scopes are queued for the background worker; you can leave the page and come back.</CardDescription>
      </CardHeader>
      <CardContent>
        <form
          className="space-y-5"
          onSubmit={(e) => {
            e.preventDefault();
            const built = buildScenarioBody(form);
            setProblem(built.ok ? null : built.error);
            if (built.ok) create.mutate(built.body);
          }}
        >
          <div className="grid gap-4 md:grid-cols-2">
            <SelectField
              label="Kind"
              value={form.kind}
              onChange={(v) => {
                const kind = v as ScenarioKind;
                set({ kind, scope: scopesFor(kind)[0]?.[0] ?? "NETWORK", whatIf: kind === "SIMULATION" ? form.whatIf : "supplier_delay" });
              }}
              options={(Object.keys(KIND_LABELS) as ScenarioKind[]).map((k) => [k, KIND_LABELS[k]])}
            />
            <SelectField label="Scope" value={form.scope} onChange={(v) => set({ scope: v as ScenarioScope })} options={scopesFor(form.kind)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={nameId}>Name</Label>
            <Input id={nameId} maxLength={120} value={form.name} onChange={(e) => set({ name: e.target.value })} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={descId}>Description (optional)</Label>
            <Textarea id={descId} maxLength={2000} value={form.description} onChange={(e) => set({ description: e.target.value })} />
          </div>

          {form.scope === "PRODUCT" &&
            (products.data ? <ProductPicker products={products.data} value={form.productId} onChange={(id) => set({ productId: id })} /> : <p className="text-sm text-muted-foreground">Loading products...</p>)}
          {form.scope === "LOCATION" &&
            (locations.data ? (
              <SelectField label="Location" value={String(form.locationId ?? "")} onChange={(v) => set({ locationId: v ? Number(v) : null })} options={[["", "Select a location..."], ...locations.data.map((l): [string, string] => [String(l.id), `${l.code} - ${l.name}`])]} />
            ) : (
              <p className="text-sm text-muted-foreground">Loading locations...</p>
            ))}
          {form.scope === "SUPPLIER" &&
            (suppliers.data ? (
              <SelectField label="Supplier" value={String(form.supplierId ?? "")} onChange={(v) => set({ supplierId: v ? Number(v) : null })} options={[["", "Select a supplier..."], ...suppliers.data.map((s): [string, string] => [String(s.id), s.name])]} />
            ) : (
              <p className="text-sm text-muted-foreground">Loading suppliers...</p>
            ))}

          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {form.kind === "SIMULATION" ? (
              <>
                <SelectField label="What if" value={form.whatIf} onChange={(v) => set({ whatIf: v, multiplier: v === "demand_spike" && form.multiplier === 1 ? 1.5 : form.multiplier })} options={WHAT_IFS} />
                <NumberField label="Disruption length (days, 0 = whole horizon)" value={form.disruptionDays} onChange={(v) => set({ disruptionDays: v })} min={0} max={365} />
                <NumberField label="Demand multiplier" value={form.multiplier} onChange={(v) => set({ multiplier: v })} min={0.1} max={10} step={0.1} />
                <NumberField label="Horizon (days)" value={form.horizonDays} onChange={(v) => set({ horizonDays: v })} min={7} max={365} />
              </>
            ) : (
              <>
                <NumberField label="Closed for (days)" value={form.closedDays} onChange={(v) => set({ closedDays: v })} min={1} max={365} />
                <NumberField label="Most exposed products to simulate" value={form.maxProducts} onChange={(v) => set({ maxProducts: v })} min={1} max={500} />
              </>
            )}
            <NumberField label="Monte Carlo runs" value={form.runs} onChange={(v) => set({ runs: v })} min={0} max={200} />
          </div>

          <div className="space-y-2">
            <CheckField label="Share with my company (read-only for colleagues)" checked={form.shared} onChange={(v) => set({ shared: v })} />
            <CheckField label="Run now (large scopes are queued for the background worker)" checked={form.runNow} onChange={(v) => set({ runNow: v })} />
          </div>

          {problem && (
            <p role="alert" className="text-sm text-destructive">
              {problem}
            </p>
          )}
          <ActionError error={create.error} />
          <div className="flex flex-wrap gap-2">
            <Button type="submit" disabled={create.isPending}>
              {create.isPending ? "Saving..." : form.runNow ? "Save and run" : "Save scenario"}
            </Button>
            <Button type="button" variant="outline" onClick={() => setOpen(false)}>
              Close
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

// ------------------------------------------------------------------ detail

function ScenarioDetail({ id, onDeleted }: { id: number; onDeleted: () => void }) {
  const queryClient = useQueryClient();
  const user = useUser();
  const { canWrite, canAdmin } = usePermissions();
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [copied, setCopied] = useState(false);

  const query = useQuery({
    queryKey: ["scenarios", "detail", id],
    queryFn: () => get<Scenario>(`/scenarios/${id}`),
    refetchInterval: (q) => (isActive(q.state.data?.status) ? POLL_MS : false),
  });

  // When a run finishes, refresh the list too (its own polling may have just stopped).
  const status = query.data?.status;
  useEffect(() => {
    if (status && !isActive(status)) void queryClient.invalidateQueries({ queryKey: ["scenarios", "list"] });
  }, [status, queryClient]);

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["scenarios"] });
  };
  const run = useMutation({ mutationFn: () => post<Scenario>(`/scenarios/${id}/run`), onSuccess: refresh });
  const cancel = useMutation({ mutationFn: () => post<Scenario>(`/scenarios/${id}/cancel`), onSuccess: refresh });
  const share = useMutation({ mutationFn: (shared: boolean) => patch<Scenario>(`/scenarios/${id}`, { visibility: shared ? "COMPANY" : "PRIVATE" }), onSuccess: refresh });
  const remove = useMutation({
    mutationFn: () => del(`/scenarios/${id}`),
    onSuccess: () => {
      setConfirmDelete(false);
      refresh();
      onDeleted();
    },
  });
  const exportFile = useMutation({
    mutationFn: async (kind: "pdf" | "xlsx") => saveBlob(await getBlob(`/scenarios/${id}/export.${kind}`), `scenario-${id}.${kind}`),
  });

  const copyLink = async () => {
    try {
      await navigator.clipboard.writeText(`${window.location.origin}${scenarioPath(id)}`);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };

  return (
    <QueryBoundary query={query}>
      {(s) => {
        const mine = canChangeScenario(s, user.id, { canWrite, canAdmin });
        const results = s.results;
        const m = results?.metrics;
        const cur = m?.base_currency ?? "";
        return (
          <div className="space-y-5">
            <div>
              <h2 className="text-xl font-bold">{s.name}</h2>
              <p className="text-sm text-muted-foreground">
                {titleCase(s.kind.toLowerCase())} - {titleCase(s.scope.toLowerCase())} - {s.visibility === "COMPANY" ? "Shared with the company" : "Private"} - created {formatDateTime(s.created_at)}
              </p>
              {s.description && <p className="mt-2 text-sm">{s.description}</p>}
            </div>

            <div aria-live="polite" className="space-y-2">
              <p className="flex items-center gap-2 text-sm font-medium">
                <StatusBadge status={s.status} />
                <span>{progressText(s)}</span>
              </p>
              {isActive(s.status) && <Progress value={s.progress} label={`Progress of ${s.name}`} />}
              {s.error && (
                <Alert variant="destructive">
                  <AlertDescription className="mt-0">The run failed ({s.error}).</AlertDescription>
                </Alert>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-3">
              {mine && (
                <>
                  {isActive(s.status) ? (
                    <Button variant="outline" disabled={cancel.isPending} onClick={() => cancel.mutate()}>
                      Cancel run
                    </Button>
                  ) : (
                    <Button disabled={run.isPending} onClick={() => run.mutate()}>
                      {run.isPending ? "Starting..." : s.status === "DRAFT" ? "Run" : "Run again"}
                    </Button>
                  )}
                  <CheckField label="Shared with company" checked={s.visibility === "COMPANY"} disabled={share.isPending} onChange={(v) => share.mutate(v)} />
                  {s.status !== "RUNNING" && (
                    <Button variant="outline" onClick={() => setConfirmDelete(true)}>
                      Delete
                    </Button>
                  )}
                </>
              )}
              {s.visibility === "COMPANY" && (
                <Button variant="outline" onClick={() => void copyLink()}>
                  <Copy aria-hidden="true" />
                  Copy link
                </Button>
              )}
              {s.status === "SUCCEEDED" && (
                <>
                  <Button variant="outline" disabled={exportFile.isPending} onClick={() => exportFile.mutate("pdf")}>
                    <FileDown aria-hidden="true" />
                    Download PDF
                  </Button>
                  <Button variant="outline" disabled={exportFile.isPending} onClick={() => exportFile.mutate("xlsx")}>
                    <FileSpreadsheet aria-hidden="true" />
                    Download Excel
                  </Button>
                </>
              )}
            </div>
            <p className="sr-only" aria-live="polite">
              {copied ? "Link copied to the clipboard." : ""}
            </p>
            {copied && <p className="text-sm text-muted-foreground">Link copied. Colleagues in your company can open it.</p>}
            {!mine && canWrite && <p className="text-sm text-muted-foreground">Only the creator, an admin or the owner can change this scenario.</p>}
            <ActionError error={run.error ?? cancel.error ?? share.error ?? remove.error ?? exportFile.error} />

            {results && m && (
              <div className="space-y-5">
                <section aria-label="Results" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-5">
                  <KpiCard label="Stockout probability" value={formatPercent(m.stockout_probability_avg, 1)} hint={`Average; worst product ${formatPercent(m.stockout_probability_max, 1)}`} icon={<Percent />} />
                  <KpiCard label="Lost sales" value={m.lost_value === null ? "n/a" : `${cur} ${formatNumber(m.lost_value)}`} hint={`${formatNumber(m.lost_units)} units`} icon={<Package />} />
                  <KpiCard label="Inventory value (avg)" value={m.inventory_value_avg === null ? "n/a" : `${cur} ${formatNumber(m.inventory_value_avg)}`} icon={<Banknote />} />
                  <KpiCard label="Cost" value={m.cost_total === null ? "n/a" : `${cur} ${formatNumber(m.cost_total)}`} hint="Replenishment orders + holding + expired stock" icon={<Banknote />} />
                  <KpiCard label="Emissions (estimate)" value={m.emissions_tco2e === null ? "n/a" : `${formatNumber(m.emissions_tco2e, 2)} tCO2e`} icon={<Leaf />} />
                </section>
                {results.notes.length > 0 && (
                  <ul className="list-disc space-y-1 pl-5 text-sm text-muted-foreground">
                    {results.notes.map((n) => (
                      <li key={n}>{n}</li>
                    ))}
                  </ul>
                )}
                {results.products.length > 0 && (
                  <section className="space-y-2">
                    <h3 className="text-lg font-bold">Products ({results.products_total})</h3>
                    <DataTable
                      caption="Scenario results by product"
                      rows={results.products}
                      rowKey={(p) => p.product_code}
                      columns={[
                        { key: "code", header: "Code", cell: (p) => p.product_code, sort: (p) => p.product_code },
                        { key: "name", header: "Product", cell: (p) => p.product_name },
                        { key: "risk", header: "Risk", cell: (p) => <RiskBadge risk={p.risk} /> },
                        { key: "prob", header: "Stockout probability", align: "right", cell: (p) => formatPercent(p.stockout_probability, 1), sort: (p) => num(p.stockout_probability) },
                        { key: "lu", header: "Lost units", align: "right", cell: (p) => formatNumber(p.lost_units), sort: (p) => num(p.lost_units) },
                        { key: "lv", header: `Lost value${cur ? ` (${cur})` : ""}`, align: "right", cell: (p) => formatNumber(p.lost_value), sort: (p) => num(p.lost_value) },
                        { key: "cost", header: "Cost", align: "right", cell: (p) => formatNumber(p.cost_total), sort: (p) => num(p.cost_total) },
                        { key: "co2", header: "tCO2e", align: "right", cell: (p) => formatNumber(p.emissions_tco2e, 2) },
                      ]}
                    />
                    {results.products_truncated && <p className="text-xs text-muted-foreground">Only the worst products are listed here; the exports hold the same list.</p>}
                  </section>
                )}
              </div>
            )}

            <ConfirmDialog
              open={confirmDelete}
              onOpenChange={setConfirmDelete}
              title={`Delete "${s.name}"?`}
              description="The scenario and its results are removed for everyone. This cannot be undone."
              confirmLabel="Delete scenario"
              pending={remove.isPending}
              onConfirm={() => remove.mutate()}
            />
          </div>
        );
      }}
    </QueryBoundary>
  );
}

// ------------------------------------------------------------------ compare

function ComparePanel({ rows }: { rows: Scenario[] }) {
  const [chosen, setChosen] = useState<number[]>([]);
  const finished = rows.filter((r) => r.status === "SUCCEEDED");
  const ids = chosen.filter((c) => finished.some((f) => f.id === c));
  const compare = useQuery({
    queryKey: ["scenarios", "compare", ids.join(",")],
    queryFn: () => get<ScenarioCompare>("/scenarios/compare", { ids: ids.join(",") }),
    enabled: ids.length >= 2,
  });

  if (finished.length < 2) return <p className="text-sm text-muted-foreground">Compare needs at least two finished scenarios.</p>;

  return (
    <div className="space-y-4">
      <fieldset>
        <legend className="mb-2 text-sm font-medium">Choose 2 to 4 finished scenarios. The first you tick is the baseline.</legend>
        <ul className="grid gap-1 sm:grid-cols-2">
          {finished.map((r) => {
            const position = ids.indexOf(r.id);
            return (
              <li key={r.id}>
                <label className="flex cursor-pointer items-center gap-2 rounded p-1.5 text-sm hover:bg-muted">
                  <input type="checkbox" className="size-4 accent-[var(--primary)]" checked={position >= 0} disabled={position < 0 && ids.length >= 4} onChange={() => setChosen(toggleCompare(ids, r.id))} />
                  <span>
                    #{r.id} {r.name}
                    {position === 0 && <strong> (baseline)</strong>}
                  </span>
                </label>
              </li>
            );
          })}
        </ul>
      </fieldset>

      {ids.length >= 2 && (
        <QueryBoundary query={compare}>
          {(result) => {
            const table = compareTable(result);
            const cur = result.base_currency;
            return (
              <div className="space-y-4" aria-live="polite">
                <DataTable
                  caption="Scenario comparison"
                  rows={table.rows}
                  rowKey={(r) => r.key}
                  columns={[
                    { key: "metric", header: "Metric", cell: (r) => r.label, className: "min-w-48" },
                    ...result.scenarios.map((s, i): Column<(typeof table.rows)[number]> => ({ key: `s${s.id}`, header: i === 0 ? `${s.name} (baseline)` : s.name, cell: (r) => r.cells[i] })),
                  ]}
                />
                <p className="text-xs text-muted-foreground">Changes are against the first scenario. {result.notes.join(" ")}</p>
                <div className="grid gap-4 lg:grid-cols-2">
                  <CompareBarChart title="Stockout probability (average, %)" data={compareChartData(result, "stockout_probability_avg", 100)} format={(v) => (v === null ? "n/a" : `${v.toFixed(1)}%`)} />
                  <CompareBarChart title={`Lost sales value (${cur})`} data={compareChartData(result, "lost_value")} format={(v) => (v === null ? "n/a" : formatNumber(v))} />
                </div>
              </div>
            );
          }}
        </QueryBoundary>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ page

export function ScenariosPage() {
  const { canWrite } = usePermissions();
  const params = useSearchParams();
  const [selected, setSelected] = useState<number | null>(() => parseScenarioId(params.get("scenario")));

  const list = useQuery({
    queryKey: ["scenarios", "list"],
    queryFn: () => get<Scenario[]>("/scenarios", { limit: 200 }),
    refetchInterval: (q) => pollInterval(q.state.data),
  });

  const columns: Column<Scenario>[] = useMemo(
    () => [
      { key: "id", header: "ID", cell: (r) => r.id, sort: (r) => r.id },
      { key: "name", header: "Name", cell: (r) => r.name, sort: (r) => r.name, className: "min-w-40" },
      { key: "kind", header: "Kind", cell: (r) => titleCase(r.kind.toLowerCase()) },
      { key: "scope", header: "Scope", cell: (r) => titleCase(r.scope.toLowerCase()) },
      { key: "status", header: "Status", cell: (r) => <StatusBadge status={r.status} />, sort: (r) => r.status },
      {
        key: "progress",
        header: "Progress",
        className: "min-w-28",
        cell: (r) => (isActive(r.status) ? <Progress value={r.progress} label={`Progress of ${r.name}`} /> : `${Math.round(r.progress)}%`),
        sort: (r) => r.progress,
      },
      { key: "shared", header: "Shared", cell: (r) => (r.visibility === "COMPANY" ? "Company" : "Private") },
      { key: "stockout", header: "Stockout prob. (avg)", align: "right", cell: (r) => (r.metrics ? formatPercent(r.metrics.stockout_probability_avg, 1) : "n/a"), sort: (r) => num(r.metrics?.stockout_probability_avg) },
      { key: "finished", header: "Finished", cell: (r) => (r.finished_at ? formatDateTime(r.finished_at) : "—") },
      {
        key: "open",
        header: "Details",
        cell: (r) => (
          <Button size="sm" variant={selected === r.id ? "default" : "outline"} onClick={() => setSelected(r.id)} aria-pressed={selected === r.id} aria-label={`Open scenario ${r.name}`}>
            Open
          </Button>
        ),
      },
    ],
    [selected],
  );

  return (
    <>
      <PageHeader title="Scenarios" description="Save what-if scenarios, run them (large ones in the background), compare up to four side by side, share them with your company and export them." />
      {canWrite ? <CreateForm onCreated={(s) => setSelected(s.id)} /> : <p className="mb-6 text-sm text-muted-foreground">Your role can view and compare scenarios shared with the company, but not create or run them.</p>}

      <QueryBoundary query={list}>
        {(rows) => {
          if (rows.length === 0) {
            return (
              <EmptyState
                title="No scenarios yet"
                description={canWrite ? "Use New scenario above to save a what-if, such as a supplier delay or a demand spike, and compare it with your baseline." : "Scenarios that colleagues share with the company appear here."}
                icon={<GitCompareArrows className="size-8" />}
              />
            );
          }
          const running = rows.filter((r) => ACTIVE.includes(r.status)).length;
          return (
            <div className="space-y-8">
              <section className="space-y-2">
                <p className="text-sm text-muted-foreground" aria-live="polite">
                  {running > 0 ? `${running} scenario(s) are running. This list refreshes every few seconds.` : `${rows.length} scenario(s).`}
                </p>
                <DataTable caption="Saved scenarios" columns={columns} rows={rows} rowKey={(r) => r.id} pageSize={10} />
              </section>
              {selected !== null && (
                <section aria-label="Selected scenario" className="space-y-2 border-t pt-6">
                  <ScenarioDetail key={selected} id={selected} onDeleted={() => setSelected(null)} />
                </section>
              )}
              <section className="space-y-3 border-t pt-6">
                <h2 className="text-lg font-bold">Compare</h2>
                <ComparePanel rows={rows} />
              </section>
            </div>
          );
        }}
      </QueryBoundary>
    </>
  );
}
