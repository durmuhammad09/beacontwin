import { describe, expect, it } from "vitest";
import { PLANS, SALES_EMAIL, limitLine, planLines, priceLabel, salesLink } from "./marketing";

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
    expect(priceLabel({ ...PLANS[0]!, monthlyPriceUsd: null })).toBe("On request");
    expect(priceLabel({ ...PLANS[0]!, monthlyPriceUsd: 1490 })).toBe("$1,490");
  });

  it("sends 'talk to sales' to the free trial until a sales mailbox is set", () => {
    expect(salesLink()).toEqual(SALES_EMAIL ? { href: `mailto:${SALES_EMAIL}`, label: "Talk to sales" } : { href: "/signup", label: "Start free trial" });
  });
});
