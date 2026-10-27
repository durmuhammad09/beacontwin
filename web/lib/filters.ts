// Global filters live in the URL (?loc=3&from=2026-07-01&to=2026-09-30), so views can be bookmarked and shared.

export interface Filters {
  /** Location id, or null for the whole network. */
  locationId: number | null;
  /** ISO dates (yyyy-mm-dd), inclusive; null = default window. */
  from: string | null;
  to: string | null;
}

export const DEFAULT_RANGE_DAYS = 90;
const ISO = /^\d{4}-\d{2}-\d{2}$/;

function validDate(value: string | null): string | null {
  if (!value || !ISO.test(value)) return null;
  return Number.isNaN(new Date(`${value}T00:00:00Z`).getTime()) ? null : value;
}

export function parseFilters(params: URLSearchParams | { get(name: string): string | null }): Filters {
  const loc = Number(params.get("loc"));
  let from = validDate(params.get("from"));
  let to = validDate(params.get("to"));
  if (from && to && from > to) [from, to] = [to, from];
  return { locationId: Number.isInteger(loc) && loc > 0 ? loc : null, from, to };
}

export function toSearchParams(filters: Partial<Filters>, base?: URLSearchParams): URLSearchParams {
  const params = new URLSearchParams(base?.toString());
  const set = (key: string, value: string | number | null | undefined) => {
    if (value === null || value === undefined || value === "") params.delete(key);
    else params.set(key, String(value));
  };
  if ("locationId" in filters) set("loc", filters.locationId);
  if ("from" in filters) set("from", filters.from);
  if ("to" in filters) set("to", filters.to);
  return params;
}

/** Only the global filters (drops page-specific params) as a query string including "?", or "". */
export function filterQuery(filters: Filters): string {
  const query = toSearchParams(filters).toString();
  return query ? `?${query}` : "";
}

export function isoDay(date: Date): string {
  return date.toISOString().slice(0, 10);
}

/** Whole days between the range start and today (at least 1): the `days` query of the history endpoints. */
export function rangeDays(filters: Filters, today = new Date()): number {
  if (!filters.from) return DEFAULT_RANGE_DAYS;
  const ms = new Date(`${isoDay(today)}T00:00:00Z`).getTime() - new Date(`${filters.from}T00:00:00Z`).getTime();
  return Math.min(3660, Math.max(1, Math.ceil(ms / 86_400_000)));
}

export function inRange(date: string, filters: Filters): boolean {
  const day = date.slice(0, 10);
  if (filters.from && day < filters.from) return false;
  if (filters.to && day > filters.to) return false;
  return true;
}