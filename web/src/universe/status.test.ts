// The status button's states and colours (docs/ui.md 1.7, delegates.py STATUS_BUTTON).
import { describe, expect, it } from "vitest";
import { ACCENT, ACCENT_BG, ACCENT_TEXT, LINE, PROFIT, SURFACE } from "../theme";
import { markerColor, nextStatus, statusLook, statusOf } from "./status";

describe("status", () => {
  it("reads only Held and Target from the highlights", () => {
    const h = { A: "On", B: "Tg", C: "x" } as never;
    expect([statusOf(h, "A"), statusOf(h, "B"), statusOf(h, "C"), statusOf(h, "D"), statusOf(undefined, "A")])
      .toEqual(["On", "Tg", "-", "-", "-"]);
  });

  it("looks like the desktop's button", () => {
    expect(statusLook("-")).toMatchObject({ label: "", border: LINE, fill: null });
    expect(statusLook("On")).toEqual({ label: "보유", fg: ACCENT_TEXT, border: ACCENT, fill: ACCENT_BG });
    expect(statusLook("Tg")).toEqual({ label: "관심", fg: SURFACE, border: ACCENT, fill: ACCENT });
    expect(statusLook("??")).toEqual(statusLook("-"));
  });

  it("says 강세 alone or beside the saved status", () => {
    expect(statusLook("-", true)).toEqual({ label: "강세", fg: PROFIT, border: PROFIT, fill: null });
    expect(statusLook("On", true)).toEqual({ ...statusLook("On"), label: "보유·강세" });
    expect(statusLook("Tg", true)).toEqual({ ...statusLook("Tg"), label: "관심·강세" });
  });

  it("marks Held and Target, and cycles as the server does", () => {
    expect([markerColor("On"), markerColor("Tg"), markerColor("-")]).toEqual([ACCENT, ACCENT, LINE]);
    expect(["-", "On", "Tg", "??"].map(nextStatus)).toEqual(["On", "Tg", "-", "On"]);
  });
});
