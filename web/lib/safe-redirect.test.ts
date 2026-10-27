import { describe, expect, it } from "vitest";
import { safeNext } from "./safe-redirect";

describe("safeNext", () => {
  it("keeps same-origin paths", () => {
    expect(safeNext("/inventory-risk")).toBe("/inventory-risk");
    expect(safeNext("/forecast?loc=2")).toBe("/forecast?loc=2");
  });
  it.each([null, undefined, "", "https://evil.example", "//evil.example", "/\\evil.example", "javascript:alert(1)", "/login", "/api/auth/me", "/ok\nSet-Cookie: x=1"])("falls back to / for %s", (value) => {
    expect(safeNext(value)).toBe("/");
  });
});