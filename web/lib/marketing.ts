// Content of the public website. Plan limits mirror the seeded plans (core/billing.py DEFAULT_PLANS); prices and the
// sales address are set here when they are decided (null shows "On request" / sends people to the free trial).

/** Public sales contact (for example "sales@beacontwin.com"), or null until the mailbox exists. */
export const SALES_EMAIL: string | null = null;

/** Where "Talk to sales" goes: the sales mailbox when there is one, else the free trial. */
export function salesLink(): { href: string; label: string } {
  return SALES_EMAIL ? { href: `mailto:${SALES_EMAIL}`, label: "Talk to sales" } : { href: "/signup", label: "Start free trial" };
}

export interface PublicPlan {
  code: "STARTER" | "GROWTH" | "ENTERPRISE";
  name: string;
  tagline: string;
  /** Monthly price in USD, or null until pricing is published. */
  monthlyPriceUsd: number | null;
  highlighted?: boolean;
  limits: { products: number | null; locations: number | null; users: number | null; aiQuestions: number | null; integrations: boolean };
  extras: string[];
}

export const PLANS: PublicPlan[] = [
  {
    code: "STARTER",
    name: "Starter",
    tagline: "For one team getting visibility into stock and suppliers.",
    monthlyPriceUsd: null,
    limits: { products: 500, locations: 3, users: 3, aiQuestions: 300, integrations: false },
    extras: ["Every planning and risk feature", "CSV and Excel imports"],
  },
  {
    code: "GROWTH",
    name: "Growth",
    tagline: "Scenarios, integrations and purchasing for growing operations.",
    monthlyPriceUsd: null,
    highlighted: true,
    limits: { products: 5000, locations: 15, users: 15, aiQuestions: 3000, integrations: true },
    extras: ["Everything in Starter", "Shopify and API integrations"],
  },
  {
    code: "ENTERPRISE",
    name: "Enterprise",
    tagline: "For complex networks with security and compliance needs.",
    monthlyPriceUsd: null,
    limits: { products: null, locations: null, users: null, aiQuestions: null, integrations: true },
    extras: ["Everything in Growth", "No limits on products, sites or users"],
  },
];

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

export function priceLabel(plan: PublicPlan): string {
  return plan.monthlyPriceUsd === null ? "On request" : `$${plan.monthlyPriceUsd.toLocaleString("en-US")}`;
}
