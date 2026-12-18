import { describe, expect, it } from "vitest";
import type { Row, SignalRun } from "../api";
import { cleanBounds, conditionCounts, describeRanges, formatBound, meetsRanges, parseBound, rowPasses, rowValue } from "./filters";
import { pinRows } from "./pins";

const stock = (over: Partial<Row> = {}): Row => ({
  ticker: "005930", name: "삼성전자", market: "KOSPI", market_cap: 4_000_000_000_000, trailing_per: 11.5,
  changes: { "1d": 1.2, "1w": -3, ma20_div: 104, ma60_div: 0, "52w_low": 100, "52w_high": 200,
             atr: { rank: 0.7, low: 1, high: 3, pct: 2 } },
  price: 180, ...over,
});

describe("rowValue", () => {
  it("reads what the cells show", () => {
    const r = stock();
    expect(rowValue(r, "cap", 20)).toBe(40000);
    expect(rowValue(r, "tper", 20)).toBe(11.5);
    expect(rowValue(r, "chg", 20)).toBe(1.2);
    expect(rowValue(r, "w1", 20)).toBe(-3);
    expect(rowValue(r, "ma20div", 20)).toBe(104);
    expect(rowValue(r, "ma60div", 20)).toBeNull();      // 0 is "none"
    expect(rowValue(r, "range52w", 20)).toBeCloseTo(0.8);
    expect(rowValue(r, "atr", 20)).toBe(0.7);
    expect(rowValue(r, "atr", 14)).toBeNull();          // no ATR(14) figure
    expect(rowValue(r, "beta", 20)).toBeNull();
  });
});

describe("meetsRanges", () => {
  it("bounds in typed units, a scale below 1 divided", () => {
    expect(meetsRanges(stock(), { atr: [70, null] }, 20)).toBe(true);   // exactly 0.7 passes "70 and up"
    expect(meetsRanges(stock(), { tper: [0, 12] }, 20)).toBe(true);
    expect(meetsRanges(stock(), { tper: [12, null] }, 20)).toBe(false);
    expect(meetsRanges(stock(), { ma60div: [null, 100] }, 20)).toBe(false);   // no value never passes
  });
  it("change conditions skip rows not in %", () => {
    expect(meetsRanges(stock({ change_mode: "bp" }), { chg: [null, 10] }, 20)).toBe(false);
  });
  it("a reversal level is that level or stronger", () => {
    const r = stock({ changes: { reversal: { code: 2 } } });
    expect(meetsRanges(r, { reversal: [1, null] }, 20)).toBe(true);
    expect(meetsRanges(stock(), { reversal: [1, null] }, 20)).toBe(false);
  });
});

describe("rowPasses", () => {
  it("the status filter", () => {
    expect(rowPasses(stock(), "On", { "005930": "On" }, {}, 20)).toBe(true);
    expect(rowPasses(stock(), "Tg", { "005930": "On" }, {}, 20)).toBe(false);
    expect(rowPasses(stock(), "", {}, {}, 20)).toBe(true);
  });
});

describe("conditions", () => {
  it("counts each condition alone", () => {
    expect(conditionCounts([stock(), stock({ ticker: "x", trailing_per: 30 })], { tper: [null, 12] }, 20)).toEqual({ tper: 1 });
  });
  it("describes, parses and formats bounds", () => {
    expect(describeRanges({ tper: [0, 12], range52w: [90, null], reversal: [2, null] }))
      .toBe("tPER 0–12 · 52주 위치 ≥ 90 · 리버모어 반전 · 전일 저가 이탈까지");
    expect(parseBound(" 1,234 ")).toBe(1234);
    expect(parseBound("")).toBeNull();
    expect(Number.isNaN(parseBound("abc"))).toBe(true);
    expect(parseBound(formatBound(1234567.25))).toBe(1234567.25);
    expect(cleanBounds({ a: [5, 1], b: [null, null] })).toEqual({ a: [1, 5] });
  });
});

describe("pinRows", () => {
  it("puts Top then Bottom first with their tags", () => {
    const rows: Row[] = [{ ticker: "I", is_index: true }, stock({ ticker: "A" }), stock({ ticker: "B" }), stock({ ticker: "C" })];
    const run: SignalRun = { variant: "C1", as_of: "2026-12-18", status: "",
      top: [{ ticker: "C", name: "", rank: 1, tag: "C1 상위 1", tip: "+1" }],
      bottom: [{ ticker: "A", name: "", rank: 1, tag: "C1 하위 1", tip: "-1" }] };
    const got = pinRows(rows, run);
    expect(got.map((r) => r.ticker)).toEqual(["C", "A", "I", "B"]);
    expect(got[0].signal_tag).toBe("C1 상위 1");
    expect(rows[3].signal_tag).toBeUndefined();     // the input rows are not touched
  });
});
