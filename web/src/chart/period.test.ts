import { describe, expect, it, vi } from "vitest";
import { monthsBefore, startIndex } from "./period";

describe("monthsBefore", () => {
  it("holds the day to the target month's last one", () => {
    expect(monthsBefore("2026-03-31", 1)).toBe("2026-02-28");
    expect(monthsBefore("2028-03-31", 1)).toBe("2028-02-29");
    expect(monthsBefore("2024-02-29", 12)).toBe("2023-02-28");
    expect(monthsBefore("2026-05-31", 1)).toBe("2026-04-30");
  });
  it("crosses years", () => {
    expect(monthsBefore("2026-01-15", 1)).toBe("2025-12-15");
    expect(monthsBefore("2026-12-17", 120)).toBe("2016-12-17");
    expect(monthsBefore("2026-02-10", 3)).toBe("2025-11-10");
  });
  it("is the same in every time zone", () => {
    try {
      for (const tz of ["Asia/Seoul", "America/New_York", "UTC"]) {
        vi.stubEnv("TZ", tz);
        expect(monthsBefore("2026-03-31", 1)).toBe("2026-02-28");
        expect(monthsBefore("2026-03-01", 1)).toBe("2026-02-01");
      }
    } finally {
      vi.unstubAllEnvs();
    }
  });
});

describe("startIndex", () => {
  it("keeps the bars of early March in a one-month view from 03-31", () => {
    const dates = ["2026-02-27", "2026-03-02", "2026-03-03", "2026-03-31"];
    expect(startIndex(dates, 1)).toBe(1);        // was 2: setMonth made "02-31" the 3rd of March
  });
  it("is 0 for the whole range, no dates, or a range shorter than the period", () => {
    expect(startIndex(["2026-03-02", "2026-03-31"], null)).toBe(0);
    expect(startIndex([], 12)).toBe(0);
    expect(startIndex(["2026-03-02", "2026-03-31"], 12)).toBe(0);
  });
});
