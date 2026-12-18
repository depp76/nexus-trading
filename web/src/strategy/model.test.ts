import { describe, expect, it } from "vitest";
import {
  basisText, comparisonRows, defaultId, devOnly, drawdown, firstCost, fmtPct, fmtPp, formKey, holdoutConfirmLines, includesHoldout,
  mddBadge, meetsTargets, resultKey, selectionAt, seriesColors, sharpeBadge, statusSummary, toggled, tradeSummary,
  validationErrors, type Form, type Metrics, type Result, type Run, type Trade,
} from "./model";
import { SERIES_BENCH, SERIES_PALETTE } from "../theme";

const ORDER = ["A0", "A1", "C1"];

function metrics(sharpe: number | null, mdd: number | null = -0.1): Metrics {
  return { cagr: 0.1, vol: 0.2, sharpe, mdd, calmar: 1, n_trades: 3, bm1_excess_cagr: 0.01 };
}
function run(id: string, sharpe: number | null, mult = 1, kind: Run["kind"] = id.startsWith("BM") ? "benchmark" : "strategy"): Run {
  return { id, kind, cost_mult: mult, label: id, entry: id, metrics: metrics(sharpe), dates: [], nav: [], summary: [], n_trades: 0 };
}
const FORM: Form = {
  conditions: { variant_ids: ["C1", "A0"], universe_size: 200, min_liquidity_eok: 100, max_positions: 6, check_weekday: 0,
                cost_choice: 1, target_sharpe: 1.0 },
  markets: ["KOSPI"], start: "2021-01-01", end: "2024-12-31",
};

describe("texts", () => {
  it("writes percentages as Python does", () => {
    expect(fmtPct(0.1234)).toBe("12.3%");
    expect(fmtPct(null)).toBe("-");
    expect(fmtPp(0.012)).toBe("+1.2%p");
    expect(fmtPp(-0.012)).toBe("-1.2%p");
  });
});

describe("targets", () => {
  it("judges Sharpe and MDD", () => {
    expect(sharpeBadge(1.0, 1.0)[0]).toBe("ok");
    expect(sharpeBadge(0.9, 1.0)).toEqual(["fail", "✕ 1.0 미만"]);
    expect(sharpeBadge(null, 1.0)[0]).toBe("na");
    expect(mddBadge(-0.15000000000000002)[0]).toBe("ok");
    expect(mddBadge(-0.2)).toEqual(["fail", "✕ 15% 초과"]);
    expect(meetsTargets(metrics(1.2, -0.1), 1.0)).toBe(true);
    expect(meetsTargets(metrics(1.2, null), 1.0)).toBeNull();
  });
});

describe("runs and selection", () => {
  const runs = [run("BM1", 0.5), run("C1", 0.9), run("A0", 1.1), run("BM2", 0.4), run("A0", 0.8, 2)];
  it("orders strategies by rule, then benchmarks", () => {
    expect(comparisonRows(runs, 1, ORDER).map((r) => r.id)).toEqual(["A0", "C1", "BM1", "BM2"]);
    expect(firstCost(runs)).toBe(1);
    expect(firstCost([run("A0", 1, 2), run("A0", 1, 0)])).toBe(0);
  });
  it("starts on the best strategy and BM1", () => {
    const rows = comparisonRows(runs, 1, ORDER);
    expect(defaultId(rows)).toBe("A0");
    expect(defaultId([run("A0", null), run("C1", null)])).toBe("A0");     // the first of equals
    expect(defaultId([run("BM2", 1), run("BM1", 1)])).toBe("BM1");
    expect(selectionAt(rows, null)).toEqual({ ids: ["A0", "BM1"], focus: "A0" });
    expect(selectionAt(rows, { ids: ["C1", "ZZ"], focus: "ZZ" })).toEqual({ ids: ["C1"], focus: "C1" });
  });
  it("adds and removes runs, never the last", () => {
    const sel = { ids: ["A0", "BM1"], focus: "A0" };
    expect(toggled(sel, "C1", true)).toEqual({ ids: ["A0", "BM1", "C1"], focus: "A0" });
    expect(toggled(sel, "A0", false)).toEqual({ ids: ["BM1"], focus: "BM1" });
    expect(toggled({ ids: ["A0"], focus: "A0" }, "A0", false)).toEqual({ ids: ["A0"], focus: "A0" });
  });
  it("colours BM1 apart", () => {
    expect(seriesColors(["A0", "BM1", "C1"])).toEqual({ A0: SERIES_PALETTE[0], BM1: SERIES_BENCH, C1: SERIES_PALETTE[1] });
  });
  it("draws the drawdown from a peak of 1", () => {
    expect(drawdown([0.9, 1.2, 0.6, null])).toEqual([0.9 - 1, 0, -0.5, null]);
  });
});

