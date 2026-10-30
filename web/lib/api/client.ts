// The typed API client. Types come from the FastAPI OpenAPI schema (npm run gen:api -> lib/api/schema.d.ts).
// The browser only ever talks to this app's own origin: /api/backend/* is proxied to FastAPI by the server, which adds
// the access token from an httpOnly cookie. No token is ever readable here.
import createClient, { type Middleware } from "openapi-fetch";
import type { paths } from "./schema";
import { ApiError, errorFromBody } from "./errors";
import { reportPaymentRequired } from "../read-only";

export const PROXY_BASE = "/api/backend";
export const CSRF_HEADERS = { "x-scdt-csrf": "1" } as const;

/** Where to send the user when the session is gone. Set by the app shell so we navigate through the router. */
let onSessionExpired: (() => void) | null = null;
export function setSessionExpiredHandler(handler: (() => void) | null): void {
  onSessionExpired = handler;
}

export function notifySessionExpired(): void {
  onSessionExpired?.();
}

const guard: Middleware = {
  onRequest({ request }) {
    request.headers.set("x-scdt-csrf", "1");
    return request;
  },
  async onResponse({ response }) {
    if (response.status === 401) notifySessionExpired();
    if (response.status === 402) reportPaymentRequired();
    return undefined;
  },
};

export const api = createClient<paths>({ baseUrl: PROXY_BASE, credentials: "same-origin" });
api.use(guard);

type Result<T> = { data?: T; error?: unknown; response: Response };

/** Returns the data of an openapi-fetch result, or throws an ApiError. T is the caller's type for untyped endpoints. */
export function unwrap<T>(result: Result<unknown>): T {
  if (result.error !== undefined || !result.response.ok) {
    throw errorFromBody(result.response.status, result.error);
  }
  return result.data as T;
}

/** For endpoints the generated types do not describe (plain-dict reports) and for multipart-free JSON calls. */
export async function request<T>(
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  options: { query?: Record<string, string | number | boolean | null | undefined>; body?: unknown; signal?: AbortSignal } = {},
): Promise<T> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(options.query ?? {})) {
    if (value !== null && value !== undefined && value !== "") params.set(key, String(value));
  }
  const url = `${PROXY_BASE}${path}${params.size ? `?${params}` : ""}`;

  let response: Response;
  try {
    response = await fetch(url, {
      method,
      credentials: "same-origin",
      headers: {
        accept: "application/json",
        ...CSRF_HEADERS,
        ...(options.body !== undefined ? { "content-type": "application/json" } : {}),
      },
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: options.signal,
    });
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw new ApiError(0, "Cannot reach the server. Check your connection and try again.");
  }

  if (response.status === 401) notifySessionExpired();
  if (response.status === 204) return undefined as T;

  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const error = errorFromBody(response.status, body);
    if (response.status === 402) reportPaymentRequired(error.message);
    throw error;
  }
  return body as T;
}

export const get = <T>(path: string, query?: Record<string, string | number | boolean | null | undefined>, signal?: AbortSignal) =>
  request<T>("GET", path, { query, signal });
export const post = <T>(path: string, body?: unknown) => request<T>("POST", path, { body: body ?? {} });
export const put = <T>(path: string, body?: unknown) => request<T>("PUT", path, { body });
export const patch = <T>(path: string, body?: unknown) => request<T>("PATCH", path, { body });
export const del = <T>(path: string) => request<T>("DELETE", path);

/** Downloads a binary response (PDF, XLSX) through the proxy as a Blob. The session cookie travels with the request; no token is in the URL. */
export async function getBlob(path: string, signal?: AbortSignal): Promise<Blob> {
  let response: Response;
  try {
    response = await fetch(`${PROXY_BASE}${path}`, { method: "GET", credentials: "same-origin", headers: { ...CSRF_HEADERS }, signal });
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw new ApiError(0, "Cannot reach the server. Check your connection and try again.");
  }
  if (response.status === 401) notifySessionExpired();
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const error = errorFromBody(response.status, body);
    if (response.status === 402) reportPaymentRequired(error.message);
    throw error;
  }
  return response.blob();
}

/** Calls one of the BFF's own routes (/api/auth/*). */
export async function authRequest<T>(path: string, body?: unknown, method: "GET" | "POST" = "POST"): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api/auth${path}`, {
      method,
      credentials: "same-origin",
      headers: { accept: "application/json", ...(method === "POST" ? { ...CSRF_HEADERS, "content-type": "application/json" } : {}) },
      body: method === "POST" ? JSON.stringify(body ?? {}) : undefined,
    });
  } catch {
    throw new ApiError(0, "Cannot reach the server. Check your connection and try again.");
  }
  const parsed: unknown = await response.json().catch(() => null);
  if (!response.ok) throw errorFromBody(response.status, parsed);
  return parsed as T;
}