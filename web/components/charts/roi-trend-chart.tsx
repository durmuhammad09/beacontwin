"use client";

import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { DataTable } from "@/components/data-table";
import { AXIS_TICK, ChartFrame, GRID_STROKE, TOOLTIP_STYLE } from "./chart-frame";

export interface TrendDatum {
  month: string;
  value: number;
}

/** One ROI metric per month, with a table alternative. `format` renders a value as text (units and currency included). */
export function RoiTrendChart({ title, data, format }: { title: string; data: TrendDatum[]; format: (value: number) => string }) {
  const summary = data.map((d) => `${d.month}: ${format(d.value)}`).join("; ");
  return (
    <ChartFrame
      title={title}
      summary={summary}
      height={260}
      table={
        <DataTable
          caption={title}
          rows={data}
          rowKey={(d) => d.month}
          columns={[
            { key: "m", header: "Month", cell: (d) => d.month },
            { key: "v", header: "Value", align: "right", cell: (d) => format(d.value) },
          ]}
        />
      }
    >
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 12, right: 8, left: 0, bottom: 0 }} accessibilityLayer>
          <CartesianGrid stroke={GRID_STROKE} vertical={false} />
          <XAxis dataKey="month" tick={AXIS_TICK} tickLine={false} />
          <YAxis tick={AXIS_TICK} tickLine={false} axisLine={false} width={64} />
          <Tooltip contentStyle={TOOLTIP_STYLE} cursor={{ fill: "var(--muted)" }} formatter={(v) => [format(Number(v)), title]} />
          <Bar dataKey="value" fill="var(--chart-1)" radius={[4, 4, 0, 0]} />
        </BarChart>
      </ResponsiveContainer>
    </ChartFrame>
  );
}
