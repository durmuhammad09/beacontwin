// The end user's address, passed on to the API so its per-IP rate limits and audit log see the user and not this server.
// Read from X-Forwarded-For only when TRUST_PROXY_HEADERS=true (a trusted reverse proxy in front of this app sets it),
// and from the RIGHT: the last TRUSTED_PROXY_HOPS entries were added by our own proxies, anything further left was
// written by the client. The API accepts the address only with the shared CLIENT_IP_SECRET (X-SCDT-Client-IP);
// X-Forwarded-For is also sent for APIs that trust their own proxy instead.
const IP_PATTERN = /^[0-9a-fA-F:.]{2,45}$/;

export function clientIp(headers: Headers, trustProxy: boolean, hops = 1): string | undefined {
  if (!trustProxy) return undefined;
  const entries = (headers.get("x-forwarded-for") ?? "")
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
  if (entries.length < hops) return undefined;
  const chosen = entries[entries.length - hops];
  return chosen && IP_PATTERN.test(chosen) ? chosen : undefined;
}

/** Headers that carry the client address to the API. */
export function clientIpHeaders(ip: string | undefined, secret: string | null): Record<string, string> {
  if (!ip) return {};
  return {
    "x-forwarded-for": ip,
    ...(secret ? { "x-scdt-client-ip": ip, "x-scdt-client-ip-secret": secret } : {}),
  };
}
