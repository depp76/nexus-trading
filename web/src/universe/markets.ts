// The Trading Universe's market toggles (docs/ui.md 2.1): KOSPI / KOSDAQ / NASDAQ 100 / S&P 500,
// any combination, at least one on. The server keeps the choice (custom_settings.json `markets`)
// and loads a market switched on; the page hides a market switched off at once, before the
// server's new rows arrive. Pure functions, tested in markets.test.ts.
import type { Row } from "../api";

/** Market key -> label, in display order (ui/universe_views.py MARKETS). */
export const MARKETS: readonly (readonly [string, string])[] = [
  ["KOSPI", "KOSPI"], ["KOSDAQ", "KOSDAQ"], ["NASDAQ 100", "NASDAQ 100"], ["S&P500", "S&P 500"],
];

/** `markets` with `market` switched on or off, in display order; unchanged when it would leave none. */
export function toggleMarket(markets: readonly string[], market: string): string[] {
  const on = new Set(markets);
  if (on.has(market)) on.delete(market);
  else on.add(market);
  const next = MARKETS.map(([key]) => key).filter((key) => on.has(key));
  return next.length ? next : [...markets];
}

const TOGGLED = new Set(MARKETS.map(([key]) => key));

/** The rows to show for `markets`: the index rows, the rows of a market that is on (its own
 *  or, for a name in two markets, the other one in `also_in`), and a name added from a market
 *  without a toggle (NASDAQ / NYSE: universe_views.matches shows those always). */
export function rowsForMarkets(rows: readonly Row[], markets: readonly string[]): Row[] {
  const on = new Set(markets);
  return rows.filter((r) => r.is_index || on.has(r.market ?? "") || !TOGGLED.has(r.market ?? "")
    || (r.also_in ?? []).some((m) => on.has(m)));
}

/** The markets switched on that have no row yet: the server is loading them -- but not one
 *  whose load failed (`failed`, the retry status' failed parts): it waits for the retry. */
export function loadingMarkets(rows: readonly Row[], markets: readonly string[], failed: readonly string[] = []): string[] {
  const present = new Set(rows.filter((r) => !r.is_index).map((r) => r.market));
  return markets.filter((m) => !present.has(m) && !failed.includes(m));
}
