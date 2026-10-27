// Small helpers for route handlers. Error bodies are always { detail } and never echo tokens or request data.
import { NextResponse } from "next/server";

export function json(body: unknown, status = 200, headers?: HeadersInit): NextResponse {
  const response = NextResponse.json(body, { status, headers });
  response.headers.set("cache-control", "no-store");
  return response;
}

export function problem(status: number, detail: string, extra?: Record<string, unknown>, headers?: HeadersInit): NextResponse {
  return json({ detail, ...extra }, status, headers);
}

export const SESSION_EXPIRED = { code: "session_expired" } as const;

export function sessionExpired(): NextResponse {
  return problem(401, "Your session has ended. Please sign in again.", SESSION_EXPIRED);
}

export function unavailable(): NextResponse {
  return problem(502, "The service is temporarily unavailable. Please try again.");
}

/** Reads a small JSON object body (sign-in forms). Null when it is missing, too large or not an object. */
export async function readJsonObject(request: Request, maxBytes = 16 * 1024): Promise<Record<string, unknown> | null> {
  const length = Number(request.headers.get("content-length") ?? "0");
  if (length > maxBytes) return null;
  try {
    const text = await request.text();
    if (text.length > maxBytes) return null;
    const parsed: unknown = JSON.parse(text);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

export function str(value: unknown, min: number, max: number): string | null {
  return typeof value === "string" && value.length >= min && value.length <= max ? value : null;
}

/** A message from the API's { detail } that is safe to show (a plain short string), else the fallback. */
export function safeDetail(body: unknown, fallback: string): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string" && detail.length > 0 && detail.length <= 300) return detail;
  }
  return fallback;
}