describe("trade summary", () => {
  const t = (pnl: number, ret: number, days: number, reason = "channel"): Trade => ({
    ticker: "X", name: "", market: "KOSPI", entry_date: "2021-01-01", exit_date: "2021-02-01", entry_price: 1,
    exit_price: 1, qty: 1, pnl, ret_pct: ret, reason, reason_label: reason, holding_days: days, cost: 0 });
  it("counts the exits apart from the trims", () => {
    expect(tradeSummary([])).toBe("매매 없음");
    expect(tradeSummary([t(1000, 10, 20), t(-500, -5, 10), t(200, 1, 5, "year_end_trim")]))
      .toBe("3건 (청산 2건) · 승률 50% · 평균 수익률 +2.5% · 평균 보유 15일 · 손익 합계 +700원");
    expect(tradeSummary([t(-200, -1, 5, "weight_trim")])).toBe("1건 (비중 축소·연말 정산만) · 손익 합계 -200원");
  });
});

describe("form", () => {
  it("checks and sums up", () => {
    expect(validationErrors(FORM)).toEqual({});
    expect(Object.keys(validationErrors({ ...FORM, start: "2025-01-01" }))).toEqual(["period"]);
    expect(Object.keys(validationErrors({ ...FORM, conditions: { ...FORM.conditions, variant_ids: [] } }))).toEqual(["rules"]);
    expect(statusSummary({ ...FORM, markets: ["KOSPI", "KOSDAQ"] }, ["0·1·2배 비교", "1배만"]))
      .toBe("규칙 2개 · 시총 상위 200 · 비용 1배만 · 목표 Sharpe ≥ 1.0 · KOSPI+KOSDAQ 원화 시총 합산");
  });
  it("knows the hold-out and the development window", () => {
    expect(includesHoldout("2025-01-02", "2024-12-31")).toBe(true);
    expect(includesHoldout("2024-12-31", "2024-12-31")).toBe(false);
    expect(devOnly({ ...FORM, end: "2025-06-01" }, "2021-01-01", "2024-12-31").form.end).toBe("2024-12-31");
    const moved = devOnly({ ...FORM, start: "2025-02-01", end: "2025-06-01" }, "2021-01-01", "2024-12-31");
    expect(moved.form.start).toBe("2021-01-01");
    expect(moved.note).toContain("개발 기본 구간");
  });
  it("tells a changed form from the shown result", () => {
    const result: Result = {
      created_at: "", spec_version: "v07",
      request: { start: "2021-01-01", end: "2024-12-31", variant_ids: ["A0", "C1"], cost_multipliers: [1], markets: ["KOSPI"],
                 allow_holdout: false, universe_size: 200,
                 params: { universe_size: 200, min_avg_trading_value: 100e8, max_positions: 6, check_weekday: 0 } },
      info: { eval_start: "2021-03-02", eval_end: "2024-12-30", markets: ["KOSPI"], n_tickers: 200 },
      runs: [run("A0", 1)], summary_headers: [], warnings: [], skipped: {},
    };
    expect(formKey(FORM, ORDER)).toBe(resultKey(result, 1.0, ORDER));
    expect(formKey({ ...FORM, conditions: { ...FORM.conditions, target_sharpe: 1.2 } }, ORDER)).not.toBe(resultKey(result, 1.0, ORDER));
    expect(basisText(result, 1, 1.0, "A0"))
      .toBe("현재 결과 기준 · 추세추종 · KOSPI 상위 200 · 2021-03-02 ~ 2024-12-30 · 규칙 A0, C1 · 비용 1x · 목표 Sharpe ≥ 1.0 · 상세 기준 A0");
  });
});

describe("hold-out confirmation (docs/ui.md 8.185)", () => {
  const form = { conditions: {} as Form["conditions"], markets: ["KOSPI"], start: "2021-01-01", end: "2025-06-30" } as Form;
  it("names the window, the rule and the earlier openings", () => {
    const first = holdoutConfirmLines(form, "2024-12-31", { count: 0, last: null, unreadable: 0, dev_end: "2024-12-31" });
    expect(first.what).toBe("홀드아웃(2025-01-01 ~ 2025-06-30)을 포함해 2021-01-01 ~ 2025-06-30를 실행합니다.");
    expect(first.rule.join(" ")).toContain("최종 1회");
    expect(first.past).toBe("이전 홀드아웃 실행: 없음 (이번이 처음)");
    expect(first.pastWarn).toBe(false);
    const again = holdoutConfirmLines(form, "2024-12-31", { count: 2, last: "2026-12-01T09:30:00", unreadable: 0, dev_end: "2024-12-31" });
    expect(again.past).toBe("이전 홀드아웃 실행: 2회 · 마지막 2026-12-01 09:30:00");
    expect(again.pastWarn).toBe(true);
  });
  it("says so when the ledger could not be read", () => {
    const got = holdoutConfirmLines(form, "2024-12-31", null, "503");
    expect(got.past).toBe("이전 홀드아웃 실행 횟수를 읽지 못했습니다 (503)");
    expect(got.pastWarn).toBe(true);
  });
  it("is needed only past the development window", () => {
    expect(includesHoldout("2024-12-31", "2024-12-31")).toBe(false);
    expect(includesHoldout("2025-01-01", "2024-12-31")).toBe(true);
  });
});
