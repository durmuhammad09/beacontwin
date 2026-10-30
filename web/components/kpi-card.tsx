import { Card, CardContent } from "@/components/ui/card";

export function KpiCard({ label, value, hint, icon, children }: { label: string; value: React.ReactNode; hint?: string; icon?: React.ReactNode; children?: React.ReactNode }) {
  return (
    <Card>
      <CardContent className="p-5">
        <div className="flex items-start justify-between gap-3">
          <p className="text-sm font-medium text-muted-foreground">{label}</p>
          {icon && (
            <span aria-hidden="true" className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-primary-soft text-primary [&_svg]:size-[18px]">
              {icon}
            </span>
          )}
        </div>
        <p className="mt-2 text-[28px] font-extrabold leading-tight tracking-tight">{value}</p>
        {hint && <p className="mt-1 text-xs text-muted-foreground">{hint}</p>}
        {children}
      </CardContent>
    </Card>
  );
}
