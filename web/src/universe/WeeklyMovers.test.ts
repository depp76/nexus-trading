import { describe, expect, it } from "vitest";
import type { Row } from "../api";
import { activeMarket, closeText, diffText, marketComposition, weekLabel } from "./WeeklyMovers";

describe("weekly movers texts", () => {
  it("labels a week by its first and last day", () => {
    expect(weekLabel("2026-12-14", "2026-12-18")).toBe("12.14~12.18");
    expect(weekLabel("2026-12-14", "2026-12-14")).toBe("12.14");
    expect(weekLabel("2026-12-14", null)).toBe("12.14");
  });
  it("writes won without decimals and dollars with two", () => {
    expect(closeText(71234.4, false)).toBe("71,234");
    expect(closeText(1234.5, true)).toBe("$1,234.50");
  });
});

describe("weekly movers tooltip", () => {
  it("signs the difference between the close and the start", () => {
    expect(diffText(71500, 70250, false)).toBe("+1,250");
    expect(diffText(70000, 71500, false)).toBe("-1,500");
    expect(diffText(96.8, 100, true)).toBe("-$3.20");
    expect(diffText(100.001, 100, true)).toBe("+$0.00");
  });
});

describe("weekly movers market (codex.md 2026-12-18 P1)", () => {
  it("falls back to the first market switched on", () => {
    expect(activeMarket(["KOSPI", "KOSDAQ"], "KOSDAQ")).toBe("KOSDAQ");
    expect(activeMarket(["KOSPI", "S&P500"], "KOSDAQ")).toBe("KOSPI");
    expect(activeMarket(["S&P500", "NASDAQ 100"], "KOSPI")).toBe("NASDAQ 100");   // display order
    expect(activeMarket([], "KOSPI")).toBe("KOSPI");
  });
  it("changes with the stocks, not with the quotes", () => {
    const rows: Row[] = [{ ticker: "^KS11", is_index: true, market: "KOSPI" }, { ticker: "005930", name: "삼성전자", market: "KOSPI", price: 1 },
      { ticker: "AAPL", name: "Apple", market: "NASDAQ 100", also_in: ["S&P500"] }];
    const before = marketComposition(rows, "KOSPI");
    expect(before).toBe("005930\t삼성전자");
    expect(marketComposition([...rows.slice(0, 1), { ...rows[1], price: 2 }, rows[2]], "KOSPI")).toBe(before);
    expect(marketComposition([...rows, { ticker: "000660", name: "SK하이닉스", market: "KOSPI" }], "KOSPI")).not.toBe(before);
    expect(marketComposition(rows, "S&P500")).toBe("AAPL\tApple");
    expect(marketComposition([], "KOSPI")).toBe("");
  });
});
