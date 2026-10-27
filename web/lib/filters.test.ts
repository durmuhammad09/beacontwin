import { describe, expect, it } from "vitest";
import { filterQuery, inRange, parseFilters, rangeDays, toSearchParams } from "./filters";

describe("filters in the URL", () => {
  it("parses location and dates, ignoring junk", () => {
    expect(parseFilters(new URLSearchParams("loc=7&from=2026-01-01&to=2026-03-01"))).toEqual({ locationId: 7, from: "2026-01-01", to: "2026-03-01" });
    expect(parseFilters(new URLSearchParams("loc=abc&from=yesterday&to=2026-13-45"))).toEqual({ locationId: null, from: null, to: null });
    expect(parseFilters(new URLSearchParams("loc=-3"))).toMatchObject({ locationId: null });
  });

  it("swaps a reversed range", () => {
    expect(parseFilters(new URLSearchParams("from=2026-05-01&to=2026-02-01"))).toMatchObject({ from: "2026-02-01", to: "2026-05-01" });
  });

  it("updates only the given keys and keeps unrelated params", () => {
    const base = new URLSearchParams("loc=2&tab=users");
    expect(toSearchParams({ from: "2026-01-01" }, base).toString()).toBe("loc=2&tab=users&from=2026-01-01");
    expect(toSearchParams({ locationId: null }, base).toString()).toBe("tab=users");
  });

  it("builds a query string for navigation links", () => {
    expect(filterQuery({ locationId: 4, from: null, to: null })).toBe("?loc=4");
    expect(filterQuery({ locationId: null, from: null, to: null })).toBe("");
  });

  it("computes the history window and range membership", () => {
    const today = new Date("2026-10-27T12:00:00Z");
    expect(rangeDays({ locationId: null, from: "2026-10-17", to: null }, today)).toBe(10);
    expect(rangeDays({ locationId: null, from: null, to: null }, today)).toBe(90);
    expect(inRange("2026-10-20T10:00:00", { locationId: null, from: "2026-10-17", to: "2026-10-20" })).toBe(true);
    expect(inRange("2026-10-21", { locationId: null, from: "2026-10-17", to: "2026-10-20" })).toBe(false);
  });
});