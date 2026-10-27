import { describe, expect, it } from "vitest";
import { errorFromBody } from "./errors";

describe("errorFromBody", () => {
  it("uses a short string detail", () => {
    const e = errorFromBody(403, { detail: "Admin role required." });
    expect(e.message).toBe("Admin role required.");
    expect(e.isForbidden).toBe(true);
  });

  it("reads the validation format with field errors", () => {
    const e = errorFromBody(422, { detail: "Invalid request data.", errors: [{ field: "Row 2: name", message: "Field required" }] });
    expect(e.errors).toEqual([{ field: "Row 2: name", message: "Field required" }]);
  });

  it("reads a bulk import refusal ({ detail: { errors: [...] } })", () => {
    const e = errorFromBody(422, { detail: { errors: ["Row 3: supplier 'X' does not exist."] } });
    expect(e.message).toMatch(/Nothing was imported/);
    expect(e.errors[0]?.message).toBe("Row 3: supplier 'X' does not exist.");
  });

  it("falls back to a generic message and never echoes huge or odd bodies", () => {
    expect(errorFromBody(500, { detail: "x".repeat(1000) }).message).toBe("Something went wrong. Please try again.");
    expect(errorFromBody(402, null).isPaymentRequired).toBe(true);
    expect(errorFromBody(429, "oops").message).toMatch(/Too many requests/);
  });
});