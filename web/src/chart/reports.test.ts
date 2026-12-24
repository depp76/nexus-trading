import { describe, expect, it } from "vitest";
import { changeText, consensusUrl, estimateChange, estimateUnit, opinionText, pct, targetsOption, within, won, type EstimateRow, type Opinion } from "./reports";

const o = (over: Partial<Opinion> = {}): Opinion =>
  ({ date: "2026-12-14", broker: "키움", opinion: "BUY", prev_opinion: "", target: 270000, change: null, upside: 0.5, split: false, ...over });

describe("리포트 tab", () => {
  it("words numbers, changes and opinions", () => {
    expect([won(270000.4), won(null)]).toEqual(["270,000", "-"]);
    expect([pct(0.056), pct(-0.048), pct(0.0001), pct(null)]).toEqual(["+5.6%", "−4.8%", "0.0%", "-"]);
    expect([o({ change: 0 }), o({ change: 0.1 }), o()].map(changeText)).toEqual(["유지", "+10.0%", "-"]);
    expect([o(), o({ prev_opinion: "HOLD" }), o({ opinion: "" })].map(opinionText)).toEqual(["BUY", "HOLD → BUY", "-"]);
  });

  it("links to a year of the stock's reports", () => {
    const url = new URL(consensusUrl("삼성E&A", new Date(2026, 11, 24)));
    expect(url.searchParams.get("search_text")).toBe("삼성E&A");
    expect([url.searchParams.get("sdate"), url.searchParams.get("edate")]).toEqual(["2025-12-24", "2026-12-24"]);
  });

  it("draws each target once by its change, none of before a split, on days without a close too", () => {
    const rows = [o({ change: 0.1 }), o({ change: -0.1, date: "2026-12-13" }), o({ change: 0 }), o(), o({ split: true }), o({ target: null })];
    const option = targetsOption({ status: "ok", rows, closes: [["2026-12-11", 1], ["2026-12-14", 2]] }) as
      { xAxis: { data: string[] }; series: { data: unknown[] }[]; tooltip: { formatter: (p: { dataIndex: number }[]) => string } };
    expect(option.xAxis.data).toEqual(["2026-12-11", "2026-12-13", "2026-12-14"]);
    expect(option.series.slice(1).map((s) => s.data.length)).toEqual([1, 2, 1]);
    expect(option.series[0].data).toEqual([1, null, 2]);
  });

  it("keeps the rows and closes of the last six months", () => {
    const got = within({ status: "ok", at: "2026-12-24 13:00", rows: [o(), o({ date: "2026-06-24" }), o({ date: "2026-06-23" })],
                         closes: [["2026-06-23", 1], ["2026-06-24", 2]] }, 6);
    expect(got.rows!.map((r) => r.date)).toEqual(["2026-12-14", "2026-06-24"]);
    expect(got.closes).toEqual([["2026-06-24", 2]]);
  });

  it("words the estimates in 조 or 억 and a turn to profit or loss", () => {
    const r = (value: number | null, over: Partial<EstimateRow> = {}): EstimateRow => ({ value, base: null, change: null, turn: null, ...over });
    const part = (value: number) => ({ label: "2026", base_label: "2025", rows: [r(value)] });
    const big = estimateUnit({ names: [], annual: part(7184987), quarter: null }), small = estimateUnit({ names: [], annual: part(3048), quarter: null });
    expect([big.name, big.text(7184987), small.name, small.text(3048), small.text(-120), small.text(null)]).toEqual(["조 원", "718.5", "억 원", "3,048", "−120", "-"]);
    expect([r(1, { change: 1.154 }), r(1, { turn: "turn_profit" }), r(-1, { change: -2, turn: "turn_loss" }), r(1)].map(estimateChange))
      .toEqual(["+115.4%", "흑자전환", "적자전환", "-"]);
  });

  it("escapes the broker's name in the tooltip", () => {
    const option = targetsOption({ status: "ok", rows: [o({ broker: "<b>" })], closes: [] }) as
      { tooltip: { formatter: (p: { dataIndex: number }[]) => string } };
    expect(option.tooltip.formatter([{ dataIndex: 0 }])).toBe("2026-12-14<br/>&lt;b&gt; 270,000 (-)");
  });
});
