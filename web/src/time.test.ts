import { describe, expect, it } from "vitest";
import { parseServerTime, todayKst } from "./time";

describe("todayKst", () => {
  it("the day in Seoul, whatever the browser's zone", () => {
    expect(todayKst(new Date("2026-12-18T14:59:59Z"))).toBe("2026-12-18");
    expect(todayKst(new Date("2026-12-18T15:00:00Z"))).toBe("2026-12-19");   // midnight in Seoul
    expect(todayKst(new Date("2026-12-31T23:00:00-08:00"))).toBe("2027-01-01");
  });
});

describe("parseServerTime", () => {
  it("a naive time is Korean", () => {
    expect(parseServerTime("2026-12-18T10:04:31").toISOString()).toBe("2026-12-18T01:04:31.000Z");
    expect(parseServerTime("2026-12-18 10:04:31").toISOString()).toBe("2026-12-18T01:04:31.000Z");
    expect(parseServerTime("2026-12-18T10:04:00.5").toISOString()).toBe("2026-12-18T01:04:00.500Z");
    expect(parseServerTime("2026-12-18T10:04:00.123456").toISOString()).toBe("2026-12-18T01:04:00.123Z");
  });
  it("an explicit offset is kept", () => {
    expect(parseServerTime("2026-12-18T10:04:31Z").toISOString()).toBe("2026-12-18T10:04:31.000Z");
    expect(parseServerTime("2026-12-18T10:04:31+00:00").toISOString()).toBe("2026-12-18T10:04:31.000Z");
  });
});
