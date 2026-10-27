import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const alertVariants = cva("relative flex gap-3 rounded-lg border p-4 text-sm [&_svg]:mt-0.5 [&_svg]:size-4 [&_svg]:shrink-0", {
  variants: {
    variant: {
      default: "bg-card text-card-foreground",
      info: "border-[var(--ring)] bg-muted text-foreground",
      destructive: "border-destructive bg-card text-foreground [&_svg]:text-destructive",
      warning: "border-[var(--chart-medium)] bg-[var(--risk-medium-bg)] text-[var(--risk-medium-fg)]",
      success: "border-[var(--chart-low)] bg-[var(--risk-low-bg)] text-[var(--risk-low-fg)]",
    },
  },
  defaultVariants: { variant: "default" },
});

export interface AlertProps extends React.HTMLAttributes<HTMLDivElement>, VariantProps<typeof alertVariants> {}

/** Errors and warnings are announced to screen readers (role=alert); info is a polite status. */
export function Alert({ className, variant, ...props }: AlertProps) {
  const role = variant === "destructive" || variant === "warning" ? "alert" : "status";
  return <div role={role} className={cn(alertVariants({ variant }), className)} {...props} />;
}
export const AlertTitle = ({ className, ...props }: React.HTMLAttributes<HTMLParagraphElement>) => (
  <p className={cn("font-semibold leading-none", className)} {...props} />
);
export const AlertDescription = ({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) => (
  <div className={cn("mt-1 text-sm opacity-95", className)} {...props} />
);