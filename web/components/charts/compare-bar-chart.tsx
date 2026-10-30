"use client";

import { Bar, BarChart, CartesianGrid, LabelList, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { DataTable } from "@/components/data-table";
import { AXIS_TICK, ChartFrame, GRID_STROKE, TOOLTIP_STYLE } from "./chart-frame";

export interface CompareDatum {
  name: string;
  value: number | null;
}

/** One metric across the compared scenarios, with a table alternative. `format` renders a value as text. */
export function CompareBarChart({ title, data, format }: { title: string; data: CompareDatum[]; format: (value: number | null) => string }) {
  const summary = data.map((d) => `${d.name}: ${format(d.value)}`).join("; ");
  const plotted = data.map((d) => ({ name: d.name, value: d.value ?? 0 }));
  return (
    <ChartFrame
      title={title}
      summary={summary}
      height={260}
      table={
        <DataTable
          caption={title}
          rows={data}
          rowKey={(d) => d.name}
          columns={[
            { key: "n", header: "Scenario", cell: (d) => d.name },
            { key: "v", header: "Value", align: "right", cell: (d) => format(d.value) },
          ]}
        />
      }
    >
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={plotted} margin={{ top: 20, right: 8, left: 0, bottom: 0 }} accessibilityLayer>
          <CartesianGrid stroke={GRID_STROKE} vertical={false} />
          <XAxis dataKey="name" tick={AXIS_TICK} tickLine={false} interval={0} />
          <YAxis tick={AXIS_TICK} tickLine={false} axisLine={false} width={56} />
          <Tooltip contentStyle={TOOLTIP_STYLE} cursor={{ fill: "var(--muted)" }} formatter={(v) => [format(Number(v)), title]} />
          <Bar dataKey="value" fill="var(--chart-1)" radius={[4, 4, 0, 0]}>
            <LabelList dataKey="value" position="top" fill="var(--foreground)" fontSize={12} formatter={(v: unknown) => format(Number(v))} />
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </ChartFrame>
  );
}
