"use client";

import { CartesianGrid, Legend, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis, ZAxis } from "recharts";
import { DataTable } from "@/components/data-table";
import { AXIS_TICK, ChartFrame, GRID_STROKE, LEGEND_PROPS, TOOLTIP_STYLE } from "./chart-frame";

export interface CostEmissionPoint {
  name: string;
  cost: number;
  kgco2e: number;
  current: boolean;
}

/** Cost against estimated emissions per unit, one point per supplier. The current supplier has its own series (and shape), so colour is never the only cue. */
export function CostEmissionsScatter({ title, points, currency }: { title: string; points: CostEmissionPoint[]; currency: string }) {
  const current = points.filter((p) => p.current);
  const others = points.filter((p) => !p.current);
  const summary = points.map((p) => `${p.name}${p.current ? " (current)" : ""}: ${p.cost.toFixed(2)} ${currency}, ${p.kgco2e.toFixed(3)} kgCO2e`).join("; ");
  return (
    <ChartFrame
      title={title}
      description="Estimated emissions. Lower left is cheaper and cleaner."
      summary={summary}
      height={380}
      table={
        <DataTable
          caption={title}
          rows={points}
          rowKey={(p) => p.name}
          columns={[
            { key: "n", header: "Supplier", cell: (p) => p.name },
            { key: "c", header: "Current supplier", cell: (p) => (p.current ? "Yes" : "No") },
            { key: "l", header: `Landed cost (${currency})`, align: "right", cell: (p) => p.cost.toFixed(2) },
            { key: "e", header: "kgCO2e per unit (est.)", align: "right", cell: (p) => p.kgco2e.toFixed(3) },
          ]}
        />
      }
    >
      <ResponsiveContainer width="100%" height="100%">
        <ScatterChart margin={{ top: 12, right: 16, left: 0, bottom: 24 }} accessibilityLayer>
          <CartesianGrid stroke={GRID_STROKE} />
          <XAxis type="number" dataKey="cost" name="Landed cost" tick={AXIS_TICK} tickLine={false} label={{ value: `Landed cost per unit (${currency})`, position: "insideBottom", offset: -12, fill: "var(--chart-axis)", fontSize: 12 }} />
          <YAxis type="number" dataKey="kgco2e" name="kgCO2e per unit" tick={AXIS_TICK} tickLine={false} axisLine={false} width={64} />
          <ZAxis range={[110, 110]} />
          <Tooltip contentStyle={TOOLTIP_STYLE} cursor={{ strokeDasharray: "3 3" }} formatter={(v, name) => [Number(v).toFixed(3), String(name)]} labelFormatter={() => ""} />
          <Legend {...LEGEND_PROPS} wrapperStyle={{ fontSize: 12 }} />
          <Scatter name="Current supplier" data={current} fill="var(--chart-1)" shape="diamond" />
          <Scatter name="Alternatives" data={others} fill="var(--chart-medium)" shape="circle" />
        </ScatterChart>
      </ResponsiveContainer>
    </ChartFrame>
  );
}
