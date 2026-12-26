import { describe, expect, it } from "vitest";
import type { Row } from "../api";
import { capText, identitySearchText, usdMarketCap, ratioTip, changeText, unitOf } from "./format";

describe("identitySearchText", () => {
  it("has the name and the code", () => {
    const text = identitySearchText({ ticker: "005930", name: "삼성전자" });
    expect(text).toContain("삼성전자");
    expect(text).toContain("005930");
    expect(identitySearchText({ ticker: "AAPL" })).toBe("AAPL");
  });
});

describe("the US market cap", () => {
  const us: Row = { ticker: "AAPL", currency: "$", price: 300_000, usd_price: 200, market_cap: 4.5e15 };
  it("is usd_market_cap when the row has one", () => {
    expect(usdMarketCap({ ...us, usd_market_cap: 3.1e12 })).toBe(3.1e12);
    expect(capText({ ...us, usd_market_cap: 3.1e12 })).toBe("$3,100.0B");
  });
  it("is the KRW cap at the row's own price ratio for an older row", () => {
    expect(usdMarketCap(us)).toBe(3e12);
    expect(capText(us)).toBe("$3,000.0B");
  });
  it("leaves KRW rows in 억", () => {
    expect(capText({ ticker: "005930", price: 70_000, market_cap: 4.2e14 })).toBe("4,200,000");
  });
});

describe("ratioTip", () => {
  const us = { ticker: "^DJI", is_index: true, trailing_per: 19.7, forward_per: 18.4, trailing_pbr: 5.25, forward_pbr: null,
    per_basis: { source: "yahoo", etf: "DIA", etf_day: "2026-12-26", fn: 30, f_day: "2026-12-25" },
    pbr_basis: { source: "yahoo", etf: "DIA", etf_day: "2026-12-26" } };
  it("names the US source and its day", () => {
    expect(ratioTip(us, "trailing_per")).toBe("DIA ETF 보유 종목 기준 (Yahoo, 12/26 조회)");
    expect(ratioTip(us, "forward_per")).toContain("구성 종목 30개의 다음 회계연도 예상 이익 기준 (Yahoo, 12/25 조회)");
    expect(ratioTip(us, "forward_pbr")).toContain("추정 BPS");
    expect(ratioTip({ ...us, ticker: "^IXIC", forward_per: null }, "forward_per")).toContain("나스닥 종합");
  });
  it("names Korea's, and nothing on a stock", () => {
    const kr = { ticker: "^KS11", is_index: true, trailing_per: 7, per_basis: { n: 317, fn: 200 } };
    expect(ratioTip(kr, "trailing_per")).toBe("Universe 종목 317개 합산, 적자 기업 포함 (네이버)");
    expect(ratioTip(kr, "forward_per")).toBeUndefined();
    expect(ratioTip({ ticker: "005930", trailing_per: 5.8 }, "trailing_per")).toBeUndefined();
  });
});

describe("an abs change names its unit (docs/ui.md 8.246)", () => {
  const text = (ticker: string, v: number, mode: "pct" | "bp" | "abs" = "abs") => changeText(v, mode, unitOf({ ticker }));
  it("won, dollars and points", () => {
    expect([text("KRW=X", 10), text("KRW=X", -213.7), text("KRW=X", -99.96)]).toEqual(["+10.0원", "-214원", "-100원"]);
    expect([text("CL=F", -0.36), text("CL=F", 10.59)]).toEqual(["-$0.36", "+$10.59"]);
    expect([text("^VIX", -0.86), text("VKOSPI", -53.81), text("^VIX", 9.996)]).toEqual(["-0.86p", "-53.8p", "+10.0p"]);
  });
  it("leaves % and bp as they were", () => {
    expect([text("^GSPC", 0.71, "pct"), text("^TNX", -13, "bp")]).toEqual(["+0.7%", "-13bp"]);
  });
});
