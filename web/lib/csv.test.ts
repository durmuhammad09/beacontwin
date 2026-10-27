import { describe, expect, it } from "vitest";
import { parseCsv } from "./csv";

describe("parseCsv", () => {
  it("reads headers and rows, trimming cells and dropping blank lines", () => {
    const csv = parseCsv("Product Code, Name\r\nP1, Widget \r\n\r\nP2,Gadget\r\n");
    expect(csv.headers).toEqual(["Product Code", "Name"]);
    expect(csv.rows).toEqual([{ "Product Code": "P1", Name: "Widget" }, { "Product Code": "P2", Name: "Gadget" }]);
  });

  it("handles quotes, embedded commas, doubled quotes, newlines in cells and a BOM", () => {
    const csv = parseCsv('\uFEFFname,note\n"Smith, J","He said ""hi""\nthere"\n');
    expect(csv.rows).toEqual([{ name: "Smith, J", note: 'He said "hi"\nthere' }]);
  });

  it("fills missing trailing cells with empty strings", () => {
    expect(parseCsv("a,b,c\n1,2\n").rows).toEqual([{ a: "1", b: "2", c: "" }]);
  });

  it("returns nothing for an empty file and refuses files with too many rows", () => {
    expect(parseCsv("")).toEqual({ headers: [], rows: [] });
    expect(() => parseCsv("a\n1\n2\n3\n", 2)).toThrow(/more than/);
  });
});