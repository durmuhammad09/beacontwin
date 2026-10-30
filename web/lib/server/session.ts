// Session handling for the BFF: tokens live ONLY in httpOnly cookies set by this server.
//  - access token  (scdt_at):  short lived, sent to the API as "Authorization: Bearer"
//  - refresh token (scdt_rt):  only ever sent to the API's /auth/refresh and /auth/logout, never forwarded elsewhere
// Refresh rotation: the API revokes a refresh token when it is used, and revokes EVERY session of the user if
// a revoked token is presented again. So parallel requests that all find the access token expired must share ONE
// refresh call (single flight), and requests that were already in flight with the old cookie get the same result.
import { createHash } from "node:crypto";
import {
  ACCESS_COOKIE,
  MFA_COOKIE,
  REFRESH_COOKIE,
  SSO_VERIFIER_COOKIE,
  apiBaseUrl,
  clientIpSecret,
  cookieSettings,
  type CookieSettings,
} from "./config";
import { clientIpHeaders } from "./client-ip";

export interface CookieOptions {
  httpOnly: boolean;
  secure: boolean;
  sameSite: "lax" | "strict";
  path: string;
  maxAge: number;
}

export interface CookieJar {
  get(name: string): string | undefined;
  set(name: string, value: string, options: CookieOptions): void;
}

export interface TokenSet {
  access_token: string;
  refresh_token: string;
  expires_in: number;
}

export type RefreshResult =
  | { ok: true; tokens: TokenSet; user?: unknown }
  | { ok: false; reason: "invalid" | "unavailable" };

const AUTH_PATH = "/api/auth";

// ---------- cookies ----------

function baseOptions(settings: CookieSettings, maxAge: number, path = "/"): CookieOptions {
  return { httpOnly: true, secure: settings.secure, sameSite: settings.sameSite, path, maxAge };
}

/** The "exp" claim (seconds since epoch) of a JWT, read WITHOUT verifying it (only used to size the cookie lifetime). */
export function jwtExpiry(token: string): number | null {
  try {
    const part = token.split(".")[1];
    if (!part) return null;
    const json = JSON.parse(Buffer.from(part.replace(/-/g, "+").replace(/_/g, "/"), "base64").toString("utf8"));
    return typeof json.exp === "number" ? json.exp : null;
  } catch {
    return null;
  }
}

export function setSession(jar: CookieJar, tokens: TokenSet, settings: CookieSettings = cookieSettings(), now = Date.now()): void {
  const accessAge = Math.max(30, Math.min(Math.floor(tokens.expires_in || 0) || 900, 24 * 3600));
  const exp = jwtExpiry(tokens.refresh_token);
  const refreshAge = exp ? Math.max(60, exp - Math.floor(now / 1000)) : settings.refreshDefaultMaxAge;

  jar.set(ACCESS_COOKIE, tokens.access_token, baseOptions(settings, accessAge));
  jar.set(REFRESH_COOKIE, tokens.refresh_token, baseOptions(settings, refreshAge));
}

export function clearSession(jar: CookieJar, settings: CookieSettings = cookieSettings()): void {
  jar.set(ACCESS_COOKIE, "", baseOptions(settings, 0));
  jar.set(REFRESH_COOKIE, "", baseOptions(settings, 0));
}

/** Short-lived cookies for the two-step flows. Scoped to /api/auth so they are never sent with data requests. */
export function setStepCookie(
  jar: CookieJar,
  name: typeof MFA_COOKIE | typeof SSO_VERIFIER_COOKIE,
  value: string,
  maxAge: number,
  settings: CookieSettings = cookieSettings(),
): void {
  jar.set(name, value, { ...baseOptions(settings, maxAge, AUTH_PATH), sameSite: "strict" });
}

export function clearStepCookie(
  jar: CookieJar,
  name: typeof MFA_COOKIE | typeof SSO_VERIFIER_COOKIE,
  settings: CookieSettings = cookieSettings(),
): void {
  setStepCookie(jar, name, "", 0, settings);
}

// ---------- refresh (single flight) ----------

// The grace cache is short and bound to the browser session: a result is shared only with requests carrying the same
// refresh token AND the same access cookie, so someone holding just a stolen, already-rotated refresh token cannot
// collect the new pair from it (the API's reuse detection then revokes every session instead).
export const GRACE_MS = 5_000;
const inflight = new Map<string, Promise<RefreshResult>>();
const recent = new Map<string, { at: number; result: RefreshResult }>();

function cacheKey(refreshToken: string, binding: string | undefined): string {
  return createHash("sha256").update(refreshToken).update("\u0000").update(binding ?? "").digest("base64url");
}

/** For tests. */
export function resetRefreshState(): void {
  inflight.clear();
  recent.clear();
}

