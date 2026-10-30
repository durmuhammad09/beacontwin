import { Info, OctagonAlert, TriangleAlert } from "lucide-react";
import { Badge } from "@/components/ui/badge";

const CONFIG = {
  CRITICAL: { variant: "high", Icon: OctagonAlert, label: "Critical" },
  WARNING: { variant: "medium", Icon: TriangleAlert, label: "Warning" },
  INFO: { variant: "unknown", Icon: Info, label: "Info" },
} as const;

export function severityLabel(severity: string | null | undefined): string {
  const key = (severity ?? "").toUpperCase();
  return key in CONFIG ? CONFIG[key as keyof typeof CONFIG].label : "Info";
}

export function severityRank(severity: string | null | undefined): number {
  const key = (severity ?? "").toUpperCase();
  return key === "CRITICAL" ? 0 : key === "WARNING" ? 1 : 2;
}

/** Alert / event severity. Colour is never the only signal: each level has its own icon and a text label. */
export function SeverityBadge({ severity }: { severity: string | null | undefined }) {
  const key = (severity ?? "").toUpperCase();
  const { variant, Icon, label } = key in CONFIG ? CONFIG[key as keyof typeof CONFIG] : CONFIG.INFO;
  return (
    <Badge variant={variant}>
      <Icon className="size-3.5" aria-hidden="true" />
      {label}
    </Badge>
  );
}
