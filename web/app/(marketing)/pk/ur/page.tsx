import type { Metadata } from "next";
import { ArrowLeft, BadgePercent, Check, FileSpreadsheet, Landmark, Mail, MessageCircle, Presentation, type LucideIcon } from "lucide-react";
import { Noto_Nastaliq_Urdu } from "next/font/google";
import Link from "next/link";
import { buttonVariants } from "@/components/ui/button";
import {
  COMPANY_LOCATION, FOUNDING_OFFER, PLANS, SALES_EMAIL, SALES_WHATSAPP, annualPrice, salesLink, whatsappLink, type PublicPlan,
} from "@/lib/marketing";
import { cn } from "@/lib/utils";

// Self-hosted at build time by next/font, like the Latin font in the root layout: the browser never contacts Google.
const nastaliq = Noto_Nastaliq_Urdu({ subsets: ["arabic", "latin"], display: "swap" });

// The Urdu version of /pk: the same sections and the same PKR prices (web/lib/marketing.ts). Digits stay 0-9.
export const metadata: Metadata = {
  title: { absolute: "BeaconTwin پاکستان | سپلائی چین کی منصوبہ بندی، قیمتیں روپوں میں" },
  description:
    "اسٹاک آؤٹ اور ڈیڈ اسٹاک کو روکیں۔ پاکستان میں ڈسٹری بیوٹرز، فارما اور مینوفیکچررز کے لیے آپ کی سپلائی چین کا ڈیجیٹل ٹوئن۔",
};

const INCLUDED: { title: string; body: string; icon: LucideIcon }[] = [
  { title: "ہم آپ کا ڈیٹا امپورٹ کرتے ہیں", body: "مصنوعات، اسٹاک اور سپلائرز کی اپنی Excel شیٹس ہمیں بھیجیں۔ ہم بغیر کسی لاگت کے ان سے آپ کا اکاؤنٹ سیٹ اپ کر دیتے ہیں۔", icon: FileSpreadsheet },
  { title: "آپ کی ٹیم کے لیے لائیو ڈیمو", body: "آپ کے پلانرز کے ساتھ آپ ہی کے ڈیٹا پر کال، تاکہ پہلے دن سے ہر کوئی اسے استعمال کرنا جانتا ہو۔", icon: Presentation },
  { title: "بینک ٹرانسفر سے ادائیگی", body: "ماہانہ یا سالانہ انوائسز روپوں میں، بینک ٹرانسفر سے ادا کریں۔ کارڈ کی ضرورت نہیں۔", icon: Landmark },
];

const BUILT_FOR = [
  "FMCG اور فوڈ ڈسٹری بیوٹرز",
  "فارماسیوٹیکل ڈسٹری بیوٹرز (بیچ اور ایکسپائری ٹریکنگ)",
  "ٹیکسٹائل اور دیگر مینوفیکچررز (بل آف میٹریلز)",
];

const TAGLINES: Record<PublicPlan["code"], string> = {
  STARTER: "ایک ٹیم کے لیے جو اسٹاک اور سپلائرز کا واضح منظر چاہتی ہے۔",
  GROWTH: "بڑھتے ہوئے آپریشنز کے لیے سیناریوز، انٹیگریشنز اور خریداری۔",
  ENTERPRISE: "پیچیدہ نیٹ ورکس کے لیے، جنہیں سیکیورٹی اور کمپلائنس درکار ہے۔",
};

const EXTRAS: Record<string, string> = {
  "Every planning and risk feature": "منصوبہ بندی اور رسک کی ہر خصوصیت",
  "CSV and Excel imports": "CSV اور Excel امپورٹس",
  "Everything in Starter": "Starter کی ہر چیز",
  "Shopify and API integrations": "Shopify اور API انٹیگریشنز",
  "Everything in Growth": "Growth کی ہر چیز",
  "No limits on products, sites or users": "مصنوعات، سائٹس یا صارفین پر کوئی حد نہیں",
};

/** "9,999 روپے" (rupees grouped the Pakistani way, digits 0-9). */
const rupees = (amount: number) => `${amount.toLocaleString("en-IN")} روپے`;

function limit(value: number | null, unit: string, suffix = ""): string {
  return value === null ? `نامحدود ${unit}` : `${value.toLocaleString("en-US")} ${unit}${suffix}`;
}

function urduPlanLines(plan: PublicPlan): string[] {
  const { limits } = plan;
  return [
    limit(limits.products, "مصنوعات"),
    limit(limits.locations, "مقامات"),
    limit(limits.users, "صارفین"),
    limit(limits.aiQuestions, "AI سوالات", " / ماہ"),
    // An extra without a translation falls back to the English text rather than disappearing.
    ...plan.extras.map((extra) => EXTRAS[extra] ?? extra),
  ];
}

