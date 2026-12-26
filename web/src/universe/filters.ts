// The Trading Universe's row filters, ported from src/ui/universe_views.py (docs/ui.md 2.6, 8.9, 8.95):
// the status filter (the 종목 menu: 전체 / 보유 / 관심 / 주간 강세, docs/ui.md 8.189, 8.225) and the 전략 신호 panel's range
// conditions. A row's value for a condition is what its cell shows (StockTable.row_values);
// a row with no value never passes a condition on that column. Pure functions, tested in
// filters.test.ts.
import type { Bounds, Ranges, Row } from "../api";
import { atrBar, rangeBar } from "./cells";
import { capEok, modeOf } from "./format";
import { statusOf, type Highlights } from "./status";
import { STRONG, type StrongMap } from "./strength";

export interface RangeField {
  key: string;
  label: string;
  unit: string;
  scale: number;              // typed value * scale = the cell's value
  pctOnly: boolean;           // change columns: rows not in % (yields, levels) never match
  choices?: [number, string][];   // a pattern: "this level or stronger", stored [value, null]
}

/** universe_views.RANGE_FIELDS, in table order. */
export const RANGE_FIELDS: RangeField[] = [
  { key: "chg", label: "등락", unit: "%", scale: 1, pctOnly: true },
  { key: "w1", label: "1주", unit: "%", scale: 1, pctOnly: true },
  { key: "w2", label: "2주", unit: "%", scale: 1, pctOnly: true },
  { key: "m1", label: "1개월", unit: "%", scale: 1, pctOnly: true },
  { key: "m3", label: "3개월", unit: "%", scale: 1, pctOnly: true },
  { key: "m6", label: "6개월", unit: "%", scale: 1, pctOnly: true },
  { key: "range52w", label: "52주 위치", unit: "범위 대비 %", scale: 0.01, pctOnly: false },
  { key: "ma20div", label: "MA20 Div", unit: "가격 / MA x100", scale: 1, pctOnly: false },
  { key: "ma60div", label: "MA60 Div", unit: "가격 / MA x100", scale: 1, pctOnly: false },
  { key: "beta", label: "Beta", unit: "지수 대비", scale: 1, pctOnly: false },
  { key: "atr", label: "ATR% 순위", unit: "1년 중 %", scale: 0.01, pctOnly: false },
  { key: "cap", label: "시총", unit: "억원", scale: 1, pctOnly: false },
  { key: "tper", label: "tPER", unit: "x", scale: 1, pctOnly: false },
  { key: "fper", label: "fPER", unit: "x", scale: 1, pctOnly: false },
  { key: "tpbr", label: "tPBR", unit: "x", scale: 1, pctOnly: false },
  { key: "fpbr", label: "fPBR", unit: "x", scale: 1, pctOnly: false },
  { key: "reversal", label: "리버모어 반전", unit: "", scale: 1, pctOnly: true,
    choices: [[1, "반전 패턴"], [2, "전일 저가 이탈까지"]] },
];
const FIELD = new Map(RANGE_FIELDS.map((f) => [f.key, f]));

/** The 종목 menu's choices (docs/ui.md 8.189): what is kept ("" all, "On" 보유, "Tg" 관심, STRONG the computed 주간 강세,
 *  8.225), its label, and the button's word when shorter (`종목: 강세 ▾`: every toolbar button is as wide as the
 *  widest label, 8.17). */
export const STATUS_FILTERS: [string, string, string?][] =
  [["", "전체"], ["On", "보유"], ["Tg", "관심"], [STRONG, "주간 강세", "강세"]];

function num(v: unknown): number | null {
  return v === null || v === undefined || v === "" || Number.isNaN(Number(v)) ? null : Number(v);
}

/** _reversal_code: the one-day reversal level, or null (index rows, rows not in %). */
export function reversalCode(row: Row): number | null {
  if (row.is_index || modeOf(row) !== "pct") return null;
  const found = (row.changes || {}).reversal as { code?: number } | undefined;
  return found && typeof found === "object" && found.code ? Number(found.code) : null;
}

const CHANGE_KEYS: Record<string, string> = { chg: "1d", w1: "1w", w2: "2w", m1: "1m", m3: "3m", m6: "6m" };

