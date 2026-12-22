// watchServer: a refused session ends the reconnecting and asks for the login
// (code review/codex.md, gemini.md 2026-12-17); any other drop reconnects, and so does a socket
// that has been silent for WATCHDOG_MS. (watchUniverse, its Universe-only wrapper, was removed
// unused on 2026-12-18; its cases are kept here on watchServer.)
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DEFAULT_TIMEOUT_MS, SLOW_TIMEOUT_MS, timeoutFor, watchServer, WATCHDOG_MS, type Notice } from "./api";

/** watchUniverse as it was: the universe notices' (version, error, status), and the highlights cue. */
function watchUniverse(onNotice: (version: number, error: string, status: string) => void,
                       onDenied: () => void, onHighlights?: () => void): () => void {
  return watchServer((msg: Notice) => {
    if (msg.type === "universe") onNotice(msg.version as number, (msg.error as string) ?? "", (msg.status as string) ?? "");
    else if (msg.type === "highlights") onHighlights?.();
  }, onDenied);
}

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

  it("ignores a frame that is not JSON", () => {
    const seen: Notice[] = [];
    watchServer((n) => seen.push(n), () => {});
    FakeSocket.made[0].onmessage!({ data: "not json" });
    FakeSocket.made[0].onmessage!({ data: JSON.stringify({ type: "assets" }) });
    expect(seen).toEqual([{ type: "assets" }]);
  });

  it("opens a new socket after WATCHDOG_MS without a notice, and a notice resets the wait", async () => {
    vi.stubGlobal("fetch", answer(200));
    const stop = watchServer(() => {}, () => {});
    await vi.advanceTimersByTimeAsync(WATCHDOG_MS - 1000);
    FakeSocket.made[0].onmessage!({ data: JSON.stringify({ type: "universe" }) });
    await vi.advanceTimersByTimeAsync(WATCHDOG_MS - 1000);
    expect(FakeSocket.made).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(2000);
    expect(FakeSocket.made).toHaveLength(2);
    expect(FakeSocket.made[0].closed).toBe(true);
    // The dropped socket's own late close opens nothing more.
    FakeSocket.made[0].onclose?.({ code: 1006 });
    await vi.advanceTimersByTimeAsync(10_000);
    expect(FakeSocket.made).toHaveLength(2);
    stop();
    await vi.advanceTimersByTimeAsync(WATCHDOG_MS * 2);
    expect(FakeSocket.made).toHaveLength(2);
  });
});

describe("timeoutFor", () => {
  it("gives the slow routes longer", () => {
    expect(timeoutFor("/api/universe")).toBe(DEFAULT_TIMEOUT_MS);
    expect(timeoutFor("/api/stock-report")).toBe(SLOW_TIMEOUT_MS);
    expect(timeoutFor("/api/history/kis/apply")).toBe(SLOW_TIMEOUT_MS);
    expect(timeoutFor("/api/cash-check/run")).toBe(SLOW_TIMEOUT_MS);          // KIS, a stock at a time
    expect(timeoutFor("/api/cash-check")).toBe(DEFAULT_TIMEOUT_MS);
    expect(timeoutFor("/api/chart?ticker=005930&market=KOSPI")).toBe(SLOW_TIMEOUT_MS);
  });
});
