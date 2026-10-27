"use client";

import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { AXIS_TICK, ChartFrame, GRID_STROKE, TOOLTIP_STYLE } from "./chart-frame";

/** Bins coverage days (capped at `cap`) into equal-width buckets. Exported for tests. */
export function binCoverage(values: number[], cap = 60, width = 2): Array<{ range: string; products: number }> {
  const bins = Math.ceil(cap / width);
  const counts = new Array<number>(bins).fill(0);
  for (const value of values) {
    const index = Math.min(bins - 1, Math.max(0, Math.floor(Math.min(value, cap - 0.0001) / width)));
    counts[index] = (counts[index] ?? 0) + 1;
  }
  return counts.map((products, i) => ({
    range: i === bins - 1 ? `${i * width}+` : `${i * width}-${(i + 1) * width}`,
    products,
  }));
}

export function CoverageHistogram({ values }: { values: number[] }) {
  const data = binCoverage(values);
  const low = values.filter((v) => v < 14).length;
  const summary = `${values.length} products with coverage data; ${low} have less than 14 days of stock. Values above 60 days are grouped together.`;

  return (
    <ChartFrame title="Coverage distribution" description="Days of stock, capped at 60." summary={summary} height={240}>
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 8, right: 8, left: -16, bottom: 0 }} accessibilityLayer>
          <CartesianGrid stroke={GRID_STROKE} vertical={false} />
          <XAxis dataKey="range" tick={AXIS_TICK} tickLine={false} interval={4} />
          <YAxis allowDecimals={false} tick={AXIS_TICK} tickLine={false} axisLine={false} />
          <Tooltip contentStyle={TOOLTIP_STYLE} cursor={{ fill: "var(--muted)" }} />
          <Bar dataKey="products" name="Products" fill="var(--chart-1)" radius={[3, 3, 0, 0]} isAnimationActive={false} />
        </BarChart>
      </ResponsiveContainer>
    </ChartFrame>
  );
}