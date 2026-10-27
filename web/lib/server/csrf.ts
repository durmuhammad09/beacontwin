// CSRF protection for state-changing requests to the BFF. Three independent layers:
//  1. SameSite cookies (set in session.ts),
//  2. the request must come from our own origin (Origin header; Sec-Fetch-Site as a fallback),
//  3. a custom header that a cross-site page cannot add without a CORS preflight (which we never answer).

export const CSRF_HEADER = "x-scdt-csrf";
export const CSRF_VALUE = "1";

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

export function isSafeMethod(method: string): boolean {
  return SAFE_METHODS.has(method.toUpperCase());
}

export interface CsrfContext {
  method: string;
  headers: Headers;
  /** Configured public origin (APP_ORIGIN), if any. */
  appOrigin?: string | null;
}

/** Null when the request passes; otherwise a short reason (safe to log, never contains user data). */
export function csrfProblem({ method, headers, appOrigin }: CsrfContext): string | null {
  if (isSafeMethod(method)) return null;

  if (headers.get(CSRF_HEADER) !== CSRF_VALUE) return "missing csrf header";

  const origin = headers.get("origin");

  if (origin) {
    if (appOrigin) return origin === appOrigin ? null : "origin mismatch";
    const host = headers.get("host");
    try {
      return host && new URL(origin).host === host ? null : "origin mismatch";
    } catch {
      return "origin mismatch";
    }
  }

  // No Origin (some same-origin requests): the browser's own Sec-Fetch-Site must say so.
  return headers.get("sec-fetch-site") === "same-origin" ? null : "no origin";
}