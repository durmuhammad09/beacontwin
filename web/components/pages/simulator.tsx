"use client";

import { useMutation } from "@tanstack/react-query";
import { FlaskConical } from "lucide-react";
import { useId, useState } from "react";
import { SimulationChart, type SimulationDatum } from "@/components/charts/simulation-chart";
import { DataTable } from "@/components/data-table";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { ProductPicker, useProducts } from "@/components/product-picker";
import { RiskBadge } from "@/components/risk-badge";
import { ActionError, EmptyState, ErrorState, PageSkeleton } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useFilters } from "@/hooks/use-filters";
import { post } from "@/lib/api/client";
import type { SimulationResult } from "@/lib/api/types";
import { formatNumber, formatPercent, num, titleCase } from "@/lib/utils";

const SCENARIOS = [
  { value: "supplier_delay", label: "Supplier delay", text: "Orders placed during the disruption take longer to arrive." },
  { value: "transport_delay", label: "Transport delay", text: "Every shipment due during the disruption arrives late, including open orders." },
  { value: "supplier_failure", label: "Supplier failure", text: "No new orders can be placed, and open orders due in the window are lost." },
  { value: "demand_spike", label: "Demand spike", text: "Demand is multiplied during the disruption window." },
  { value: "baseline", label: "Baseline (no disruption)", text: "Normal operation, for comparison." },
] as const;

const RUNS = [0, 100, 200, 500, 1000];

export function simulationData(result: SimulationResult): SimulationDatum[] {
  const bands = new Map((result.bands ?? []).map((b) => [b.day, b]));
  return result.daily.map((d) => {
    const b = bands.get(d.day);
    const p10 = b ? (num(b.p10) ?? 0) : undefined;
    const p90 = b ? (num(b.p90) ?? 0) : undefined;
    return {
      day: d.day,
      inventory: num(d.inventory) ?? 0,
      received: num(d.received) ?? 0,
      lost: num(d.lost_sales) ?? 0,
      p10,
      band: p10 !== undefined && p90 !== undefined ? Math.max(0, p90 - p10) : undefined,
    };
  });
}

