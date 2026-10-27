import { CircleAlert, CircleCheck, CircleHelp, OctagonAlert, TriangleAlert } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { normalizeRisk, type RiskLevel } from "@/lib/risk";

const VARIANT = { CRITICAL: "high", HIGH: "high", MEDIUM: "medium", LOW: "low", UNKNOWN: "unknown" } as const;
const ICON = { CRITICAL: OctagonAlert, HIGH: TriangleAlert, MEDIUM: CircleAlert, LOW: CircleCheck, UNKNOWN: CircleHelp } as const;

/** Colour is never the only signal: every level also has its own icon and a text label. */
export function RiskBadge({ risk }: { risk: string | null | undefined }) {
  const level: RiskLevel = normalizeRisk(risk);
  const Icon = ICON[level];
  return (
    <Badge variant={VARIANT[level]}>
      <Icon className="size-3.5" aria-hidden="true" />
      {level.charAt(0) + level.slice(1).toLowerCase()}
    </Badge>
  );
}