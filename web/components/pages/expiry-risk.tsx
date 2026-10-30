"use client";

import { useQuery } from "@tanstack/react-query";
import { Boxes, CircleAlert, Coins, Hourglass, OctagonAlert, TriangleAlert, CircleCheck } from "lucide-react";
import { useState } from "react";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { AXIS_TICK, ChartFrame, GRID_STROKE, TOOLTIP_STYLE } from "@/components/charts/chart-frame";
import { DataTable, type Column } from "@/components/data-table";
import { SelectField } from "@/components/form-fields";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { EmptyState, QueryBoundary } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useFilters } from "@/hooks/use-filters";
import { get } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import type { ExpiryLotRow, ExpiryReport } from "@/lib/api/types";
import { formatDate, formatNumber, num } from "@/lib/utils";

type Lot = components["schemas"]["LotOut"];

export const LOOKAHEAD_DAYS = [7, 14, 30, 60, 90, 180, 365] as const;

export interface ExpiryChartPoint {
  date: string;
  expired: number;
  atRisk: number;
}

/** Units at risk per expiry date, split into already expired and still at risk (sorted by date). */
export function expiryChartData(lots: ExpiryLotRow[]): ExpiryChartPoint[] {
  const byDate = new Map<string, ExpiryChartPoint>();
  for (const lot of lots) {
    const point = byDate.get(lot.expiry_date) ?? { date: lot.expiry_date, expired: 0, atRisk: 0 };
    const qty = num(lot.at_risk_quantity) ?? 0;
    if (lot.status === "EXPIRED") point.expired += qty;
    else point.atRisk += qty;
    byDate.set(lot.expiry_date, point);
  }
  return [...byDate.values()].sort((a, b) => a.date.localeCompare(b.date));
}

/** "WH1 120, WH2 40" for the lots-on-hand table. */
export function balancesText(lot: Pick<Lot, "balances">): string {
  return lot.balances.map((b) => `${b.location_code} ${formatNumber(b.on_hand)}`).join(", ");
}

export function expiryStatusLabel(status: string): string {
  return status === "AT_RISK" ? "At risk" : status === "NO_EXPIRY" ? "No expiry" : status.charAt(0) + status.slice(1).toLowerCase();
}

function StatusBadge({ status }: { status: string }) {
  if (status === "EXPIRED") {
    return (
      <Badge variant="high">
        <OctagonAlert className="size-3.5" aria-hidden="true" />
        Expired
      </Badge>
    );
  }
  if (status === "AT_RISK") {
    return (
      <Badge variant="medium">
        <TriangleAlert className="size-3.5" aria-hidden="true" />
        At risk
      </Badge>
    );
  }
  return (
    <Badge variant={status === "OK" ? "low" : "unknown"}>
      <CircleCheck className="size-3.5" aria-hidden="true" />
      {expiryStatusLabel(status)}
    </Badge>
  );
}

const riskColumns: Column<ExpiryLotRow>[] = [
  { key: "status", header: "Status", cell: (r) => <StatusBadge status={r.status} />, sort: (r) => r.status },
  { key: "exp", header: "Expires", cell: (r) => formatDate(r.expiry_date), sort: (r) => r.expiry_date },
  { key: "days", header: "Days", align: "right", cell: (r) => formatNumber(r.days_to_expiry), sort: (r) => r.days_to_expiry },
  { key: "code", header: "Code", cell: (r) => r.product_code, sort: (r) => r.product_code },
  { key: "name", header: "Product", cell: (r) => r.product_name, sort: (r) => r.product_name },
  { key: "loc", header: "Location", cell: (r) => r.location_code, sort: (r) => r.location_code },
  { key: "lot", header: "Lot", cell: (r) => r.lot_code, sort: (r) => r.lot_code },
  { key: "oh", header: "On hand", align: "right", cell: (r) => formatNumber(r.on_hand), sort: (r) => num(r.on_hand) },
  { key: "use", header: "Used before expiry", align: "right", cell: (r) => formatNumber(r.expected_use), sort: (r) => num(r.expected_use) },
  { key: "risk", header: "At risk", align: "right", cell: (r) => formatNumber(r.at_risk_quantity), sort: (r) => num(r.at_risk_quantity) },
  { key: "val", header: "Value at risk", align: "right", cell: (r) => formatNumber(r.at_risk_value), sort: (r) => num(r.at_risk_value) },
  { key: "dd", header: "Daily demand", align: "right", cell: (r) => formatNumber(r.daily_demand, 2), sort: (r) => num(r.daily_demand) },
];

const chartTableColumns: Column<ExpiryChartPoint>[] = [
  { key: "date", header: "Expiry date", cell: (r) => formatDate(r.date) },
  { key: "expired", header: "Expired units", align: "right", cell: (r) => formatNumber(r.expired) },
  { key: "atRisk", header: "At-risk units", align: "right", cell: (r) => formatNumber(r.atRisk) },
];

