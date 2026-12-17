// watchUniverse: a refused session ends the reconnecting and asks for the login
// (code review/codex.md, gemini.md 2026-12-17); any other drop reconnects.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { watchUniverse } from "./api";

class FakeSocket {
  static made: FakeSocket[] = [];
  onmessage: ((ev: { data: string }) => void) | null = null;
  onclose: ((ev: { code: number }) => void) | null = null;
  closed = false;
  constructor(public url: string) { FakeSocket.made.push(this); }
  close() { this.closed = true; }
}

function answer(status: number) {
  return vi.fn(async () => new Response(JSON.stringify({ ok: status === 200 }), { status }));
}

beforeEach(() => {
  FakeSocket.made = [];
  vi.useFakeTimers();
  vi.stubGlobal("WebSocket", FakeSocket);
  vi.stubGlobal("window", globalThis);
  vi.stubGlobal("location", { protocol: "https:", host: "nexus.test" });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("watchUniverse", () => {
  it("passes the versions on", () => {
    const seen: [number, string, string][] = [];
    watchUniverse((v, error, status) => seen.push([v, error, status]), () => {});
    expect(FakeSocket.made[0].url).toBe("wss://nexus.test/ws");
    FakeSocket.made[0].onmessage!({ data: JSON.stringify({ type: "universe", version: 7, error: "" }) });
    FakeSocket.made[0].onmessage!({ data: JSON.stringify({ type: "universe", version: 7, error: "no quotes" }) });
    // The retry status since 2026-12-17 (a server started before the network).
    FakeSocket.made[0].onmessage!({ data: JSON.stringify({ type: "universe", version: 7, error: "no quotes",
      status: "retry 2 2026-12-17T07:01:30" }) });
    expect(seen).toEqual([[7, "", ""], [7, "no quotes", ""], [7, "no quotes", "retry 2 2026-12-17T07:01:30"]]);
  });

  it("calls onHighlights when another browser changed a status", () => {
    const heard = vi.fn();
    const highlights = vi.fn();
    watchUniverse(heard, () => {}, highlights);
    FakeSocket.made[0].onmessage!({ data: JSON.stringify({ type: "highlights" }) });
    expect(highlights).toHaveBeenCalledTimes(1);
    expect(heard).not.toHaveBeenCalled();
  });

  it("stops at the server's 4401 without asking again", async () => {
    const fetch = answer(200);
    vi.stubGlobal("fetch", fetch);
    const denied = vi.fn();
    watchUniverse(() => {}, denied);
    FakeSocket.made[0].onclose!({ code: 4401 });
    await vi.advanceTimersByTimeAsync(60_000);
    expect(denied).toHaveBeenCalledTimes(1);
    expect(fetch).not.toHaveBeenCalled();
    expect(FakeSocket.made).toHaveLength(1);
  });

  it("asks for the session after a drop without a code, and stops at its 401", async () => {
    vi.stubGlobal("fetch", answer(401));
    const denied = vi.fn();
    watchUniverse(() => {}, denied);
    FakeSocket.made[0].onclose!({ code: 1006 });
    await vi.advanceTimersByTimeAsync(60_000);
    expect(denied).toHaveBeenCalledTimes(1);
    expect(FakeSocket.made).toHaveLength(1);
  });

  it("reconnects when the session still holds or the server cannot be reached", async () => {
    vi.stubGlobal("fetch", answer(200));
    const denied = vi.fn();
    const stop = watchUniverse(() => {}, denied);
    FakeSocket.made[0].onclose!({ code: 1006 });
    await vi.advanceTimersByTimeAsync(5_000);
    expect(FakeSocket.made).toHaveLength(2);
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    FakeSocket.made[1].onclose!({ code: 1006 });
    await vi.advanceTimersByTimeAsync(5_000);
    expect(FakeSocket.made).toHaveLength(3);
    expect(denied).not.toHaveBeenCalled();
    stop();
    FakeSocket.made[2].onclose!({ code: 1006 });
    await vi.advanceTimersByTimeAsync(60_000);
    expect(FakeSocket.made).toHaveLength(3);
  });
});
