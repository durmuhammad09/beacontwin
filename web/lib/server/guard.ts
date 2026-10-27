import "server-only";
import type { NextResponse } from "next/server";
import { appOrigin } from "./config";
import { csrfProblem } from "./csrf";
import { problem } from "./http";

/** Rejects cross-site state-changing requests. Returns a response to send, or null when the request may continue. */
export function csrfGuard(request: Request): NextResponse | null {
  const reason = csrfProblem({ method: request.method, headers: request.headers, appOrigin: appOrigin() });
  return reason ? problem(403, "Request blocked.") : null;
}