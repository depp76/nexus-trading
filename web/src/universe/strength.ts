// 주간 강세 (docs/ui.md 8.225): the 종목 menu's computed choice. The server finds the stocks among a market's weekly
// risers in at least two of the last four finished weeks and among its fallers in none (services/weekly_movers.py
// weekly_strength); here the price must also stand above its 60-day average, by the figure the table shows. Nothing
// is saved, and it is apart from 보유 / 관심: a stock can be both. A list to look through, not a buy signal. Pure
// functions, tested in strength.test.ts.
import type { Row, WeeklyStrength } from "../api";
import { signed } from "../numbers";
import { MARKETS } from "./markets";

/** The status filter's key for 주간 강세 (filters.ts STATUS_FILTERS); never a saved status. */
export const STRONG = "Wk";

/** `market`: the label of the market the weeks are ranked in; `hits`: a week, its rank and its change, as shown. */
export interface Strong { tag: string; count: number; weeks: number; market: string; hits: { week: string; rank: number; ret: string }[] }
export type StrongMap = ReadonlyMap<string, Strong>;

const md = (d: string) => `${d.slice(5, 7)}.${d.slice(8, 10)}`;

/** ticker -> its tag ("주간 3/4") and weeks, for the rows that meet the whole rule in a market of `markets`. A
 *  name in two markets takes the one it came up in more often (the first in display order on a tie). */
export function strongRows(rows: readonly Row[], got: WeeklyStrength | null, markets: readonly string[]): Map<string, Strong> {
  const out = new Map<string, Strong>();
  if (!got) return out;
  const above = new Set(rows.filter((r) => !r.is_index && Number(r.changes?.ma60_div) > 100).map((r) => r.ticker));
  const best = new Map<string, number>();
  for (const [key, label] of MARKETS) {
    if (!markets.includes(key)) continue;
    for (const s of got.markets[key]?.stocks ?? []) {
      if (!above.has(s.ticker) || s.count <= (best.get(s.ticker) ?? 0)) continue;
      best.set(s.ticker, s.count);
      out.set(s.ticker, {
        tag: `주간 ${s.count}/${got.weeks}`,
        count: s.count, weeks: got.weeks,
        market: label,
        hits: s.hits.map((h) => ({ week: `${md(h.start)}~${md(h.end)}`, rank: h.rank, ret: `${signed(h.ret, 1)}%` })),
      });
    }
  }
  return out;
}

/** "주간 강세 기준: 11.23~12.18 (끝난 4주)"; by market where the weeks differ (a KR week ends on Saturday, a US one on
 *  Sunday). Says that a new week has been taken in (docs/ui.md 8.236). */
export function strengthPeriod(got: WeeklyStrength, markets: readonly string[]): string {
  const by = new Map<string, string[]>();
  for (const [key, label] of MARKETS) {
    const m = markets.includes(key) ? got.markets[key] : undefined;
    if (!m) continue;
    const span = `${md(m.from)}~${md(m.to)}`;
    by.set(span, [...(by.get(span) ?? []), label]);
  }
  if (!by.size) return "";
  const text = by.size === 1 ? [...by.keys()][0] : [...by].map(([span, names]) => `${names.join(" · ")} ${span}`).join(", ");
  return `주간 강세 기준: ${text} (끝난 ${got.weeks}주)`;
}

/** When the list is asked for again: the shown stocks change, or an hour has passed on the rows' clock (a new
 *  day ends a week; bars that could not be read come later) -- not at every minute's quotes. */
export function strengthKey(rows: readonly Row[], markets: readonly string[], updatedAt: string | null): string {
  const stocks = rows.filter((r) => !r.is_index).map((r) => r.ticker).sort().join(" ");
  return `${markets.join(",")}|${(updatedAt ?? "").slice(0, 13)}|${stocks}`;
}
