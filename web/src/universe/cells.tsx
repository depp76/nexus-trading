// The Universe's drawn cells, ported from src/ui/delegates.py: the identity cell (status marker,
// name + faint "ticker · market", the fixed-size status button), the 52W Range / ATR% bars and
// the Trend polyline.
import type { PointerEvent } from "react";
import type { CustomCellRendererProps } from "ag-grid-react";
import type { Row } from "../api";
import { FLAT, LOSS, PROFIT, TEXT, TEXT_FAINT, WARN } from "../theme";
import { marketLabel, modeOf, priceValue, rangeEndText } from "./format";
import { markerColor, statusLook, statusOf, type Highlights } from "./status";
import { nameTip, type NameTip } from "./NameTip";
import type { StrongMap } from "./strength";

/** What the identity cells read through the grid's context: the rows' status and the button's action. */
export interface IdentityContext {
  highlights: Highlights; onCycle: (ticker: string) => void;
  /** The 주간 강세 stocks (docs/ui.md 8.225): their tag stands where the market is, which the box then names. */
  strong?: StrongMap;
  /** The ⋯ button shown on the hovered row (docs/ui.md 8.191): the right-click menu at the button. */
  onMore?: (row: Row, x: number, y: number) => void;
  /** The box over the name (docs/ui.md 8.234); null puts it away. */
  onTip?: (tip: NameTip | null, cell?: DOMRect) => void;
}

/** IdentityDelegate: a 3 px status marker, the name with its meta, and the 56 x 18 status button
 *  at the right that cycles the row's status (docs/ui.md 1.7, 2.2). */
export function IdentityCell({ data, context }: CustomCellRendererProps<Row, unknown, IdentityContext>) {
  if (!data) return null;
  const strong = context?.strong?.get(data.ticker);
  const signal = data.signal_tag as string | undefined;    // a pinned 전략 신호 run's tag goes first
  const showTip = (e: PointerEvent<HTMLElement>) => {
    if (e.pointerType === "touch") return;          // a tap would leave the box standing; the long-press menu is there
    const name = e.currentTarget.querySelector(".identity-name");
    const tip = nameTip(data, strong, !!name && name.scrollWidth > name.clientWidth);
    context?.onTip?.(tip, e.currentTarget.getBoundingClientRect());
  };
  const status = statusOf(context?.highlights, data.ticker);
  const look = statusLook(status);
  return (
    <span className="identity">
      <span className="status-marker" style={{ background: markerColor(status) }} />
      <span className="identity-text" onPointerEnter={showTip} onPointerMove={showTip}
            onPointerLeave={() => context?.onTip?.(null)}>
        <span className="identity-name">{data.name || data.ticker}</span>
        <span className="identity-meta">
          {signal || <>{data.ticker} · {strong ? <span className="identity-weekly" style={{ color: PROFIT }}>{strong.tag}</span> : marketLabel(data.market)}</>}
        </span>
      </span>
      {context?.onMore && (
        // The row menu without a right click (8.191): drawn over the name's end on the hovered / focused row only,
        // so no column is added and the name keeps its width otherwise.
        <button type="button" className="more-btn" title="메뉴 (우클릭 · 길게 누르기와 같음)" aria-label={`${data.name || data.ticker} 메뉴`}
                onMouseDown={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}
                onClick={(e) => {
                  e.stopPropagation();
                  const r = e.currentTarget.getBoundingClientRect();
                  context.onMore?.(data, r.left, r.bottom);
                }}>⋯</button>
      )}
      <button
        type="button"
        className="status-btn"
        title="상태: 없음 → 보유 → 관심"
        aria-label={`${data.name || data.ticker} 상태 ${look.label || "없음"}`}
        style={{ color: look.fg, borderColor: look.border, background: look.fill ?? "transparent" }}
        onClick={(e) => { e.stopPropagation(); context?.onCycle(data.ticker); }}
        onDoubleClick={(e) => e.stopPropagation()}
      >
        {look.label}
      </button>
    </span>
  );
}

export interface BarData { low: string; high: string; pos: number; posLabel: string; color: string }

