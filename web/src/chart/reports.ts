// The 리포트 tab's data (GET /api/opinions, services/opinion_view.py), its wording and its chart (docs/ui.md 8.238).
import type { EChartsCoreOption } from "echarts";
import * as T from "../theme";
import { monthsBefore } from "./period";

export interface Opinion {
  date: string; broker: string; opinion: string; prev_opinion: string;
  target: number | null; change: number | null; upside: number | null; split: boolean;
}
export interface OpinionSummary {
  since: string; brokers: number; mean: number | null; high: number | null; low: number | null; upside: number | null;
  up: number; same: number; down: number; unknown: number;
}
export type Turn = "turn_profit" | "turn_loss" | "loss_continued" | null;
export interface EstimateRow { value: number | null; base: number | null; change: number | null; turn: Turn }
export interface EstimatePart { label: string; base_label: string; rows: EstimateRow[] }
export interface Estimates { names: string[]; annual: EstimatePart | null; quarter: EstimatePart | null }
export interface StockOpinions {
  estimates?: Estimates | null;
  status: "ok" | "none" | "failed";
  message?: string;
  at?: string; price?: number | null; latest?: string; stale?: boolean;
  summary?: OpinionSummary; rows?: Opinion[]; closes?: [string, number][];
}

export const won = (n: number | null | undefined) => (n == null ? "-" : Math.round(n).toLocaleString("ko-KR"));

/** "+5.6%", "−4.8%", "-" for none. */
export function pct(v: number | null | undefined): string {
  if (v == null) return "-";
  const text = (Math.abs(v) * 100).toFixed(1);
  return text === "0.0" ? "0.0%" : `${v > 0 ? "+" : "−"}${text}%`;
}

/** The target against the same broker's one before: "유지" when it is the same. */
export const changeText = (o: Opinion) => (o.change === 0 ? "유지" : pct(o.change));

export const signColor = (v: number | null | undefined) => (v == null || v === 0 ? T.TEXT_MUTED : v > 0 ? T.PROFIT : T.LOSS);

/** "BUY", or "HOLD → BUY" when the opinion changed. */
export const opinionText = (o: Opinion) => (o.prev_opinion ? `${o.prev_opinion} → ${o.opinion || "-"}` : o.opinion || "-");

/** The stock's reports of the last year on Hankyung Consensus, opened by the user only. */
export function consensusUrl(name: string, today: Date = new Date()): string {
  const day = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const from = new Date(today.getFullYear() - 1, today.getMonth(), today.getDate());
  const query = new URLSearchParams({ skinType: "business", sdate: day(from), edate: day(today), now_page: "1", pagenum: "20", search_text: name });
  return `https://consensus.hankyung.com/analysis/list?${query}`;
}

const escape = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

/** The rows and closes of the last `months` months before the day KIS was asked. */
export function within(view: StockOpinions, months: number): StockOpinions {
  const from = monthsBefore((view.at ?? "").slice(0, 10), months);
  return { ...view, rows: view.rows?.filter((o) => o.date >= from), closes: view.closes?.filter(([d]) => d >= from) };
}

const TURNS = { turn_profit: "흑자전환", turn_loss: "적자전환", loss_continued: "적자지속" };
export const estimateChange = (r: EstimateRow) => (r.turn ? TURNS[r.turn] : pct(r.change));
export const estimateColor = (r: EstimateRow) =>
  (r.turn ? (r.turn === "turn_profit" ? T.PROFIT : T.LOSS) : signColor(r.change));

/** 조 원 from ten 조 of revenue on, else 억 원 (the figures come in 억). */
export function estimateUnit(e: Estimates): { name: string; text: (v: number | null) => string } {
  const largest = Math.max(0, ...[e.annual, e.quarter].flatMap((p) => p?.rows ?? []).flatMap((r) => [r.value, r.base]).map((v) => Math.abs(v ?? 0)));
  const jo = largest >= 100_000;
  return {
    name: jo ? "조 원" : "억 원",
    text: (v) => (v === null ? "-" : (jo ? v / 10_000 : v).toLocaleString("ko-KR", jo ? { minimumFractionDigits: 1, maximumFractionDigits: 1 } : { maximumFractionDigits: 0 })
      .replace("-", "−")),
  };
}

// The shape tells the change as well as the color.
const KINDS: { name: string; symbol: string; color: string; of: (o: Opinion) => boolean }[] = [
  { name: "상향", symbol: "triangle", color: T.PROFIT, of: (o) => (o.change ?? 0) > 0 },
  { name: "유지 · 비교 없음", symbol: "circle", color: T.WARN, of: (o) => !o.change },
  { name: "하향", symbol: "path://M0,0 L100,0 L50,90 Z", color: T.LOSS, of: (o) => (o.change ?? 0) < 0 },
];

/** The closes with every target on its day; targets of before a split are left out (other shares). */
export function targetsOption(view: StockOpinions): EChartsCoreOption {
  const points = (view.rows ?? []).filter((o) => o.target !== null && !o.split);
  const closes = new Map(view.closes ?? []);
  const dates = [...new Set([...closes.keys(), ...points.map((o) => o.date)])].sort();
  const label = { color: T.TEXT_MUTED, fontFamily: T.FONT_FAMILY, fontSize: 11 };
  return {
    backgroundColor: "transparent", animation: false, textStyle: { fontFamily: T.FONT_FAMILY },
    grid: { left: 74, right: 20, top: 32, bottom: 26 },
    legend: { top: 4, left: 74, itemWidth: 12, itemHeight: 10, textStyle: { color: T.TEXT_MUTED, fontSize: 11 } },
    xAxis: {
      type: "category", data: dates, boundaryGap: false, axisLine: { lineStyle: { color: T.LINE } }, axisTick: { show: false },
      axisLabel: { ...label, hideOverlap: true, interval: (i: number, d: string) => i > 0 && dates[i - 1].slice(0, 7) !== d.slice(0, 7),
                   formatter: (d: string) => `${d.slice(2, 4)}.${d.slice(5, 7)}` },
    },
    yAxis: { type: "value", scale: true, axisLabel: { ...label, formatter: (v: number) => won(v) }, splitLine: { lineStyle: { color: T.LINE_GRID } } },
    tooltip: {
      trigger: "axis", axisPointer: { type: "line", lineStyle: { color: T.TEXT_FAINT } },
      backgroundColor: T.BG, borderColor: T.LINE, textStyle: { color: T.TEXT, fontSize: 12 },
      formatter: (p: { dataIndex: number }[]) => {
        const day = dates[p[0]?.dataIndex];
        if (!day) return "";
        return [day, ...(closes.has(day) ? [`종가 ${won(closes.get(day))}`] : []),
                ...points.filter((o) => o.date === day).map((o) => `${o.broker} ${won(o.target)} (${changeText(o)})`)].map(escape).join("<br/>");
      },
    },
    series: [
      { name: "종가", type: "line", data: dates.map((d) => closes.get(d) ?? null), connectNulls: true, showSymbol: false, symbol: "none",
        lineStyle: { color: T.TEXT, width: 2 }, itemStyle: { color: T.TEXT } },
      ...KINDS.map((k) => ({
        name: k.name, type: "scatter", symbol: k.symbol, symbolSize: 9, z: 5,
        itemStyle: { color: k.color, borderColor: T.SURFACE, borderWidth: 1 },
        data: points.filter(k.of).map((o) => [o.date, o.target]),
      })),
    ],
  };
}
