"use client";

import { Area, Bar, CartesianGrid, ComposedChart, Legend, Line, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { AXIS_TICK, ChartFrame, GRID_STROKE, LEGEND_PROPS, TOOLTIP_STYLE } from "./chart-frame";

export interface SimulationDatum {
  day: number;
  inventory: number;
  received: number;
  lost: number;
  p10?: number;
  band?: number;
}

export function SimulationChart({
  data,
  reorderPoint,
  disruptionEnd,
  summary,
}: {
  data: SimulationDatum[];
  reorderPoint: number | null;
  disruptionEnd: number | null;
  summary: string;
}) {
  return (
    <ChartFrame title="Projected inventory" description="Expected inventory per day, with the P10-P90 range when Monte Carlo runs are on." summary={summary} height={420}>
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={data} margin={{ top: 8, right: 12, left: -8, bottom: 16 }} accessibilityLayer>
          <CartesianGrid stroke={GRID_STROKE} vertical={false} />
          <XAxis dataKey="day" tick={AXIS_TICK} tickLine={false} label={{ value: "Day", position: "insideBottom", offset: -8, fill: "var(--chart-axis)" }} />
          <YAxis tick={AXIS_TICK} tickLine={false} axisLine={false} />
          <Tooltip contentStyle={TOOLTIP_STYLE} />
          <Legend {...LEGEND_PROPS} verticalAlign="top" />
          {disruptionEnd !== null && <ReferenceArea x1={1} x2={disruptionEnd} fill="var(--chart-high)" fillOpacity={0.08} label={{ value: "Disruption", fill: "var(--chart-axis)", fontSize: 12 }} />}
          {data.some((d) => d.band !== undefined) && (
            <>
              <Area dataKey="p10" stackId="mc" stroke="none" fill="transparent" legendType="none" isAnimationActive={false} />
              <Area dataKey="band" stackId="mc" stroke="none" fill="var(--chart-1)" fillOpacity={0.18} name="P10-P90 range" isAnimationActive={false} />
            </>
          )}
          <Bar dataKey="received" name="Deliveries" fill="var(--chart-low)" fillOpacity={0.6} isAnimationActive={false} />
          <Bar dataKey="lost" name="Lost sales" fill="var(--chart-high)" fillOpacity={0.8} isAnimationActive={false} />
          <Line type="monotone" dataKey="inventory" name="Expected inventory" stroke="var(--chart-1)" strokeWidth={3} dot={{ r: 2 }} isAnimationActive={false} />
          {reorderPoint !== null && <ReferenceLine y={reorderPoint} stroke="var(--chart-medium)" strokeDasharray="4 4" label={{ value: "Reorder point", fill: "var(--chart-axis)", fontSize: 12, position: "insideTopLeft" }} />}
        </ComposedChart>
      </ResponsiveContainer>
    </ChartFrame>
  );
}