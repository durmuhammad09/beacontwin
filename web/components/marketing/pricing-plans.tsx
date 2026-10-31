import { Check } from "lucide-react";
import Link from "next/link";
import { buttonVariants } from "@/components/ui/button";
import { PLANS, annualPrice, formatMoney, planLines, priceLabel, type Currency } from "@/lib/marketing";
import { cn } from "@/lib/utils";

/** A centred eyebrow, heading and intro for a section of the public site. */
export function SectionIntro({ eyebrow, title, accent, body }: { eyebrow: string; title: string; accent: string; body?: string }) {
  return (
    <div className="mx-auto flex max-w-2xl flex-col items-center gap-4 text-center">
      <span className="rounded-full bg-primary-soft px-3.5 py-1.5 text-xs font-bold tracking-[0.08em] text-primary-strong">{eyebrow}</span>
      <h2 className="text-3xl font-extrabold leading-tight tracking-tight sm:text-[44px]">
        {title} <span className="text-primary">{accent}</span>
      </h2>
      {body && <p className="text-lg leading-relaxed text-muted-foreground">{body}</p>}
    </div>
  );
}

/** The plan cards in one currency. Enterprise goes to `sales`; the others start a free trial. */
export function PricingPlans({ currency, sales }: { currency: Currency; sales: { href: string; label: string } }) {
  return (
    <ul className="mt-14 grid items-stretch gap-5 lg:grid-cols-3">
      {PLANS.map((plan) => {
        const amount = plan.monthlyPrice[currency];
        const yearly = annualPrice(plan, currency);
        return (
          <li
            key={plan.code}
            className={cn(
              "flex flex-col gap-5 rounded-[20px] border bg-card p-7",
              plan.highlighted ? "border-2 border-primary shadow-raised" : "shadow-card",
            )}
          >
            <div className="flex items-center justify-between gap-3">
              <h3 className="text-lg font-bold">{plan.name}</h3>
              {plan.highlighted && <span className="rounded-full bg-primary px-3 py-1 text-xs font-bold text-primary-foreground">MOST POPULAR</span>}
            </div>
            <div className="space-y-1">
              <p className="text-4xl font-extrabold tracking-tight">
                {amount !== null && plan.priceFrom && <span className="block text-base font-medium text-muted-foreground">From</span>}
                {amount !== null && plan.priceFrom ? formatMoney(amount, currency) : priceLabel(plan, currency)}
                {amount !== null && <span className="whitespace-nowrap text-base font-medium text-muted-foreground"> / month</span>}
              </p>
              {yearly !== null && (
                <p className="text-sm text-muted-foreground">
                  or {formatMoney(yearly, currency)} / year (2 months free)
                </p>
              )}
            </div>
            <p className="text-[15px] text-muted-foreground">{plan.tagline}</p>
            <ul className="flex-1 space-y-2.5 text-[15px]">
              {planLines(plan).map((line) => (
                <li key={line} className="flex items-start gap-2.5">
                  <Check className="mt-0.5 size-[18px] shrink-0 text-primary" aria-hidden="true" />
                  {line}
                </li>
              ))}
            </ul>
            {plan.code === "ENTERPRISE" ? (
              <Link href={sales.href} className={cn(buttonVariants({ variant: "outline", size: "lg" }), "w-full")}>
                {sales.label}
              </Link>
            ) : (
              <Link href="/signup" className={cn(buttonVariants({ variant: plan.highlighted ? "default" : "outline", size: "lg" }), "w-full")}>
                Start free trial
              </Link>
            )}
          </li>
        );
      })}
    </ul>
  );
}
