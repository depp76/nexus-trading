// The Trading Universe's cell texts and colors, ported from src/ui/universe_table.py and
// src/ui/universe_columns.py (same rules, same numbers).
import type { Row } from "../api";
import { OK, TEXT, WARN, heatmapBg } from "../theme";
import { marketName } from "./markets";

export type Mode = "pct" | "bp" | "abs";
const BP_HEAT_SCALE = 25;

export function modeOf(row: Row): Mode {
  return (row.change_mode as Mode) || "pct";
}

export function isUsd(row: Row): boolean {
  return row.currency === "$" && row.usd_price !== undefined && row.usd_price !== null;
}

/** _price_value_and_text */
export function priceValue(row: Row): number {
  return Number(isUsd(row) ? row.usd_price : row.price) || 0;
}

export function priceText(row: Row): string {
  const v = priceValue(row);
  const mode = modeOf(row);
  if (mode === "bp") return `${v.toFixed(2)}%`;
  if (isUsd(row)) return `$${v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  if (row.is_index || mode === "abs")
    return v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return Math.trunc(v).toLocaleString("en-US");
}

export type Unit = "원" | "$" | "p";

/** What an "abs" row's change is in: the exchange rate's won, WTI's dollars, VIX / VKOSPI's points (docs/ui.md 8.246). */
export function unitOf(row: Row): Unit {
  return row.ticker === "KRW=X" ? "원" : row.ticker === "CL=F" ? "$" : "p";
}

/** _fmt_change; an "abs" change names its unit, or +10.00 reads as 10%. Fewer decimals on the long ones: they fit the column. */
export function changeText(v: number, mode: Mode, unit: Unit = "p"): string {
  const sign = v > 0 ? "+" : v < 0 ? "-" : "+";
  const a = Math.abs(v);
  if (mode === "bp") return `${sign}${a.toFixed(0)}bp`;
  if (mode === "abs") {
    if (unit === "$") return `${sign}$${a.toFixed(2)}`;
    if (unit === "원") return `${sign}${a.toFixed(a < 99.95 ? 1 : 0)}원`;
    return `${sign}${a.toFixed(a < 9.995 ? 2 : 1)}p`;
  }
  return `${sign}${a.toFixed(1)}%`;
}

/** _change_bg */
export function changeBg(v: number, scale: number | null, mode: Mode): string | undefined {
  if (mode === "abs" || scale === null) return undefined;
  return heatmapBg(v, mode === "bp" ? BP_HEAT_SCALE : scale);
}

/** Market cap: whole 억 for KRW rows, $ billions for US rows (docs/ui.md 8.31); null for none. */
export function capEok(row: Row): number | null {
  if (row.is_index) return null;
  const cap = Number(row.market_cap) || 0;
  return cap > 0 ? Math.floor(cap / 100_000_000) : null;
}

/** _usd_market_cap: a US row's cap in USD -- `usd_market_cap`, else (rows cached before
 *  2026-11-18) the KRW cap converted back at the row's own price ratio. */
export function usdMarketCap(row: Row): number {
  if (row.usd_market_cap !== undefined && row.usd_market_cap !== null) return Number(row.usd_market_cap) || 0;
  const price = Number(row.price) || 0;
  const usdPrice = Number(row.usd_price) || 0;
  return price > 0 && usdPrice > 0 ? ((Number(row.market_cap) || 0) * usdPrice) / price : 0;
}

export function capText(row: Row): string {
  const eok = capEok(row);
  if (eok === null) return "-";
  if (isUsd(row)) {
    const usd = usdMarketCap(row);
    if (usd > 0) return `$${(usd / 1e9).toLocaleString("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 1 })}B`;
  }
  return eok.toLocaleString("en-US");
}

/** _fmt_pbr */
export function pbrText(v: number): string {
  const a = Math.abs(v);
  return a < 10 ? v.toFixed(2) : a < 100 ? v.toFixed(1) : v.toFixed(0);
}

const RATIO_FIELDS = ["trailing_per", "forward_per", "trailing_pbr", "forward_pbr"];
const monthDay = (day?: string | null) => (day ? `, ${Number(day.slice(5, 7))}/${Number(day.slice(8, 10))} 조회` : "");

/** What an index row's PER / PBR cell stands on (docs/ui.md 8.245); undefined for a stock and an index that has none. */
export function ratioTip(row: Row | undefined, field: string): string | undefined {
  if (!row?.is_index || !RATIO_FIELDS.includes(field)) return undefined;
  const basis = field.endsWith("per") ? row.per_basis : row.pbr_basis;
  if (!basis) return undefined;
  const shown = typeof row[field] === "number";
  if (basis.source === "yahoo") {
    if (field === "forward_pbr") return "미국은 추정 BPS를 주는 곳이 없습니다";
    if (field === "forward_per") {
      if (row.ticker === "^IXIC") return "Yahoo에 나스닥 종합의 예상 PER이 없습니다";
      return shown ? `구성 종목 ${basis.fn}개의 다음 회계연도 예상 이익 기준 (Yahoo${monthDay(basis.f_day)})\n개별 종목의 fPER은 올해 예상 이익 기준입니다` : undefined;
    }
    return shown ? `${basis.etf} ETF 보유 종목 기준 (Yahoo${monthDay(basis.etf_day)})` : undefined;
  }
  if (!shown) return undefined;
  return field.startsWith("forward") ? `컨센서스가 있는 Universe 종목 ${basis.fn}개 합산, 올해 예상 기준 (네이버)`
    : `Universe 종목 ${basis.n}개 합산${field === "trailing_per" ? ", 적자 기업 포함" : ""} (네이버)`;
}

/** tPER color: green below 12x, warning above 60x or negative (stocks only). */
export function perColor(v: number): string {
  return v < 0 || v > 60 ? WARN : v < 12 ? OK : TEXT;
}

/** tPBR color: green below 1x, warning above 5x or negative. */
export function pbrColor(v: number): string {
  return v < 0 || v > 5 ? WARN : v < 1 ? OK : TEXT;
}

/** _fmt_range_end */
export function rangeEndText(v: number, row: Row): string {
  const inWon = modeOf(row) === "pct" && !row.is_index && row.currency !== "$";
  const digits = inWon || v >= 1000 ? 0 : v >= 100 ? 1 : 2;
  return v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function marketLabel(market: string | undefined): string {
  return market === "Index" ? "지수" : marketName(market);
}

/** What the search box matches on the identity column: the name and the code. The cell's value
 *  is the name alone (it sorts by it), so "005930" found no row (code review/codex.md 2026-12-17). */
export function identitySearchText(row: Row): string {
  return [row.name, row.ticker].filter(Boolean).join(" ");
}
