import { describe, expect, it } from "vitest";
import { clientIp, clientIpHeaders } from "./client-ip";
import { clientIpSecret, trustedProxyHops } from "./config";

const h = (xff?: string) => new Headers(xff ? { "x-forwarded-for": xff } : {});

describe("clientIp", () => {
  it("ignores X-Forwarded-For unless the proxy is trusted (it would be spoofable)", () => {
    expect(clientIp(h("6.6.6.6"), false)).toBeUndefined();
  });
  it("reads from the right: the entry our own proxy appended, never what the client wrote", () => {
    expect(clientIp(h("6.6.6.6, 203.0.113.9"), true)).toBe("203.0.113.9");
    expect(clientIp(h("6.6.6.6, 203.0.113.9, 10.0.0.1"), true, 2)).toBe("203.0.113.9");
    expect(clientIp(h("2001:db8::1"), true)).toBe("2001:db8::1");
    expect(clientIp(h("203.0.113.9"), true, 2)).toBeUndefined(); // fewer entries than our proxies add
  });
  it("rejects values that are not addresses (header injection)", () => {
    expect(clientIp(h("1.2.3.4 X-Evil: 1"), true)).toBeUndefined();
    expect(clientIp(h("<script>"), true)).toBeUndefined();
    expect(clientIp(h(), true)).toBeUndefined();
  });
});

describe("clientIpHeaders", () => {
  it("sends the address with the shared secret only when one is configured", () => {
    const secret = "s".repeat(40);
    expect(clientIpHeaders("203.0.113.9", secret)).toEqual({
      "x-forwarded-for": "203.0.113.9",
      "x-scdt-client-ip": "203.0.113.9",
      "x-scdt-client-ip-secret": secret,
    });
    expect(clientIpHeaders("203.0.113.9", null)).toEqual({ "x-forwarded-for": "203.0.113.9" });
    expect(clientIpHeaders(undefined, secret)).toEqual({});
  });
  it("reads its settings safely", () => {
    const env = (values: Record<string, string>) => values as unknown as NodeJS.ProcessEnv;
    expect(clientIpSecret(env({ CLIENT_IP_SECRET: "short" }))).toBeNull();
    expect(clientIpSecret(env({ CLIENT_IP_SECRET: ` ${"x".repeat(32)} ` }))).toBe("x".repeat(32));
    expect(trustedProxyHops(env({ TRUSTED_PROXY_HOPS: "2" }))).toBe(2);
    expect(trustedProxyHops(env({ TRUSTED_PROXY_HOPS: "9" }))).toBe(1);
  });
});
