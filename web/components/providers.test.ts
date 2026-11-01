import { describe, expect, it } from "vitest";
import { isBrandPage } from "./providers";

describe("isBrandPage", () => {
  it("forces the light brand look only on the public and sign-in pages", () => {
    for (const path of ["/", "/pk", "/login", "/signup", "/sso/callback", "/verify-email", "/pk/ur", "/terms", "/privacy", "/forgot-password", "/reset-password"]) expect(isBrandPage(path)).toBe(true);
    for (const path of ["/overview", "/inventory-risk", "/admin", "/pkg", null]) expect(isBrandPage(path)).toBe(false);
  });
});