function Bar({ bar }: { bar: BarData }) {
  const pos = Math.max(0, Math.min(1, bar.pos));
  return (
    <span className="bar">
      <span className="bar-track">
        <span className="bar-marker" style={{ left: `${pos * 100}%`, background: bar.color }} />
      </span>
      <span className="bar-labels">
        <span>{bar.low}</span>
        <span style={{ color: bar.color }}>{bar.posLabel}</span>
        <span>{bar.high}</span>
      </span>
    </span>
  );
}

/** RangeBarDelegate's data for the 52W Range (universe_table._set_range_cell); null without a range. */
export function rangeBar(row: Row): BarData | null {
  const ch = row.changes || {};
  const low = Number(ch["52w_low"]) || 0;
  const high = Number(ch["52w_high"]) || 0;
  if (!(high > low && low > 0)) return null;
  const pos = Math.max(0, Math.min(1, (priceValue(row) - low) / (high - low)));
  const color = pos > 0.8 ? PROFIT : pos < 0.25 ? LOSS : FLAT;
  return { low: rangeEndText(low, row), high: rangeEndText(high, row), pos, posLabel: `${(pos * 100).toFixed(0)}%`, color };
}

type Atr = { rank: number; low: number | null; high: number | null; pct: number; n?: number; date?: string };

/** "12.3%", "-" for a bound the server did not have. */
function boundText(v: number | null | undefined): string {
  return typeof v === "number" && Number.isFinite(v) ? `${v.toFixed(1)}%` : "-";
}

/** The ATR% rank bar (universe_table._set_atr_cell); `period` 14 or 20. */
export function atrBar(row: Row, period: number): BarData | null {
  if (row.is_index) return null;
  const key = period === 20 ? "atr" : `atr${period}`;
  const atr = (row.changes || {})[key] as Atr | undefined;
  if (!atr || !Number.isFinite(Number(atr.rank))) return null;
  const rank = Math.max(0, Math.min(1, Number(atr.rank)));
  const color = rank >= 0.8 ? WARN : rank <= 0.2 ? TEXT_FAINT : TEXT;
  return { low: boundText(atr.low), high: boundText(atr.high), pos: rank, posLabel: `${(rank * 100).toFixed(0)}%`, color };
}

export function BarCell({ value }: CustomCellRendererProps<Row, BarData | null>) {
  return value ? <Bar bar={value} /> : null;
}

/** universe_table.trend_path: the price 6M / 3M / 1M / 2W / 1W ago and now, from the readings. */
export function trendPath(row: Row): { points: (number | null)[]; color: string } {
  const ch = row.changes || {};
  const readings = ["1w", "2w", "1m", "3m", "6m"].map((k) => (ch[k] === undefined || ch[k] === null ? null : Number(ch[k])));
  const mode = modeOf(row);
  const back = (r: number | null) => (r === null ? null : mode !== "pct" ? -r : r > -100 ? 1 / (1 + r / 100) : null);
  const past = [...readings].reverse().map(back);
  const now = mode === "pct" ? 1 : 0;
  const known = readings.filter((r): r is number => r !== null);
  return {
    points: [...past, past.some((p) => p !== null) ? now : null],
    color: known.length && known[known.length - 1] >= 0 ? PROFIT : LOSS,
  };
}

export function TrendCell({ data }: CustomCellRendererProps<Row>) {
  if (!data) return null;
  const { points, color } = trendPath(data);
  const pts = points.map((v, i) => [i, v] as const).filter((p): p is readonly [number, number] => p[1] !== null);
  if (pts.length < 2) return null;
  const W = 64, H = 18, n = points.length;
  const values = pts.map((p) => p[1]);
  const lo = Math.min(...values), hi = Math.max(...values), span = hi - lo;
  const d = pts
    .map(([i, v], k) => `${k ? "L" : "M"}${((W * i) / (n - 1)).toFixed(1)},${(H - (span ? (v - lo) / span : 0.5) * H).toFixed(1)}`)
    .join(" ");
  return (
    <svg className="trend" viewBox={`-1 -1 ${W + 2} ${H + 2}`} preserveAspectRatio="none">
      {/* TrendDelegate's 1.4 cosmetic pen is 2 device pixels on the 175% display; 1.4 CSS px drew 3-4. */}
      <path d={d} fill="none" stroke={color} strokeWidth={1.1} vectorEffect="non-scaling-stroke" />
    </svg>
  );
}
