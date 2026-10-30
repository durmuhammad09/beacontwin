"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Banknote, FileDown, PiggyBank, ShieldCheck, TrendingDown, TrendingUp } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { RoiTrendChart } from "@/components/charts/roi-trend-chart";
import { CheckField } from "@/components/form-fields";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { DataTable } from "@/components/data-table";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { ActionError, EmptyState, ErrorState, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { get, getBlob, post, put } from "@/lib/api/client";
import type { RoiBaseline, RoiDetails, RoiMetric, RoiMonth, RoiSummary } from "@/lib/api/types";
import { usePermissions } from "@/lib/auth/user";
import { saveBlob } from "@/lib/download";
import { formatNumber, num, titleCase } from "@/lib/utils";

export const HEADLINE_METRICS: Array<[string, string]> = [
  ["stockouts_avoided", "Stockouts avoided"],
  ["revenue_protected", "Revenue protected"],
  ["working_capital_freed", "Working capital freed"],
  ["forecast_accuracy_improvement", "Forecast accuracy change"],
];
export const EXTRA_METRICS: Array<[string, string]> = [
  ["stockouts_predicted", "Stockouts predicted"],
  ["excess_reduced", "Excess inventory reduced"],
];
const ALL_METRICS = [...HEADLINE_METRICS, ...EXTRA_METRICS];
/** Metrics for which a month-on-month change is meaningful (counts and revenue; the others are positions). */
const DELTA_METRICS = new Set(["stockouts_avoided", "revenue_protected", "stockouts_predicted"]);

/** "Estimated" rests on stated assumptions; "Measured" is read straight from stored data. */
export function labelText(label: string): string {
  if (label === "estimate") return "Estimated";
  if (label === "measured") return "Measured";
  return titleCase(label);
}

/** A metric value as text with its unit; "n/a" when it cannot be computed. */
export function metricValue(metric: Pick<RoiMetric, "value" | "unit" | "currency">): string {
  const n = num(metric.value);
  if (n === null) return "n/a";
  if (metric.unit === "money") return `${metric.currency ?? ""} ${formatNumber(n, 0)}`.trim();
  if (metric.unit === "percentage_points") return `${n >= 0 ? "+" : "-"}${Math.abs(n).toFixed(1)} pts`;
  return formatNumber(n, 0);
}

/** Month-on-month change in words (never colour alone); null when it does not apply. */
export function monthDelta(name: string, now: RoiMetric | undefined, before: RoiMetric | undefined): string | null {
  if (!DELTA_METRICS.has(name) || !now || !before) return null;
  const a = num(now.value);
  const b = num(before.value);
  if (a === null || b === null) return null;
  const diff = a - b;
  if (diff === 0) return "No change vs previous month";
  const text = formatNumber(Math.abs(diff), 0);
  const amount = now.unit === "money" && now.currency ? `${now.currency} ${text}` : text;
  return `${diff > 0 ? "Up" : "Down"} ${amount} vs previous month`;
}

/** Newest month first, for the month picker. */
export function monthOptions(months: Array<Pick<RoiMonth, "month">>): string[] {
  return months.map((m) => m.month).reverse();
}

/** The months with a value for one metric, oldest first (for the trend chart). */
export function trendPoints(months: RoiMonth[], name: string): Array<{ month: string; value: number }> {
  const points: Array<{ month: string; value: number }> = [];
  for (const m of months) {
    const value = num(m.metrics[name]?.value);
    if (value !== null) points.push({ month: m.month, value });
  }
  return points;
}

export function baselineText(b: RoiBaseline): string {
  const wmape = typeof b.forecast_wmape === "number" ? `, forecast WMAPE ${(b.forecast_wmape * 100).toFixed(1)}%` : "";
  return `Baseline captured ${b.as_of} (${b.source.replace(/_/g, " ").toLowerCase()}): inventory ${b.currency} ${formatNumber(b.inventory_value, 0)}, excess ${b.currency} ${formatNumber(b.excess_value, 0)}${wmape}.`;
}

/** A detail-table cell: records hold ids, dates, numbers and sometimes nested values. */
export function cellText(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

export function detailColumns(items: Array<Record<string, unknown>>): string[] {
  const keys: string[] = [];
  for (const item of items.slice(0, 50)) for (const key of Object.keys(item)) if (!keys.includes(key)) keys.push(key);
  return keys.slice(0, 12);
}

function MetricCard({ name, title, metric, before, icon }: { name: string; title: string; metric: RoiMetric | undefined; before: RoiMetric | undefined; icon: React.ReactNode }) {
  if (!metric) return <KpiCard label={title} value="n/a" icon={icon} />;
  const delta = monthDelta(name, metric, before);
  return (
    <KpiCard label={title} value={metricValue(metric)} hint={metric.method} icon={icon}>
      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
        <Badge variant={metric.label === "measured" ? "low" : "unknown"}>{labelText(metric.label)}</Badge>
        {delta && <span className="text-muted-foreground">{delta}</span>}
      </div>
      {metric.note && <p className="mt-1 text-xs text-muted-foreground">{metric.note}</p>}
    </KpiCard>
  );
}

function MetricDetails({ name, title, month }: { name: string; title: string; month: string }) {
  const [open, setOpen] = useState(false);
  const details = useQuery({
    queryKey: ["roi", "details", name, month],
    queryFn: () => get<RoiDetails>(`/roi/metrics/${name}/details`, { month, limit: 500 }),
    enabled: open,
  });
  return (
    <details className="rounded-lg border bg-card p-4" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer text-sm font-semibold">{title}: the records behind this number</summary>
      <div className="mt-3 space-y-3" aria-live="polite">
        {open && details.isPending && <Skeleton className="h-24" />}
        {open && details.isError && <ErrorState error={details.error} onRetry={() => details.refetch()} />}
        {details.data && <DetailsBody details={details.data} />}
      </div>
    </details>
  );
}

function DetailsBody({ details }: { details: RoiDetails }) {
  const columns = useMemo(() => detailColumns(details.items), [details.items]);
  return (
    <>
      <p className="text-sm text-muted-foreground">
        {labelText(details.label)}. {details.method}
      </p>
      {details.baseline && <p className="text-sm text-muted-foreground">{baselineText(details.baseline)}</p>}
      {details.items.length === 0 ? (
        <p className="text-sm">Nothing to show for this month.</p>
      ) : (
        <>
          <DataTable
            caption={`${details.title}: records for ${details.month}`}
            rows={details.items}
            rowKey={(_, i) => i}
            pageSize={10}
            columns={columns.map((key) => ({ key, header: titleCase(key), cell: (row: Record<string, unknown>) => cellText(row[key]) }))}
          />
          <p className="text-xs text-muted-foreground">
            {details.total} record(s); showing {details.items.length}.
          </p>
        </>
      )}
    </>
  );
}

const ICONS: Record<string, React.ReactNode> = {
  stockouts_avoided: <ShieldCheck />,
  revenue_protected: <Banknote />,
  working_capital_freed: <PiggyBank />,
  forecast_accuracy_improvement: <TrendingUp />,
  stockouts_predicted: <TrendingDown />,
  excess_reduced: <PiggyBank />,
};

function ReportSection({ month }: { month: string }) {
  const { canAdmin, canOwn } = usePermissions();
  const queryClient = useQueryClient();
  const [confirm, setConfirm] = useState(false);
  const pdf = useMutation({
    mutationFn: async () => saveBlob(await getBlob(`/roi/report.pdf?month=${encodeURIComponent(month)}`), `roi-summary-${month}.pdf`),
  });
  const settings = useQuery({ queryKey: ["roi", "settings"], queryFn: () => get<{ monthly_email: boolean }>("/roi/settings"), enabled: canAdmin });
  const email = useMutation({
    mutationFn: (enabled: boolean) => put<{ monthly_email: boolean }>("/roi/settings", { monthly_email: enabled }),
    onSuccess: (saved) => queryClient.setQueryData(["roi", "settings"], saved),
  });
  const recapture = useMutation({
    mutationFn: () => post<unknown>("/roi/baseline/recapture"),
    onSuccess: () => {
      setConfirm(false);
      void queryClient.invalidateQueries({ queryKey: ["roi"] });
    },
  });

  return (
    <section className="space-y-3" aria-labelledby="roi-report">
      <h2 id="roi-report" className="text-lg font-bold">
        Report
      </h2>
      <div className="flex flex-wrap items-center gap-3">
        <Button variant="outline" onClick={() => pdf.mutate()} disabled={pdf.isPending}>
          <FileDown aria-hidden="true" />
          {pdf.isPending ? "Preparing..." : "Download the PDF summary"}
        </Button>
        {canAdmin && settings.data && (
          <CheckField
            label="Email the monthly summary to owners and admins"
            checked={settings.data.monthly_email}
            disabled={email.isPending}
            onChange={(v) => email.mutate(v)}
          />
        )}
      </div>
      <ActionError error={pdf.error ?? email.error} />
      <div aria-live="polite">{email.isSuccess && <p className="text-sm text-muted-foreground">Saved.</p>}</div>

      {canOwn && (
        <Card>
          <CardHeader>
            <CardTitle>Reset the baseline</CardTitle>
            <CardDescription>
              Replaces the baseline with your figures as they are today. Use it after loading your full stock and demand history. Earlier improvements are then measured from the new baseline. This is recorded in the audit log.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            <Button variant="outline" onClick={() => setConfirm(true)}>
              Recapture baseline now
            </Button>
            <ActionError error={recapture.error} />
          </CardContent>
        </Card>
      )}
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Recapture the baseline?"
        description="Every improvement shown here is measured against the baseline. Replacing it changes the figures of all months. The key figures of the previous baseline stay in the audit log."
        confirmLabel="Recapture baseline"
        pending={recapture.isPending}
        onConfirm={() => recapture.mutate()}
      />
    </section>
  );
}

function RoiBody({ summary }: { summary: RoiSummary }) {
  const monthId = useId();
  const options = useMemo(() => monthOptions(summary.months), [summary.months]);
  const [picked, setPicked] = useState<string | null>(null);
  const [trendName, setTrendName] = useState("stockouts_avoided");
  const month = picked && options.includes(picked) ? picked : (options[0] ?? "");
  const index = summary.months.findIndex((m) => m.month === month);
  const data = summary.months[index];
  const previous = index > 0 ? summary.months[index - 1] : undefined;

  if (!data) return null;

  return (
    <div className="space-y-6">
      {summary.baseline ? (
        <p className="text-sm text-muted-foreground">{baselineText(summary.baseline)}</p>
      ) : (
        <Alert variant="info">
          <AlertDescription className="mt-0">
            No baseline yet. It is captured automatically after your first stock import (or from the first nightly snapshot), and improvements are measured against it.
          </AlertDescription>
        </Alert>
      )}

      <div className="space-y-1.5">
        <Label htmlFor={monthId}>Month</Label>
        <Select id={monthId} value={month} onChange={(e) => setPicked(e.target.value)} className="w-44">
          {options.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </Select>
      </div>

      {data.snapshot_days === 0 && (
        <Alert variant="warning">
          <AlertDescription className="mt-0">No nightly snapshots exist for this month, so there is nothing to measure yet.</AlertDescription>
        </Alert>
      )}

      <section aria-label="Headline figures" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {HEADLINE_METRICS.map(([name, title]) => (
          <MetricCard key={name} name={name} title={title} metric={data.metrics[name]} before={previous?.metrics[name]} icon={ICONS[name]} />
        ))}
      </section>
      <section aria-label="More figures" className="grid gap-4 sm:grid-cols-2">
        {EXTRA_METRICS.map(([name, title]) => (
          <MetricCard key={name} name={name} title={title} metric={data.metrics[name]} before={previous?.metrics[name]} icon={ICONS[name]} />
        ))}
      </section>
      <p className="text-xs text-muted-foreground">{summary.note}</p>

      <section className="space-y-2">
        <h2 className="text-lg font-bold">Trend</h2>
        <Tabs value={trendName} onValueChange={setTrendName}>
          <TabsList aria-label="Trend metric">
            {HEADLINE_METRICS.map(([name, title]) => (
              <TabsTrigger key={name} value={name}>
                {title}
              </TabsTrigger>
            ))}
          </TabsList>
          {HEADLINE_METRICS.map(([name, title]) => {
            const points = trendPoints(summary.months, name);
            const sample = summary.months.find((m) => m.metrics[name])?.metrics[name];
            return (
              <TabsContent key={name} value={name}>
                {points.length < 2 || !sample ? (
                  <p className="text-sm text-muted-foreground">The trend appears once at least two months have a value.</p>
                ) : (
                  <RoiTrendChart title={`${title} per month`} data={points} format={(v) => metricValue({ value: v, unit: sample.unit, currency: sample.currency })} />
                )}
              </TabsContent>
            );
          })}
        </Tabs>
      </section>

      <section className="space-y-2">
        <h2 className="text-lg font-bold">Where the numbers come from</h2>
        {ALL_METRICS.map(([name, title]) => (
          <MetricDetails key={`${name}-${month}`} name={name} title={title} month={month} />
        ))}
      </section>

      <ReportSection month={month} />
    </div>
  );
}

export function RoiPage() {
  const summary = useQuery({ queryKey: ["roi", "summary"], queryFn: () => get<RoiSummary>("/roi/summary") });
  return (
    <>
      <PageHeader
        title="Executive ROI"
        description="The money value of the platform, month by month. Figures marked Estimated rest on stated assumptions and are not audited results; Measured figures are read straight from stored data."
      />
      <QueryBoundary query={summary}>
        {(s) =>
          s.months.length === 0 ? (
            <EmptyState title="No ROI figures yet" description="Figures appear once the first nightly snapshot exists. Import your stock and demand history in Data Management to get started." icon={<TrendingUp className="size-8" />} />
          ) : (
            <RoiBody summary={s} />
          )
        }
      </QueryBoundary>
    </>
  );
}
