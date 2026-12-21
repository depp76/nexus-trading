// docs/ui.md 8.217: the MA chart's side table.
import { describe, expect, it } from "vitest";
import * as T from "../theme";
import { expectsSide, sideTable } from "./side";

describe("sideTable", () => {
  it("is null without rows", () => {
    expect(sideTable("AAPL", [])).toBeNull();
    expect(sideTable("005930", undefined)).toBeNull();
  });
  it("draws a stock's investor flows, signed in colour, newest first as given", () => {
    const t = sideTable("005930", [
      { Date: "2026-12-19", Close: 71200, Foreigner: 1234567, Institution: -89000, Retail: 0 },
      { Date: "2026-12-18", Close: 70800, Foreigner: -5, Institution: 6, Retail: -1 },
    ])!;
    expect(t.title).toBe("투자자별 순매수 (주, 최근 2일)");
    expect(t.columns.map((c) => c.header)).toEqual(["날짜", "종가", "외국인", "기관", "개인"]);
    expect(t.rows[0].map((c) => c.text)).toEqual(["2026-12-19", "71,200", "1,234,567", "-89,000", "0"]);
    expect(t.rows[0][2].color).toBe(T.PROFIT);
    expect(t.rows[0][3].color).toBe(T.LOSS);
    expect(t.rows[0][4].color).toBeUndefined();
  });
  it("has the same columns and widths for every stock, 투신 · 사모 from KIS left out (8.220)", () => {
    const naver = sideTable("005930", [{ Date: "2026.12.19", Close: 71200, Foreigner: 1, Institution: 2, Retail: 3 }])!;
    const kis = sideTable("000660", [{ Date: "2026.12.19", Close: 1849000, Foreigner: -12345678, Institution: 2,
                                       Retail: 3, InvestmentTrust: 4, PrivateEquity: 5 }])!;
    expect(kis.columns).toEqual(naver.columns);
    expect(kis.columns.map((c) => c.header)).toEqual(["날짜", "종가", "외국인", "기관", "개인"]);
  });
  it("names the unit: shares for a stock, 억원 for an index, whose close keeps its decimals", () => {
    const t = sideTable("^KS11", [{ Date: "2026.12.19", Close: 2501.5, Foreigner: 1, Institution: 2, Retail: 3 }])!;
    expect(t.title).toBe("투자자별 순매수 (억원, 최근 1일)");
    expect(t.rows[0][1].text).toBe("2,501.50");
  });
  it("draws WTI's futures curve", () => {
    const t = sideTable("CL=F", [{ Contract: "2027-01", Symbol: "CLF27.NYM", Close: 71.5 }])!;
    expect(t.title).toBe("선물 가격");
    expect(t.rows[0].map((c) => c.text)).toEqual(["WTI 2027-01", "CLF27.NYM", "$71.50"]);
  });
});

describe("expectsSide", () => {
  it("follows the server's rule: KR stocks, KOSPI / KOSDAQ, WTI", () => {
    expect(expectsSide("005930", "KOSPI")).toBe(true);
    expect(expectsSide("091990", "KOSDAQ")).toBe(true);
    expect(expectsSide("^KS11", "Index")).toBe(true);
    expect(expectsSide("CL=F", "Index")).toBe(true);
    expect(expectsSide("^GSPC", "Index")).toBe(false);
    expect(expectsSide("AAPL", "NASDAQ")).toBe(false);
  });
});
