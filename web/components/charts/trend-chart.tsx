"use client";

import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { SnapshotSummaryPoint } from "@/lib/api/types";
import { AXIS_TICK, ChartFrame, GRID_STROKE, LEGEND_PROPS, TOOLTIP_STYLE } from "./chart-frame";

export function RiskTrendChart({ points }: { points: SnapshotSummaryPoint[] }) {
  const first = points[0];
  const last = points[points.length - 1];
  const summary =
    first && last
      ? `${points.length} nightly snapshots from ${first.snapshot_date} to ${last.snapshot_date}. High-risk products went from ${first.high_risk} to ${last.high_risk}; products to reorder now from ${first.reorder_now} to ${last.reorder_now}.`
      : "No snapshots.";

  return (
    <ChartFrame title="Risk over time" description="Nightly snapshots: how many products are at risk." summary={summary} height={280}>
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={points} margin={{ top: 8, right: 12, left: -16, bottom: 0 }} accessibilityLayer>
          <CartesianGrid stroke={GRID_STROKE} vertical={false} />
          <XAxis dataKey="snapshot_date" tick={AXIS_TICK} tickLine={false} minTickGap={32} />
          <YAxis allowDecimals={false} tick={AXIS_TICK} tickLine={false} axisLine={false} />
          <Tooltip contentStyle={TOOLTIP_STYLE} />
          <Legend {...LEGEND_PROPS} />
          <Line type="monotone" dataKey="high_risk" name="High risk" stroke="var(--chart-high)" strokeWidth={2} dot={false} />
          <Line type="monotone" dataKey="medium_risk" name="Medium risk" stroke="var(--chart-medium)" strokeWidth={2} strokeDasharray="6 3" dot={false} />
          <Line type="monotone" dataKey="stockout_high" name="Stockout high" stroke="var(--chart-2)" strokeWidth={2} strokeDasharray="2 3" dot={false} />
          <Line type="monotone" dataKey="reorder_now" name="Reorder now" stroke="var(--chart-1)" strokeWidth={2} dot={false} />
        </LineChart>
      </ResponsiveContainer>
    </ChartFrame>
  );
}