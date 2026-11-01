// The sign-in flows of the BFF, independent of Next.js (so they can be unit tested with a fake cookie jar).
import { createHash, randomBytes } from "node:crypto";
import { clientIpHeaders } from "./client-ip";
import { MFA_COOKIE, REFRESH_COOKIE, SSO_VERIFIER_COOKIE, apiBaseUrl, clientIpSecret } from "./config";
import { safeDetail, str } from "./http";
import {
  authedFetch,
  clearSession,
  clearStepCookie,
  setSession,
  setStepCookie,
  type CookieJar,
  type TokenSet,
} from "./session";

export interface FlowResult {
  status: number;
  body: Record<string, unknown>;
  headers?: Record<string, string>;
}

const UNAVAILABLE: FlowResult = { status: 502, body: { detail: "The service is temporarily unavailable. Please try again." } };
const EXPIRED: FlowResult = { status: 401, body: { detail: "Sign-in expired. Please sign in again.", code: "signin_expired" } };

async function postJson(path: string, payload: unknown, ip?: string): Promise<{ response: Response; body: unknown } | null> {
  try {
    const response = await fetch(`${apiBaseUrl()}/${path}`, {
      method: "POST",
      headers: { "content-type": "application/json", accept: "application/json", ...clientIpHeaders(ip, clientIpSecret()) },
      body: JSON.stringify(payload),
      cache: "no-store",
      redirect: "manual",
      signal: AbortSignal.timeout(20_000),
    });
    const body: unknown = await response.json().catch(() => null);
    return { response, body };
  } catch {
    return null;
  }
}

/** Machine-readable codes from the API that the sign-in pages act on; any other code is dropped. */
const PASSED_CODES = new Set(["email_unverified"]);

function failure(response: Response, body: unknown): FlowResult {
  const status = response.status;
  if (status === 429) {
    const retry = response.headers.get("retry-after");
    return {
      status,
      body: { detail: "Too many attempts. Please wait a moment and try again." },
      headers: retry ? { "retry-after": retry } : undefined,
    };
  }
  if (status === 400 || status === 401 || status === 403) {
    const code = body && typeof body === "object" ? (body as { code?: unknown }).code : undefined;
    return { status, body: { detail: safeDetail(body, "Sign-in failed."), ...(typeof code === "string" && PASSED_CODES.has(code) ? { code } : {}) } };
  }
  if (status === 422) return { status, body: { detail: "Please check the details you entered." } };
  return UNAVAILABLE;
}

function isTokenResponse(body: unknown): body is TokenSet & { user: unknown } {
  return !!body && typeof body === "object" && typeof (body as TokenSet).access_token === "string" && typeof (body as TokenSet).refresh_token === "string";
}

/** Password sign-in. Result: { user } (signed in) or { mfa_required: true } (second step pending in a cookie). */
export async function login(jar: CookieJar, input: Record<string, unknown>, ip?: string): Promise<FlowResult> {
  const email = str(input.email, 3, 320);
  const password = str(input.password, 1, 128);
  if (!email || !password) return { status: 422, body: { detail: "Enter your email and password." } };

  const result = await postJson("auth/login", { email, password }, ip);
  if (!result) return UNAVAILABLE;
  if (!result.response.ok) return failure(result.response, result.body);

  const body = result.body as Record<string, unknown> | null;

  if (body && body.mfa_required === true && typeof body.mfa_token === "string") {
    const ttl = typeof body.expires_in === "number" ? Math.min(Math.max(body.expires_in, 60), 900) : 300;
    setStepCookie(jar, MFA_COOKIE, body.mfa_token, ttl);
    return { status: 200, body: { mfa_required: true } };
  }

  if (!isTokenResponse(body)) return UNAVAILABLE;
  setSession(jar, body);
  return { status: 200, body: { user: body.user } };
}

const TERMS_REQUIRED = "Accept the Terms of Service and Privacy Policy to create an account.";

