"use client";

import { CartesianGrid, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis, ZAxis, Legend } from "recharts";
import type { SupplierRiskRow } from "@/lib/api/types";
import { normalizeRisk, RISK_CHART_COLOR } from "@/lib/risk";
import { num } from "@/lib/utils";
import { AXIS_TICK, ChartFrame, GRID_STROKE, LEGEND_PROPS, TOOLTIP_STYLE } from "./chart-frame";

export function SupplierScatter({ rows }: { rows: SupplierRiskRow[] }) {
  const series = (["HIGH", "MEDIUM", "LOW"] as const).map((level) => ({
    level,
    data: rows
      .filter((r) => normalizeRisk(r.risk) === level || (level === "HIGH" && normalizeRisk(r.risk) === "CRITICAL"))
      .map((r) => ({ name: r.supplier_name, leadTime: num(r.lead_time) ?? 0, reliability: (num(r.reliability) ?? 0) * 100, products: r.products_supplied })),
  }));
  const summary = `${rows.length} suppliers plotted by lead time and reliability; ${series.map((s) => `${s.data.length} ${s.level.toLowerCase()} risk`).join(", ")}.`;

  return (
    <ChartFrame title="Lead time vs reliability" description="Bubble size = products supplied." summary={summary} height={380}>
      <ResponsiveContainer width="100%" height="100%">
        <ScatterChart margin={{ top: 8, right: 16, left: -4, bottom: 20 }} accessibilityLayer>
          <CartesianGrid stroke={GRID_STROKE} />
          <XAxis type="number" dataKey="leadTime" name="Lead time" unit=" d" tick={AXIS_TICK} label={{ value: "Lead time (days)", position: "insideBottom", offset: -10, fill: "var(--chart-axis)" }} />
          <YAxis type="number" dataKey="reliability" name="Reliability" unit="%" tick={AXIS_TICK} domain={[0, 100]} />
          <ZAxis type="number" dataKey="products" range={[60, 400]} name="Products" />
          <Tooltip contentStyle={TOOLTIP_STYLE} cursor={{ strokeDasharray: "3 3" }} />
          <Legend {...LEGEND_PROPS} verticalAlign="top" wrapperStyle={{ paddingBottom: 8 }} />
          {series.map((s) => (
            <Scatter key={s.level} name={s.level.charAt(0) + s.level.slice(1).toLowerCase()} data={s.data} fill={RISK_CHART_COLOR[s.level]} fillOpacity={0.85} isAnimationActive={false} />
          ))}
        </ScatterChart>
      </ResponsiveContainer>
    </ChartFrame>
  );
}