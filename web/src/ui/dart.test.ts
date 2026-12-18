import { describe, expect, it } from "vitest";
import { dartLine } from "./dart";
import { DANGER, WARN } from "../theme";

describe("dartLine", () => {
  it("shows nothing while the server does not collect", () => {
    expect(dartLine(undefined)).toBeNull();
    expect(dartLine({ type: "dart", enabled: false, text: "DART 12-18 19:42" })).toBeNull();
    expect(dartLine({ type: "dart", enabled: true, text: "" })).toBeNull();
  });

  it("puts the limit line before the tip and colours by tone", () => {
    const got = dartLine({ type: "dart", enabled: true, text: "DART 한도 소진", tone: "warn",
                           tip: "오늘 API 한도를 모두 사용함", limit: "DART 오늘 API 한도(19,000건)를 모두 사용해 수집을 멈췄습니다" });
    expect(got).toEqual({ text: "DART 한도 소진", color: WARN,
                          tip: "DART 오늘 API 한도(19,000건)를 모두 사용해 수집을 멈췄습니다\n오늘 API 한도를 모두 사용함" });
    expect(dartLine({ type: "dart", enabled: true, text: "DART 실패", tone: "danger", tip: "x" })?.color).toBe(DANGER);
    expect(dartLine({ type: "dart", enabled: true, text: "DART 수집 중", tone: "", tip: "" })).toEqual(
      { text: "DART 수집 중", tip: "", color: undefined });
  });
});
