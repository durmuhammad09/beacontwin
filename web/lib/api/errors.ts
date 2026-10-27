export interface FieldError {
  field: string;
  message: string;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code?: string;
  readonly errors: FieldError[];

  constructor(status: number, message: string, options: { code?: string; errors?: FieldError[] } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = options.code;
    this.errors = options.errors ?? [];
  }

  /** 402: plan limit reached or subscription ended (the workspace is read-only). */
  get isPaymentRequired(): boolean {
    return this.status === 402;
  }

  get isForbidden(): boolean {
    return this.status === 403;
  }

  get isSessionExpired(): boolean {
    return this.status === 401;
  }
}

/** Builds an ApiError from a failed response body ({ detail, errors?, code? }). Never includes request data. */
export function errorFromBody(status: number, body: unknown): ApiError {
  const fallback: Record<number, string> = {
    400: "The request could not be processed.",
    401: "Your session has ended. Please sign in again.",
    402: "Your plan does not allow this action.",
    403: "You do not have permission to do this.",
    404: "Not found.",
    409: "This change conflicts with another change. Please retry.",
    413: "The upload is too large.",
    422: "Please check the values you entered.",
    429: "Too many requests. Please wait a moment and try again.",
  };
  let message = fallback[status] ?? (status >= 500 ? "Something went wrong. Please try again." : "The request failed.");
  let code: string | undefined;
  let errors: FieldError[] = [];

  if (body && typeof body === "object") {
    const record = body as Record<string, unknown>;
    if (typeof record.detail === "string" && record.detail.length <= 400) message = record.detail;
    // Bulk imports refuse the whole file with { detail: { errors: ["Row 3: ...", ...] } } (nothing is imported).
    if (record.detail && typeof record.detail === "object" && !Array.isArray(record.detail)) {
      const nested = (record.detail as Record<string, unknown>).errors;
      if (Array.isArray(nested)) {
        message = "The file has errors. Nothing was imported.";
        errors = nested.slice(0, 200).map((e) => ({ field: "", message: String(e).slice(0, 500) }));
      }
    }
    if (typeof record.code === "string") code = record.code;
    if (Array.isArray(record.errors) && errors.length === 0) {
      errors = record.errors
        .filter((e): e is Record<string, unknown> => !!e && typeof e === "object")
        .map((e) => ({ field: String(e.field ?? ""), message: String(e.message ?? "") }))
        .slice(0, 200);
    } else if (Array.isArray(record.detail)) {
      // FastAPI's default validation format, if it ever comes through.
      errors = (record.detail as Array<Record<string, unknown>>).slice(0, 100).map((e) => ({
        field: Array.isArray(e.loc) ? e.loc.filter((p) => p !== "body").join(".") : "",
        message: String(e.msg ?? "Invalid value"),
      }));
      message = fallback[422] as string;
    }
  }

  return new ApiError(status, message, { code, errors });
}