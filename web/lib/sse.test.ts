import { describe, expect, it } from "vitest";
import { parseSseChunk, readSse } from "./sse";

describe("parseSseChunk", () => {
  it("returns complete events and keeps the unfinished tail", () => {
    const { events, rest } = parseSseChunk('event: meta\ndata: {"intent":"risk"}\n\nevent: delta\ndata: {"text":"Hel');
    expect(events).toEqual([{ event: "meta", data: { intent: "risk" } }]);
    expect(rest).toBe('event: delta\ndata: {"text":"Hel');
  });

  it("handles CRLF, multi-line data and skips malformed events", () => {
    const { events } = parseSseChunk('event: a\r\ndata: {"x":\r\ndata: 1}\r\n\r\nevent: b\r\ndata: not-json\r\n\r\n');
    expect(events).toEqual([{ event: "a", data: { x: 1 } }]);
  });
});

describe("readSse", () => {
  it("reassembles events split across chunks", async () => {
    const enc = new TextEncoder();
    const parts = ['event: delta\ndata: {"te', 'xt":"Hi"}\n\nevent: answer\n', 'data: {"result":{"response":"Hi"}}\n\n'];
    const body = new ReadableStream<Uint8Array>({ start(c) { parts.forEach((p) => c.enqueue(enc.encode(p))); c.close(); } });
    const seen: string[] = [];
    for await (const e of readSse(body)) seen.push(e.event);
    expect(seen).toEqual(["delta", "answer"]);
  });
});