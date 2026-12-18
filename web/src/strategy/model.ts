// The Strategy tab's types and pure rules (ported from the desktop's ui/trend_following_tab.py TrendFollowingTab,
// ui/strategy_widgets.py): the form's checks and summary, which runs are compared and
// which one the cards show, the targets (criterion H) and the texts the desktop wrote.
// The research runs on the server (src/server/strategy_state.py); nothing here recomputes
// a metric the result reports.
import { SERIES_BENCH, SERIES_PALETTE } from "../theme";

export interface Metrics {
  cagr: number | null; vol: number | null; sharpe: number | null; mdd: number | null; calmar: number | null;
  n_trades: number | null; bm1_excess_cagr: number | null;
}
export interface Run {
  id: string; kind: "strategy" | "benchmark"; cost_mult: number; label: string; entry: string; metrics: Metrics;
  dates: string[]; nav: (number | null)[]; summary: string[]; n_trades: number;
}
export interface Params { universe_size: number; min_avg_trading_value: number; max_positions: number; check_weekday: number }
export interface Result {
  created_at: string; spec_version: string;
  request: { start: string; end: string | null; variant_ids: string[]; cost_multipliers: number[]; markets: string[];
             allow_holdout: boolean; universe_size: number; params: Params };
  info: { eval_start: string | null; eval_end: string | null; markets: string[]; n_tickers: number };
  runs: Run[]; summary_headers: string[]; warnings: string[]; skipped: Record<string, string>;
}
export interface StrategyView {
  version: number; running: boolean; progress: string; message: string; error: string; target_sharpe: number;
  result: Result | null;
}
export interface Variant {
  id: string; title: string; summary: string; group: string; needs_flows: boolean;
  sections: { heading: string; lines: string[] }[];
}
export interface Conditions {
  variant_ids: string[]; universe_size: number; min_liquidity_eok: number; max_positions: number;
  check_weekday: number; cost_choice: number; target_sharpe: number;
}
export interface Meta {
  spec_version: string; markets: string[]; dev_start: string; dev_end: string; today: string; variants: Variant[];
  weekdays: string[]; cost_choices: string[]; defaults: Conditions;
  ranges: Record<"universe_size" | "min_liquidity_eok" | "max_positions" | "target_sharpe", [number, number]>;
  target_mdd: number;
}
export interface Form { conditions: Conditions; markets: string[]; start: string; end: string }
export interface Trade {
  ticker: string; name: string; market: string; entry_date: string; exit_date: string; entry_price: number;
  exit_price: number; qty: number; pnl: number; ret_pct: number; reason: string; reason_label: string;
  holding_days: number; cost: number;
}
export interface Detail {
  id: string; cost_mult: number; kind: string; label: string;
  years: { year: number; months: (number | null)[]; total: number | null }[]; trades: Trade[];
}

/** The cost multipliers of the 거래비용 choices (services.strategy.cost_choices). */
export const COST_MULTS: number[][] = [[0, 1, 2], [1]];
export const ALL_COSTS = [0, 1, 2];
export const TARGET_MDD = 0.15;
export const DEFAULT_TARGET_SHARPE = 1.0;

const finite = (x: number | null | undefined): x is number => typeof x === "number" && Number.isFinite(x);

// --- texts (strategy_widgets fmt_*) ---
/** f"{x * 100:.{digits}f}%"; "-" for none. */
export function fmtPct(x: number | null | undefined, digits = 1): string {
  return finite(x) ? `${(x * 100).toFixed(digits)}%` : "-";
}
/** f"{x * 100:+.{digits}f}%p"; "-" for none. */
export function fmtPp(x: number | null | undefined, digits = 1): string {
  if (!finite(x)) return "-";
  const t = (x * 100).toFixed(digits);
  return `${t.startsWith("-") ? t : `+${t}`}%p`;
}
export function fmtNum(x: number | null | undefined, digits = 2): string {
  return finite(x) ? x.toFixed(digits) : "-";
}
export function fmtTarget(t: number): string {
  return t.toFixed(1);
}

