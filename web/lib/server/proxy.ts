// The data proxy: browser -> /api/backend/<path> -> FastAPI, adding the user's access token server-side.
import { clientIp } from "./client-ip";
import { csrfProblem } from "./csrf";
import { json, problem, sessionExpired, unavailable } from "./http";
import { ALLOWED_METHODS, forwardRequestHeaders, forwardResponseHeaders, safeBackendPath } from "./proxy-rules";
import { authedFetch, type CookieJar } from "./session";

export interface ProxyOptions {
  maxBodyBytes: number;
  appOrigin: string | null;
  /** Trust X-Forwarded-For from a reverse proxy in front of this app (TRUST_PROXY_HEADERS). */
  trustProxy?: boolean;
  /** How many X-Forwarded-For entries our own proxies add (TRUSTED_PROXY_HOPS). */
  proxyHops?: number;
}

/** The request body, or "too_large" when it exceeds the limit (checked up front and while streaming). */
export async function readLimitedBody(request: Request, maxBytes: number): Promise<ArrayBuffer | "too_large" | undefined> {
  const declared = Number(request.headers.get("content-length") ?? "0");
  if (declared > maxBytes) return "too_large";
  if (!request.body) return undefined;

  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;

  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > maxBytes) {
      void reader.cancel();
      return "too_large";
    }
    chunks.push(value);
  }

  if (total === 0) return undefined;
  const out = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return out.buffer;
}

function timeoutFor(path: string): number {
  return path.startsWith("multi-agent") ? 300_000 : 120_000;
}

export async function handleProxy(
  request: Request,
  segments: string[] | undefined,
  jar: CookieJar,
  options: ProxyOptions,
): Promise<Response> {
  const method = request.method.toUpperCase();

  if (!ALLOWED_METHODS.has(method)) {
    return problem(405, "Method not allowed.", undefined, { allow: [...ALLOWED_METHODS].join(", ") });
  }

  const path = safeBackendPath(segments);
  if (!path) return problem(404, "Not found.");

  if (csrfProblem({ method, headers: request.headers, appOrigin: options.appOrigin })) {
    return problem(403, "Request blocked.");
  }

  let body: ArrayBuffer | undefined;
  if (method !== "GET") {
    const read = await readLimitedBody(request, options.maxBodyBytes);
    if (read === "too_large") return problem(413, "The upload is too large.");
    body = read;
  }

  const search = new URL(request.url).search;

  const result = await authedFetch(jar, {
    method,
    path,
    search,
    headers: forwardRequestHeaders(request.headers),
    body,
    clientIp: clientIp(request.headers, options.trustProxy ?? false, options.proxyHops ?? 1),
    signal: AbortSignal.timeout(timeoutFor(path)),
  });

  if (result.kind === "unauthenticated") return sessionExpired();
  if (result.kind === "unavailable") return unavailable();

  const upstream = result.response;

  if (upstream.status >= 300 && upstream.status < 400) {
    void upstream.body?.cancel();
    return json({ detail: "Unexpected response from the service." }, 502);
  }

  const headers = forwardResponseHeaders(upstream.headers);
  const hasBody = ![101, 204, 205, 304].includes(upstream.status);
  return new Response(hasBody ? upstream.body : null, { status: upstream.status, headers });
}