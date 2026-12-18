import { describe, expect, it } from "vitest";
import { filterTrades, positionCells, stockFilterLabel, withMonthRows, type Trade } from "./rows";

function trade(over: Partial<Trade>): Trade {
  return {
    id: 1, orig_key: "k", kind: "open", held: true, company: "삼성전자", market: "KOSPI", ticker: "005930",
    buy_date: "2026-11-02", buy_price: 70000, qty: 10, buy_amount: 700000, sell_date: null, days_held: 0,
    sell_price: null, sell_qty: null, sell_amount: null, pl: 0, pl_pct: 0, curr_days: 45, curr_price: 77000,
    curr_pl: 70000, curr_pl_pct: 10, wk1: 1.5, wk2: 0, mth1: 0, split: null, recorded_qty: null, recorded_price: null,
    ...over,
  };
}
const closed = (over: Partial<Trade>) => trade({
  kind: "closed", held: false, sell_date: "2026-12-10", sell_price: 120000, sell_qty: 5, sell_amount: 600000,
  pl: 100000, pl_pct: 20, curr_days: 7, curr_price: 110000, curr_pl: 0, curr_pl_pct: -8.3, ...over,
});

describe("filterTrades", () => {
  const rows = [trade({}), trade({ company: "SK하이닉스", ticker: "000660" }), trade({ company: "Apple", ticker: "AAPL" })];
  it("matches a part of the name or the ticker, any case", () => {
    expect(filterTrades(rows, "aap").map((r) => r.ticker)).toEqual(["AAPL"]);
    expect(filterTrades(rows, "하이닉").map((r) => r.ticker)).toEqual(["000660"]);
    expect(filterTrades(rows, "00").map((r) => r.ticker)).toEqual(["005930", "000660"]);
    expect(filterTrades(rows, " ")).toBe(rows);
  });
  it("matches the ticker whole when exact", () => {
    expect(filterTrades(rows, "0059", true)).toEqual([]);
    expect(filterTrades(rows, "aapl", true).map((r) => r.ticker)).toEqual(["AAPL"]);
  });
});

describe("withMonthRows", () => {
  it("sums each buy month: realized of the sold, unrealized of the held, wins of the sold", () => {
    const rows = [
      trade({ buy_date: "2026-11-20" }),
      closed({ buy_date: "2026-11-05" }),
      closed({ buy_date: "2026-11-01", pl: -30000 }),
      trade({ buy_date: "2026-10-09", curr_pl: -5000 }),
    ];
    const out = withMonthRows(rows);
    expect(out.map((r) => r.type)).toEqual(["trade", "trade", "trade", "month", "trade", "month"]);
    expect(out[3]).toEqual({ type: "month", summary: { month: "2026-11", trades: 3, buyAmount: 2100000, pl: 140000, winRate: 50 } });
    expect(out[5]).toEqual({ type: "month", summary: { month: "2026-10", trades: 1, buyAmount: 700000, pl: -5000, winRate: null } });
  });
});

describe("positionCells", () => {
  it("shows an open lot's price and P/L, and waits for a quote", () => {
    expect(positionCells(trade({}), true)).toEqual({ days: 45, price: 77000, pl: 70000, plPct: 10, w1: 1.5, w2: null, m1: null });
    const waiting = positionCells(trade({ curr_price: 0 }), true);
    expect([waiting.price, waiting.pl, waiting.plPct]).toEqual(["loading", "loading", "loading"]);
  });
  it("shows only the % since the sale for a sold lot, both figures when sold today", () => {
    expect(positionCells(closed({}), true)).toMatchObject({ days: 7, price: 110000, pl: null, plPct: -8.3 });
    const today = positionCells(closed({ curr_days: 0, curr_price: 126000 }), true);
    expect(today.pl).toBe(30000);
    expect(today.plPct).toBeCloseTo(5);
    expect(positionCells(closed({ curr_price: 0 }), true)).toMatchObject({ price: null, pl: null, plPct: null });
  });
  it("hides a lot sold more than 30 days ago unless every price is asked for", () => {
    const old = closed({ curr_days: 31 });
    expect(positionCells(old, true)).toEqual({ days: null, price: null, pl: null, plPct: null, w1: null, w2: null, m1: null });
    expect(positionCells(old, false).price).toBe(110000);
  });
});

describe("stock filter line (docs/ui.md 8.194)", () => {
  it("names the stock, else the code", () => {
    expect(stockFilterLabel([trade({})], "005930")).toBe("삼성전자");
    expect(stockFilterLabel([trade({})], "000660")).toBe("000660");
    expect(stockFilterLabel([trade({})], "")).toBe("");
  });
});
