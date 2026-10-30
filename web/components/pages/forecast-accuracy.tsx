"use client";

import { useQuery } from "@tanstack/react-query";
import { Crosshair, Gauge, Scale, Target } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { AccuracyTrendChart } from "@/components/charts/accuracy-trend-chart";
import { DataTable } from "@/components/data-table";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { useProducts } from "@/components/product-picker";
import { EmptyState, QueryBoundary } from "@/components/states";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/input";
import { useFilters } from "@/hooks/use-filters";
import { get } from "@/lib/api/client";
import type { AccuracyMetrics, AccuracyReport, AccuracyTrendPoint, ForecastModelChoice } from "@/lib/api/types";
import { formatDateTime, formatPercent, num, titleCase } from "@/lib/utils";

export const WINDOWS = [7, 30, 90] as const;

/** A ratio as a percentage; "n/a" when it cannot be computed (no demand in the window). */
export function pct(value: number | null | undefined): string {
  return value === null || value === undefined ? "n/a" : formatPercent(value, 1);
}

/** Bias in words, so the sign is never the only signal. */
export function biasLabel(bias: number | null | undefined): string {
  if (bias === null || bias === undefined) return "n/a";
  if (Math.abs(bias) < 0.005) return "Balanced";
  return bias > 0 ? `Over-forecasting (${pct(bias)})` : `Under-forecasting (${pct(bias)})`;
}

/** How the interval coverage compares with the ~95% target. */
export function coverageNote(coverage: number | null | undefined): string {
  if (coverage === null || coverage === undefined) return "No data";
  if (coverage >= 0.9 && coverage <= 0.99) return "Close to the 95% target";
  return coverage < 0.9 ? "Ranges are too narrow" : "Ranges are wider than needed";
}

export function hasAccuracy(report: Pick<AccuracyReport, "summary">): boolean {
  return !!report.summary && report.summary.n_points > 0;
}

export function metricCells(row: AccuracyMetrics) {
  return { wmape: pct(row.wmape), mape: pct(row.mape), bias: biasLabel(row.bias), coverage: pct(row.coverage) };
}

