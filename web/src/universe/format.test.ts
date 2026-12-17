import { describe, expect, it } from "vitest";
import type { Row } from "../api";
import { capText, identitySearchText, usdMarketCap } from "./format";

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