// --- targets (criterion H) ---
export function sharpeOk(s: number | null | undefined, target: number): boolean | null {
  return finite(s) ? s >= target - 1e-12 : null;
}
export function mddOk(m: number | null | undefined): boolean | null {
  return finite(m) ? Math.abs(m) <= TARGET_MDD + 1e-12 : null;
}
export function meetsTargets(m: Metrics, target: number): boolean | null {
  const s = sharpeOk(m.sharpe, target), d = mddOk(m.mdd);
  return s === null || d === null ? null : s && d;
}
export type BadgeKind = "ok" | "fail" | "na";
export function sharpeBadge(s: number | null | undefined, target: number): [BadgeKind, string] {
  const ok = sharpeOk(s, target);
  if (ok === null) return ["na", "값 없음"];
  return ok ? ["ok", "✓ 목표 충족"] : ["fail", `✕ ${fmtTarget(target)} 미만`];
}
export function mddBadge(m: number | null | undefined): [BadgeKind, string] {
  const ok = mddOk(m);
  if (ok === null) return ["na", "값 없음"];
  const pct = `${TARGET_MDD * 100}%`;
  return ok ? ["ok", `✓ ${pct} 이내`] : ["fail", `✕ ${pct} 초과`];
}
export function targetText(target: number): string {
  return `Sharpe ≥ ${fmtTarget(target)}, |MDD| ≤ ${TARGET_MDD * 100}% 동시 충족`;
}

