import { describe, expect, it } from "vitest";
import type { Row } from "../api";
import { loadingMarkets, marketName, rowsForMarkets, toggleMarket } from "./markets";

describe("toggleMarket", () => {
  it("switches a market on in display order", () => {
    expect(toggleMarket(["KOSPI", "KOSDAQ"], "US")).toEqual(["KOSPI", "KOSDAQ", "US"]);
    expect(toggleMarket(["US"], "KOSPI")).toEqual(["KOSPI", "US"]);
  });
  it("switches one off but never the last", () => {
    expect(toggleMarket(["KOSPI", "US"], "KOSPI")).toEqual(["US"]);
    expect(toggleMarket(["KOSPI"], "KOSPI")).toEqual(["KOSPI"]);
  });
});

const rows: Row[] = [
  { ticker: "^KS11", is_index: true, market: "Index" },
  { ticker: "005930", market: "KOSPI" },
  { ticker: "AAPL", market: "US", indices: ["S&P500", "NASDAQ 100"] },
  { ticker: "JPM", market: "US", indices: ["S&P500"] },
  { ticker: "ASML", market: "US", indices: ["NASDAQ 100"] },
];
const added: Row = { ticker: "COIN", market: "US" };        // 종목 추가: in neither index

describe("rowsForMarkets", () => {
  it("keeps the indices and the markets that are on", () => {
    expect(rowsForMarkets(rows, ["KOSPI"]).map((r) => r.ticker)).toEqual(["^KS11", "005930"]);
  });
  it("shows the US market whole or one index of it", () => {
    const shown = (index?: string) => rowsForMarkets(rows, ["US"], index).map((r) => r.ticker);
    expect(shown()).toEqual(["^KS11", "AAPL", "JPM", "ASML"]);
    expect(shown("S&P500")).toEqual(["^KS11", "AAPL", "JPM"]);
    expect(shown("NASDAQ 100")).toEqual(["^KS11", "AAPL", "ASML"]);
  });
  it("always shows a US stock the user added", () => {
    expect(rowsForMarkets([...rows, added], ["KOSPI"], "S&P500").map((r) => r.ticker)).toEqual(["^KS11", "005930", "COIN"]);
  });
});

describe("loadingMarkets", () => {
  it("names the markets on with no row yet", () => {
    expect(loadingMarkets(rows, ["KOSPI", "KOSDAQ", "US"])).toEqual(["KOSDAQ"]);
    expect(loadingMarkets([added], ["US"])).toEqual(["US"]);        // an added stock is not the market
  });
  it("leaves out a market whose load failed", () => {
    expect(loadingMarkets(rows, ["KOSPI", "KOSDAQ"], ["KOSDAQ"])).toEqual([]);
  });
});

describe("marketName", () => {
  it("is Korean for the US market only", () => {
    expect(["US", "KOSPI", "NYSE", undefined].map(marketName)).toEqual(["미국", "KOSPI", "NYSE", ""]);
  });
});
