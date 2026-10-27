"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useId, useMemo, useState } from "react";
import { ForecastChart, type ForecastDatum } from "@/components/charts/forecast-chart";
import { DataTable } from "@/components/data-table";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { ProductPicker, useProducts } from "@/components/product-picker";
import { ActionError, EmptyState, ErrorState, PageSkeleton } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input, Textarea } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useFilters } from "@/hooks/use-filters";
import { get, post } from "@/lib/api/client";
import type { AdhocForecast, ProductForecast } from "@/lib/api/types";
import { inRange } from "@/lib/filters";
import { formatNumber, titleCase } from "@/lib/utils";

const METHOD_LABELS: Record<string, string> = {
  holt_winters: "Holt-Winters (trend + weekly seasonality)",
  holt: "Holt (damped trend)",
  mean: "Average of history",
  baseline_daily_demand: "Flat: product daily demand (no history yet)",
};

function addDays(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

export function buildForecastData(result: ProductForecast, today = new Date().toISOString().slice(0, 10), keep: (date: string) => boolean = () => true): ForecastDatum[] {
  const history = (result.history ?? []).filter((h) => keep(h.date));
  const all = result.history ?? [];
  const start = all.length ? (all[all.length - 1] as { date: string }).date.slice(0, 10) : today;
  const data: ForecastDatum[] = history.map((h) => ({ x: h.date.slice(0, 10), actual: h.quantity }));
  for (const row of result.forecast) {
    data.push({ x: addDays(start, row.day), forecast: row.predicted_demand, lower: row.lower, band: Math.max(0, row.upper - row.lower) });
  }
  return data;
}

function ProductTab() {
  const { filters } = useFilters();
  const products = useProducts();
  const [productId, setProductId] = useState<number | null>(null);
  const [days, setDays] = useState(28);
  const daysId = useId();

  const forecast = useQuery({
    queryKey: ["forecast", productId, days, filters.locationId],
    queryFn: () => get<ProductForecast>(`/products/${productId}/forecast`, { days, location_id: filters.locationId }),
    enabled: productId !== null,
  });

  const data = useMemo(() => (forecast.data ? buildForecastData(forecast.data, undefined, (d) => inRange(d, filters)) : []), [forecast.data, filters]);

  if (products.isPending) return <PageSkeleton kpis={0} blocks={1} />;
  if (products.isError) return <ErrorState error={products.error} onRetry={() => products.refetch()} />;
  if (products.data.length === 0) return <EmptyState title="No products yet" description="Add products in Data Management first." />;

  const result = forecast.data;
  const total = result ? result.forecast.reduce((s, r) => s + r.predicted_demand, 0) : 0;

  return (
    <div className="space-y-5">
      <div className="grid gap-4 md:grid-cols-[1fr_10rem]">
        <ProductPicker products={products.data} value={productId} onChange={setProductId} />
        <div className="space-y-1.5">
          <Label htmlFor={daysId}>Horizon (days)</Label>
          <Input id={daysId} type="number" min={1} max={180} value={days} onChange={(e) => setDays(Math.min(180, Math.max(1, Number(e.target.value) || 1)))} />
        </div>
      </div>

      {productId === null && <EmptyState title="Choose a product" description="Pick a product to see its demand forecast." />}
      {productId !== null && forecast.isPending && <PageSkeleton />}
      {forecast.isError && <ErrorState error={forecast.error} onRetry={() => forecast.refetch()} />}

      {result && (
        <>
          <section aria-label="Key figures" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <KpiCard label="Method" value={titleCase(result.method)} hint={METHOD_LABELS[result.method]} />
            <KpiCard label="History points" value={formatNumber(result.history_points)} />
            <KpiCard label={`Total demand, next ${days} d`} value={formatNumber(total)} />
            <KpiCard label="In-sample error (MAE)" value={result.mae !== null && result.mae !== undefined ? formatNumber(result.mae, 1) : "\u2014"} />
          </section>
          {result.note && (
            <Alert variant="info">
              <AlertDescription className="mt-0">{result.note} Import demand history in Data Management for a real forecast.</AlertDescription>
            </Alert>
          )}
          <ForecastChart
            title={`${result.product_name}: demand forecast`}
            data={data}
            summary={`${titleCase(result.method)} forecast for ${days} days, ${formatNumber(total)} units in total.`}
          />
          <details className="text-sm">
            <summary className="cursor-pointer font-medium text-primary">Forecast table</summary>
            <div className="mt-2">
              <DataTable
                caption="Forecast by day"
                rows={data.filter((d) => d.forecast !== undefined)}
                rowKey={(r) => String(r.x)}
                columns={[
                  { key: "d", header: "Date", cell: (r) => String(r.x) },
                  { key: "f", header: "Predicted demand", align: "right", cell: (r) => formatNumber(r.forecast, 1) },
                  { key: "l", header: "Lower", align: "right", cell: (r) => formatNumber(r.lower, 1) },
                  { key: "u", header: "Upper", align: "right", cell: (r) => formatNumber((r.lower ?? 0) + (r.band ?? 0), 1) },
                ]}
              />
            </div>
          </details>
        </>
      )}
    </div>
  );
}

export function parseSeries(text: string): number[] | null {
  const parts = text.split(/[\n,;]+/).map((s) => s.trim()).filter(Boolean);
  if (parts.length < 2) return null;
  const values = parts.map(Number);
  return values.every((v) => Number.isFinite(v)) ? values : null;
}

function AdhocTab() {
  const textId = useId();
  const daysId = useId();
  const [text, setText] = useState("80, 90, 100, 110, 120, 130, 140");
  const [days, setDays] = useState(14);
  const [values, setValues] = useState<number[]>([]);
  const [localError, setLocalError] = useState<string | null>(null);

  const run = useMutation({
    mutationFn: (series: number[]) => post<AdhocForecast>("/forecast", { historical_demand: series, forecast_days: days }),
  });

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const series = parseSeries(text);
    if (!series) {
      setLocalError("Enter at least two numbers, separated by commas or new lines.");
      return;
    }
    setLocalError(null);
    setValues(series);
    run.mutate(series);
  };

  const n = values.length;
  const data: ForecastDatum[] = run.data
    ? [
        ...values.map((v, i) => ({ x: i + 1, actual: v })),
        ...run.data.forecast.map((r) => ({ x: n + r.day, forecast: r.predicted_demand, lower: r.lower, band: Math.max(0, r.upper - r.lower) })),
      ]
    : [];

  return (
    <div className="space-y-5">
      <form onSubmit={submit} className="grid gap-4 md:grid-cols-[1fr_10rem]" noValidate>
        <div className="space-y-1.5">
          <Label htmlFor={textId}>Historical demand (comma or new-line separated)</Label>
          <Textarea id={textId} value={text} onChange={(e) => setText(e.target.value)} aria-invalid={!!localError} />
          {localError && <p className="text-sm text-destructive">{localError}</p>}
        </div>
        <div className="space-y-1.5">
          <Label htmlFor={daysId}>Forecast days</Label>
          <Input id={daysId} type="number" min={1} max={365} value={days} onChange={(e) => setDays(Math.min(365, Math.max(1, Number(e.target.value) || 1)))} />
          <Button type="submit" className="mt-3 w-full" disabled={run.isPending}>
            {run.isPending ? "Forecasting..." : "Generate forecast"}
          </Button>
        </div>
      </form>
      <ActionError error={run.error} />
      {run.data && <ForecastChart title="Ad-hoc forecast" data={data} unit="Units per period" summary={`${titleCase(run.data.method)} forecast of ${days} periods from ${n} values.`} />}
    </div>
  );
}

export function ForecastPage() {
  return (
    <>
      <PageHeader title="Demand forecast" description="Forecasts are fitted to each product's recorded daily demand. The date range filter limits the history shown." />
      <Tabs defaultValue="product">
        <TabsList aria-label="Forecast type">
          <TabsTrigger value="product">Product forecast</TabsTrigger>
          <TabsTrigger value="adhoc">Ad-hoc series</TabsTrigger>
        </TabsList>
        <TabsContent value="product">
          <ProductTab />
        </TabsContent>
        <TabsContent value="adhoc">
          <AdhocTab />
        </TabsContent>
      </Tabs>
    </>
  );
}