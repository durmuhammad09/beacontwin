/** Where a signed-in user lands: the app's overview ("/" is the public home page). */
export const APP_HOME = "/overview";

/** A same-origin path from a ?next= parameter, or APP_HOME. Blocks absolute URLs, protocol-relative URLs and backslash tricks. */
export function safeNext(value: string | null | undefined): string {
  if (!value) return APP_HOME;
  if (!value.startsWith("/") || value.startsWith("//") || value.includes("\\") || /[\u0000-\u001f]/.test(value)) return APP_HOME;
  if (value === "/" || value.startsWith("/login") || value.startsWith("/signup") || value.startsWith("/sso/callback") || value.startsWith("/verify-email") || value.startsWith("/api/")) return APP_HOME;
  return value;
}
