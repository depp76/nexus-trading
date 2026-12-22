// Trading History's 주간 수익률 (docs/ui.md 8.221): the texts, colors and tooltips of the weekly table.
// The figures come from the server (src/portfolio/weekly_returns.py); nothing here computes a return.
import { fixed, signed } from "../numbers";
import * as T from "../theme";

export type WeekKind = "week" | "sell" | "open";

export interface WeekCell {
  n: number;
  /** The reference day (YYYY-MM-DD): the week's last session held, or the sell day. */
  ref: string;
  /** The reference day as the server words it: "2025-06-05 (금 휴장 → 목)", "2025-05-12 매도". */
  label: string;
  kind: WeekKind;
  wk: number;
  cum: number;
  pl: number;
  /** When the live price that values this week was read ("2026-12-22 13:05"), "" at a close (docs/ui.md 8.227). */
  live: string;
}

export interface WeeklyLot {
  seq: number;
  id: number;
  part: "" | "sold" | "held";
  ticker: string;
  company: string;
  market: string;
  buy_date: string;
  qty: number;
  cost: number;
  closed: boolean;
  sell_date: string;
  note: string;
  weeks: WeekCell[];
}

export interface WeeklyResult {
  held: WeeklyLot[];
  closed: WeeklyLot[];
  max_weeks: number;
  /** The newest close used (YYYY-MM-DD), "" for none. */
  as_of: string;
  /** When the newest live price used was read, "" when every lot is at a close. */
  live_at: string;
  /** Tickers whose closes could not be read, and why. */
  errors: Record<string, string>;
}

export interface WeeklyState {
  version: number;
  running: boolean;
  error: string;
  result: WeeklyResult | null;
}

export type Mode = "wk" | "cum";

/** Where a cell's color is at its strongest (the user's brief): weekly ±15 %, cumulative ±50 %. */
export const CAP: Record<Mode, number> = { wk: 15, cum: 50 };

/** "+1.9%", "-4.9%", "0.0%": one decimal, the sign always shown but on zero. */
export function pctText(v: number): string {
  const pct = v * 100;
  if (Math.abs(pct) < 0.05) return "0.0%";
  return `${signed(pct, 1)}%`;
}

/** The cell's background: PROFIT blue or LOSS red, stronger with the size of the move up to `CAP`. */
export function cellBg(v: number, mode: Mode): string | undefined {
  const pct = v * 100;
  if (Math.abs(pct) < 0.05 || !Number.isFinite(pct)) return undefined;
  const alpha = 0.06 + Math.min(Math.abs(pct) / CAP[mode], 1) * 0.42;
  return T.withAlpha(pct > 0 ? T.PROFIT : T.LOSS, Number(alpha.toFixed(3)));
}

export function wonText(v: number): string {
  return `${signed(Math.round(v))}원`;
}

/** "삼성전자 · 3주차 / 2025-03-14 (금) / 주간 +1.9% · 누적 -4.6% / 누적 손익 -91,281원". */
export function cellTitle(lot: WeeklyLot, w: WeekCell): string {
  return [`${lot.company} · ${w.n}주차`, w.label, `주간 ${pctText(w.wk)} · 누적 ${pctText(w.cum)}`,
          `누적 손익 ${wonText(w.pl)}`].join("\n");
}

/** The row's identity tooltip: the code, the quantity and cost, the sale, a partly sold row's part. */
export function lotTitle(lot: WeeklyLot): string {
  const part = lot.part === "sold" ? " (부분 매도분)" : lot.part === "held" ? " (부분 매도 후 잔량)" : "";
  return [`${lot.company} (${lot.ticker})${part}`, `매수 ${lot.buy_date} · ${fixed(lot.qty)}주 · ${fixed(Math.round(lot.cost))}원`,
          lot.closed ? `매도 ${lot.sell_date}` : "보유 중"].join("\n");
}

/** What the last value rests on: the sale, the live price or the newest close. */
export function finalKind(w: WeekCell): string {
  return w.kind === "sell" ? "매도" : w.live ? "현재가" : "평가";
}

/** The footer's basis: "종가 2026-12-21 기준 · 보유 종목 현재가 13:05". */
export function basisText(result: WeeklyResult): string {
  return [result.as_of && `종가 ${result.as_of} 기준`, result.live_at && `보유 종목 현재가 ${result.live_at.slice(11)}`]
    .filter(Boolean).join(" · ");
}

/** The table's week columns: at least one, so an empty result still has its header. */
export function weekColumns(result: WeeklyResult): number[] {
  return Array.from({ length: Math.max(result.max_weeks, 1) }, (_, i) => i + 1);
}

/** The cell's frame: the sale week bold, a held lot's last (not final) week dotted. */
export function cellClass(w: WeekCell): string {
  return w.kind === "sell" ? "wr-cell sell" : w.kind === "open" ? "wr-cell open" : "wr-cell";
}