export function ForecastAccuracyPage() {
  const { filters } = useFilters();
  const windowId = useId();
  const [windowDays, setWindowDays] = useState<number>(30);
  const products = useProducts();

  const report = useQuery({
    queryKey: ["forecast-accuracy", filters.locationId, windowDays],
    queryFn: () => get<AccuracyReport>("/forecast-accuracy", { location_id: filters.locationId, window_days: windowDays, limit: 20 }),
  });
  const trend = useQuery({
    queryKey: ["forecast-accuracy", "trend", windowDays],
    queryFn: () => get<AccuracyTrendPoint[]>("/forecast-accuracy/trend", { window_days: windowDays, days: 180 }),
  });
  const models = useQuery({ queryKey: ["forecast-models"], queryFn: () => get<ForecastModelChoice[]>("/forecast-models", { limit: 200 }) });
  const names = useMemo(() => new Map((products.data ?? []).map((p) => [p.id, `${p.product_code} ${p.name}`])), [products.data]);

  return (
    <>
      <PageHeader
        title="Forecast Accuracy"
        description="Forecasts are saved every night and compared with the demand that really happened. WMAPE is the share of demand the forecasts missed by; bias above 0 means over-forecasting."
      />
      <div className="mb-5 space-y-1.5">
        <Label htmlFor={windowId}>Look back</Label>
        <Select id={windowId} value={windowDays} onChange={(e) => setWindowDays(Number(e.target.value))} className="w-44">
          {WINDOWS.map((d) => (
            <option key={d} value={d}>
              {d} days
            </option>
          ))}
        </Select>
      </div>

      <QueryBoundary query={report}>
        {(r) => {
          if (!hasAccuracy(r) || !r.summary) {
            return <EmptyState title="No accuracy figures yet" description="Forecasts are published by the nightly job and judged once the demand they predicted is recorded. Upload demand history in Data Management to speed this up." icon={<Target className="size-8" />} />;
          }
          const s = r.summary;
          return (
            <div className="space-y-6">
              <section aria-label="Key figures" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
                <KpiCard label="WMAPE" value={pct(s.wmape)} hint="Sum of absolute errors / total demand. Lower is better." icon={<Target />} />
                <KpiCard label="MAPE" value={pct(s.mape)} hint="Average percentage error on days with demand (zero-demand days are left out)." icon={<Gauge />} />
                <KpiCard label="Bias" value={pct(s.bias)} hint={biasLabel(s.bias)} icon={<Scale />} />
                <KpiCard label="95% interval coverage" value={pct(s.coverage)} hint={`${coverageNote(s.coverage)}. Share of days actual demand fell inside the forecast range.`} icon={<Crosshair />} />
              </section>
              <p className="text-sm text-muted-foreground" aria-live="polite">
                As of {r.as_of}: {s.products} product(s), {s.n_points} forecast days.
              </p>

              <QueryBoundary query={trend} skeleton={<p className="text-sm text-muted-foreground">Loading the trend...</p>}>
                {(points) => (points.length > 0 ? <AccuracyTrendChart points={points} windowDays={windowDays} /> : <p className="text-sm text-muted-foreground">The trend appears after a few nightly evaluations.</p>)}
              </QueryBoundary>

              <section className="space-y-2">
                <h2 className="text-lg font-bold">Least accurate products</h2>
                {r.worst_products.length === 0 ? (
                  <p className="text-sm text-muted-foreground">No product had demand in this window.</p>
                ) : (
                  <DataTable
                    caption="Least accurate products"
                    rows={r.worst_products}
                    rowKey={(p) => p.product_id}
                    columns={[
                      { key: "code", header: "Code", cell: (p) => p.product_code, sort: (p) => p.product_code },
                      { key: "name", header: "Product", cell: (p) => p.product_name },
                      { key: "demand", header: "Total demand", align: "right", cell: (p) => p.total_demand.toLocaleString("en-US", { maximumFractionDigits: 0 }), sort: (p) => p.total_demand },
                      { key: "wmape", header: "WMAPE", align: "right", cell: (p) => pct(p.wmape), sort: (p) => num(p.wmape) },
                      { key: "mape", header: "MAPE", align: "right", cell: (p) => pct(p.mape), sort: (p) => num(p.mape) },
                      { key: "bias", header: "Bias", cell: (p) => biasLabel(p.bias) },
                      { key: "cov", header: "Coverage", align: "right", cell: (p) => pct(p.coverage), sort: (p) => num(p.coverage) },
                      { key: "n", header: "Days", align: "right", cell: (p) => p.n_points },
                    ]}
                  />
                )}
              </section>

              {r.by_model.length > 0 && (
                <section className="space-y-2">
                  <h2 className="text-lg font-bold">By model</h2>
                  <DataTable
                    caption="Accuracy by forecast model"
                    rows={r.by_model}
                    rowKey={(m) => m.model}
                    columns={[
                      { key: "model", header: "Model", cell: (m) => titleCase(m.model) },
                      { key: "wmape", header: "WMAPE", align: "right", cell: (m) => pct(m.wmape), sort: (m) => num(m.wmape) },
                      { key: "mape", header: "MAPE", align: "right", cell: (m) => pct(m.mape) },
                      { key: "bias", header: "Bias", cell: (m) => biasLabel(m.bias) },
                      { key: "cov", header: "Coverage", align: "right", cell: (m) => pct(m.coverage) },
                      { key: "n", header: "Days", align: "right", cell: (m) => m.n_points },
                    ]}
                  />
                </section>
              )}
            </div>
          );
        }}
      </QueryBoundary>

      <section className="mt-6 space-y-2">
        <h2 className="text-lg font-bold">Chosen model per product</h2>
        <QueryBoundary query={models} skeleton={<p className="text-sm text-muted-foreground">Loading...</p>}>
          {(list) =>
            list.length === 0 ? (
              <p className="text-sm text-muted-foreground">No model has been chosen yet; products use the automatic model until the nightly job backtests them.</p>
            ) : (
              <DataTable
                caption="Forecast model chosen for each product"
                rows={list}
                rowKey={(m) => m.product_id}
                columns={[
                  { key: "p", header: "Product", cell: (m) => names.get(m.product_id) ?? `Product #${m.product_id}`, sort: (m) => names.get(m.product_id) ?? m.product_id },
                  { key: "m", header: "Model", cell: (m) => titleCase(m.model) },
                  { key: "r", header: "Reason", cell: (m) => m.reason ?? "—", className: "min-w-48" },
                  { key: "t", header: "Chosen", cell: (m) => formatDateTime(m.selected_at) },
                ]}
              />
            )
          }
        </QueryBoundary>
      </section>
    </>
  );
}
