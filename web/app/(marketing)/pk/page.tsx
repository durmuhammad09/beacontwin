import type { Metadata } from "next";
import { ArrowRight, BadgePercent, Check, FileSpreadsheet, Landmark, Mail, MessageCircle, Presentation, type LucideIcon } from "lucide-react";
import Link from "next/link";
import { PricingPlans, SectionIntro } from "@/components/marketing/pricing-plans";
import { buttonVariants } from "@/components/ui/button";
import { COMPANY_LOCATION, FOUNDING_OFFER, SALES_EMAIL, SALES_WHATSAPP, salesLink, whatsappLink } from "@/lib/marketing";
import { cn } from "@/lib/utils";

// The Pakistan page: prices in PKR. Shared directly (sales, WhatsApp, LinkedIn); the main site keeps its own prices.
export const metadata: Metadata = {
  title: { absolute: "BeaconTwin Pakistan | Supply chain planning, priced in PKR" },
  description:
    "Stop stock-outs and dead stock. The digital twin of your supply chain for distributors, pharma and manufacturers in Pakistan.",
};

const INCLUDED: { title: string; body: string; icon: LucideIcon }[] = [
  { title: "We import your data", body: "Send us your Excel sheets of products, stock and suppliers. We set up your account with them, at no cost.", icon: FileSpreadsheet },
  { title: "A live demo for your team", body: "A call with your planners on your own data, so everyone knows how to use it from day one.", icon: Presentation },
  { title: "Pay by bank transfer", body: "Monthly or yearly invoices in PKR, paid by bank transfer. No card needed.", icon: Landmark },
];

const BUILT_FOR = ["FMCG and food distributors", "Pharmaceutical distributors (batch and expiry tracking)", "Textile and other manufacturers (bills of materials)"];

