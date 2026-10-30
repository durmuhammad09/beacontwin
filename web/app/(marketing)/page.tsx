import type { Metadata } from "next";
import {
  ArrowRight, Bot, Boxes, Calculator, Check, ChartLine, FileSpreadsheet, FlaskConical, KeyRound, Leaf, LockKeyhole, Network,
  ShieldCheck, ShoppingCart, Sparkles, Truck, UsersRound, type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { buttonVariants } from "@/components/ui/button";
import { PLANS, planLines, priceLabel, salesLink } from "@/lib/marketing";
import { cn } from "@/lib/utils";

export const metadata: Metadata = {
  title: { absolute: "BeaconTwin | The digital twin of your supply chain" },
  description:
    "See stock-outs, supplier risk and disruptions before they happen. Test every decision on a live copy of your supply network.",
};

const FEATURES: { title: string; body: string; icon: LucideIcon }[] = [
  { title: "Inventory risk", body: "Days of cover and stock-out dates for every product at every location.", icon: Boxes },
  { title: "Supplier risk", body: "Scores for every supplier that move when lead times, reliability or outside events change.", icon: Truck },
  { title: "Demand forecast", body: "Forecasts per product with accuracy tracking, so you know which numbers to trust.", icon: ChartLine },
  { title: "Scenario simulator", body: "Ask what happens if a port closes or a supplier fails. Save, compare and share the answer.", icon: FlaskConical },
  { title: "Supply network map", body: "Plants, warehouses and suppliers on one map, with a disruption mode.", icon: Network },
  { title: "AI Analyst", body: "Ask questions in plain English and get answers built on your own data.", icon: Bot },
  { title: "Purchasing and approvals", body: "Suggested orders become purchase orders with approval steps and a supplier portal.", icon: ShoppingCart },
  { title: "Landed cost and tariffs", body: "Duty rates and the full landed cost per lane, with a tariff what-if.", icon: Calculator },
  { title: "ESG and executive ROI", body: "Scope 3 emissions estimates and the money value of every decision, month by month.", icon: Leaf },
];

const STEPS = [
  { title: "Bring your data", body: "Import products, stock, suppliers and orders from CSV or Excel, or connect Shopify and the API." },
  { title: "See the risk", body: "BeaconTwin builds the twin of your network and flags what will run short, and why." },
  { title: "Act with confidence", body: "Test the fix as a scenario, then turn it into purchase orders your team approves." },
];

const SECURITY: { title: string; body: string; icon: LucideIcon }[] = [
  { title: "Tenant isolation", body: "Every record belongs to one company and every query is filtered by it.", icon: LockKeyhole },
  { title: "SSO and MFA", body: "SAML and OIDC single sign-on, plus authenticator-app sign-in.", icon: KeyRound },
  { title: "Role-based access", body: "Viewer, Buyer, Admin and Owner roles with clear permissions.", icon: UsersRound },
  { title: "Encrypted secrets and backups", body: "Integration keys and backups are encrypted at rest.", icon: ShieldCheck },
];

const WORKS_WITH = [
  { label: "Shopify", icon: ShoppingCart },
  { label: "CSV and Excel", icon: FileSpreadsheet },
  { label: "REST API", icon: Network },
  { label: "SAML and OIDC", icon: KeyRound },
];

function SectionIntro({ eyebrow, title, accent, body }: { eyebrow: string; title: string; accent: string; body?: string }) {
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

/** A drawing of the product in the hero. Figures are illustrative; the label says so. */
function HeroIllustration() {
  return (
    <div className="relative">
      <div aria-hidden="true" className="absolute -bottom-6 -left-6 size-24 rotate-45 rounded-[22px] bg-primary opacity-90" />
      <figure className="relative space-y-4 rounded-[20px] border bg-card p-5 shadow-raised sm:p-6">
        <figcaption className="flex items-center justify-between gap-3">
          <span>
            <span className="block text-[13px] text-muted-foreground">Control tower</span>
            <span className="block text-lg font-bold">Network health</span>
          </span>
          <span className="rounded-full bg-muted px-3 py-1.5 text-xs font-semibold text-muted-foreground">Illustration</span>
        </figcaption>
        <dl className="grid grid-cols-3 gap-3">
          {[
            { label: "At-risk products", value: "18", note: "stock-out < 14 days", tone: "text-[var(--risk-medium-fg)]" },
            { label: "High-risk suppliers", value: "4", note: "2 new signals", tone: "text-[var(--risk-high-fg)]" },
            { label: "POs to approve", value: "7", note: "suggested", tone: "text-primary-strong" },
          ].map((kpi) => (
            <div key={kpi.label} className="rounded-[14px] bg-background p-3 sm:p-3.5">
              <dt className="text-xs text-muted-foreground">{kpi.label}</dt>
              <dd className="mt-1 text-2xl font-extrabold">{kpi.value}</dd>
              <dd className={cn("text-xs font-semibold", kpi.tone)}>{kpi.note}</dd>
            </div>
          ))}
        </dl>
        <div className="rounded-[14px] border p-3.5">
          <p className="mb-2 flex justify-between text-[13px] text-muted-foreground">
            <span className="font-semibold text-foreground">Projected stock, one product</span>
            <span>next 60 days</span>
          </p>
          <svg viewBox="0 0 480 140" className="block h-32 w-full" role="img" aria-label="Projected stock falls below safety stock around day 38">
            <line x1="0" y1="100" x2="480" y2="100" stroke="var(--chart-critical)" strokeWidth="1.5" strokeDasharray="5 5" />
            <path d="M0 30 L60 38 L120 34 L180 52 L240 64 L300 92 L360 108 L420 116 L480 120 L480 140 L0 140 Z" fill="var(--primary-soft)" />
            <path d="M0 30 L60 38 L120 34 L180 52 L240 64 L300 92 L360 108 L420 116 L480 120" fill="none" stroke="var(--primary)" strokeWidth="3" strokeLinejoin="round" />
            <circle cx="310" cy="100" r="6" fill="var(--card)" stroke="var(--chart-critical)" strokeWidth="3" />
            <text x="4" y="94" fontSize="12" fill="var(--chart-critical)">
              Safety stock
            </text>
          </svg>
        </div>
        <p className="flex items-center gap-3 rounded-[14px] bg-primary-soft px-3.5 py-3 text-sm">
          <span aria-hidden="true" className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground">
            <Sparkles className="size-[18px]" />
          </span>
          <span>
            <b>AI Analyst:</b> order from your backup supplier this week to close the gap.
          </span>
        </p>
      </figure>
    </div>
  );
}

export default function HomePage() {
  const sales = salesLink();

  return (
    <>
      {/* Hero */}
      <section className="bg-grid border-b">
        <div className="mx-auto grid max-w-[1200px] items-center gap-14 px-4 pb-20 pt-16 sm:px-6 lg:grid-cols-2 lg:pt-24">
          <div className="space-y-6">
            <p className="inline-flex items-center gap-2.5 rounded-full border bg-card py-1.5 pl-1.5 pr-4 text-sm text-foreground/80">
              <span className="rounded-full bg-primary-soft px-2.5 py-1 text-xs font-bold text-primary-strong">NEW</span>
              Saved scenarios: compare and share what-ifs
            </p>
            <h1 className="text-[42px] font-extrabold leading-[1.05] tracking-tight sm:text-6xl">
              The digital twin of your <span className="text-primary">supply chain</span>
            </h1>
            <p className="max-w-xl text-lg leading-relaxed text-muted-foreground sm:text-[19px]">
              See stock-outs, supplier risk and disruptions before they happen. Test every decision on a live copy of your network, then act with
              confidence.
            </p>
            <div className="flex flex-wrap gap-3">
              <Link href="/signup" className={buttonVariants({ size: "lg" })}>
                Start 14-day free trial
                <ArrowRight aria-hidden="true" />
              </Link>
              <Link href="/#how-it-works" className={buttonVariants({ size: "lg", variant: "outline" })}>
                See how it works
              </Link>
            </div>
            <ul className="flex flex-wrap gap-x-6 gap-y-2 text-sm text-muted-foreground">
              {["14-day free trial", "SSO and MFA", "Your data isolated per company"].map((point) => (
                <li key={point} className="flex items-center gap-2">
                  <Check className="size-[18px] text-[var(--chart-low)]" aria-hidden="true" />
                  {point}
                </li>
              ))}
            </ul>
          </div>
          <HeroIllustration />
        </div>
      </section>

      {/* Works with */}
      <section aria-label="Works with your data" className="border-b">
        <div className="mx-auto flex max-w-[1200px] flex-wrap items-center justify-center gap-x-10 gap-y-4 px-4 py-7 sm:px-6">
          <span className="text-xs font-bold tracking-[0.12em] text-muted-foreground">WORKS WITH YOUR DATA</span>
          {WORKS_WITH.map(({ label, icon: Icon }) => (
            <span key={label} className="flex items-center gap-2 font-bold text-foreground/80">
              <Icon className="size-[18px] text-primary" aria-hidden="true" />
              {label}
            </span>
          ))}
        </div>
      </section>

      {/* Features */}
      <section id="features" className="mx-auto max-w-[1200px] scroll-mt-20 px-4 py-24 sm:px-6">
        <SectionIntro
          eyebrow="FEATURES"
          title="Everything you need to"
          accent="stay ahead"
          body="One live model of your products, locations and suppliers, with the planning tools your team uses every day."
        />
        <ul className="mt-14 grid gap-5 sm:grid-cols-2 lg:grid-cols-3">
          {FEATURES.map(({ title, body, icon: Icon }) => (
            <li key={title} className="flex flex-col gap-3 rounded-[18px] border bg-card p-6 shadow-card">
              <span aria-hidden="true" className="flex size-11 items-center justify-center rounded-xl bg-primary-soft text-primary">
                <Icon className="size-[22px]" />
              </span>
              <h3 className="text-lg font-bold">{title}</h3>
              <p className="text-[15px] leading-relaxed text-muted-foreground">{body}</p>
            </li>
          ))}
        </ul>
      </section>

      {/* How it works */}
      <section id="how-it-works" className="scroll-mt-20 border-y bg-background">
        <div className="mx-auto max-w-[1200px] px-4 py-24 sm:px-6">
          <SectionIntro eyebrow="HOW IT WORKS" title="From spreadsheet to" accent="early warning" body="Three steps from the spreadsheets you have today to an early warning system." />
          <ol className="mt-14 grid gap-5 md:grid-cols-3">
            {STEPS.map((step, i) => (
              <li key={step.title} className="rounded-[18px] border bg-card p-7 shadow-card">
                <span aria-hidden="true" className="flex size-10 items-center justify-center rounded-full bg-primary text-base font-extrabold text-primary-foreground">
                  {i + 1}
                </span>
                <h3 className="mt-5 text-lg font-bold">{step.title}</h3>
                <p className="mt-2 text-[15px] leading-relaxed text-muted-foreground">{step.body}</p>
              </li>
            ))}
          </ol>
        </div>
      </section>

      {/* Security */}
      <section id="security" className="relative scroll-mt-20 overflow-hidden bg-navy text-white">
        <div className="relative mx-auto grid max-w-[1200px] items-center gap-12 px-4 py-24 sm:px-6 lg:grid-cols-[2fr_3fr]">
          <div className="space-y-5">
            <span className="inline-block rounded-full bg-white/10 px-3.5 py-1.5 text-xs font-bold tracking-[0.08em] text-[#cbd8ff]">BUILT FOR ENTERPRISE</span>
            <h2 className="text-3xl font-extrabold leading-tight tracking-tight sm:text-[42px]">
              Security your IT team <span className="text-[#a9c0ff]">will approve</span>
            </h2>
            <p className="text-lg leading-relaxed text-[#cbd5e1]">Designed for mid-market and enterprise companies in the USA, Canada and Europe.</p>
          </div>
          <ul className="grid gap-4 sm:grid-cols-2">
            {SECURITY.map(({ title, body, icon: Icon }) => (
              <li key={title} className="flex gap-4 rounded-2xl border border-white/10 bg-white/[0.06] p-5">
                <Icon className="mt-0.5 size-[22px] shrink-0 text-[#a9c0ff]" aria-hidden="true" />
                <div>
                  <h3 className="font-bold">{title}</h3>
                  <p className="mt-1 text-sm leading-relaxed text-[#cbd5e1]">{body}</p>
                </div>
              </li>
            ))}
          </ul>
        </div>
      </section>

      {/* Pricing */}
      <section id="pricing" className="mx-auto max-w-[1200px] scroll-mt-20 px-4 py-24 sm:px-6">
        <SectionIntro eyebrow="PRICING" title="Plans that" accent="grow with you" body="Every plan starts with a 14-day free trial." />
        <ul className="mt-14 grid items-stretch gap-5 lg:grid-cols-3">
          {PLANS.map((plan) => (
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
              <p className="text-4xl font-extrabold tracking-tight">
                {priceLabel(plan)}
                {plan.monthlyPriceUsd !== null && <span className="text-base font-medium text-muted-foreground"> / month</span>}
              </p>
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
          ))}
        </ul>
      </section>

      {/* Call to action */}
      <section className="mx-auto max-w-[1200px] px-4 pb-24 sm:px-6">
        <div className="flex flex-wrap items-center justify-between gap-8 rounded-[28px] bg-primary px-8 py-14 text-primary-foreground sm:px-12">
          <div className="max-w-xl">
            <h2 className="text-3xl font-extrabold leading-tight sm:text-[38px]">Test your next disruption before it happens</h2>
            <p className="mt-3 text-lg opacity-90">Import your data in minutes and see your first risk report today.</p>
          </div>
          <div className="flex flex-wrap gap-3">
            <Link href="/signup" className={cn(buttonVariants({ size: "lg" }), "bg-card text-foreground hover:bg-card/90")}>
              Start free trial
            </Link>
            <Link href="/login" className={cn(buttonVariants({ size: "lg", variant: "outline" }), "border-white/60 bg-transparent text-primary-foreground hover:bg-white/10 hover:text-primary-foreground")}>
              Sign in
            </Link>
          </div>
        </div>
      </section>
    </>
  );
}
