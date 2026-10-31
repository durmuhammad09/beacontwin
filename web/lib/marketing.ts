// Content of the public website. Plan limits mirror the seeded plans (core/billing.py DEFAULT_PLANS); prices and the
// sales address are set here when they are decided (null shows "On request" / sends people to the free trial).

/** Public sales contact (for example "sales@beacontwin.com"), or null until the mailbox exists. */
export const SALES_EMAIL: string | null = "beacontwin.sales@gmail.com";

/** Public WhatsApp number for sales in Pakistan, in international form (for example "+92 300 1234567"), or null. */
export const SALES_WHATSAPP: string | null = "+92 304 8230266";

/** Where the business is, shown on the Pakistan page. */
export const COMPANY_LOCATION = "Shaheed Benazirabad, Sindh, Pakistan";

/** Where "Talk to sales" goes: the sales mailbox when there is one, else the free trial. */
export function salesLink(): { href: string; label: string } {
  return SALES_EMAIL ? { href: `mailto:${SALES_EMAIL}`, label: "Talk to sales" } : { href: "/signup", label: "Start free trial" };
}

/** A wa.me chat link for a number in any common spelling ("+92 300-1234567"), or null when there is no number. */
export function whatsappLink(number: string | null = SALES_WHATSAPP): string | null {
  const digits = number?.replace(/\D/g, "") ?? "";
  return digits.length >= 8 ? `https://wa.me/${digits}` : null;
}

/**
 * USD on the main site (USA, Canada, Europe); PKR only on the Pakistan page (/pk). Prices differ by region, so each page
 * shows its own currency and never the other.
 */
export type Currency = "USD" | "PKR";

export interface PublicPlan {
  code: "STARTER" | "GROWTH" | "ENTERPRISE";
  name: string;
  tagline: string;
  /** Monthly price per currency, excluding tax, or null until it is published ("On request"). */
  monthlyPrice: Record<Currency, number | null>;
  /** Negotiated plans: the price is where it starts ("From ..."), and there is no list price per year. */
  priceFrom?: boolean;
  highlighted?: boolean;
  limits: { products: number | null; locations: number | null; users: number | null; aiQuestions: number | null; integrations: boolean };
  extras: string[];
}

export const PLANS: PublicPlan[] = [
  {
    code: "STARTER",
    name: "Starter",
    tagline: "For one team getting visibility into stock and suppliers.",
    monthlyPrice: { USD: null, PKR: 9999 },
    limits: { products: 500, locations: 3, users: 3, aiQuestions: 300, integrations: false },
    extras: ["Every planning and risk feature", "CSV and Excel imports"],
  },
  {
    code: "GROWTH",
    name: "Growth",
    tagline: "Scenarios, integrations and purchasing for growing operations.",
    monthlyPrice: { USD: null, PKR: 29999 },
    highlighted: true,
    limits: { products: 5000, locations: 15, users: 15, aiQuestions: 3000, integrations: true },
    extras: ["Everything in Starter", "Shopify and API integrations"],
  },
  {
    code: "ENTERPRISE",
    name: "Enterprise",
    tagline: "For complex networks with security and compliance needs.",
    monthlyPrice: { USD: null, PKR: 150000 },
    priceFrom: true,
    limits: { products: null, locations: null, users: null, aiQuestions: null, integrations: true },
    extras: ["Everything in Growth", "No limits on products, sites or users"],
  },
];

/** A yearly plan costs this many months: two months free. */
export const ANNUAL_MONTHS_PAID = 10;

/** Introductory offer on the Pakistan page: the first customers get a discount for their first year. */
export const FOUNDING_OFFER = { customers: 10, discountPercent: 50, months: 12 };

/** "500 products", "Unlimited users", "3,000 AI questions / month". */
export function limitLine(value: number | null, unit: string, suffix = ""): string {
  return value === null ? `Unlimited ${unit}` : `${value.toLocaleString("en-US")} ${unit}${suffix}`;
}

export function planLines(plan: PublicPlan): string[] {
  const { limits } = plan;
  return [
    limitLine(limits.products, "products"),
    limitLine(limits.locations, "locations"),
    limitLine(limits.users, "users"),
    limitLine(limits.aiQuestions, "AI questions", " / month"),
    ...plan.extras,
  ];
}

/** "$1,490"; rupees are grouped the Pakistani way: "Rs 1,50,000". */
export function formatMoney(amount: number, currency: Currency): string {
  return currency === "PKR" ? `Rs ${amount.toLocaleString("en-IN")}` : `$${amount.toLocaleString("en-US")}`;
}

export function priceLabel(plan: PublicPlan, currency: Currency = "USD"): string {
  const amount = plan.monthlyPrice[currency];
  if (amount === null) return "On request";
  return plan.priceFrom ? `From ${formatMoney(amount, currency)}` : formatMoney(amount, currency);
}

/** The yearly price (two months free), or null for a negotiated or unpublished price. */
export function annualPrice(plan: PublicPlan, currency: Currency): number | null {
  const amount = plan.monthlyPrice[currency];
  return amount === null || plan.priceFrom ? null : amount * ANNUAL_MONTHS_PAID;
}
