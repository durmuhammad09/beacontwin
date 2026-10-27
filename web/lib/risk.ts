export const RISK_ORDER = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"] as const;
export type RiskLevel = (typeof RISK_ORDER)[number];

export function normalizeRisk(value: string | null | undefined): RiskLevel {
  const upper = (value ?? "UNKNOWN").toUpperCase();
  return (RISK_ORDER as readonly string[]).includes(upper) ? (upper as RiskLevel) : "UNKNOWN";
}

export function riskRank(value: string | null | undefined): number {
  return RISK_ORDER.indexOf(normalizeRisk(value));
}

export function riskCounts<T>(rows: T[], pick: (row: T) => string | null | undefined): Record<RiskLevel, number> {
  const counts: Record<RiskLevel, number> = { CRITICAL: 0, HIGH: 0, MEDIUM: 0, LOW: 0, UNKNOWN: 0 };
  for (const row of rows) counts[normalizeRisk(pick(row))] += 1;
  return counts;
}

/** Chart colour tokens (defined per theme in globals.css; each has >= 3:1 contrast on the page background). */
export const RISK_CHART_COLOR: Record<RiskLevel, string> = {
  CRITICAL: "var(--chart-critical)",
  HIGH: "var(--chart-high)",
  MEDIUM: "var(--chart-medium)",
  LOW: "var(--chart-low)",
  UNKNOWN: "var(--chart-unknown)",
};