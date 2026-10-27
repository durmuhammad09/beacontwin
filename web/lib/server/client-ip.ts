// The end user's address, passed on to the API (as X-Forwarded-For) so its per-IP rate limits and audit log see the
// user and not this server. Only read from X-Forwarded-For when TRUST_PROXY_HEADERS=true, i.e. when a trusted reverse
// proxy in front of this app sets it; otherwise it would be spoofable.
const IP_PATTERN = /^[0-9a-fA-F:.]{2,45}$/;

export function clientIp(headers: Headers, trustProxy: boolean): string | undefined {
  if (!trustProxy) return undefined;
  const first = headers.get("x-forwarded-for")?.split(",")[0]?.trim();
  return first && IP_PATTERN.test(first) ? first : undefined;
}