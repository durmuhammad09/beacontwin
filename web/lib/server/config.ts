// Server-only settings. Nothing in this file may be imported from client components
// (and none of these variables use the NEXT_PUBLIC_ prefix, so they never reach the browser).
import "server-only";

export { ACCESS_COOKIE, MFA_COOKIE, REFRESH_COOKIE, SSO_VERIFIER_COOKIE } from "../cookie-names";

export interface CookieSettings {
  secure: boolean;
  sameSite: "lax" | "strict";
  refreshDefaultMaxAge: number;
}

function flag(raw: string | undefined, fallback: boolean): boolean {
  if (raw === undefined || raw.trim() === "") return fallback;
  return ["1", "true", "yes", "on"].includes(raw.trim().toLowerCase());
}

export function cookieSettings(env: NodeJS.ProcessEnv = process.env): CookieSettings {
  const days = Number(env.SESSION_REFRESH_MAX_AGE_DAYS ?? "7");
  const sameSite = (env.SESSION_COOKIE_SAMESITE ?? "lax").trim().toLowerCase();
  return {
    secure: flag(env.SESSION_COOKIE_SECURE, env.NODE_ENV === "production"),
    sameSite: sameSite === "strict" ? "strict" : "lax",
    refreshDefaultMaxAge: Math.round((Number.isFinite(days) && days > 0 ? Math.min(days, 90) : 7) * 86400),
  };
}

/** The FastAPI base URL, without a trailing slash. Only http(s) is accepted. */
export function apiBaseUrl(env: NodeJS.ProcessEnv = process.env): string {
  const raw = (env.API_BASE_URL ?? "http://localhost:8000").trim();
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new Error("API_BASE_URL is not a valid URL.");
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error("API_BASE_URL must start with http:// or https://.");
  }
  return `${url.origin}${url.pathname.replace(/\/+$/, "")}`;
}

export function maxBodyBytes(env: NodeJS.ProcessEnv = process.env): number {
  const mb = Number(env.PROXY_MAX_BODY_MB ?? "32");
  return Math.round((Number.isFinite(mb) && mb > 0 ? Math.min(mb, 256) : 32) * 1024 * 1024);
}

/** True when this app runs behind a reverse proxy that sets X-Forwarded-For (never enable it when the app is reachable directly). */
export function trustProxyHeaders(env: NodeJS.ProcessEnv = process.env): boolean {
  return flag(env.TRUST_PROXY_HEADERS, false);
}

/** How many X-Forwarded-For entries (from the right) our own proxies add (TRUSTED_PROXY_HOPS, 1-5, default 1). */
export function trustedProxyHops(env: NodeJS.ProcessEnv = process.env): number {
  const hops = Number((env.TRUSTED_PROXY_HOPS ?? "1").trim() || "1");
  return Number.isInteger(hops) && hops >= 1 && hops <= 5 ? hops : 1;
}

/** Shared with the API: lets it trust the client address this server sends (CLIENT_IP_SECRET, at least 32 characters). */
export function clientIpSecret(env: NodeJS.ProcessEnv = process.env): string | null {
  const secret = (env.CLIENT_IP_SECRET ?? "").trim();
  return secret.length >= 32 ? secret : null;
}

export function appOrigin(env: NodeJS.ProcessEnv = process.env): string | null {
  const raw = (env.APP_ORIGIN ?? "").trim();
  if (!raw) return null;
  try {
    return new URL(raw).origin;
  } catch {
    return null;
  }
}