function Intro({ eyebrow, title, accent, body }: { eyebrow: string; title: string; accent: string; body?: string }) {
  return (
    <div className="mx-auto flex max-w-2xl flex-col items-center gap-4 text-center">
      <span className="rounded-full bg-primary-soft px-4 py-1 text-sm font-bold text-primary-strong">{eyebrow}</span>
      <h2 className="text-3xl font-extrabold leading-[1.9] sm:text-[40px]">
        {title} <span className="text-primary">{accent}</span>
      </h2>
      {body && <p className="text-lg text-muted-foreground">{body}</p>}
    </div>
  );
}

export default function PakistanUrduPage() {
  const whatsapp = whatsappLink();
  const sales = whatsapp ? { href: whatsapp, label: "WhatsApp پر ہم سے بات کریں" } : { href: salesLink().href, label: "سیلز سے بات کریں" };

  return (
    <div dir="rtl" lang="ur" className={cn(nastaliq.className, "text-[17px] leading-[2]")}>
      {/* Hero */}
      <section className="bg-grid border-b">
        <div className="mx-auto max-w-[900px] space-y-6 px-4 pb-20 pt-8 text-center sm:px-6 lg:pt-10">
          <p className="text-start">
            <Link href="/pk" lang="en" dir="ltr" className="inline-block rounded-md border bg-card px-3 py-1 text-sm font-semibold leading-normal text-foreground/80 hover:text-primary">
              English
            </Link>
          </p>
          <p className="inline-flex items-center gap-2.5 rounded-full border bg-card py-1 pe-4 ps-1.5 text-sm text-foreground/80">
            <span className="rounded-full bg-primary-soft px-3 py-0.5 text-sm font-bold text-primary-strong">پاکستان</span>
            قیمتیں روپوں میں، ادائیگی بینک ٹرانسفر سے
          </p>
          <h1 className="text-[34px] font-extrabold leading-[1.9] sm:text-5xl">
            اسٹاک آؤٹ اور <span className="text-primary">ڈیڈ اسٹاک</span> کو روکیں
          </h1>
          <p className="mx-auto max-w-2xl text-lg text-muted-foreground sm:text-[19px]">
            BeaconTwin اسٹاک کی اسپریڈشیٹس کی جگہ آپ کی مصنوعات، گوداموں اور سپلائرز کا ایک لائیو منظر دیتا ہے، اور کسی آئٹم کے ختم ہونے یا اس کی میعاد پوری ہونے سے پہلے آپ کو خبردار کرتا ہے۔
          </p>
          <div className="flex flex-wrap justify-center gap-3">
            <Link href="/signup" className={cn(buttonVariants({ size: "lg" }), "leading-normal")}>
              14 دن کا مفت ٹرائل شروع کریں
              <ArrowLeft aria-hidden="true" />
            </Link>
            <Link href="#pricing" className={cn(buttonVariants({ size: "lg", variant: "outline" }), "leading-normal")}>
              قیمتیں دیکھیں
            </Link>
          </div>
          <ul className="flex flex-wrap justify-center gap-x-6 gap-y-1 text-sm text-muted-foreground">
            {BUILT_FOR.map((point) => (
              <li key={point} className="flex items-center gap-2">
                <Check className="size-[18px] shrink-0 text-[var(--chart-low)]" aria-hidden="true" />
                {point}
              </li>
            ))}
          </ul>
        </div>
      </section>

      {/* Founding offer */}
      <section aria-label="بانی صارفین کی پیشکش" className="mx-auto max-w-[1200px] px-4 pt-16 sm:px-6">
        <div className="flex flex-col gap-5 rounded-[20px] border-2 border-primary bg-primary-soft px-6 py-6 sm:flex-row sm:items-center sm:px-8">
          <span aria-hidden="true" className="flex size-12 shrink-0 items-center justify-center rounded-xl bg-primary text-primary-foreground">
            <BadgePercent className="size-6" />
          </span>
          <div className="min-w-0 flex-1">
            <h2 className="text-xl font-extrabold leading-[1.9]">
              بانی صارفین: {FOUNDING_OFFER.months} ماہ کے لیے {FOUNDING_OFFER.discountPercent}% رعایت
            </h2>
            <p className="mt-1 text-[15px] text-foreground/80">
              پاکستان میں ہماری پہلی {FOUNDING_OFFER.customers} کمپنیوں کے لیے، کسی بھی پلان پر، ایمانداری سے رائے اور ایک مختصر کیس اسٹڈی کے بدلے۔
            </p>
          </div>
          <Link href={sales.href} className={cn(buttonVariants({ size: "lg" }), "w-full leading-normal sm:w-auto")}>
            {sales.label}
          </Link>
        </div>
      </section>

      {/* Pricing */}
      <section id="pricing" className="mx-auto max-w-[1200px] scroll-mt-20 px-4 py-20 sm:px-6">
        <Intro eyebrow="قیمتیں" title="سادہ قیمتیں" accent="روپوں میں" body="ہر پلان 14 دن کے مفت ٹرائل سے شروع ہوتا ہے۔ قیمتوں میں سیلز ٹیکس شامل نہیں۔" />
        <ul className="mt-14 grid items-stretch gap-5 lg:grid-cols-3">
          {PLANS.map((plan) => {
            const amount = plan.monthlyPrice.PKR;
            const yearly = annualPrice(plan, "PKR");
            return (
              <li
                key={plan.code}
                className={cn("flex flex-col gap-5 rounded-[20px] border bg-card p-7", plan.highlighted ? "border-2 border-primary shadow-raised" : "shadow-card")}
              >
                <div className="flex items-center justify-between gap-3">
                  <h3 lang="en" className="text-lg font-bold">{plan.name}</h3>
                  {plan.highlighted && <span className="rounded-full bg-primary px-3 py-0.5 text-sm font-bold text-primary-foreground">سب سے مقبول</span>}
                </div>
                <div className="space-y-1">
                  <p className="text-3xl font-extrabold leading-[1.6]">
                    {amount === null ? (
                      "قیمت درخواست پر"
                    ) : (
                      <>
                        {plan.priceFrom && <span className="block text-base font-medium text-muted-foreground">شروع از</span>}
                        {rupees(amount)}
                        <span className="whitespace-nowrap text-base font-medium text-muted-foreground"> / ماہ</span>
                      </>
                    )}
                  </p>
                  {yearly !== null && <p className="text-sm text-muted-foreground">یا {rupees(yearly)} / سال (2 ماہ مفت)</p>}
                </div>
                <p className="text-[15px] text-muted-foreground">{TAGLINES[plan.code]}</p>
                <ul className="flex-1 space-y-1 text-[15px]">
                  {urduPlanLines(plan).map((line) => (
                    <li key={line} className="flex items-start gap-2.5">
                      <Check className="mt-2 size-[18px] shrink-0 text-primary" aria-hidden="true" />
                      {line}
                    </li>
                  ))}
                </ul>
                {plan.code === "ENTERPRISE" ? (
                  <Link href={sales.href} className={cn(buttonVariants({ variant: "outline", size: "lg" }), "w-full leading-normal")}>
                    {sales.label}
                  </Link>
                ) : (
                  <Link href="/signup" className={cn(buttonVariants({ variant: plan.highlighted ? "default" : "outline", size: "lg" }), "w-full leading-normal")}>
                    مفت ٹرائل شروع کریں
                  </Link>
                )}
              </li>
            );
          })}
        </ul>
      </section>

      {/* Included */}
      <section className="border-y bg-muted/40">
        <div className="mx-auto max-w-[1200px] px-4 py-20 sm:px-6">
          <Intro eyebrow="شامل" title="آپ کے لیے سیٹ اپ،" accent="آپ کی محنت کے بغیر" />
          <ul className="mt-12 grid gap-5 md:grid-cols-3">
            {INCLUDED.map(({ title, body, icon: Icon }) => (
              <li key={title} className="space-y-3 rounded-[20px] border bg-card p-6 shadow-card">
                <span aria-hidden="true" className="flex size-11 items-center justify-center rounded-xl bg-primary-soft text-primary">
                  <Icon className="size-[22px]" />
                </span>
                <h3 className="text-lg font-bold leading-[1.9]">{title}</h3>
                <p className="text-[15px] text-muted-foreground">{body}</p>
              </li>
            ))}
          </ul>
        </div>
      </section>

      {/* Contact */}
      <section className="mx-auto max-w-[1200px] px-4 py-20 sm:px-6">
        <div className="flex flex-wrap items-center justify-between gap-8 rounded-[28px] bg-primary px-8 py-14 text-primary-foreground sm:px-12">
          <div className="max-w-xl">
            <h2 className="text-3xl font-extrabold leading-[1.9] sm:text-[38px]">اسے اپنے ہی ڈیٹا پر دیکھیں</h2>
            <p className="mt-3 text-lg opacity-90">مفت ٹرائل شروع کریں، یا ہم سے رابطہ کریں اور ہم آپ کی اسپریڈشیٹس سے اسے سیٹ اپ کر دیں گے۔</p>
            <p dir="ltr" lang="en" className="mt-2 text-start text-sm opacity-80">BeaconTwin, {COMPANY_LOCATION}</p>
          </div>
          <div className="flex flex-wrap gap-3">
            {whatsapp && (
              <a href={whatsapp} dir="ltr" className={cn(buttonVariants({ size: "lg" }), "bg-card text-foreground hover:bg-card/90")}>
                <MessageCircle aria-hidden="true" />
                WhatsApp {SALES_WHATSAPP}
              </a>
            )}
            {SALES_EMAIL && (
              <a
                href={`mailto:${SALES_EMAIL}`}
                dir="ltr"
                className={cn(buttonVariants({ size: "lg", variant: "outline" }), "border-white/60 bg-transparent text-primary-foreground hover:bg-white/10 hover:text-primary-foreground")}
              >
                <Mail aria-hidden="true" />
                {SALES_EMAIL}
              </a>
            )}
            <Link href="/signup" className={cn(buttonVariants({ size: "lg" }), "bg-card text-foreground leading-normal hover:bg-card/90")}>
              مفت ٹرائل شروع کریں
            </Link>
          </div>
        </div>
      </section>
    </div>
  );
}
