/** A same-origin path from a ?next= parameter, or "/". Blocks absolute URLs, protocol-relative URLs and backslash tricks. */
export function safeNext(value: string | null | undefined): string {
  if (!value) return "/";
  if (!value.startsWith("/") || value.startsWith("//") || value.includes("\\") || /[\u0000-\u001f]/.test(value)) return "/";
  if (value.startsWith("/login") || value.startsWith("/sso/callback") || value.startsWith("/api/")) return "/";
  return value;
}