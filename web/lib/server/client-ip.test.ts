import { describe, expect, it } from "vitest";
import { clientIp } from "./client-ip";

const h = (xff?: string) => new Headers(xff ? { "x-forwarded-for": xff } : {});

describe("clientIp", () => {
  it("ignores X-Forwarded-For unless the proxy is trusted (it would be spoofable)", () => {
    expect(clientIp(h("6.6.6.6"), false)).toBeUndefined();
  });
  it("uses the first address when trusted", () => {
    expect(clientIp(h("203.0.113.9, 10.0.0.1"), true)).toBe("203.0.113.9");
    expect(clientIp(h("2001:db8::1"), true)).toBe("2001:db8::1");
  });
  it("rejects values that are not addresses (header injection)", () => {
    expect(clientIp(h("1.2.3.4 X-Evil: 1"), true)).toBeUndefined();
    expect(clientIp(h("<script>"), true)).toBeUndefined();
    expect(clientIp(h(), true)).toBeUndefined();
  });
});