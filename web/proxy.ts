// Route guard (Next.js 16 renamed the "middleware" file convention to "proxy"; this is that file). Unauthenticated visitors are sent to /login. This only checks that a session cookie EXISTS (cheap, runs on
// every navigation); the API validates the token on every data request, and an invalid session ends at /login via the app shell.
import { NextResponse, type NextRequest } from "next/server";
import { ACCESS_COOKIE, REFRESH_COOKIE } from "@/lib/cookie-names";
import { makeNonce, pageCsp } from "@/lib/csp";
import { APP_HOME, safeNext } from "@/lib/safe-redirect";

/** Public pages: the marketing home, Pakistan, terms and privacy pages, sign-in, password reset, sign-up, the SSO landing page and the email confirmation link. */
const PUBLIC_PATHS = ["/pk", "/terms", "/privacy", "/login", "/signup", "/forgot-password", "/reset-password", "/sso/callback", "/verify-email"];
/** Pages a signed-in user skips (straight into the app). */
const SIGNED_OUT_ONLY = ["/", "/login", "/signup", "/forgot-password"];

export function proxy(request: NextRequest) {
  const { pathname, searchParams } = request.nextUrl;

  // The API sends the browser back to "<SSO_DASHBOARD_URL>/?sso_code=..." (or ?sso_error=...).
  if (pathname === "/") {
    const code = searchParams.get("sso_code");
    const error = searchParams.get("sso_error");
    if (code) {
      const url = request.nextUrl.clone();
      url.pathname = "/sso/callback";
      url.search = "";
      url.searchParams.set("code", code);
      return NextResponse.redirect(url);
    }
    if (error) {
      const url = request.nextUrl.clone();
      url.pathname = "/login";
      url.search = "";
      url.searchParams.set("sso_error", error.slice(0, 50));
      return NextResponse.redirect(url);
    }
  }

  const signedIn = request.cookies.has(ACCESS_COOKIE) || request.cookies.has(REFRESH_COOKIE);
  const isPublic = pathname === "/" || PUBLIC_PATHS.some((p) => pathname === p || pathname.startsWith(`${p}/`));

  if (!signedIn && !isPublic) {
    const url = request.nextUrl.clone();
    url.pathname = "/login";
    url.search = "";
    const next = safeNext(pathname);
    if (next !== APP_HOME) url.searchParams.set("next", next);
    return NextResponse.redirect(url);
  }

  if (signedIn && SIGNED_OUT_ONLY.includes(pathname)) {
    const url = request.nextUrl.clone();
    url.pathname = pathname === "/login" ? safeNext(searchParams.get("next")) : APP_HOME;
    url.search = "";
    return NextResponse.redirect(url);
  }

  // A fresh nonce per page request: Next reads it from the request's CSP header and puts it on its own scripts; the root
  // layout passes it to the theme script. The same policy goes to the browser.
  const nonce = makeNonce();
  const csp = pageCsp(nonce, process.env.NODE_ENV === "development");
  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("x-nonce", nonce);
  requestHeaders.set("Content-Security-Policy", csp);
  const response = NextResponse.next({ request: { headers: requestHeaders } });
  response.headers.set("Content-Security-Policy", csp);
  return response;
}

export const config = {
  // Everything except Next internals, the BFF routes (they authenticate themselves) and static files.
  matcher: ["/((?!api/|_next/|favicon.ico|.*\\.(?:png|jpg|jpeg|svg|ico|webp|txt|xml|json)$).*)"],
};
