"use client";

import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { DataTable } from "@/components/data-table";
import type { AccuracyTrendPoint } from "@/lib/api/types";
import { formatPercent } from "@/lib/utils";
import { AXIS_TICK, ChartFrame, GRID_STROKE, TOOLTIP_STYLE } from "./chart-frame";

export interface TrendDatum {
  as_of: string;
  wmape: number;
}

/** WMAPE as a percentage per day; days without a value (no demand yet) are left out. */
export function trendData(points: AccuracyTrendPoint[]): TrendDatum[] {
  return points.filter((p) => p.wmape !== null && Number.isFinite(p.wmape)).map((p) => ({ as_of: p.as_of, wmape: Math.round((p.wmape as number) * 1000) / 10 }));
}

export function AccuracyTrendChart({ points, windowDays }: { points: AccuracyTrendPoint[]; windowDays: number }) {
  const data = trendData(points);
  const first = data[0];
  const last = data[data.length - 1];
  const summary =
    first && last
      ? `${data.length} days from ${first.as_of} to ${last.as_of}. WMAPE went from ${first.wmape.toFixed(1)}% to ${last.wmape.toFixed(1)}%. Lower is better.`
      : "No trend yet.";

  return (
    <ChartFrame
      title={`WMAPE over time (${windowDays}-day window)`}
      description="Share of demand the forecasts missed by, per nightly evaluation. Lower is better."
      summary={summary}
      height={280}
      table={
        <DataTable
          caption="WMAPE by day"
          rows={data}
          rowKey={(d) => d.as_of}
          pageSize={15}
          columns={[
            { key: "d", header: "Date", cell: (d) => d.as_of },
            { key: "w", header: "WMAPE", align: "right", cell: (d) => formatPercent(d.wmape / 100, 1) },
          ]}
        />
      }
    >
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 8, right: 12, left: -8, bottom: 0 }} accessibilityLayer>
          <CartesianGrid stroke={GRID_STROKE} vertical={false} />
          <XAxis dataKey="as_of" tick={AXIS_TICK} tickLine={false} minTickGap={32} />
          <YAxis tick={AXIS_TICK} tickLine={false} axisLine={false} unit="%" domain={[0, "auto"]} />
          <Tooltip contentStyle={TOOLTIP_STYLE} formatter={(v) => [`${Number(v).toFixed(1)}%`, "WMAPE"]} />
          <Line type="monotone" dataKey="wmape" name="WMAPE %" stroke="var(--chart-1)" strokeWidth={2} dot={data.length < 30} />
        </LineChart>
      </ResponsiveContainer>
    </ChartFrame>
  );
}