// --- the result's runs ---
/** The runs at one cost: strategies in the rule order, then benchmarks by id (comparison_rows). */
export function comparisonRows(runs: Run[], mult: number, order: string[]): Run[] {
  const pos = new Map(order.map((id, i) => [id, i]));
  return runs.filter((r) => Math.abs(r.cost_mult - mult) < 1e-9).sort((a, b) =>
    Number(a.kind !== "strategy") - Number(b.kind !== "strategy")
    || (pos.get(a.id) ?? 99) - (pos.get(b.id) ?? 99) || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
}

/** The cost multipliers the result ran, ascending. */
export function runCosts(runs: Run[]): number[] {
  return [...new Set(runs.map((r) => r.cost_mult))].sort((a, b) => a - b);
}

/** The cost first shown: 1x when it ran, else the lowest. */
export function firstCost(runs: Run[]): number | null {
  const costs = runCosts(runs);
  return costs.includes(1) ? 1 : costs.length ? costs[0] : null;
}

/** The strategy with the best Sharpe (an initial choice only), else BM1, else the first. */
export function defaultId(rows: Run[]): string {
  const strategies = rows.filter((r) => r.kind === "strategy");
  if (strategies.length) {
    // max() keeps the first of equal keys.
    const key = (r: Run) => (finite(r.metrics.sharpe) ? r.metrics.sharpe : -Infinity);
    let best = strategies[0];
    for (const r of strategies.slice(1)) if (key(r) > key(best)) best = r;
    return best.id;
  }
  return rows.find((r) => r.id === "BM1")?.id ?? rows[0].id;
}

export interface Selection { ids: string[]; focus: string }

/** The selection at a new cost (set_cost): the runs still there keep it, else the best strategy and BM1. */
export function selectionAt(rows: Run[], prev: Selection | null): Selection | null {
  if (!rows.length) return null;
  const ids = rows.map((r) => r.id);
  const keep = (prev?.ids ?? []).filter((i) => ids.includes(i));
  if (keep.length) return { ids: keep, focus: keep.includes(prev!.focus) ? prev!.focus : keep[keep.length - 1] };
  const best = defaultId(rows);
  return { ids: [best, ...(ids.includes("BM1") && best !== "BM1" ? ["BM1"] : [])], focus: best };
}

/** A segment click (toggle_variant): add the run, or take it out -- never the last one. */
export function toggled(sel: Selection, id: string, on: boolean): Selection {
  if (on) return sel.ids.includes(id) ? sel : { ids: [...sel.ids, id], focus: sel.focus };
  const rest = sel.ids.filter((i) => i !== id);
  if (!rest.length) return sel;
  return { ids: rest, focus: rest.includes(sel.focus) ? sel.focus : rest[rest.length - 1] };
}

/** Run id -> line colour: BM1 SERIES_BENCH, the others SERIES_PALETTE in selection order. */
export function seriesColors(ids: string[]): Record<string, string> {
  const out: Record<string, string> = {};
  let k = 0;
  for (const id of ids) out[id] = id === "BM1" ? SERIES_BENCH : SERIES_PALETTE[k++ % SERIES_PALETTE.length];
  return out;
}

/** nav / running peak - 1 (<= 0), the peak starting at `base` as metrics.max_drawdown. */
export function drawdown(nav: (number | null)[], base = 1): (number | null)[] {
  let peak = base;
  return nav.map((v) => {
    if (v === null) return null;
    peak = Math.max(peak, v);
    return peak > 0 ? v / peak - 1 : 0;
  });
}

// --- the trades' summary line (strategy_widgets.trade_summary) ---
export function tradeSummary(trades: Trade[]): string {
  if (!trades.length) return "매매 없음";
  const real = trades.filter((t) => t.reason !== "year_end_trim" && t.reason !== "weight_trim");
  const pnl = trades.reduce((s, t) => s + t.pnl, 0);
  const won = (v: number) => {
    const t = Math.round(v).toLocaleString("en-US");
    return t.startsWith("-") ? t : `+${t}`;
  };
  if (!real.length) return `${trades.length}건 (비중 축소·연말 정산만) · 손익 합계 ${won(pnl)}원`;
  const wins = real.filter((t) => t.pnl > 0).length;
  const meanRet = real.reduce((s, t) => s + t.ret_pct, 0) / real.length;
  const meanDays = real.reduce((s, t) => s + t.holding_days, 0) / real.length;
  const ret = meanRet.toFixed(1);
  return `${trades.length}건 (청산 ${real.length}건) · 승률 ${Math.round((wins / real.length) * 100)}% · 평균 수익률 `
    + `${ret.startsWith("-") ? ret : `+${ret}`}% · 평균 보유 ${meanDays.toFixed(0)}일 · 손익 합계 ${won(pnl)}원`;
}

// --- the form ---
export function validationErrors(form: Form): Record<string, string> {
  const errors: Record<string, string> = {};
  if (!form.start || !form.end || form.start >= form.end) errors.period = "시작일이 종료일보다 앞이어야 합니다";
  if (!form.conditions.variant_ids.length) errors.rules = "매매전략에서 규칙을 1개 이상 선택하세요";
  return errors;
}

/** '규칙 2개 · 시총 상위 200 · 비용 1배만 · 목표 Sharpe ≥ 1.0' (+ the markets when several). */
export function statusSummary(form: Form, costLabels: string[]): string {
  const c = form.conditions;
  const parts = [`규칙 ${c.variant_ids.length}개`, `시총 상위 ${c.universe_size}`, `비용 ${costLabels[c.cost_choice] ?? ""}`,
                 `목표 Sharpe ≥ ${fmtTarget(c.target_sharpe)}`];
  if (form.markets.length > 1) parts.push(`${form.markets.join("+")} 원화 시총 합산`);
  return parts.join(" · ");
}

export function includesHoldout(end: string, devEnd: string): boolean {
  return !!end && end > devEnd;
}

/** GET /api/strategy/holdout: the hold-out ledger's openings so far (docs/ui.md 8.185). */
export interface HoldoutHistory { count: number; last: string | null; unreadable: number; dev_end: string }

/** The day after `day` (YYYY-MM-DD). */
function nextDay(day: string): string {
  const d = new Date(`${day}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + 1);
  return d.toISOString().slice(0, 10);
}

/** The hold-out confirmation window's lines (docs/ui.md 8.185): what runs, the one-evaluation rule
 *  (docs/nexus/README.md 3, 5-1) and the earlier openings the server's ledger holds. `history` null:
 *  the ledger could not be read (`error` says why); the window still lets the run go, said plainly. */
export function holdoutConfirmLines(form: Form, devEnd: string, history: HoldoutHistory | null, error = ""): {
  what: string; rule: string[]; past: string; pastWarn: boolean;
} {
  const what = `홀드아웃(${nextDay(devEnd)} ~ ${form.end})을 포함해 ${form.start} ~ ${form.end}를 실행합니다.`;
  const rule = [
    "운영 규칙(docs/nexus/README.md 3장 · 5-1): 홀드아웃 결과는 사용자 승인 뒤 최종 1회만 평가합니다.",
    "결과를 본 뒤 파라미터를 고치지 않습니다. 이 실행은 홀드아웃 원장에 시각과 설정이 기록됩니다.",
  ];
  let past: string;
  if (!history) past = `이전 홀드아웃 실행 횟수를 읽지 못했습니다${error ? ` (${error})` : ""}`;
  else if (!history.count) past = "이전 홀드아웃 실행: 없음 (이번이 처음)";
  else past = `이전 홀드아웃 실행: ${history.count}회${history.last ? ` · 마지막 ${history.last.replace("T", " ")}` : ""}`
    + (history.unreadable ? ` · 읽지 못한 줄 ${history.unreadable}` : "");
  return { what, rule, past, pastWarn: !history || history.count > 0 };
}

/** 개발 구간만: end on DEV_END; a start that leaves no window goes back to the default start. */
export function devOnly(form: Form, devStart: string, devEnd: string): { form: Form; note: string } {
  const moved = form.start >= devEnd;
  return {
    form: { ...form, start: moved ? devStart : form.start, end: devEnd },
    note: moved ? `기간을 개발 기본 구간 ${devStart} ~ ${devEnd}로 바꿨습니다` : "",
  };
}

/** The rules in the order of `order`, unknown ids dropped (TrendConditions.__post_init__). */
export function orderedRules(ids: string[], order: string[]): string[] {
  const chosen = new Set(ids);
  return order.filter((id) => chosen.has(id));
}

/** The form's run inputs and the shown result's, comparable ("다음 실행에 적용" when they differ). */
export function formKey(form: Form, order: string[]): string {
  const c = form.conditions;
  return JSON.stringify([form.start, form.end, c.universe_size, c.min_liquidity_eok * 1e8, c.max_positions,
    c.check_weekday, orderedRules(c.variant_ids, order), COST_MULTS[c.cost_choice] ?? [],
    [...form.markets].sort(), Math.round(c.target_sharpe * 10) / 10]);
}
export function resultKey(result: Result, target: number, order: string[]): string {
  const r = result.request, p = r.params;
  return JSON.stringify([r.start, r.end, p.universe_size, p.min_avg_trading_value, p.max_positions, p.check_weekday,
    orderedRules(r.variant_ids, order), r.cost_multipliers, [...r.markets].sort(), Math.round(target * 10) / 10]);
}

/** '현재 결과 기준 · 추세추종 · KOSPI 상위 200 · start ~ end · 규칙 … · 비용 1x · 목표 … · 상세 기준 …'. */
export function basisText(result: Result | null, mult: number | null, target: number, focus: string | null): string {
  if (!result || !result.runs.length) return "";
  const req = result.request, info = result.info;
  const markets = (info.markets.length ? info.markets : req.markets).join("+");
  const parts = ["추세추종", `${markets} 상위 ${req.universe_size}`,
                 `${info.eval_start ?? req.start} ~ ${info.eval_end ?? req.end ?? ""}`];
  if (req.variant_ids.length) parts.push(`규칙 ${req.variant_ids.join(", ")}`);
  if (mult !== null) parts.push(`비용 ${mult}x`);
  parts.push(`목표 Sharpe ≥ ${fmtTarget(target)}`);
  if (focus) parts.push(`상세 기준 ${focus}`);
  if (req.allow_holdout) parts.push("홀드아웃 포함");
  return `현재 결과 기준 · ${parts.join(" · ")}`;
}