/** The cell value a condition on `key` reads (StockTable.row_values); null for a "-" cell. */
export function rowValue(row: Row, key: string, atrPeriod: number): number | null {
  const ch = row.changes || {};
  switch (key) {
    case "cap": return capEok(row);
    case "tper": return num(row.trailing_per);
    case "fper": return num(row.forward_per);
    case "tpbr": return num(row.trailing_pbr);
    case "fpbr": return num(row.forward_pbr);
    case "beta": return row.is_index ? null : num(row.beta);
    case "atr": return atrBar(row, atrPeriod)?.pos ?? null;
    case "range52w": return rangeBar(row)?.pos ?? null;
    case "ma20div": case "ma60div": {
      const v = num(ch[key === "ma20div" ? "ma20_div" : "ma60_div"]);
      return v === null || v === 0 ? null : v;
    }
    case "reversal": return reversalCode(row);
    default: return key in CHANGE_KEYS ? num(ch[CHANGE_KEYS[key]]) : null;
  }
}

/** _stored: a typed bound in the cell's units (70 / 100, not 70 * 0.01). */
function stored(typed: number, scale: number): number {
  return scale >= 1 ? typed * scale : typed / (1 / scale);
}

/** Does `row` meet every condition of `ranges`? */
export function meetsRanges(row: Row, ranges: Ranges, atrPeriod: number): boolean {
  for (const [key, bounds] of Object.entries(ranges)) {
    const field = FIELD.get(key);
    if (!field || !bounds) continue;
    const [lo, hi] = bounds;
    if (lo === null && hi === null) continue;
    if (field.pctOnly && modeOf(row) !== "pct") return false;
    const v = rowValue(row, key, atrPeriod);
    if (v === null) return false;
    if (lo !== null && v < stored(lo, field.scale)) return false;
    if (hi !== null && v > stored(hi, field.scale)) return false;
  }
  return true;
}

/** universe_views.matches without the market and search parts (rowsForMarkets and the grid do those). */
export function rowPasses(row: Row, status: string, highlights: Highlights, ranges: Ranges, atrPeriod: number,
                          strong?: StrongMap): boolean {
  if (status === STRONG) {
    if (!strong?.has(row.ticker)) return false;
  } else if (status && statusOf(highlights, row.ticker) !== status) return false;
  return meetsRanges(row, ranges, atrPeriod);
}

/** {key: the rows that condition alone would show} (UniverseTab._signal_counts). */
export function conditionCounts(rows: readonly Row[], conditions: Ranges, atrPeriod: number): Record<string, number> {
  const out: Record<string, number> = {};
  for (const [key, bounds] of Object.entries(conditions)) {
    out[key] = rows.filter((r) => meetsRanges(r, { [key]: bounds }, atrPeriod)).length;
  }
  return out;
}

function g(v: number): string {
  return String(Number(v.toPrecision(6)));
}

/** describe_ranges: 'tPER 0–12 · 52주 위치 ≥ 90'. */
export function describeRanges(ranges: Ranges): string {
  const parts: string[] = [];
  for (const f of RANGE_FIELDS) {
    const b = ranges[f.key];
    if (!b) continue;
    const [lo, hi] = b;
    if (f.choices) {
      const label = f.choices.find(([v]) => lo !== null && v === lo)?.[1];
      parts.push(label ? `${f.label} · ${label}` : f.label);
    } else if (lo !== null && hi !== null) parts.push(`${f.label} ${g(lo)}–${g(hi)}`);
    else if (lo !== null) parts.push(`${f.label} ≥ ${g(lo)}`);
    else if (hi !== null) parts.push(`${f.label} ≤ ${g(hi)}`);
  }
  return parts.join(" · ");
}

/** The conditions dialog's text field -> bound: null for blank, NaN for what is no number. */
export function parseBound(text: string): number | null {
  const t = text.replace(/,/g, "").trim();
  if (!t) return null;
  const v = Number(t);
  return Number.isFinite(v) ? v : NaN;
}

/** A saved bound as field text that parseBound reads back unchanged (format_bound). */
export function formatBound(v: number | null): string {
  if (v === null) return "";
  return Number.isInteger(v) ? v.toLocaleString("en-US") : v.toLocaleString("en-US", { maximumFractionDigits: 20 });
}

/** Filled rows of the dialog -> conditions: min <= max (swapped), rows with no bound dropped. */
export function cleanBounds(raw: Record<string, Bounds>): Ranges {
  const out: Ranges = {};
  for (const [k, [lo0, hi0]] of Object.entries(raw)) {
    let lo = lo0, hi = hi0;
    if (lo !== null && hi !== null && lo > hi) [lo, hi] = [hi, lo];
    if (lo !== null || hi !== null) out[k] = [lo, hi];
  }
  return out;
}
