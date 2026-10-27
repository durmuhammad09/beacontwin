"use client";

import { Bar, BarChart, CartesianGrid, Cell, LabelList, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { RISK_CHART_COLOR, RISK_ORDER, type RiskLevel } from "@/lib/risk";
import { AXIS_TICK, ChartFrame, GRID_STROKE, TOOLTIP_STYLE } from "./chart-frame";

export function RiskBarChart({ title, counts }: { title: string; counts: Partial<Record<string, number>> }) {
  const data = RISK_ORDER.filter((level) => (counts[level] ?? 0) > 0).map((level) => ({ level: level as RiskLevel, count: counts[level] ?? 0 }));
  const summary = data.length ? data.map((d) => `${d.count} ${d.level.toLowerCase()}`).join(", ") : "No data.";

  return (
    <ChartFrame title={title} summary={summary} height={240}>
      {data.length === 0 ? (
        <p className="flex h-full items-center justify-center text-sm text-muted-foreground">No data</p>
      ) : (
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={data} margin={{ top: 16, right: 8, left: -16, bottom: 0 }} accessibilityLayer>
            <CartesianGrid stroke={GRID_STROKE} vertical={false} />
            <XAxis dataKey="level" tick={AXIS_TICK} tickLine={false} />
            <YAxis allowDecimals={false} tick={AXIS_TICK} tickLine={false} axisLine={false} />
            <Tooltip contentStyle={TOOLTIP_STYLE} cursor={{ fill: "var(--muted)" }} />
            <Bar dataKey="count" name="Products" radius={[4, 4, 0, 0]}>
              {data.map((d) => (
                <Cell key={d.level} fill={RISK_CHART_COLOR[d.level]} />
              ))}
              <LabelList dataKey="count" position="top" fill="var(--foreground)" fontSize={12} />
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      )}
    </ChartFrame>
  );
}