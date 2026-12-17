import { describe, expect, it } from "vitest";
import { eokText, monthLabel, windowStart, withdrawn } from "./series";

describe("dashboard series", () => {
  it("writes won as 억", () => {
    expect(eokText(350_000_000)).toBe("3.5억");
    expect(eokText(0)).toBe("0.0억");
    expect(eokText(null)).toBe("-");
  });
  it("finds where the last months start", () => {
    const dates = ["2025-01-03", "2025-06-06", "2025-12-05", "2026-06-05", "2026-12-04"];
    expect(windowStart(dates, 24)).toBe(0);
    expect(windowStart(dates, 12)).toBe(2);
    expect(windowStart(dates, 6)).toBe(3);
    expect(windowStart([], 24)).toBe(0);
  });
  it("takes the withdrawn money as total less securities", () => {
    expect(withdrawn([10, 5, null, 3], [4, 6, 1, null])).toEqual([6, 0, null, null]);
  });
  it("labels a week by its month", () => {
    expect(monthLabel("2026-12-04")).toBe("26.12");
  });
});
