// Content-Security-Policy for pages. Scripts need a per-request nonce ('strict-dynamic' lets Next's own scripts load their
// chunks), so injected markup cannot run script. Styles keep 'unsafe-inline': React style attributes and chart libraries
// use inline styles, and a nonce cannot cover style attributes. Everything else is same-origin only: the browser talks to
// this server only (the API is reached through /api/backend).

/** A fresh, unguessable nonce (128 random bits, base64). */
export function makeNonce(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return btoa(String.fromCharCode(...bytes));
}

export function pageCsp(nonce: string, isDev: boolean): string {
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${isDev ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self' data:",
    `connect-src 'self'${isDev ? " ws: wss:" : ""}`,
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "object-src 'none'",
  ].join("; ");
}

/** For responses that are not pages (BFF JSON, static files): nothing may load or frame them. */
export const NON_PAGE_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'";
