import { describe, expect, it } from "vitest";
import * as T from "../theme";
import { basisText, cellBg, cellClass, cellTitle, finalKind, lotTitle, pctText, weekColumns, type WeekCell, type WeeklyLot } from "./weekly";

const week = (over: Partial<WeekCell> = {}): WeekCell => ({
  n: 3, ref: "2025-03-14", label: "2025-03-14 (금)", kind: "week", wk: 0.0186, cum: -0.0455, pl: -91281.4, live: "", ...over,
});

const lot = (over: Partial<WeeklyLot> = {}): WeeklyLot => ({
  seq: 1, id: 2256, part: "", ticker: "005930", company: "삼성전자", market: "KOSPI", buy_date: "2025-02-24", qty: 35,
  cost: 2005800, closed: true, sell_date: "2025-05-12", note: "", weeks: [], ...over,
});

describe("pctText", () => {
  it("writes one decimal with its sign", () => {
    expect(pctText(0.1280)).toBe("+12.8%");
    expect(pctText(-0.049)).toBe("-4.9%");
    expect(pctText(0.0004)).toBe("0.0%");
    expect(pctText(-0.0004)).toBe("0.0%");
  });
});

describe("cellBg", () => {
  it("is blue up, red down and none at zero", () => {
    expect(cellBg(0.05, "wk")).toBe(T.withAlpha(T.PROFIT, 0.2));      // 0.06 + 5/15 x 0.42
    expect(cellBg(-0.05, "wk")).toBe(T.withAlpha(T.LOSS, 0.2));
    expect(cellBg(0, "cum")).toBeUndefined();
  });

  it("stops growing at the mode's cap", () => {
    expect(cellBg(0.15, "wk")).toBe(cellBg(0.40, "wk"));
    expect(cellBg(0.15, "cum")).not.toBe(cellBg(0.50, "cum"));
    expect(cellBg(0.50, "cum")).toBe(cellBg(0.90, "cum"));
  });
});

describe("tooltips", () => {
  it("name the week, its day, both returns and the P/L", () => {
    expect(cellTitle(lot(), week())).toBe("삼성전자 · 3주차\n2025-03-14 (금)\n주간 +1.9% · 누적 -4.6%\n누적 손익 -91,281원");
  });

  it("tell a partly sold row's part", () => {
    expect(lotTitle(lot({ part: "held", closed: false }))).toBe(
      "삼성전자 (005930) (부분 매도 후 잔량)\n매수 2025-02-24 · 35주 · 2,005,800원\n보유 중");
  });
});

describe("live prices", () => {
  it("say what the last value rests on", () => {
    expect(finalKind(week({ kind: "sell" }))).toBe("매도");
    expect(finalKind(week({ kind: "open" }))).toBe("평가");
    expect(finalKind(week({ kind: "open", live: "2026-12-22 13:05" }))).toBe("현재가");
  });

  it("are named with their time beside the closes", () => {
    const result = { held: [], closed: [], max_weeks: 0, as_of: "2026-12-21", live_at: "", errors: {} };
    expect(basisText(result)).toBe("종가 2026-12-21 기준");
    expect(basisText({ ...result, live_at: "2026-12-22 13:05" })).toBe("종가 2026-12-21 기준 · 보유 종목 현재가 13:05");
    expect(basisText({ ...result, as_of: "" })).toBe("");
  });
});

describe("cellClass / weekColumns", () => {
  it("frames the sale bold and the open week dotted", () => {
    expect(cellClass(week({ kind: "sell" }))).toBe("wr-cell sell");
    expect(cellClass(week({ kind: "open" }))).toBe("wr-cell open");
    expect(cellClass(week())).toBe("wr-cell");
  });

  it("has a column per week, at least one", () => {
    expect(weekColumns({ held: [], closed: [], max_weeks: 0, as_of: "", live_at: "", errors: {} })).toEqual([1]);
    expect(weekColumns({ held: [], closed: [], max_weeks: 3, as_of: "", live_at: "", errors: {} })).toEqual([1, 2, 3]);
  });
});
