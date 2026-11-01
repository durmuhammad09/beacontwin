// What the catch-all proxy (app/api/backend/[...path]) forwards, and what it refuses.

export const ALLOWED_METHODS = new Set(["GET", "POST", "PUT", "PATCH", "DELETE"]);

/** Request headers copied to the API. Everything else (cookie, host, origin, referer, hop-by-hop...) is dropped. */
const FORWARD_REQUEST_HEADERS = ["accept", "accept-language", "content-type", "x-request-id"];

/** Response headers copied back. set-cookie, www-authenticate and hop-by-hop headers are never copied. */
const FORWARD_RESPONSE_HEADERS = [
  "content-type",
  "content-disposition",
  "content-language",
  "retry-after",
  "x-request-id",
  "etag",
];

/** Backend routes the browser may never reach through the proxy (sign-in is the BFF's job; the rest is machine-to-machine). */
const BLOCKED_PREFIXES = [
  "auth/login",
  "auth/refresh",
  "auth/logout",
  "auth/register",
  "auth/verify-email",
  "auth/resend-verification",
  "auth/forgot-password",
  "auth/reset-password",
  "auth/sso",
  "auth/mfa/verify",
  "billing/webhooks",
  "shopify/webhooks",
  "scim",
  "portal",
  "metrics",
  "health",
  "docs",
  "redoc",
  "openapi.json",
  "v1",
];

const SEGMENT = /^[A-Za-z0-9._~-]+$/;

/** The validated backend path ("products/12") or null when the request must be refused. */
export function safeBackendPath(segments: string[] | undefined): string | null {
  if (!segments || segments.length === 0 || segments.length > 8) return null;

  for (const segment of segments) {
    if (!SEGMENT.test(segment) || segment === "." || segment === ".." || segment.length > 120) return null;
  }

  const path = segments.join("/");
  const lower = path.toLowerCase();

  for (const blocked of BLOCKED_PREFIXES) {
    if (lower === blocked || lower.startsWith(`${blocked}/`)) return null;
  }

  return path;
}

export function forwardRequestHeaders(incoming: Headers): Headers {
  const out = new Headers();
  for (const name of FORWARD_REQUEST_HEADERS) {
    const value = incoming.get(name);
    if (value) out.set(name, value);
  }
  return out;
}

export function forwardResponseHeaders(upstream: Headers): Headers {
  const out = new Headers();
  for (const name of FORWARD_RESPONSE_HEADERS) {
    const value = upstream.get(name);
    if (value) out.set(name, value);
  }
  // Authenticated data is never cached by the browser or an intermediary.
  out.set("cache-control", "no-store");
  out.set("x-accel-buffering", "no");
  return out;
}