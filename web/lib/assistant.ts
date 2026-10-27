// Asks the AI analyst: streamed (server-sent events through the BFF proxy) with a fallback to the plain endpoint.
import { ApiError, errorFromBody } from "@/lib/api/errors";
import { CSRF_HEADERS, PROXY_BASE, notifySessionExpired, post } from "@/lib/api/client";
import type { AssistantEnvelope, AssistantResult } from "@/lib/api/types";
import { reportPaymentRequired } from "@/lib/read-only";
import { readSse } from "@/lib/sse";

export interface AskHandlers {
  onMeta?: (meta: { intent?: string; provider?: string; mode?: string }) => void;
  /** Unverified narration as it arrives; the final answer replaces it. */
  onDelta?: (text: string) => void;
  onTool?: (tool: { name?: string; ok?: boolean }) => void;
}

export async function askAnalyst(query: string, handlers: AskHandlers = {}, signal?: AbortSignal): Promise<AssistantResult> {
  let response: Response;
  try {
    response = await fetch(`${PROXY_BASE}/multi-agent/stream`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "content-type": "application/json", accept: "text/event-stream", ...CSRF_HEADERS },
      body: JSON.stringify({ query }),
      signal,
    });
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw new ApiError(0, "Cannot reach the server. Check your connection and try again.");
  }

  if (response.status === 401) notifySessionExpired();

  if (!response.ok) {
    // Quota (402), read-only, validation or rate-limit errors: report them, do not silently retry.
    const error = errorFromBody(response.status, await response.json().catch(() => null));
    if (response.status === 402) reportPaymentRequired(error.message);
    throw error;
  }

  const type = response.headers.get("content-type") ?? "";
  if (!response.body || !type.includes("text/event-stream")) {
    // The stream is unavailable (e.g. buffered by an intermediary): use the plain endpoint.
    return (await post<AssistantEnvelope>("/multi-agent", { query })).result;
  }

  let final: AssistantResult | null = null;
  for await (const event of readSse(response.body, signal)) {
    const data = (event.data ?? {}) as Record<string, unknown>;
    if (event.event === "meta") handlers.onMeta?.(data as { intent?: string; provider?: string; mode?: string });
    else if (event.event === "delta" && typeof data.text === "string") handlers.onDelta?.(data.text);
    else if (event.event === "tool") handlers.onTool?.(data as { name?: string; ok?: boolean });
    else if (event.event === "answer") final = (data.result ?? null) as AssistantResult | null;
  }

  if (!final) throw new ApiError(502, "The answer was interrupted. Please ask again.");
  return final;
}