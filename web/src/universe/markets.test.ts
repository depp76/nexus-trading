import { describe, expect, it } from "vitest";
import type { Row } from "../api";
import { loadingMarkets, rowsForMarkets, toggleMarket } from "./markets";

describe("toggleMarket", () => {
  it("switches a market on in display order", () => {
    expect(toggleMarket(["KOSPI", "KOSDAQ"], "S&P500")).toEqual(["KOSPI", "KOSDAQ", "S&P500"]);
    expect(toggleMarket(["S&P500"], "KOSPI")).toEqual(["KOSPI", "S&P500"]);
  });
  it("switches one off but never the last", () => {
    expect(toggleMarket(["KOSPI", "NASDAQ 100"], "KOSPI")).toEqual(["NASDAQ 100"]);
    expect(toggleMarket(["KOSPI"], "KOSPI")).toEqual(["KOSPI"]);
  });
});

const rows: Row[] = [
  { ticker: "^KS11", is_index: true, market: "Index" },
  { ticker: "005930", market: "KOSPI" },
  { ticker: "AAPL", market: "NASDAQ 100", also_in: ["S&P500"] },
  { ticker: "JPM", market: "S&P500" },
];

describe("rowsForMarkets", () => {
  it("keeps the indices and the markets that are on", () => {
    expect(rowsForMarkets(rows, ["KOSPI"]).map((r) => r.ticker)).toEqual(["^KS11", "005930"]);
  });
  it("keeps a name in two markets while either is on", () => {
    expect(rowsForMarkets(rows, ["S&P500"]).map((r) => r.ticker)).toEqual(["^KS11", "AAPL", "JPM"]);
  });
});

describe("loadingMarkets", () => {
  it("names the markets on with no row yet", () => {
    expect(loadingMarkets(rows, ["KOSPI", "KOSDAQ", "S&P500"])).toEqual(["KOSDAQ"]);
  });
  it("leaves out a market whose load failed", () => {
    expect(loadingMarkets(rows, ["KOSPI", "KOSDAQ"], ["KOSDAQ"])).toEqual([]);
  });
});
