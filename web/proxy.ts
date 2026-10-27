// Route guard (Next.js 16 renamed the "middleware" file convention to "proxy"; this is that file). Unauthenticated visitors are sent to /login. This only checks that a session cookie EXISTS (cheap, runs on
// every navigation); the API validates the token on every data request, and an invalid session ends at /login via the app shell.
import { NextResponse, type NextRequest } from "next/server";
import { ACCESS_COOKIE, REFRESH_COOKIE } from "@/lib/cookie-names";
import { safeNext } from "@/lib/safe-redirect";

const PUBLIC_PATHS = ["/login", "/sso/callback"];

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
  const isPublic = PUBLIC_PATHS.some((p) => pathname === p || pathname.startsWith(`${p}/`));

  if (!signedIn && !isPublic) {
    const url = request.nextUrl.clone();
    url.pathname = "/login";
    url.search = "";
    const next = safeNext(pathname);
    if (next !== "/") url.searchParams.set("next", next);
    return NextResponse.redirect(url);
  }

  if (signedIn && pathname === "/login") {
    const url = request.nextUrl.clone();
    url.pathname = safeNext(searchParams.get("next"));
    url.search = "";
    return NextResponse.redirect(url);
  }

  return NextResponse.next();
}

export const config = {
  // Everything except Next internals, the BFF routes (they authenticate themselves) and static files.
  matcher: ["/((?!api/|_next/|favicon.ico|.*\\.(?:png|jpg|jpeg|svg|ico|webp|txt|xml|json)$).*)"],
};