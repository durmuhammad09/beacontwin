import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ACCESS_COOKIE, REFRESH_COOKIE, cookieSettings } from "./config";
import { GRACE_MS, authedFetch, clearSession, jwtExpiry, refreshOnce, resetRefreshState, setSession } from "./session";
import { fakeJar, fakeJwt, jsonResponse, tokenBody } from "./testing";

const fetchMock = vi.fn();

beforeEach(() => {
  resetRefreshState();
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubEnv("API_BASE_URL", "http://api.test:8000");
  vi.stubEnv("SESSION_COOKIE_SECURE", "true");
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

const auth = (init: RequestInit | undefined) => new Headers(init?.headers).get("authorization");

describe("cookies", () => {
  it("sets httpOnly, Secure, SameSite cookies sized from the token lifetimes", () => {
    const jar = fakeJar();
    const tokens = tokenBody(1);
    setSession(jar, tokens, cookieSettings(), Date.now());

    const access = jar.writes.find((w) => w.name === ACCESS_COOKIE)!;
    const refresh = jar.writes.find((w) => w.name === REFRESH_COOKIE)!;
    for (const w of [access, refresh]) {
      expect(w.options.httpOnly).toBe(true);
      expect(w.options.secure).toBe(true);
      expect(w.options.sameSite).toBe("lax");
      expect(w.options.path).toBe("/");
    }
    expect(access.options.maxAge).toBe(1800);
    expect(refresh.options.maxAge).toBeGreaterThan(6 * 86400);
    expect(refresh.options.maxAge).toBeLessThanOrEqual(7 * 86400);
  });

  it("honours SameSite=strict and a non-secure override for plain http", () => {
    vi.stubEnv("SESSION_COOKIE_SECURE", "false");
    vi.stubEnv("SESSION_COOKIE_SAMESITE", "strict");
    const s = cookieSettings();
    expect(s.secure).toBe(false);
    expect(s.sameSite).toBe("strict");
  });

  it("falls back to the configured refresh age when the token has no exp", () => {
    vi.stubEnv("SESSION_REFRESH_MAX_AGE_DAYS", "3");
    const jar = fakeJar();
    setSession(jar, { ...tokenBody(1), refresh_token: "opaque-token-without-exp" });
    expect(jar.writes.find((w) => w.name === REFRESH_COOKIE)!.options.maxAge).toBe(3 * 86400);
  });

  it("clears both cookies", () => {
    const jar = fakeJar({ [ACCESS_COOKIE]: "a", [REFRESH_COOKIE]: "r" });
    clearSession(jar);
    expect(jar.store.size).toBe(0);
  });

  it("reads exp from a JWT without verifying it", () => {
    expect(jwtExpiry(fakeJwt({ exp: 123 }))).toBe(123);
    expect(jwtExpiry("garbage")).toBeNull();
  });
});

describe("authedFetch", () => {
  const request = { method: "GET", path: "products" } as const;

  it("sends the access token from the cookie as a bearer header, never the cookies", async () => {
    const jar = fakeJar({ [ACCESS_COOKIE]: "access-0", [REFRESH_COOKIE]: "refresh-0" });
    fetchMock.mockResolvedValue(jsonResponse([]));

    const result = await authedFetch(jar, { ...request, headers: new Headers({ cookie: "x=1" }) });

    expect(result.kind).toBe("ok");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("http://api.test:8000/products");
    expect(auth(init)).toBe("Bearer access-0");
    expect(new Headers(init.headers).get("cookie")).toBeNull();
    expect(init.redirect).toBe("manual");
  });

  it("refreshes once on 401, stores the rotated tokens and retries", async () => {
    const jar = fakeJar({ [ACCESS_COOKIE]: "expired", [REFRESH_COOKIE]: "refresh-0" });
    const fresh = tokenBody(2);
    fetchMock.mockImplementation(async (url: string, init: RequestInit) => {
      if (url.endsWith("/auth/refresh")) return jsonResponse(fresh);
      return auth(init) === "Bearer expired" ? jsonResponse({ detail: "expired" }, 401) : jsonResponse({ ok: true });
    });

    const result = await authedFetch(jar, request);

    expect(result.kind).toBe("ok");
    expect(jar.store.get(ACCESS_COOKIE)).toBe("access-2");
    expect(jar.store.get(REFRESH_COOKIE)).toBe(fresh.refresh_token);
    const refreshCall = fetchMock.mock.calls.find(([u]) => String(u).endsWith("/auth/refresh"))!;
    expect(JSON.parse(refreshCall[1].body)).toEqual({ refresh_token: "refresh-0" });
    expect(fetchMock.mock.calls.filter(([u]) => String(u).endsWith("/products"))).toHaveLength(2);
  });

  it("refreshes first when the access cookie has expired (is missing)", async () => {
    const jar = fakeJar({ [REFRESH_COOKIE]: "refresh-0" });
    fetchMock.mockImplementation(async (url: string) => (url.endsWith("/auth/refresh") ? jsonResponse(tokenBody(3)) : jsonResponse([])));
    const result = await authedFetch(jar, request);
    expect(result.kind).toBe("ok");
    expect(fetchMock.mock.calls[0]![0]).toContain("/auth/refresh");
  });

  it("clears the session and reports unauthenticated when the refresh token is rejected", async () => {
    const jar = fakeJar({ [ACCESS_COOKIE]: "expired", [REFRESH_COOKIE]: "revoked" });
    fetchMock.mockImplementation(async (url: string) => (url.endsWith("/auth/refresh") ? jsonResponse({ detail: "Session expired." }, 401) : jsonResponse({}, 401)));

    const result = await authedFetch(jar, request);

    expect(result.kind).toBe("unauthenticated");
    expect(jar.store.has(ACCESS_COOKIE)).toBe(false);
    expect(jar.store.has(REFRESH_COOKIE)).toBe(false);
  });

  it("does not log the user out when the API is merely unavailable during a refresh", async () => {
    const jar = fakeJar({ [ACCESS_COOKIE]: "expired", [REFRESH_COOKIE]: "refresh-0" });
    fetchMock.mockImplementation(async (url: string) => (url.endsWith("/auth/refresh") ? jsonResponse({}, 503) : jsonResponse({}, 401)));

    const result = await authedFetch(jar, request);

    expect(result.kind).toBe("unavailable");
    expect(jar.store.get(REFRESH_COOKIE)).toBe("refresh-0");
  });

  it("gives up after one refresh when the API still answers 401", async () => {
    const jar = fakeJar({ [ACCESS_COOKIE]: "a", [REFRESH_COOKIE]: "r" });
    fetchMock.mockImplementation(async (url: string) => (url.endsWith("/auth/refresh") ? jsonResponse(tokenBody(4)) : jsonResponse({}, 401)));
    const result = await authedFetch(jar, request);
    expect(result.kind).toBe("unauthenticated");
    expect(fetchMock.mock.calls.filter(([u]) => String(u).endsWith("/auth/refresh"))).toHaveLength(1);
  });

  it("returns unauthenticated without calling the API when there is no session at all", async () => {
    const result = await authedFetch(fakeJar(), request);
    expect(result.kind).toBe("unauthenticated");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("lets a body be built from the refreshed refresh token (logout)", async () => {
    const jar = fakeJar({ [REFRESH_COOKIE]: "refresh-0" });
    const fresh = tokenBody(5);
    fetchMock.mockImplementation(async (url: string) => (url.endsWith("/auth/refresh") ? jsonResponse(fresh) : jsonResponse({}, 204)));
    await authedFetch(jar, { method: "POST", path: "auth/logout", bodyFactory: (r) => JSON.stringify({ refresh_token: r }) });
    const logout = fetchMock.mock.calls.find(([u]) => String(u).endsWith("/auth/logout"))!;
    expect(JSON.parse(logout[1].body)).toEqual({ refresh_token: fresh.refresh_token });
  });
});

describe("refreshOnce (rotation safety)", () => {
  it("shares one API call between concurrent requests with the same refresh token", async () => {
    let calls = 0;
    fetchMock.mockImplementation(async () => {
      calls += 1;
      await new Promise((r) => setTimeout(r, 10));
      return jsonResponse(tokenBody(calls));
    });
    const [a, b, c] = await Promise.all([refreshOnce("same"), refreshOnce("same"), refreshOnce("same")]);
    expect(calls).toBe(1);
    expect(a).toBe(b);
    expect(b).toBe(c);
  });

  it("serves a request that still carries the OLD cookie from the grace cache instead of replaying it", async () => {
    fetchMock.mockImplementation(async () => jsonResponse(tokenBody(1)));
    await refreshOnce("old-token");
    const again = await refreshOnce("old-token"); // would otherwise trip the API's reuse detection
    expect(again.ok).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("shares a result only with the same session, and only briefly", async () => {
    fetchMock.mockImplementation(async () => jsonResponse(tokenBody(1)));
    const start = Date.now();
    await refreshOnce("rotated", undefined, start, "victim-access");

    // Same session (same access cookie) within the grace window: served from the cache.
    await refreshOnce("rotated", undefined, start + 1_000, "victim-access");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // Only the stolen refresh token (no or another access cookie): goes to the API, whose reuse detection then fires.
    await refreshOnce("rotated", undefined, start + 1_000, undefined);
    await refreshOnce("rotated", undefined, start + 1_000, "attacker-access");
    expect(fetchMock).toHaveBeenCalledTimes(3);

    // After the grace window even the same session is not served from the cache.
    await refreshOnce("rotated", undefined, start + GRACE_MS + 1_000, "victim-access");
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("does not cache failures", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({}, 401)).mockResolvedValueOnce(jsonResponse(tokenBody(2)));
    expect((await refreshOnce("t")).ok).toBe(false);
    expect((await refreshOnce("t")).ok).toBe(true);
  });
});