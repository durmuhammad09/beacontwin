import "server-only";
import type { NextResponse } from "next/server";
import type { FlowResult } from "./auth-flows";
import { clientIp } from "./client-ip";
import { trustedProxyHops, trustProxyHeaders } from "./config";
import { csrfGuard } from "./guard";
import { json, problem, readJsonObject } from "./http";
import { nextCookieJar } from "./jar";
import type { CookieJar } from "./session";

/** A POST route: CSRF check, small JSON body, flow, JSON answer. */
export function postFlow(
  flow: (jar: CookieJar, input: Record<string, unknown>, ip?: string) => Promise<FlowResult>,
  options: { body: boolean } = { body: true },
) {
  return async function POST(request: Request): Promise<NextResponse> {
    const blocked = csrfGuard(request);
    if (blocked) return blocked;

    let input: Record<string, unknown> = {};
    if (options.body) {
      const parsed = await readJsonObject(request);
      if (!parsed) return problem(400, "Invalid request.");
      input = parsed;
    }

    const result = await flow(await nextCookieJar(), input, clientIp(request.headers, trustProxyHeaders(), trustedProxyHops()));
    return json(result.body, result.status, result.headers);
  };
}