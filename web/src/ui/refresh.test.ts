import { describe, expect, it } from "vitest";
import { refreshState, refreshText } from "./refresh";
import { toolbarWidth, TOOLBAR_MIN_W } from "./toolbar";

describe("refreshState", () => {
  // The server's times are Korean (+09:00), read so in any browser zone.
  const now = new Date("2026-12-18T10:05:00+09:00");
  it("failure, waiting, late, ok", () => {
    expect(refreshState("2026-12-18T10:04:00", "timeout", now)[0]).toBe("failed");
    expect(refreshState(null, "", now)[0]).toBe("waiting");
    expect(refreshState("2026-12-18T10:02:00", "", now)[0]).toBe("late");
    expect(refreshState("2026-12-18T10:04:00.5", "", now)[0]).toBe("ok");
  });
  it("the time to the minute", () => {
    expect(refreshText("2026-12-18T10:04:31")).toBe("최근 갱신 10:04");
    expect(refreshText(null)).toBe("최근 갱신 -");
  });
});

describe("toolbarWidth", () => {
  it("the widest label plus padding, at least the minimum", () => {
    expect(toolbarWidth((t) => t.length * 10, ["ab", "abcdefghij"])).toBe(126);
    expect(toolbarWidth(() => 1, ["a"])).toBe(TOOLBAR_MIN_W);
  });
});
