import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/card";

/**
 * Wraps a chart: a visible title, a plain-language summary for screen readers (the SVG itself is hidden from them),
 * and an optional data table behind a disclosure so the numbers are available without the picture.
 */
export function ChartFrame({
  title,
  description,
  summary,
  table,
  children,
  height = 300,
}: {
  title: string;
  description?: string;
  summary: string;
  table?: React.ReactNode;
  children: React.ReactNode;
  height?: number;
}) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        {description && <CardDescription>{description}</CardDescription>}
      </CardHeader>
      <CardContent>
        <figure>
          <div role="img" aria-label={`${title}. ${summary}`} style={{ height }} className="w-full">
            {children}
          </div>
          <figcaption className="sr-only">{summary}</figcaption>
        </figure>
        {table && (
          <details className="mt-3 text-sm">
            <summary className="cursor-pointer font-medium text-primary">View data as a table</summary>
            <div className="mt-2">{table}</div>
          </details>
        )}
      </CardContent>
    </Card>
  );
}

export const AXIS_TICK = { fill: "var(--chart-axis)", fontSize: 12 };
export const GRID_STROKE = "var(--chart-grid)";
export const TOOLTIP_STYLE = {
  background: "var(--card)",
  border: "1px solid var(--border)",
  borderRadius: 8,
  color: "var(--card-foreground)",
  fontSize: 13,
};

/**
 * Shared legend settings: series in the order the chart draws them (Recharts 3 sorts legend entries alphabetically by
 * default, which put "Low" between "High" and "Medium"), with labels in the text colour rather than the series colour.
 */
export const LEGEND_PROPS = {
  itemSorter: null,
  formatter: (value: string) => <span style={{ color: "var(--foreground)" }}>{value}</span>,
};
