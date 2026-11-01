import { describe, expect, it } from "vitest";
import { siteLinks } from "./site-links";

describe("public site links", () => {
  it("points Pricing at the main site's prices, and at the PKR prices on the Pakistan page", () => {
    const pricing = (path: string) => siteLinks(path).find((l) => l.label === "Pricing")!.href;
    expect(pricing("/")).toBe("/#pricing");
    expect(pricing("/pk")).toBe("/pk#pricing");
    expect(pricing("/pk/ur")).toBe("/pk/ur#pricing");
    expect(pricing("/pkg")).toBe("/#pricing");
  });
});
