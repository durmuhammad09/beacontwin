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

  it("does not add ?next for the home page", () => {
    expect(call("/").headers.get("location")).toBe("https://web.test/login");
  });

  it("lets signed-in users in and bounces them off /login", () => {
    expect(call("/forecast", "scdt_rt=abc").headers.get("location")).toBeNull();
    expect(call("/login", "scdt_at=abc").headers.get("location")).toBe("https://web.test/");
  });

  it("treats the login page and SSO callback as public", () => {
    expect(call("/login").headers.get("location")).toBeNull();
    expect(call("/sso/callback?code=x").headers.get("location")).toBeNull();
  });

  it("routes the API's SSO redirect (/?sso_code=...) to the callback, and errors to /login", () => {
    const ok = call("/?sso_code=abcdefghijklmnopqrstuvwxyz");
    expect(ok.headers.get("location")).toBe("https://web.test/sso/callback?code=abcdefghijklmnopqrstuvwxyz");
    expect(call("/?sso_error=idp_error").headers.get("location")).toBe("https://web.test/login?sso_error=idp_error");
  });

  it("never redirects to an off-site ?next", () => {
    expect(call("/login?next=https://evil.example", "scdt_at=abc").headers.get("location")).toBe("https://web.test/");
  });
});