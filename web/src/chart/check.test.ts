import { describe, expect, it } from "vitest";
import { rowBadge, verdictColor } from "./check";
import { LOSS, PROFIT } from "../theme";

describe("전략 점검 rules", () => {
  it("colours the verdict", () => {
    expect(verdictColor("entry")).toBe(PROFIT);
    expect(verdictColor("hold")).toBe(PROFIT);
    expect(verdictColor("exit")).toBe(LOSS);
    expect(verdictColor("none")).toBeUndefined();
  });

  it("badges entry and exit rows as the desktop did", () => {
    expect(rowBadge({ label: "a", ok: true, value: "" }, false)).toEqual({ kind: "ok", text: "통과" });
    expect(rowBadge({ label: "a", ok: false, value: "" }, false)).toEqual({ kind: "fail", text: "미달" });
    expect(rowBadge({ label: "a", ok: true, value: "" }, true)).toEqual({ kind: "fail", text: "발생" });
    expect(rowBadge({ label: "a", ok: false, value: "" }, true)).toEqual({ kind: "na", text: "없음" });
    expect(rowBadge({ label: "a", ok: null, value: "" }, false)).toEqual({ kind: "na", text: "-" });
    expect(rowBadge({ label: "a", ok: null, value: "97.3%" }, false)).toBeNull();
  });
});
