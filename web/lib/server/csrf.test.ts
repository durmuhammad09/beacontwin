import { describe, expect, it } from "vitest";
import { CSRF_HEADER, csrfProblem } from "./csrf";

const h = (init: Record<string, string>) => new Headers(init);

describe("csrfProblem", () => {
  it("lets safe methods through without checks", () => {
    expect(csrfProblem({ method: "GET", headers: h({}) })).toBeNull();
  });

  it("requires the custom header on state-changing requests", () => {
    expect(csrfProblem({ method: "POST", headers: h({ origin: "https://app.example.com", host: "app.example.com" }) })).toBe("missing csrf header");
  });

  it("accepts a same-origin request by Host", () => {
    expect(csrfProblem({ method: "POST", headers: h({ [CSRF_HEADER]: "1", origin: "https://app.example.com", host: "app.example.com" }) })).toBeNull();
  });

  it("rejects a foreign origin even with the header", () => {
    expect(csrfProblem({ method: "DELETE", headers: h({ [CSRF_HEADER]: "1", origin: "https://evil.example", host: "app.example.com" }) })).toBe("origin mismatch");
  });

  it("uses the configured APP_ORIGIN when set", () => {
    const headers = h({ [CSRF_HEADER]: "1", origin: "https://app.example.com", host: "internal:3000" });
    expect(csrfProblem({ method: "POST", headers, appOrigin: "https://app.example.com" })).toBeNull();
    expect(csrfProblem({ method: "POST", headers, appOrigin: "https://other.example.com" })).toBe("origin mismatch");
  });

  it("falls back to Sec-Fetch-Site when there is no Origin", () => {
    expect(csrfProblem({ method: "POST", headers: h({ [CSRF_HEADER]: "1", "sec-fetch-site": "same-origin" }) })).toBeNull();
    expect(csrfProblem({ method: "POST", headers: h({ [CSRF_HEADER]: "1", "sec-fetch-site": "cross-site" }) })).toBe("no origin");
    expect(csrfProblem({ method: "POST", headers: h({ [CSRF_HEADER]: "1" }) })).toBe("no origin");
  });

  it("rejects an unparsable origin", () => {
    expect(csrfProblem({ method: "POST", headers: h({ [CSRF_HEADER]: "1", origin: "null", host: "app.example.com" }) })).toBe("origin mismatch");
  });
});