export default function PakistanPage() {
  const whatsapp = whatsappLink();
  const sales = whatsapp ? { href: whatsapp, label: "Talk to us on WhatsApp" } : salesLink();

  return (
    <>
      {/* Hero */}
      <section className="bg-grid border-b">
        <div className="mx-auto max-w-[900px] space-y-6 px-4 pb-20 pt-8 text-center sm:px-6 lg:pt-10">
          <p className="text-end">
            <Link href="/pk/ur" lang="ur" className="inline-block rounded-md border bg-card px-3 py-1 text-sm font-semibold text-foreground/80 hover:text-primary">
              اردو
            </Link>
          </p>
          <p className="inline-flex items-center gap-2.5 rounded-full border bg-card py-1.5 pl-1.5 pr-4 text-sm text-foreground/80">
            <span className="rounded-full bg-primary-soft px-2.5 py-1 text-xs font-bold text-primary-strong">PAKISTAN</span>
            Prices in PKR, paid by bank transfer
          </p>
          <h1 className="text-[40px] font-extrabold leading-[1.05] tracking-tight sm:text-6xl">
            Stop stock-outs and <span className="text-primary">dead stock</span>
          </h1>
          <p className="mx-auto max-w-2xl text-lg leading-relaxed text-muted-foreground sm:text-[19px]">
            BeaconTwin replaces the stock spreadsheets with one live view of your products, warehouses and suppliers, and warns you before an
            item runs out or expires.
          </p>
          <div className="flex flex-wrap justify-center gap-3">
            <Link href="/signup" className={buttonVariants({ size: "lg" })}>
              Start 14-day free trial
              <ArrowRight aria-hidden="true" />
            </Link>
            <Link href="#pricing" className={buttonVariants({ size: "lg", variant: "outline" })}>
              See prices
            </Link>
          </div>
          <ul className="flex flex-wrap justify-center gap-x-6 gap-y-2 text-sm text-muted-foreground">
            {BUILT_FOR.map((point) => (
              <li key={point} className="flex items-center gap-2">
                <Check className="size-[18px] text-[var(--chart-low)]" aria-hidden="true" />
                {point}
              </li>
            ))}
          </ul>
        </div>
      </section>

      {/* Founding offer */}
      <section aria-label="Founding customer offer" className="mx-auto max-w-[1200px] px-4 pt-16 sm:px-6">
        <div className="flex flex-col gap-5 rounded-[20px] border-2 border-primary bg-primary-soft px-6 py-6 sm:flex-row sm:items-center sm:px-8">
          <span aria-hidden="true" className="flex size-12 shrink-0 items-center justify-center rounded-xl bg-primary text-primary-foreground">
            <BadgePercent className="size-6" />
          </span>
          <div className="min-w-0 flex-1">
            <h2 className="text-xl font-extrabold">
              Founding customers: {FOUNDING_OFFER.discountPercent}% off for {FOUNDING_OFFER.months} months
            </h2>
            <p className="mt-1 text-[15px] text-foreground/80">
              For our first {FOUNDING_OFFER.customers} companies in Pakistan, on any plan, in return for honest feedback and a short case study.
            </p>
          </div>
          <Link href={sales.href} className={cn(buttonVariants({ size: "lg" }), "w-full sm:w-auto")}>
            {sales.label}
          </Link>
        </div>
      </section>

      {/* Pricing */}
      <section id="pricing" className="mx-auto max-w-[1200px] scroll-mt-20 px-4 py-20 sm:px-6">
        <SectionIntro eyebrow="PRICING" title="Simple prices" accent="in rupees" body="Every plan starts with a 14-day free trial. Prices exclude sales tax." />
        <PricingPlans currency="PKR" sales={sales} />
      </section>

      {/* Included */}
      <section className="border-y bg-muted/40">
        <div className="mx-auto max-w-[1200px] px-4 py-20 sm:px-6">
          <SectionIntro eyebrow="INCLUDED" title="Set up for you," accent="not by you" />
          <ul className="mt-12 grid gap-5 md:grid-cols-3">
            {INCLUDED.map(({ title, body, icon: Icon }) => (
              <li key={title} className="space-y-3 rounded-[20px] border bg-card p-6 shadow-card">
                <span aria-hidden="true" className="flex size-11 items-center justify-center rounded-xl bg-primary-soft text-primary">
                  <Icon className="size-[22px]" />
                </span>
                <h3 className="text-lg font-bold">{title}</h3>
                <p className="text-[15px] leading-relaxed text-muted-foreground">{body}</p>
              </li>
            ))}
          </ul>
        </div>
      </section>

      {/* Contact */}
      <section className="mx-auto max-w-[1200px] px-4 py-20 sm:px-6">
        <div className="flex flex-wrap items-center justify-between gap-8 rounded-[28px] bg-primary px-8 py-14 text-primary-foreground sm:px-12">
          <div className="max-w-xl">
            <h2 className="text-3xl font-extrabold leading-tight sm:text-[38px]">See it on your own data</h2>
            <p className="mt-3 text-lg opacity-90">Start the free trial, or contact us and we will set it up with your spreadsheets.</p>
            <p className="mt-2 text-sm opacity-80">BeaconTwin, {COMPANY_LOCATION}</p>
          </div>
          <div className="flex flex-wrap gap-3">
            {whatsapp && (
              <a href={whatsapp} className={cn(buttonVariants({ size: "lg" }), "bg-card text-foreground hover:bg-card/90")}>
                <MessageCircle aria-hidden="true" />
                WhatsApp {SALES_WHATSAPP}
              </a>
            )}
            {SALES_EMAIL && (
              <a
                href={`mailto:${SALES_EMAIL}`}
                className={cn(buttonVariants({ size: "lg", variant: "outline" }), "border-white/60 bg-transparent text-primary-foreground hover:bg-white/10 hover:text-primary-foreground")}
              >
                <Mail aria-hidden="true" />
                {SALES_EMAIL}
              </a>
            )}
            <Link href="/signup" className={cn(buttonVariants({ size: "lg" }), "bg-card text-foreground hover:bg-card/90")}>
              Start free trial
            </Link>
          </div>
        </div>
      </section>
    </>
  );
}
