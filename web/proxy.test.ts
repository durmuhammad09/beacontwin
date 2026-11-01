import { NextRequest } from "next/server";
import { describe, expect, it } from "vitest";
import { proxy } from "./proxy";

const call = (path: string, cookie?: string) => proxy(new NextRequest(`https://web.test${path}`, { headers: cookie ? { cookie } : {} }));

describe("route guard", () => {
  it("sends visitors without a session to /login and remembers the page", () => {
    const res = call("/inventory-risk");
    expect(res.status).toBe(307);
    expect(res.headers.get("location")).toBe("https://web.test/login?next=%2Finventory-risk");
  });

  it("does not add ?next for the app home", () => {
    expect(call("/overview").headers.get("location")).toBe("https://web.test/login");
  });

  it("lets signed-in users in and bounces them off /login", () => {
    expect(call("/forecast", "scdt_rt=abc").headers.get("location")).toBeNull();
    expect(call("/login", "scdt_at=abc").headers.get("location")).toBe("https://web.test/overview");
    expect(call("/login?next=%2Fforecast", "scdt_at=abc").headers.get("location")).toBe("https://web.test/forecast");
  });

  it("treats the home page, the Pakistan page, login, sign-up, SSO callback and email confirmation as public", () => {
    expect(call("/").headers.get("location")).toBeNull();
    expect(call("/pk").headers.get("location")).toBeNull();
    expect(call("/login").headers.get("location")).toBeNull();
    expect(call("/signup").headers.get("location")).toBeNull();
    expect(call("/sso/callback?code=x").headers.get("location")).toBeNull();
    expect(call("/verify-email?token=abc").headers.get("location")).toBeNull();
    expect(call("/pk/ur").headers.get("location")).toBeNull();
    expect(call("/terms").headers.get("location")).toBeNull();
    expect(call("/privacy").headers.get("location")).toBeNull();
    expect(call("/forgot-password").headers.get("location")).toBeNull();
    expect(call("/reset-password?token=abc").headers.get("location")).toBeNull();
  });

  it("keeps terms, privacy and the reset-password link readable when signed in; sends signed-in users away from forgot-password", () => {
    expect(call("/terms", "scdt_at=abc").headers.get("location")).toBeNull();
    expect(call("/privacy", "scdt_rt=abc").headers.get("location")).toBeNull();
    expect(call("/pk/ur", "scdt_at=abc").headers.get("location")).toBeNull();
    expect(call("/reset-password?token=abc", "scdt_at=abc").headers.get("location")).toBeNull();
    expect(call("/forgot-password", "scdt_at=abc").headers.get("location")).toBe("https://web.test/overview");
  });

  it("sends signed-in users from the home page and sign-up straight into the app", () => {
    expect(call("/", "scdt_at=abc").headers.get("location")).toBe("https://web.test/overview");
    expect(call("/signup", "scdt_rt=abc").headers.get("location")).toBe("https://web.test/overview");
    expect(call("/pk", "scdt_at=abc").headers.get("location")).toBeNull(); // prices stay readable when signed in
  });

  it("routes the API's SSO redirect (/?sso_code=...) to the callback, and errors to /login", () => {
    const ok = call("/?sso_code=abcdefghijklmnopqrstuvwxyz");
    expect(ok.headers.get("location")).toBe("https://web.test/sso/callback?code=abcdefghijklmnopqrstuvwxyz");
    expect(call("/?sso_error=idp_error").headers.get("location")).toBe("https://web.test/login?sso_error=idp_error");
  });

  it("gives every page response a CSP with a fresh script nonce, also passed to the renderer", () => {
    const a = call("/forecast", "scdt_at=abc");
    const b = call("/forecast", "scdt_at=abc");
    const csp = a.headers.get("content-security-policy")!;
    const nonce = /'nonce-([^']+)'/.exec(csp)![1]!;
    expect(csp).toMatch(/script-src 'self' 'nonce-[^']+' 'strict-dynamic'/);
    expect(csp.split("; ").find((d) => d.startsWith("script-src"))).not.toContain("unsafe-inline");
    expect(b.headers.get("content-security-policy")).not.toContain(nonce);
    expect(a.headers.get("x-middleware-request-x-nonce")).toBe(nonce);
  });

  it("never redirects to an off-site ?next", () => {
    expect(call("/login?next=https://evil.example", "scdt_at=abc").headers.get("location")).toBe("https://web.test/overview");
  });
});
