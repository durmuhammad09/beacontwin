import { describe, expect, it } from "vitest";
import {
  ANNUAL_MONTHS_PAID, FOUNDING_OFFER, PLANS, SALES_EMAIL, annualPrice, formatMoney, limitLine, planLines, priceLabel, salesLink, whatsappLink,
} from "./marketing";

describe("public plans", () => {
  it("lists the sellable plans in order with the seeded limits", () => {
    expect(PLANS.map((p) => p.code)).toEqual(["STARTER", "GROWTH", "ENTERPRISE"]);
    expect(PLANS[0]!.limits).toEqual({ products: 500, locations: 3, users: 3, aiQuestions: 300, integrations: false });
    expect(PLANS[1]!.limits).toEqual({ products: 5000, locations: 15, users: 15, aiQuestions: 3000, integrations: true });
    expect(PLANS.filter((p) => p.highlighted)).toHaveLength(1);
  });

  it("formats limits and prices", () => {
    expect(limitLine(5000, "products")).toBe("5,000 products");
    expect(limitLine(null, "users")).toBe("Unlimited users");
    expect(planLines(PLANS[0]!).slice(0, 4)).toEqual(["500 products", "3 locations", "3 users", "300 AI questions / month"]);
    expect(priceLabel({ ...PLANS[0]!, monthlyPrice: { USD: null, PKR: null } })).toBe("On request");
    expect(priceLabel({ ...PLANS[0]!, monthlyPrice: { USD: 1490, PKR: null } })).toBe("$1,490");
  });

  it("formats rupees with Pakistani digit grouping", () => {
    expect(formatMoney(9999, "PKR")).toBe("Rs 9,999");
    expect(formatMoney(150000, "PKR")).toBe("Rs 1,50,000");
    expect(formatMoney(1500000, "USD")).toBe("$1,500,000");
  });

  it("shows the Pakistan prices in PKR, with Enterprise as a starting price", () => {
    const [starter, growth, enterprise] = PLANS;
    expect(priceLabel(starter!, "PKR")).toBe("Rs 9,999");
    expect(priceLabel(growth!, "PKR")).toBe("Rs 29,999");
    expect(priceLabel(enterprise!, "PKR")).toBe("From Rs 1,50,000");
  });

  it("keeps USD prices unpublished: the main site shows 'On request'", () => {
    expect(PLANS.map((p) => priceLabel(p))).toEqual(["On request", "On request", "On request"]);
  });

  it("prices a year as ten months, except negotiated and unpublished plans", () => {
    expect(ANNUAL_MONTHS_PAID).toBe(10);
    expect(annualPrice(PLANS[0]!, "PKR")).toBe(99990);
    expect(annualPrice(PLANS[1]!, "PKR")).toBe(299990);
    expect(annualPrice(PLANS[2]!, "PKR")).toBeNull();
    expect(annualPrice(PLANS[0]!, "USD")).toBeNull();
  });

  it("describes the founding offer", () => {
    expect(FOUNDING_OFFER).toEqual({ customers: 10, discountPercent: 50, months: 12 });
  });

  it("sends 'talk to sales' to the sales mailbox", () => {
    expect(SALES_EMAIL).toBe("beacontwin.sales@gmail.com");
    expect(salesLink()).toEqual({ href: "mailto:beacontwin.sales@gmail.com", label: "Talk to sales" });
  });

  it("builds a WhatsApp link from any spelling of the number, and none without one", () => {
    expect(whatsappLink("+92 300-1234567")).toBe("https://wa.me/923001234567");
    expect(whatsappLink(null)).toBeNull();
    expect(whatsappLink("  ")).toBeNull();
    expect(whatsappLink()).toBe("https://wa.me/923048230266");
  });
});
