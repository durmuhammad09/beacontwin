"use client";

import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { DataTable } from "@/components/data-table";
import { AXIS_TICK, ChartFrame, GRID_STROKE, LEGEND_PROPS, TOOLTIP_STYLE } from "./chart-frame";

export interface BarSeries {
  key: string;
  label: string;
  /** A design token, e.g. "var(--chart-1)". */
  color: string;
}

export type SeriesDatum = { name: string } & Record<string, string | number | null>;

function cell(value: string | number | null | undefined, format: (v: number) => string): string {
  return typeof value === "number" ? format(value) : "—";
}

/** Grouped or stacked bars of several series per category, with a legend, a text summary and a table alternative. */
export function SeriesBarChart({
  title,
  description,
  data,
  series,
  stacked = false,
  unit,
  format,
  height = 320,
}: {
  title: string;
  description?: string;
  data: SeriesDatum[];
  series: BarSeries[];
  stacked?: boolean;
  /** Axis meaning, e.g. "USD" or "tCO2e". Shown in the summary and the table headers. */
  unit: string;
  format: (value: number) => string;
  height?: number;
}) {
  const summary = `${stacked ? "Stacked" : "Grouped"} bars in ${unit} for ${data.length} item(s): ${data
    .slice(0, 8)
    .map((d) => `${d.name}: ${series.map((s) => `${s.label} ${cell(d[s.key], format)}`).join(", ")}`)
    .join("; ")}${data.length > 8 ? "; more in the table" : ""}.`;
  // Missing values are drawn as nothing, never as zero.
  const plotted = data.map((d) => Object.fromEntries(Object.entries(d).map(([k, v]) => [k, v ?? undefined])));

  return (
    <ChartFrame
      title={title}
      description={description}
      summary={summary}
      height={height}
      table={
        <DataTable
          caption={`${title} (${unit})`}
          rows={data}
          rowKey={(d) => d.name}
          pageSize={15}
          columns={[
            { key: "name", header: "Item", cell: (d) => d.name },
            ...series.map((s) => ({ key: s.key, header: `${s.label} (${unit})`, align: "right" as const, cell: (d: SeriesDatum) => cell(d[s.key], format) })),
          ]}
        />
      }
    >
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={plotted} margin={{ top: 8, right: 8, left: 0, bottom: 0 }} accessibilityLayer>
          <CartesianGrid stroke={GRID_STROKE} vertical={false} />
          <XAxis dataKey="name" tick={AXIS_TICK} tickLine={false} interval={0} angle={-30} textAnchor="end" height={64} />
          <YAxis tick={AXIS_TICK} tickLine={false} axisLine={false} width={64} />
          <Tooltip contentStyle={TOOLTIP_STYLE} cursor={{ fill: "var(--muted)" }} formatter={(v) => format(Number(v))} />
          <Legend {...LEGEND_PROPS} wrapperStyle={{ fontSize: 12 }} />
          {series.map((s) => (
            <Bar key={s.key} dataKey={s.key} name={s.label} fill={s.color} stackId={stacked ? "total" : undefined} radius={stacked ? 0 : [4, 4, 0, 0]} />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </ChartFrame>
  );
}