function ExpiryChart({ lots }: { lots: ExpiryLotRow[] }) {
  const data = expiryChartData(lots);
  const total = data.reduce((sum, d) => sum + d.expired + d.atRisk, 0);
  const summary = `${formatNumber(total)} units at risk over ${data.length} expiry date${data.length === 1 ? "" : "s"}, from ${data[0]?.date ?? "none"} to ${data[data.length - 1]?.date ?? "none"}.`;
  return (
    <ChartFrame
      title="Units at risk by expiry date"
      summary={summary}
      height={300}
      table={<DataTable caption="Units at risk by expiry date" columns={chartTableColumns} rows={data} rowKey={(r) => r.date} />}
    >
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 8, right: 12, left: -8, bottom: 0 }} accessibilityLayer>
          <CartesianGrid stroke={GRID_STROKE} vertical={false} />
          <XAxis dataKey="date" tick={AXIS_TICK} tickLine={false} minTickGap={24} />
          <YAxis allowDecimals={false} tick={AXIS_TICK} tickLine={false} axisLine={false} />
          <Tooltip contentStyle={TOOLTIP_STYLE} cursor={{ fill: "var(--muted)" }} />
          <Legend />
          <Bar dataKey="expired" name="Expired" stackId="units" fill="var(--chart-high)" />
          <Bar dataKey="atRisk" name="At risk" stackId="units" fill="var(--chart-medium)" radius={[4, 4, 0, 0]} />
        </BarChart>
      </ResponsiveContainer>
    </ChartFrame>
  );
}

const lotColumns: Column<Lot>[] = [
  { key: "code", header: "Code", cell: (r) => r.product_code, sort: (r) => r.product_code },
  { key: "lot", header: "Lot", cell: (r) => r.lot_code, sort: (r) => r.lot_code },
  { key: "exp", header: "Expires", cell: (r) => formatDate(r.expiry_date), sort: (r) => r.expiry_date },
  { key: "status", header: "Status", cell: (r) => <StatusBadge status={r.status} />, sort: (r) => r.status },
  { key: "days", header: "Days", align: "right", cell: (r) => formatNumber(r.days_to_expiry), sort: (r) => r.days_to_expiry },
  { key: "oh", header: "On hand", align: "right", cell: (r) => formatNumber(r.on_hand), sort: (r) => num(r.on_hand) },
  { key: "by", header: "By location", cell: (r) => balancesText(r), className: "min-w-48" },
];

function LotsOnHand({ locationId }: { locationId: number | null }) {
  const query = useQuery({ queryKey: ["lots", locationId], queryFn: () => get<Lot[]>("/lots", { location_id: locationId, limit: 1000 }) });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Lots on hand</CardTitle>
        <CardDescription>Every lot with stock, soonest expiry first.</CardDescription>
      </CardHeader>
      <CardContent>
        <QueryBoundary query={query} skeleton={<div className="h-40 animate-pulse rounded-xl bg-muted" aria-busy="true" />}>
          {(lots) =>
            lots.length === 0 ? (
              <EmptyState icon={<Boxes className="size-8" />} title="No lot-tracked stock yet" description="Switch on lot tracking for a product in Data Management, then receive stock with a lot code and expiry date." />
            ) : (
              <DataTable caption="Lots on hand" columns={lotColumns} rows={lots} rowKey={(r) => r.id} />
            )
          }
        </QueryBoundary>
      </CardContent>
    </Card>
  );
}

function Report({ report, days }: { report: ExpiryReport; days: number }) {
  const s = report.summary;
  const currency = report.base_currency ?? "";
  return (
    <div className="space-y-6">
      <section aria-label="Key figures" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard label="Lots at risk" value={formatNumber(s.lots_at_risk)} icon={<Hourglass />} />
        <KpiCard label="Units at risk" value={formatNumber(s.quantity_at_risk)} icon={<Boxes />} />
        <KpiCard
          label={`Value at risk${currency ? ` (${currency})` : ""}`}
          value={formatNumber(s.value_at_risk)}
          icon={<Coins />}
          hint={s.value_complete ? "At unit cost." : "At unit cost. Some products have no cost recorded."}
        />
        <KpiCard label="Already expired" value={`${formatNumber(s.expired_lots)} lot(s)`} icon={<CircleAlert />} hint={`${formatNumber(s.expired_quantity)} units to write off.`} />
      </section>

      {report.lots.length === 0 ? (
        <EmptyState icon={<CircleCheck className="size-8" />} title={`No lot is expected to expire unused in the next ${days} days`} description="Try a longer look-ahead, or check that lot tracking is on for your perishable products." />
      ) : (
        <>
          <ExpiryChart lots={report.lots} />
          <Card>
            <CardHeader>
              <CardTitle>Lots at risk</CardTitle>
              <CardDescription>Assumes demand takes the earliest-expiring lot first (FEFO).</CardDescription>
            </CardHeader>
            <CardContent className="space-y-2">
              <DataTable caption="Lots expected to expire unused" columns={riskColumns} rows={report.lots} rowKey={(r) => `${r.lot_id}-${r.location_id}`} />
              <p className="text-xs text-muted-foreground">
                Write off expired lots with an adjustment, reason Expiry, and the lot code (Data Management, Stock Movements). Move or promote lots at risk before they expire.
              </p>
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}

export function ExpiryRiskPage() {
  const { filters } = useFilters();
  const [days, setDays] = useState<number>(30);
  const query = useQuery({
    queryKey: ["expiry-risk", filters.locationId, days],
    queryFn: () => get<ExpiryReport>("/expiry-risk", { location_id: filters.locationId, days }),
  });

  return (
    <>
      <PageHeader
        title="Expiry risk"
        description="Stock of lot-tracked products that will expire before it is used, if demand takes the earliest-expiring lot first (FEFO), plus lots already expired."
      />
      <div className="space-y-6">
        <div className="max-w-xs">
          <SelectField label="Look ahead" value={String(days)} onChange={(v) => setDays(Number(v))} options={LOOKAHEAD_DAYS.map((d): [string, string] => [String(d), `${d} days`])} />
        </div>
        <QueryBoundary query={query}>{(report) => <Report report={report} days={days} />}</QueryBoundary>
        <LotsOnHand locationId={filters.locationId} />
      </div>
    </>
  );
}
