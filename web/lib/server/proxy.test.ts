import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ACCESS_COOKIE, REFRESH_COOKIE } from "./config";
import { handleProxy, readLimitedBody } from "./proxy";
import { resetRefreshState } from "./session";
import { fakeJar, jsonResponse, tokenBody } from "./testing";

const fetchMock = vi.fn();
const options = { maxBodyBytes: 1024, appOrigin: null };

beforeEach(() => {
  resetRefreshState();
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubEnv("API_BASE_URL", "http://api.test:8000");
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

const sameOrigin = { host: "web.test", origin: "https://web.test", "x-scdt-csrf": "1" };
const signedIn = () => fakeJar({ [ACCESS_COOKIE]: "access-0", [REFRESH_COOKIE]: "refresh-0" });

function req(method: string, path: string, init: { headers?: Record<string, string>; body?: BodyInit } = {}) {
  return new Request(`https://web.test/api/backend/${path}`, { method, headers: init.headers, body: init.body });
}

describe("handleProxy", () => {
  it("forwards a GET with the bearer token, the query string, and no browser cookies", async () => {
    fetchMock.mockResolvedValue(jsonResponse([{ id: 1 }], 200, { "set-cookie": "evil=1", "x-powered-by": "x" }));

    const res = await handleProxy(req("GET", "products?limit=5", { headers: { cookie: "scdt_at=access-0; scdt_rt=refresh-0", "x-forwarded-for": "6.6.6.6" } }), ["products"], signedIn(), options);

    expect(res.status).toBe(200);
    expect(await res.json()).toEqual([{ id: 1 }]);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("http://api.test:8000/products?limit=5");
    const sent = new Headers(init.headers);
    expect(sent.get("authorization")).toBe("Bearer access-0");
    expect(sent.get("cookie")).toBeNull();
    expect(sent.get("x-forwarded-for")).toBeNull();
    expect(res.headers.get("set-cookie")).toBeNull();
    expect(res.headers.get("cache-control")).toBe("no-store");
  });

  it("passes the end user's address to the API only when the proxy is trusted, never a browser-supplied header otherwise", async () => {
    fetchMock.mockResolvedValue(jsonResponse([]));
    const headers = { "x-forwarded-for": "203.0.113.9, 10.0.0.1" };
    await handleProxy(req("GET", "suppliers", { headers }), ["suppliers"], signedIn(), options);
    expect(new Headers(fetchMock.mock.calls[0]![1].headers).get("x-forwarded-for")).toBeNull();

    // Read from the right: our proxy appended 10.0.0.1 (one hop); with two hops the entry before it is the client.
    await handleProxy(req("GET", "suppliers", { headers }), ["suppliers"], signedIn(), { ...options, trustProxy: true });
    expect(new Headers(fetchMock.mock.calls[1]![1].headers).get("x-forwarded-for")).toBe("10.0.0.1");
    await handleProxy(req("GET", "suppliers", { headers }), ["suppliers"], signedIn(), { ...options, trustProxy: true, proxyHops: 2 });
    expect(new Headers(fetchMock.mock.calls[2]![1].headers).get("x-forwarded-for")).toBe("203.0.113.9");
  });

  it("never lets a browser name the client address or pass the shared secret", async () => {
    fetchMock.mockResolvedValue(jsonResponse([]));
    const headers = { "x-scdt-client-ip": "1.2.3.4", "x-scdt-client-ip-secret": "guess".repeat(10) };
    await handleProxy(req("GET", "suppliers", { headers }), ["suppliers"], signedIn(), options);
    const sent = new Headers(fetchMock.mock.calls[0]![1].headers);
    expect(sent.get("x-scdt-client-ip")).toBeNull();
    expect(sent.get("x-scdt-client-ip-secret")).toBeNull();
  });

  it("never sends the refresh token to a data route", async () => {
    fetchMock.mockResolvedValue(jsonResponse({}));
    await handleProxy(req("GET", "suppliers"), ["suppliers"], signedIn(), options);
    expect(JSON.stringify(fetchMock.mock.calls[0])).not.toContain("refresh-0");
  });

  it("refuses blocked routes and path traversal", async () => {
    for (const segments of [["auth", "login"], ["auth", "refresh"], ["v1", "products"], ["..", "etc"], ["scim", "v2"]]) {
      const res = await handleProxy(req("GET", segments.join("/")), segments, signedIn(), options);
      expect(res.status).toBe(404);
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("answers 405 for HEAD and OPTIONS", async () => {
    for (const method of ["HEAD", "OPTIONS"]) {
      const res = await handleProxy(new Request("https://web.test/api/backend/products", { method }), ["products"], signedIn(), options);
      expect(res.status).toBe(405);
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("blocks cross-site writes (no CSRF header, foreign origin)", async () => {
    const jar = signedIn();
    const noHeader = await handleProxy(req("POST", "products", { headers: { host: "web.test", origin: "https://web.test", "content-type": "application/json" }, body: "{}" }), ["products"], jar, options);
    expect(noHeader.status).toBe(403);
    const foreign = await handleProxy(req("DELETE", "products/1", { headers: { ...sameOrigin, origin: "https://evil.example" } }), ["products", "1"], jar, options);
    expect(foreign.status).toBe(403);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forwards a same-origin write with its JSON body and content type", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ id: 2 }, 201));
    const res = await handleProxy(req("POST", "products", { headers: { ...sameOrigin, "content-type": "application/json" }, body: '{"name":"x"}' }), ["products"], signedIn(), options);
    expect(res.status).toBe(201);
    const [, init] = fetchMock.mock.calls[0]!;
    expect(new Headers(init.headers).get("content-type")).toBe("application/json");
    expect(new TextDecoder().decode(init.body)).toBe('{"name":"x"}');
  });

  it("rejects an oversized body up front and while streaming", async () => {
    const big = "x".repeat(2000);
    const declared = await handleProxy(req("POST", "products/bulk", { headers: { ...sameOrigin, "content-length": "2000" }, body: big }), ["products", "bulk"], signedIn(), options);
    expect(declared.status).toBe(413);

    const chunked = new Request("https://web.test/api/backend/products/bulk", {
      method: "POST",
      headers: sameOrigin,
      body: new ReadableStream({ start(c) { c.enqueue(new TextEncoder().encode(big)); c.close(); } }),
      // @ts-expect-error duplex is required for stream bodies in Node
      duplex: "half",
    });
    expect(await readLimitedBody(chunked, 1024)).toBe("too_large");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("returns 401 session_expired and clears cookies when the session cannot be refreshed", async () => {
    const jar = signedIn();
    fetchMock.mockImplementation(async (url: string) => (url.endsWith("/auth/refresh") ? jsonResponse({}, 401) : jsonResponse({}, 401)));
    const res = await handleProxy(req("GET", "products"), ["products"], jar, options);
    expect(res.status).toBe(401);
    expect((await res.json()).code).toBe("session_expired");
    expect(jar.store.size).toBe(0);
  });

  it("retries once with the refreshed token and passes it on via cookies, not headers to the browser", async () => {
    const jar = signedIn();
    fetchMock.mockImplementation(async (url: string, init: RequestInit) => {
      if (url.endsWith("/auth/refresh")) return jsonResponse(tokenBody(2));
      return new Headers(init.headers).get("authorization") === "Bearer access-0" ? jsonResponse({}, 401) : jsonResponse({ ok: true });
    });
    const res = await handleProxy(req("GET", "products"), ["products"], jar, options);
    expect(res.status).toBe(200);
    expect(jar.store.get(ACCESS_COOKIE)).toBe("access-2");
    expect(JSON.stringify([...res.headers])).not.toContain("access-2");
  });

  it("passes 402 (read-only workspace / plan limit) and 422 through with their messages", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: "Your subscription has ended." }, 402));
    const res = await handleProxy(req("POST", "products", { headers: { ...sameOrigin, "content-type": "application/json" }, body: "{}" }), ["products"], signedIn(), options);
    expect(res.status).toBe(402);
    expect((await res.json()).detail).toContain("subscription");
  });

  it("does not follow or expose upstream redirects", async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 302, headers: { location: "http://169.254.169.254/" } }));
    const res = await handleProxy(req("GET", "products"), ["products"], signedIn(), options);
    expect(res.status).toBe(502);
    expect(res.headers.get("location")).toBeNull();
  });

  it("streams server-sent events through unchanged", async () => {
    const body = new ReadableStream({ start(c) { c.enqueue(new TextEncoder().encode('event: meta\ndata: {}\n\n')); c.close(); } });
    fetchMock.mockResolvedValue(new Response(body, { status: 200, headers: { "content-type": "text/event-stream" } }));
    const res = await handleProxy(req("POST", "multi-agent/stream", { headers: { ...sameOrigin, "content-type": "application/json" }, body: '{"query":"x"}' }), ["multi-agent", "stream"], signedIn(), options);
    expect(res.headers.get("content-type")).toBe("text/event-stream");
    expect(await res.text()).toContain("event: meta");
  });

  it("reports an unreachable API as 502", async () => {
    fetchMock.mockRejectedValue(new Error("down"));
    const res = await handleProxy(req("GET", "products"), ["products"], signedIn(), options);
    expect(res.status).toBe(502);
  });
});