export function SimulatorPage() {
  const { filters } = useFilters();
  const products = useProducts();
  const ids = { scenario: useId(), disruption: useId(), horizon: useId(), multiplier: useId(), runs: useId(), replenish: useId() };

  const [productId, setProductId] = useState<number | null>(null);
  const [scenario, setScenario] = useState<(typeof SCENARIOS)[number]["value"]>("supplier_delay");
  const [disruptionDays, setDisruptionDays] = useState(7);
  const [horizon, setHorizon] = useState(45);
  const [multiplier, setMultiplier] = useState(1.5);
  const [runs, setRuns] = useState(200);
  const [replenish, setReplenish] = useState(true);
  const [ran, setRan] = useState<{ disruptionDays: number; horizon: number; scenario: string } | null>(null);

  const simulate = useMutation({
    mutationFn: () =>
      post<SimulationResult>("/simulate-scenario", {
        product_id: productId,
        scenario_type: scenario,
        disruption_days: disruptionDays,
        demand_multiplier: scenario === "demand_spike" ? multiplier : 1,
        horizon_days: horizon,
        monte_carlo_runs: runs,
        replenish,
        location_id: filters.locationId,
      }),
    onSuccess: () => setRan({ disruptionDays, horizon, scenario }),
  });

  if (products.isPending) return <PageSkeleton kpis={0} blocks={1} />;
  if (products.isError) return <ErrorState error={products.error} onRetry={() => products.refetch()} />;

  const current = SCENARIOS.find((s) => s.value === scenario);
  const result = simulate.data;
  const data = result ? simulationData(result) : [];

  return (
    <>
      <PageHeader title="Scenario simulator" description="Day-by-day inventory projection with your reorder policy, open purchase orders, and Monte Carlo uncertainty from demand variability and supplier reliability." />
      {products.data.length === 0 ? (
        <EmptyState title="No products yet" description="Add products in Data Management first." />
      ) : (
        <div className="space-y-6">
          <Card>
            <CardContent className="space-y-5 pt-5">
              <ProductPicker products={products.data} value={productId} onChange={setProductId} />
              <div className="grid gap-4 md:grid-cols-3">
                <div className="space-y-1.5">
                  <Label htmlFor={ids.scenario}>Scenario</Label>
                  <Select id={ids.scenario} value={scenario} onChange={(e) => setScenario(e.target.value as typeof scenario)} aria-describedby={`${ids.scenario}-help`}>
                    {SCENARIOS.map((s) => (
                      <option key={s.value} value={s.value}>
                        {s.label}
                      </option>
                    ))}
                  </Select>
                  <p id={`${ids.scenario}-help`} className="text-xs text-muted-foreground">
                    {current?.text}
                  </p>
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor={ids.disruption}>Disruption length (days, 0 = whole horizon)</Label>
                  <Input id={ids.disruption} type="number" min={0} max={365} disabled={scenario === "baseline"} value={disruptionDays} onChange={(e) => setDisruptionDays(Math.min(365, Math.max(0, Math.round(Number(e.target.value) || 0))))} />
                  <Label htmlFor={ids.horizon} className="mt-3 block">
                    Horizon (days)
                  </Label>
                  <Input id={ids.horizon} type="number" min={7} max={365} value={horizon} onChange={(e) => setHorizon(Math.min(365, Math.max(7, Math.round(Number(e.target.value) || 7))))} />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor={ids.multiplier}>Demand multiplier</Label>
                  <Input id={ids.multiplier} type="number" min={0.1} max={10} step={0.1} disabled={scenario !== "demand_spike"} value={multiplier} onChange={(e) => setMultiplier(Math.min(10, Math.max(0.1, Number(e.target.value) || 1)))} />
                  <Label htmlFor={ids.runs} className="mt-3 block">
                    Monte Carlo runs
                  </Label>
                  <Select id={ids.runs} value={runs} onChange={(e) => setRuns(Number(e.target.value))}>
                    {RUNS.map((r) => (
                      <option key={r} value={r}>
                        {r === 0 ? "0 (single expected path)" : r}
                      </option>
                    ))}
                  </Select>
                </div>
              </div>
              <label htmlFor={ids.replenish} className="flex items-center gap-2 text-sm">
                <input id={ids.replenish} type="checkbox" className="size-4 accent-[var(--primary)]" checked={replenish} onChange={(e) => setReplenish(e.target.checked)} />
                Apply reorder policy during the simulation
              </label>
              <Button onClick={() => simulate.mutate()} disabled={productId === null || simulate.isPending} className="w-full sm:w-auto">
                <FlaskConical aria-hidden="true" />
                {simulate.isPending ? "Simulating..." : "Run simulation"}
              </Button>
              {productId === null && <p className="text-sm text-muted-foreground">Choose a product to simulate.</p>}
            </CardContent>
          </Card>

          <ActionError error={simulate.error} />
          {simulate.isPending && <PageSkeleton kpis={5} blocks={1} />}

          {result && !simulate.isPending && (
            <div className="space-y-6" aria-live="polite">
              <section aria-label="Results" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-5">
                <KpiCard label="Risk" value={<RiskBadge risk={result.risk} />} />
                <KpiCard label="First stockout" value={result.stockout_day ? `Day ${result.stockout_day}` : "None"} />
                <KpiCard label="Fill rate" value={formatPercent(result.fill_rate, 1)} hint={`${result.impact.fill_rate_change >= 0 ? "+" : ""}${(result.impact.fill_rate_change * 100).toFixed(1)}% vs baseline`} />
                <KpiCard label="Stockout probability" value={result.stockout_probability !== null ? formatPercent(result.stockout_probability) : "\u2014"} />
                <KpiCard label="Lost revenue vs baseline" value={formatNumber(result.impact.lost_revenue)} />
              </section>
              <p className="text-sm text-muted-foreground">
                {result.product_name} - supplier {result.supplier_name ?? "none"} - lead time {result.lead_time !== null ? `${formatNumber(result.lead_time, 1)} d` : "\u2014"} - reliability {formatPercent(result.reliability)} - demand from {titleCase(result.demand_source)} - reorder point {formatNumber(result.reorder_point)}
              </p>
              {!result.replenishment_enabled && (
                <Alert variant="warning">
                  <AlertDescription className="mt-0">No reorder policy applied (disabled, or the product has no supplier).</AlertDescription>
                </Alert>
              )}
              <SimulationChart
                data={data}
                reorderPoint={num(result.reorder_point)}
                disruptionEnd={ran && ran.scenario !== "baseline" ? (ran.disruptionDays > 0 ? ran.disruptionDays : ran.horizon) : null}
                summary={`${result.stockout_day ? `First stockout on day ${result.stockout_day}` : "No stockout"}; fill rate ${formatPercent(result.fill_rate, 1)}; ${formatNumber(result.lost_sales)} units of lost sales over ${data.length} days.`}
              />
              <p className="text-sm text-muted-foreground">
                Baseline (no disruption): first stockout {result.baseline_comparison.stockout_day ? `day ${result.baseline_comparison.stockout_day}` : "none"}, fill rate {formatPercent(result.baseline_comparison.fill_rate, 1)}, lost units {formatNumber(result.baseline_comparison.lost_sales)}. This scenario: lost units {formatNumber(result.lost_sales)}.
              </p>
              <details className="text-sm">
                <summary className="cursor-pointer font-medium text-primary">Daily detail</summary>
                <div className="mt-2">
                  <DataTable
                    caption="Simulation by day"
                    rows={result.daily}
                    rowKey={(r) => r.day}
                    pageSize={30}
                    columns={[
                      { key: "d", header: "Day", cell: (r) => r.day },
                      { key: "dem", header: "Demand", align: "right", cell: (r) => formatNumber(r.demand, 1) },
                      { key: "rec", header: "Received", align: "right", cell: (r) => formatNumber(r.received, 1) },
                      { key: "ord", header: "Ordered", align: "right", cell: (r) => formatNumber(r.ordered, 1) },
                      { key: "inv", header: "End inventory", align: "right", cell: (r) => formatNumber(r.inventory, 1) },
                      { key: "lost", header: "Lost sales", align: "right", cell: (r) => formatNumber(r.lost_sales, 1) },
                    ]}
                  />
                </div>
              </details>
            </div>
          )}
        </div>
      )}
    </>
  );
}