"use client";

import { Area, CartesianGrid, ComposedChart, Legend, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { AXIS_TICK, ChartFrame, GRID_STROKE, LEGEND_PROPS, TOOLTIP_STYLE } from "./chart-frame";

export interface ForecastDatum {
  x: string | number;
  actual?: number;
  forecast?: number;
  lower?: number;
  /** upper - lower, for the stacked interval band. */
  band?: number;
}

export function ForecastChart({ title, data, summary, unit = "Units per day" }: { title: string; data: ForecastDatum[]; summary: string; unit?: string }) {
  return (
    <ChartFrame title={title} summary={summary} height={380} description={`${unit}. The shaded band is the 95% interval.`}>
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={data} margin={{ top: 8, right: 12, left: -8, bottom: 0 }} accessibilityLayer>
          <CartesianGrid stroke={GRID_STROKE} vertical={false} />
          <XAxis dataKey="x" tick={AXIS_TICK} tickLine={false} minTickGap={32} />
          <YAxis tick={AXIS_TICK} tickLine={false} axisLine={false} />
          <Tooltip contentStyle={TOOLTIP_STYLE} />
          <Legend {...LEGEND_PROPS} />
          <Area type="monotone" dataKey="lower" stackId="interval" stroke="none" fill="transparent" legendType="none" name="Lower bound" isAnimationActive={false} />
          <Area type="monotone" dataKey="band" stackId="interval" stroke="none" fill="var(--chart-2)" fillOpacity={0.2} name="95% interval" isAnimationActive={false} />
          <Line type="monotone" dataKey="actual" name="Actual demand" stroke="var(--chart-1)" strokeWidth={2} dot={{ r: 2 }} connectNulls={false} isAnimationActive={false} />
          <Line type="monotone" dataKey="forecast" name="Forecast" stroke="var(--chart-2)" strokeWidth={3} strokeDasharray="7 4" dot={{ r: 2 }} isAnimationActive={false} />
        </ComposedChart>
      </ResponsiveContainer>
    </ChartFrame>
  );
}