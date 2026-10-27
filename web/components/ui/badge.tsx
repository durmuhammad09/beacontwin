import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva("inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-semibold whitespace-nowrap", {
  variants: {
    variant: {
      default: "bg-secondary text-secondary-foreground",
      outline: "border text-foreground",
      high: "bg-[var(--risk-high-bg)] text-[var(--risk-high-fg)]",
      medium: "bg-[var(--risk-medium-bg)] text-[var(--risk-medium-fg)]",
      low: "bg-[var(--risk-low-bg)] text-[var(--risk-low-fg)]",
      unknown: "bg-[var(--risk-unknown-bg)] text-[var(--risk-unknown-fg)]",
    },
  },
  defaultVariants: { variant: "default" },
});

export interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement>, VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />;
}