async function callRefresh(refreshToken: string, ip?: string): Promise<RefreshResult> {
  let response: Response;
  try {
    response = await fetch(`${apiBaseUrl()}/auth/refresh`, {
      method: "POST",
      headers: { "content-type": "application/json", accept: "application/json", ...clientIpHeaders(ip, clientIpSecret()) },
      body: JSON.stringify({ refresh_token: refreshToken }),
      cache: "no-store",
      redirect: "manual",
      signal: AbortSignal.timeout(15_000),
    });
  } catch {
    return { ok: false, reason: "unavailable" };
  }

  if (response.status === 401 || response.status === 403 || response.status === 422) {
    return { ok: false, reason: "invalid" };
  }
  if (!response.ok) return { ok: false, reason: "unavailable" };

  try {
    const body = (await response.json()) as TokenSet & { user?: unknown };
    if (typeof body.access_token !== "string" || typeof body.refresh_token !== "string") {
      return { ok: false, reason: "unavailable" };
    }
    return { ok: true, tokens: body, user: body.user };
  } catch {
    return { ok: false, reason: "unavailable" };
  }
}

/** `binding`: the request's access cookie (absent when it has expired). Only requests of the same session share a result. */
export function refreshOnce(refreshToken: string, ip?: string, now = Date.now(), binding?: string): Promise<RefreshResult> {
  for (const [key, entry] of recent) {
    if (now - entry.at > GRACE_MS) recent.delete(key);
  }

  const key = cacheKey(refreshToken, binding);
  const cached = recent.get(key);
  if (cached) return Promise.resolve(cached.result);

  const running = inflight.get(key);
  if (running) return running;

  const promise = callRefresh(refreshToken, ip)
    .then((result) => {
      if (result.ok) recent.set(key, { at: Date.now(), result });
      return result;
    })
    .finally(() => {
      inflight.delete(key);
    });

  inflight.set(key, promise);
  return promise;
}

// ---------- authenticated calls to the API ----------

export interface ApiRequest {
  method: string;
  /** Path below the API root without a leading slash, e.g. "products/12". */
  path: string;
  /** Query string including "?" or empty. */
  search?: string;
  headers?: Headers;
  body?: ArrayBuffer | string;
  /** Builds the body from the CURRENT refresh token (it changes when the call had to refresh first). */
  bodyFactory?: (refreshToken: string | undefined) => string;
  signal?: AbortSignal;
  /** The end user's address (see client-ip.ts), sent as X-Forwarded-For. */
  clientIp?: string;
}

export type AuthedResult =
  | { kind: "ok"; response: Response }
  | { kind: "unauthenticated" }
  | { kind: "unavailable" };

async function send(request: ApiRequest, accessToken: string, refreshToken: string | undefined): Promise<Response> {
  const headers = new Headers(request.headers);
  headers.set("authorization", `Bearer ${accessToken}`);
  headers.delete("cookie");
  for (const name of ["x-forwarded-for", "x-scdt-client-ip", "x-scdt-client-ip-secret"]) headers.delete(name);
  for (const [name, value] of Object.entries(clientIpHeaders(request.clientIp, clientIpSecret()))) headers.set(name, value);

  return fetch(`${apiBaseUrl()}/${request.path}${request.search ?? ""}`, {
    method: request.method,
    headers,
    body: request.bodyFactory ? request.bodyFactory(refreshToken) : request.body,
    cache: "no-store",
    redirect: "manual", // never follow a redirect with the Authorization header attached
    signal: request.signal,
  });
}

/**
 * Calls the API as the signed-in user. Refreshes the tokens (once) when the access token is missing or rejected,
 * stores the rotated tokens in the cookie jar, and clears the session when the refresh token is no longer valid.
 */
export async function authedFetch(jar: CookieJar, request: ApiRequest): Promise<AuthedResult> {
  const settings = cookieSettings();
  let access = jar.get(ACCESS_COOKIE);
  const sessionBinding = access;
  let currentRefresh = jar.get(REFRESH_COOKIE);
  let refreshed = false;

  const refresh = async (): Promise<"ok" | "unauthenticated" | "unavailable"> => {
    refreshed = true;
    const refreshToken = currentRefresh;
    if (!refreshToken) {
      clearSession(jar, settings);
      return "unauthenticated";
    }
    const result = await refreshOnce(refreshToken, request.clientIp, Date.now(), sessionBinding);
    if (!result.ok) {
      if (result.reason === "invalid") {
        clearSession(jar, settings);
        return "unauthenticated";
      }
      return "unavailable";
    }
    setSession(jar, result.tokens, settings);
    access = result.tokens.access_token;
    currentRefresh = result.tokens.refresh_token;
    return "ok";
  };

  if (!access) {
    const outcome = await refresh();
    if (outcome !== "ok") return { kind: outcome };
  }

  let response: Response;
  try {
    response = await send(request, access as string, currentRefresh);
  } catch {
    return { kind: "unavailable" };
  }

  if (response.status === 401 && !refreshed) {
    void response.body?.cancel();
    const outcome = await refresh();
    if (outcome !== "ok") return { kind: outcome };
    try {
      response = await send(request, access as string, currentRefresh);
    } catch {
      return { kind: "unavailable" };
    }
  }

  if (response.status === 401) {
    void response.body?.cancel();
    clearSession(jar, settings);
    return { kind: "unauthenticated" };
  }

  return { kind: "ok", response };
}