/** A safe message for a 422 from /auth/register. Only the password rule text (written by the API) is passed through. */
function registerValidationMessage(body: unknown): string {
  if (body && typeof body === "object" && (body as { detail?: unknown }).detail === TERMS_REQUIRED) return TERMS_REQUIRED;
  const errors = body && typeof body === "object" && Array.isArray((body as { detail?: unknown }).detail) ? ((body as { detail: unknown[] }).detail) : [];
  for (const error of errors) {
    if (!error || typeof error !== "object") continue;
    const loc = Array.isArray((error as { loc?: unknown }).loc) ? (error as { loc: unknown[] }).loc : [];
    const field = loc[loc.length - 1];
    if (field === "email") return "Enter a valid work email.";
    if (field === "company_name") return "Enter your company name (2 to 200 characters).";
    if (field === "password" || field === "new_password") {
      const msg = (error as { msg?: unknown }).msg;
      const text = typeof msg === "string" ? msg.replace(/^Value error, /, "") : "";
      return /^Password must contain [a-z0-9 ,]+\.$/i.test(text) ? text : "Choose a stronger password.";
    }
  }
  return "Please check the details you entered.";
}

/**
 * Self-service sign-up: creates the company and its owner, then signs in (tokens only in httpOnly cookies). When the API
 * requires email verification it answers 202 without tokens: { verification_required: true, email } is passed on.
 */
export async function register(jar: CookieJar, input: Record<string, unknown>, ip?: string): Promise<FlowResult> {
  const companyName = str(typeof input.company_name === "string" ? input.company_name.trim() : input.company_name, 2, 200);
  const email = str(input.email, 3, 320);
  const password = str(input.password, 1, 128);
  if (!companyName || !email || !password) return { status: 422, body: { detail: "Enter your company name, work email and a password." } };

  if (input.accept_terms !== true) return { status: 422, body: { detail: TERMS_REQUIRED } };

  const result = await postJson("auth/register", { company_name: companyName, email, password, accept_terms: true }, ip);
  if (!result) return UNAVAILABLE;
  if (result.response.status === 422) return { status: 422, body: { detail: registerValidationMessage(result.body) } };
  if (result.response.status === 503) return { status: 503, body: { detail: "Sign-up is temporarily unavailable. Please try again later." } };
  if (result.response.status === 202) {
    const pending = result.body as { verification_required?: unknown; email?: unknown } | null;
    if (pending?.verification_required !== true) return UNAVAILABLE;
    return { status: 202, body: { verification_required: true, email: typeof pending.email === "string" ? pending.email.slice(0, 320) : email } };
  }
  if (!result.response.ok) {
    const failed = failure(result.response, result.body);
    return failed.status === 400 || failed.status === 403 ? { ...failed, body: { detail: safeDetail(result.body, "Sign-up failed.") } } : failed;
  }

  if (!isTokenResponse(result.body)) return UNAVAILABLE;
  setSession(jar, result.body);
  return { status: 201, body: { user: result.body.user } };
}

/** The emailed confirmation link (/verify-email?token=...): confirms the address and signs in like a password sign-in. */
export async function verifyEmail(jar: CookieJar, input: Record<string, unknown>, ip?: string): Promise<FlowResult> {
  const token = str(input.token, 20, 200);
  if (!token) return { status: 400, body: { detail: "This confirmation link is invalid or has expired. Sign in to get a new one." } };

  const result = await postJson("auth/verify-email", { token }, ip);
  if (!result) return UNAVAILABLE;
  if (!result.response.ok) return failure(result.response, result.body);

  const body = result.body as Record<string, unknown> | null;

  if (body && body.mfa_required === true && typeof body.mfa_token === "string") {
    const ttl = typeof body.expires_in === "number" ? Math.min(Math.max(body.expires_in, 60), 900) : 300;
    setStepCookie(jar, MFA_COOKIE, body.mfa_token, ttl);
    return { status: 200, body: { mfa_required: true } };
  }

  if (!isTokenResponse(body)) return UNAVAILABLE;
  setSession(jar, body);
  return { status: 200, body: { user: body.user } };
}

