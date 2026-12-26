// The Trading Universe's market toggles (docs/ui.md 2.1): KOSPI / KOSDAQ / 미국,
// any combination, at least one on. The server keeps the choice (custom_settings.json `markets`)
// and loads a market switched on; the page hides a market switched off at once, before the
// server's new rows arrive. Pure functions, tested in markets.test.ts.
import type { Row } from "../api";
import { menuLabel, type MenuItem } from "../ui/menu";

/** Market key -> label, in display order (ui/universe_views.py MARKETS). */
export const MARKETS: readonly (readonly [string, string])[] = [
  ["KOSPI", "KOSPI"], ["KOSDAQ", "KOSDAQ"], ["US", "미국"],
];

/** The parts of the US market, chosen in its menu: key ("" for all) -> label (docs/ui.md 8.242). */
export const US_INDICES: readonly (readonly [string, string])[] = [
  ["", "전체"], ["S&P500", "S&P 500"], ["NASDAQ 100", "NASDAQ 100"],
];

/** The 미국 menu's key that switches the market off. */
export const US_OFF = "off";

/** The one 미국 control (docs/ui.md 8.244): its label and its choices, off or the part that is shown. */
export function usMenu(on: boolean, usIndex: string): { label: string; items: MenuItem[] } {
  const current = on ? usIndex : US_OFF;
  const choices = [[US_OFF, "끄기"] as const, ...US_INDICES];
  return {
    label: menuLabel(on ? `미국: ${US_INDICES.find(([k]) => k === usIndex)?.[1] ?? "전체"}` : "미국"),
    items: choices.map(([key, label]) => ({ key, label, checked: key === current })),
  };
}

/** A market key as the page writes it. */
export function marketName(key: string | undefined): string {
  return MARKETS.find(([k]) => k === key)?.[1] ?? key ?? "";
}

/** A US stock that is there only because the user added it: the market's own rows name their indices. */
const isAddedUs = (r: Row) => r.market === "US" && !r.indices?.length;

/** `markets` with `market` switched on or off, in display order; unchanged when it would leave none. */
export function toggleMarket(markets: readonly string[], market: string): string[] {
  const on = new Set(markets);
  if (on.has(market)) on.delete(market);
  else on.add(market);
  const next = MARKETS.map(([key]) => key).filter((key) => on.has(key));
  return next.length ? next : [...markets];
}

const TOGGLED = new Set(MARKETS.map(([key]) => key));

/** The rows to show for `markets`: the index rows, the rows of a market that is on (of the
 *  US market only `usIndex`'s, "" for all), a US stock the user added and one of a market
 *  without a toggle (NASDAQ / NYSE), both shown always. */
export function rowsForMarkets(rows: readonly Row[], markets: readonly string[], usIndex = ""): Row[] {
  const on = new Set(markets);
  return rows.filter((r) => {
    if (r.is_index || !TOGGLED.has(r.market ?? "") || isAddedUs(r)) return true;
    return on.has(r.market ?? "") && (r.market !== "US" || !usIndex || !!r.indices?.includes(usIndex));
  });
}

/** The markets switched on that have no row yet: the server is loading them -- but not one
 *  whose load failed (`failed`, the retry status' failed parts): it waits for the retry. */
export function loadingMarkets(rows: readonly Row[], markets: readonly string[], failed: readonly string[] = []): string[] {
  const present = new Set(rows.filter((r) => !r.is_index && !isAddedUs(r)).map((r) => r.market));
  return markets.filter((m) => !present.has(m) && !failed.includes(m));
}
