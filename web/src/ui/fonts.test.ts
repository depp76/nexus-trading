import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FONT_FAMILY } from "../theme";
import { chartFont, createFontGate, FONT_CHOICES, LATE_FONT_TAG, startFontGate, withChartFont } from "./fonts";

/** A FontFaceSet whose first choice (Windows' local faces) is `local`: present, or missing -- rejected at
 *  once, as Chrome does for a local() that is not installed. The served font settles by hand. */
function loader(local: "present" | "missing" = "missing") {
  let settle!: { ok: () => void; fail: () => void };
  const pending = new Promise<FontFace[]>((ok, fail) => { settle = { ok: () => ok([]), fail: () => fail(new Error("x")) }; });
  const load = vi.fn((face: string) => (face.includes("Nexus UI")
    ? (local === "present" ? Promise.resolve([]) : Promise.reject(new DOMException("no local face", "NetworkError")))
    : pending));
  return { fonts: { load }, settle };
}

describe("font gate", () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  it("waits, then opens once both weights have loaded", async () => {
    const gate = createFontGate();
    const seen: number[] = [];
    gate.subscribe(() => seen.push(gate.version()));
    const { fonts, settle } = loader();
    startFontGate(fonts, 3000, gate);
    await vi.advanceTimersByTimeAsync(0);
    expect(fonts.load.mock.calls.map((c) => (c as unknown[])[0])).toEqual([...FONT_CHOICES[0], ...FONT_CHOICES[1]]);
    expect(gate.version()).toBe(0);                      // charts do not draw yet
    settle.ok();
    await vi.runAllTimersAsync();
    expect(gate.outcome()).toBe("loaded");
    expect(seen).toEqual([1]);                           // once: the timeout no longer fires
  });

  it("uses Windows' Malgun Gothic when it is installed and never asks for the served font", async () => {
    const gate = createFontGate();
    const { fonts } = loader("present");
    startFontGate(fonts, 3000, gate);
    await vi.runAllTimersAsync();
    expect([gate.outcome(), gate.version()]).toEqual(["loaded", 1]);
    expect(fonts.load.mock.calls.map((c) => (c as unknown[])[0])).toEqual(FONT_CHOICES[0]);
  });

  it("opens on a failed load (the fallback font is drawn)", async () => {
    const gate = createFontGate();
    const { fonts, settle } = loader();
    startFontGate(fonts, 3000, gate);
    settle.fail();
    await vi.runAllTimersAsync();
    expect([gate.outcome(), gate.version()]).toEqual(["failed", 1]);
  });

  it("opens after the wait on a slow link and again when the font arrives late", async () => {
    const gate = createFontGate();
    const seen: string[] = [];
    gate.subscribe(() => seen.push(`${gate.outcome()}:${gate.version()}`));
    const { fonts, settle } = loader();
    startFontGate(fonts, 3000, gate);
    await vi.advanceTimersByTimeAsync(3000);
    expect(seen).toEqual(["timeout:1"]);                 // the charts draw with the fallback
    settle.ok();
    await vi.runAllTimersAsync();
    expect(seen).toEqual(["timeout:1", "loaded:2"]);     // ... and again with Pretendard
    expect(gate.late()).toBe(true);
    expect(chartFont(gate)).toBe(`${FONT_FAMILY}, ${LATE_FONT_TAG}`);   // a new cache key for zrender
  });

  it("is not late when the font loads within the wait", () => {
    const gate = createFontGate();
    gate.open("loaded");
    expect([gate.late(), chartFont(gate)]).toEqual([false, FONT_FAMILY]);
  });

  it("opens at once without a FontFaceSet", () => {
    const gate = createFontGate();
    startFontGate(undefined, 3000, gate);
    expect([gate.outcome(), gate.version()]).toEqual(["unsupported", 1]);
  });

  it("ignores anything after the first outcome but a late load", () => {
    const gate = createFontGate();
    gate.open("loaded");
    gate.open("timeout");
    gate.open("failed");
    expect([gate.outcome(), gate.version()]).toEqual(["loaded", 1]);
  });

  it("stops telling a listener that unsubscribed", () => {
    const gate = createFontGate();
    const fn = vi.fn();
    gate.subscribe(fn)();
    gate.open("loaded");
    expect(fn).not.toHaveBeenCalled();
  });
});

describe("withChartFont", () => {
  const option = {
    textStyle: { fontFamily: FONT_FAMILY, color: "#fff" },
    xAxis: [{ axisLabel: { fontFamily: FONT_FAMILY, fontSize: 11 } }],
    series: [{ data: [1, 2, null], name: FONT_FAMILY.slice(0, 5) }],
  };

  it("returns the option itself on a normal load", () => {
    expect(withChartFont(option, FONT_FAMILY)).toBe(option);
  });

  it("swaps every theme family, and nothing else, after a late load", () => {
    const late = `${FONT_FAMILY}, ${LATE_FONT_TAG}`;
    const got = withChartFont(option, late);
    expect(got.textStyle).toEqual({ fontFamily: late, color: "#fff" });
    expect(got.xAxis[0].axisLabel).toEqual({ fontFamily: late, fontSize: 11 });
    expect(got.series[0]).toEqual(option.series[0]);
    expect(option.textStyle.fontFamily).toBe(FONT_FAMILY);          // the original is untouched
  });
});