const RESET_INVALID = "This reset link is invalid or has expired. Ask for a new one.";
const RESET_NO_EMAIL = "Password reset by email is not available yet. Ask your company's owner to set a temporary password.";

/** "Forgot password?": the API answers the same whether or not the address has an account (nothing is revealed). */
export async function forgotPassword(_jar: CookieJar, input: Record<string, unknown>, ip?: string): Promise<FlowResult> {
  const email = str(input.email, 3, 320);
  if (!email) return { status: 422, body: { detail: "Enter your work email." } };

  const result = await postJson("auth/forgot-password", { email }, ip);
  if (!result) return UNAVAILABLE;
  if (result.response.status === 422) return { status: 422, body: { detail: "Enter a valid work email." } };
  if (result.response.status === 503) return { status: 503, body: { detail: RESET_NO_EMAIL } };
  if (!result.response.ok) return failure(result.response, result.body);
  return { status: 202, body: { requested: true } };
}

/** The emailed reset link (/reset-password?token=...): sets the new password. It does not sign in. */
export async function resetPassword(_jar: CookieJar, input: Record<string, unknown>, ip?: string): Promise<FlowResult> {
  const token = str(input.token, 20, 200);
  if (!token) return { status: 400, body: { detail: RESET_INVALID } };
  const password = str(input.new_password, 1, 128);
  if (!password) return { status: 422, body: { detail: "Choose a new password." } };

  const result = await postJson("auth/reset-password", { token, new_password: password }, ip);
  if (!result) return UNAVAILABLE;
  if (result.response.status === 422) return { status: 422, body: { detail: registerValidationMessage(result.body) } };
  if (result.response.status === 400) return { status: 400, body: { detail: RESET_INVALID } };
  if (!result.response.ok) return failure(result.response, result.body);
  return { status: 200, body: { reset: true } };
}

/** A new confirmation email. The API answers the same whether or not the address has an account waiting. */
export async function resendVerification(_jar: CookieJar, input: Record<string, unknown>, ip?: string): Promise<FlowResult> {
  const email = str(input.email, 3, 320);
  if (!email) return { status: 422, body: { detail: "Enter your work email." } };

  const result = await postJson("auth/resend-verification", { email }, ip);
  if (!result) return UNAVAILABLE;
  if (result.response.status === 422) return { status: 422, body: { detail: "Enter a valid work email." } };
  if (!result.response.ok) return failure(result.response, result.body);
  return { status: 202, body: { verification_required: true } };
}

/** Second sign-in step: the authenticator code (or a recovery code) plus the mfa token kept in the cookie. */
export async function verifyMfa(jar: CookieJar, input: Record<string, unknown>, ip?: string): Promise<FlowResult> {
  const mfaToken = jar.get(MFA_COOKIE);
  if (!mfaToken) return EXPIRED;

  const code = str(input.code, 6, 10);
  const recovery = str(input.recovery_code, 16, 40);
  if ((code === null) === (recovery === null)) return { status: 422, body: { detail: "Enter the 6-digit code or a recovery code." } };

  const result = await postJson("auth/mfa/verify", { mfa_token: mfaToken, ...(code ? { code } : { recovery_code: recovery }) }, ip);
  if (!result) return UNAVAILABLE;

  if (!result.response.ok) {
    // An expired or revoked sign-in step cannot be retried: start over. A wrong code can.
    if (result.response.status === 401 && /expired/i.test(safeDetail(result.body, ""))) clearStepCookie(jar, MFA_COOKIE);
    return failure(result.response, result.body);
  }

  if (!isTokenResponse(result.body)) return UNAVAILABLE;
  clearStepCookie(jar, MFA_COOKIE);
  setSession(jar, result.body);
  return { status: 200, body: { user: result.body.user } };
}

