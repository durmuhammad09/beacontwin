import { describe, expect, it } from "vitest";
import { forwardRequestHeaders, forwardResponseHeaders, safeBackendPath } from "./proxy-rules";

describe("safeBackendPath", () => {
  it("joins ordinary paths", () => {
    expect(safeBackendPath(["products", "12", "forecast"])).toBe("products/12/forecast");
  });

  it.each([
    [undefined],
    [[]],
    [[".."]],
    [["products", ".."]],
    [["products", "%2e%2e"]],
    [["a/b"]],
    [["products\\x"]],
    [["a", "b", "c", "d", "e", "f", "g", "h", "i"]],
    [["x".repeat(121)]],
  ])("refuses %j", (segments) => {
    expect(safeBackendPath(segments as string[] | undefined)).toBeNull();
  });

  it.each([
    [["auth", "login"]],
    [["auth", "refresh"]],
    [["auth", "logout"]],
    [["auth", "sso", "exchange"]],
    [["auth", "mfa", "verify"]],
    [["Auth", "Login"]],
    [["billing", "webhooks", "stripe"]],
    [["scim", "v2", "Users"]],
    [["portal", "me"]],
    [["auth", "verify-email"]],
    [["auth", "resend-verification"]],
    [["metrics"]],
    [["v1", "products"]],
    [["openapi.json"]],
  ])("blocks the machine-to-machine / sign-in route %j", (segments) => {
    expect(safeBackendPath(segments)).toBeNull();
  });

  it("still allows other auth routes (change password, MFA enrolment)", () => {
    expect(safeBackendPath(["auth", "change-password"])).toBe("auth/change-password");
    expect(safeBackendPath(["auth", "mfa", "enroll"])).toBe("auth/mfa/enroll");
  });
});

describe("header forwarding", () => {
  it("forwards only the allowlisted request headers (never cookie, host, origin, authorization)", () => {
    const out = forwardRequestHeaders(
      new Headers({
        cookie: "scdt_at=a; scdt_rt=r",
        authorization: "Bearer attacker",
        host: "web",
        origin: "https://web",
        referer: "https://web/x",
        connection: "keep-alive",
        "transfer-encoding": "chunked",
        "x-forwarded-for": "1.2.3.4",
        "x-api-key": "k",
        accept: "application/json",
        "content-type": "application/json",
        "x-request-id": "abc",
      }),
    );
    expect([...out.keys()].sort()).toEqual(["accept", "content-type", "x-request-id"]);
  });

  it("drops set-cookie and hop-by-hop response headers and forces no-store", () => {
    const out = forwardResponseHeaders(
      new Headers({
        "set-cookie": "a=b",
        "www-authenticate": "Bearer",
        connection: "close",
        "content-type": "text/csv",
        "content-disposition": 'attachment; filename="x.csv"',
        "cache-control": "public, max-age=999",
        server: "uvicorn",
      }),
    );
    expect(out.get("set-cookie")).toBeNull();
    expect(out.get("www-authenticate")).toBeNull();
    expect(out.get("server")).toBeNull();
    expect(out.get("content-type")).toBe("text/csv");
    expect(out.get("content-disposition")).toContain("attachment");
    expect(out.get("cache-control")).toBe("no-store");
  });
});