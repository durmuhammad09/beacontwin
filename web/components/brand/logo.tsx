import { cn } from "@/lib/utils";

export const BRAND_NAME = "BeaconTwin";

/** The BeaconTwin mark: a beacon (centre point) sending twin, mirrored signals. Decorative unless a label is given. */
export function BeaconMark({ className, label }: { className?: string; label?: string }) {
  return (
    <svg
      viewBox="0 0 32 32"
      className={cn("size-8 shrink-0", className)}
      role={label ? "img" : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
      focusable="false"
    >
      <rect width="32" height="32" rx="9" fill="var(--primary, #2457f5)" />
      <g fill="none" stroke="var(--primary-foreground, #ffffff)" strokeWidth="2.4" strokeLinecap="round">
        <path d="M11.76 11.76a6 6 0 0 0 0 8.48" />
        <path d="M20.24 11.76a6 6 0 0 1 0 8.48" />
        <path d="M8.58 8.58a10.5 10.5 0 0 0 0 14.84" />
        <path d="M23.42 8.58a10.5 10.5 0 0 1 0 14.84" />
      </g>
      <circle cx="16" cy="16" r="2.9" fill="var(--primary-foreground, #ffffff)" />
    </svg>
  );
}

/** Mark plus wordmark. The text is real text, so it scales, translates and is read by screen readers. */
export function Logo({ className, markClassName }: { className?: string; markClassName?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-2.5 text-lg font-extrabold tracking-tight text-foreground", className)}>
      <BeaconMark className={markClassName} />
      <span>
        Beacon<span className="text-primary">Twin</span>
      </span>
    </span>
  );
}