function base64url(buffer: Buffer): string {
  return buffer.toString("base64").replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** Asks the API whether the e-mail's domain uses SSO. Adds an S256 exchange challenge; the verifier stays in a cookie. */
export async function ssoDiscover(jar: CookieJar, input: Record<string, unknown>, ip?: string): Promise<FlowResult> {
  const email = str(input.email, 3, 320);
  if (!email) return { status: 422, body: { detail: "Enter your work email." } };

  const result = await postJson("auth/sso/discover", { email }, ip);
  if (!result) return UNAVAILABLE;
  if (!result.response.ok) return failure(result.response, result.body);

  const body = result.body as { sso?: boolean; start_url?: string | null } | null;
  if (!body?.sso || !body.start_url) return { status: 200, body: { sso: false } };

  let start: URL;
  try {
    start = new URL(body.start_url);
  } catch {
    return UNAVAILABLE;
  }
  if (start.protocol !== "https:" && start.protocol !== "http:") return UNAVAILABLE;

  const verifier = base64url(randomBytes(48)); // 64 characters, within the API's 43..128 range
  start.searchParams.set("exchange_challenge", base64url(createHash("sha256").update(verifier).digest()));
  start.searchParams.set("login_hint", email.slice(0, 320));
  setStepCookie(jar, SSO_VERIFIER_COOKIE, verifier, 600);

  return { status: 200, body: { sso: true, start_url: start.toString() } };
}

/** Trades the one-time sso_code (from the redirect) for the session. */
export async function ssoExchange(jar: CookieJar, input: Record<string, unknown>, ip?: string): Promise<FlowResult> {
  const code = str(input.code, 20, 200);
  if (!code) return { status: 422, body: { detail: "The sign-in link is not valid." } };

  const verifier = jar.get(SSO_VERIFIER_COOKIE);
  const result = await postJson("auth/sso/exchange", { code, ...(verifier ? { code_verifier: verifier } : {}) }, ip);
  if (!result) return UNAVAILABLE;
  clearStepCookie(jar, SSO_VERIFIER_COOKIE); // single use either way
  if (!result.response.ok) return failure(result.response, result.body);

  if (!isTokenResponse(result.body)) return UNAVAILABLE;
  setSession(jar, result.body);
  return { status: 200, body: { user: result.body.user } };
}

/** The signed-in user (refreshing the tokens when needed). */
export async function currentUser(jar: CookieJar, ip?: string): Promise<FlowResult> {
  const result = await authedFetch(jar, { method: "GET", path: "auth/me", headers: new Headers({ accept: "application/json" }), clientIp: ip });
  if (result.kind === "unauthenticated") return { status: 401, body: { detail: "Your session has ended. Please sign in again.", code: "session_expired" } };
  if (result.kind === "unavailable") return UNAVAILABLE;
  if (!result.response.ok) return UNAVAILABLE;
  const user: unknown = await result.response.json().catch(() => null);
  return user ? { status: 200, body: { user } } : UNAVAILABLE;
}

/** Revokes the refresh token at the API (best effort) and always clears the cookies. */
export async function logout(jar: CookieJar, ip?: string): Promise<FlowResult> {
  const refreshToken = jar.get(REFRESH_COOKIE);

  if (refreshToken) {
    await authedFetch(jar, {
      method: "POST",
      path: "auth/logout",
      headers: new Headers({ "content-type": "application/json" }),
      bodyFactory: (current) => JSON.stringify({ refresh_token: current }),
      clientIp: ip,
    }).catch(() => null);
  }

  clearSession(jar);
  clearStepCookie(jar, MFA_COOKIE);
  clearStepCookie(jar, SSO_VERIFIER_COOKIE);
  return { status: 200, body: { ok: true } };
}