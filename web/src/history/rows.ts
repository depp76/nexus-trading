// Trading History's table rules, pure (ported from the desktop's ui/history_table.py, src/portfolio/history_calc.py
// build_monthly_rows, ui/history_tab.py _apply_filter): which rows show, the month summary
// rows and what the Position / Past cells of a lot hold.

export interface Trade {
  id: number | null; orig_key: string | null; kind: "open" | "closed"; held: boolean;
  company: string; market: string; ticker: string;
  buy_date: string; buy_price: number; qty: number; buy_amount: number;
  sell_date: string | null; days_held: number | null; sell_price: number | null; sell_qty: number | null;
  sell_amount: number | null; pl: number | null; pl_pct: number | null;
  curr_days: number | null; curr_price: number | null; curr_pl: number | null; curr_pl_pct: number | null;
  wk1: number | null; wk2: number | null; mth1: number | null;
  split: number | null; recorded_qty: number | null; recorded_price: number | null;
}

export interface MonthSummary {
  month: string; trades: number; buyAmount: number; pl: number;
  /** Wins among the month's closed trades, in percent; null without a closed trade. */
  winRate: number | null;
}

export type TableRow = { type: "trade"; trade: Trade } | { type: "month"; summary: MonthSummary };

/** The stock filter: the ticker itself (`exact`, Total Asset's 종목별 double-click) or a part of
 *  the company name or ticker, case-insensitive. */
export function filterTrades(rows: Trade[], query: string, exact = false): Trade[] {
  const q = query.trim().toLowerCase();
  if (!q) return rows;
  return rows.filter((r) => exact
    ? (r.ticker ?? "").trim().toLowerCase() === q
    : (r.company ?? "").toLowerCase().includes(q) || (r.ticker ?? "").toLowerCase().includes(q));
}

/** The filter line's name (docs/ui.md 8.194): '삼성전자' for the ticker Total Asset asked for, the code when no trade
 *  names it (the code is in the line's tooltip). */
export function stockFilterLabel(rows: Trade[], ticker: string): string {
  const want = ticker.trim().toLowerCase();
  if (!want) return "";
  const hit = rows.find((r) => (r.ticker ?? "").trim().toLowerCase() === want && r.company);
  return hit?.company || ticker;
}

/** A summary row after each buy month's trades (build_monthly_rows): the trade count, the buy
 *  amount, realized + unrealized P/L and the win rate of the closed ones. `rows` are in buy
 *  order, so a month's rows are next to each other. */
export function withMonthRows(rows: Trade[]): TableRow[] {
  const months = new Map<string, Trade[]>();
  for (const r of rows) {
    const month = r.buy_date ? r.buy_date.slice(0, 7) : "Unknown";
    if (!months.has(month)) months.set(month, []);
    months.get(month)!.push(r);
  }
  const out: TableRow[] = [];
  for (const [month, trades] of months) {
    let buyAmount = 0, pl = 0, closed = 0, wins = 0;
    for (const t of trades) {
      out.push({ type: "trade", trade: t });
      buyAmount += t.buy_amount || 0;
      pl += (t.pl || 0) + (t.kind === "open" ? t.curr_pl || 0 : 0);
      if (t.kind === "closed") {
        closed += 1;
        if ((t.pl || 0) > 0) wins += 1;
      }
    }
    out.push({ type: "month", summary: { month, trades: trades.length, buyAmount, pl, winRate: closed ? (wins / closed) * 100 : null } });
  }
  return out;
}

/** A cell's content before formatting: a number, "loading" (an open lot without a quote yet) or
 *  null (a dash). */
export type Value = number | "loading" | null;

export interface PositionCells { days: Value; price: Value; pl: Value; plPct: Value; w1: Value; w2: Value; m1: Value }

/** The Position and Past cells (_fill_position_cells, _fill_past_cells). With `hideStale` a lot
 *  sold more than 30 days ago shows none of them. A lot sold today shows what it would have
 *  made since; any other sold lot only the % since the sale. */
export function positionCells(t: Trade, hideStale: boolean): PositionCells {
  const none: PositionCells = { days: null, price: null, pl: null, plPct: null, w1: null, w2: null, m1: null };
  if (hideStale && t.kind === "closed" && (t.curr_days ?? 0) > 30) return none;
  const past = { w1: t.wk1 || null, w2: t.wk2 || null, m1: t.mth1 || null };
  const days = typeof t.curr_days === "number" ? t.curr_days : null;
  const price = t.curr_price ?? 0;
  if (!(price > 0)) {
    const wait: Value = t.kind === "open" ? "loading" : null;
    return { days, price: wait, pl: wait, plPct: wait, ...past };
  }
  if (t.kind === "open") return { days, price, pl: t.curr_pl ?? 0, plPct: t.curr_pl_pct ?? 0, ...past };
  const sell = t.sell_price ?? 0;
  if (t.curr_days === 0 && sell > 0)
    return { days, price, pl: (price - sell) * (t.sell_qty ?? 0), plPct: ((price - sell) / sell) * 100, ...past };
  return { days, price, pl: null, plPct: t.curr_pl_pct ?? 0, ...past };
}
