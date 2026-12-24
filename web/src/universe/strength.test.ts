// The 주간 강세 rule's page half (docs/ui.md 8.225).
import { describe, expect, it } from "vitest";
import type { Row, StrongStock, WeeklyStrength } from "../api";
import { rowPasses, STATUS_FILTERS } from "./filters";
import { STRONG, strengthKey, strongRows } from "./strength";

const row = (ticker: string, ma60: number | undefined, over: Partial<Row> = {}): Row =>
  ({ ticker, name: ticker, market: "KOSPI", changes: { ma60_div: ma60 }, ...over });
const stock = (ticker: string, count: number): StrongStock => ({
  ticker, count,
  hits: Array.from({ length: count }, (_, i) => ({ start: `2026-12-0${i + 1}`, end: `2026-12-0${i + 5}`, rank: i + 3, ret: 12.34 })),
});
const answer = (markets: Record<string, StrongStock[]>): WeeklyStrength => ({
  weeks: 4, top_n: 30,
  markets: Object.fromEntries(Object.entries(markets).map(([k, stocks]) => [k, { stocks, funds_unknown: false }])),
});

describe("strongRows", () => {
  it("keeps the stocks above their 60-day average, with the market and the weeks for the box", () => {
    const rows = [row("A", 104), row("B", 100), row("C", 0), row("D", undefined), row("I", 120, { is_index: true })];
    const got = strongRows(rows, answer({ KOSPI: ["A", "B", "C", "D", "I", "GONE"].map((t) => stock(t, 2)) }), ["KOSPI"]);
    expect([...got.keys()]).toEqual(["A"]);
    expect(got.get("A")!.tag).toBe("주간 2/4");
    expect(got.get("A")!.market).toBe("KOSPI");
    expect(got.get("A")!.hits).toEqual([
      { week: "12.01~12.05", rank: 3, ret: "+12.3%" }, { week: "12.02~12.06", rank: 4, ret: "+12.3%" }]);
  });
  it("reads the markets switched on only, a name in two by its higher count", () => {
    const rows = [row("AAPL", 110, { market: "NASDAQ 100", also_in: ["S&P500"] })];
    const got = answer({ "NASDAQ 100": [stock("AAPL", 2)], "S&P500": [stock("AAPL", 3)] });
    expect(strongRows(rows, got, ["NASDAQ 100", "S&P500"]).get("AAPL")!.tag).toBe("주간 3/4");
    expect(strongRows(rows, got, ["NASDAQ 100"]).get("AAPL")!.tag).toBe("주간 2/4");
    expect(strongRows(rows, got, ["KOSPI"]).size).toBe(0);
    expect(strongRows(rows, null, ["S&P500"]).size).toBe(0);
  });
});

describe("the 주간 강세 choice", () => {
  it("is apart from the saved status", () => {
    const strong = strongRows([row("A", 104)], answer({ KOSPI: [stock("A", 2)] }), ["KOSPI"]);
    expect(STATUS_FILTERS.some(([k]) => k === STRONG)).toBe(true);
    expect(rowPasses(row("A", 104), STRONG, { A: "On" }, {}, 20, strong)).toBe(true);
    expect(rowPasses(row("A", 104), "On", { A: "On" }, {}, 20, strong)).toBe(true);
    expect(rowPasses(row("B", 104), STRONG, { B: "Tg" }, {}, 20, strong)).toBe(false);
    expect(rowPasses(row("A", 104), STRONG, {}, {}, 20)).toBe(false);                // not computed yet
    expect(rowPasses(row("A", 104), STRONG, {}, { ma60div: [110, null] }, 20, strong)).toBe(false);   // with the conditions
  });
});

describe("strengthKey", () => {
  it("changes with the stocks, the markets and the hour, not with the quotes", () => {
    const rows = [row("A", 104), row("B", 90)];
    const key = strengthKey(rows, ["KOSPI"], "2026-12-22T10:05:00");
    expect(strengthKey([row("B", 91), row("A", 99)], ["KOSPI"], "2026-12-22T10:06:00")).toBe(key);
    expect(strengthKey(rows, ["KOSPI"], "2026-12-22T11:00:00")).not.toBe(key);
    expect(strengthKey(rows.slice(1), ["KOSPI"], "2026-12-22T10:05:00")).not.toBe(key);
    expect(strengthKey(rows, ["KOSPI", "KOSDAQ"], "2026-12-22T10:05:00")).not.toBe(key);
  });
});
