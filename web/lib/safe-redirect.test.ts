import { describe, expect, it } from "vitest";
import { APP_HOME, safeNext } from "./safe-redirect";

describe("safeNext", () => {
  it("keeps same-origin paths", () => {
    expect(safeNext("/inventory-risk")).toBe("/inventory-risk");
    expect(safeNext("/forecast?loc=2")).toBe("/forecast?loc=2");
  });
  it.each([null, undefined, "", "/", "https://evil.example", "//evil.example", "/\\evil.example", "javascript:alert(1)", "/login", "/signup", "/verify-email?token=abc", "/api/auth/me", "/ok\nSet-Cookie: x=1"])(
    "falls back to the app home for %s",
    (value) => {
      expect(safeNext(value)).toBe(APP_HOME);
    },
  );
});
