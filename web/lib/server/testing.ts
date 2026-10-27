// Helpers for the server-side unit tests (not imported by application code).
import type { CookieJar, CookieOptions } from "./session";

export interface FakeJar extends CookieJar {
  store: Map<string, string>;
  writes: Array<{ name: string; value: string; options: CookieOptions }>;
}

export function fakeJar(initial: Record<string, string> = {}): FakeJar {
  const store = new Map(Object.entries(initial));
  const writes: FakeJar["writes"] = [];
  return {
    store,
    writes,
    get: (name) => store.get(name),
    set: (name, value, options) => {
      writes.push({ name, value, options });
      if (options.maxAge === 0 || value === "") store.delete(name);
      else store.set(name, value);
    },
  };
}

export function fakeJwt(payload: Record<string, unknown>): string {
  const b64 = (o: unknown) => Buffer.from(JSON.stringify(o)).toString("base64url");
  return `${b64({ alg: "HS256", typ: "JWT" })}.${b64(payload)}.signature`;
}

export function jsonResponse(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(status === 204 ? null : JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
}

export function tokenBody(n: number, extra: Record<string, unknown> = {}) {
  return {
    access_token: `access-${n}`,
    refresh_token: fakeJwt({ exp: Math.floor(Date.now() / 1000) + 7 * 86400, n }),
    token_type: "bearer",
    expires_in: 1800,
    user: { id: 1, company_id: 1, email: "a@example.com", role: "OWNER", is_active: true },
    ...extra,
  };
}