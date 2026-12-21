// The MA chart's side table (docs/ui.md 8.217; the desktop's ui/dialogs/stock_ma_side.py, lost in the web port):
// a KR stock's or index's investor net buying (services/chart.side_data -> data.flows.fetch_investor_trend, newest
// first, shares) or WTI's futures curve. Pure: what the table shows, from the chart reply's `side` rows.
import * as T from "../theme";

export interface SideColumn {
  key: string;
  header: string;
  align: "center" | "right";
  /** Fixed (docs/ui.md 8.220): every stock's table has the same columns at the same widths, so its size never
   *  follows the figures (a 7-digit close, an 8-digit net buy). */
  width: number;
}

/** The columns' widths, from the widest text each can hold in the table font (12 px; measured in Chrome) plus the
 *  cell's 12 px padding and 1 px line: a date "2026.12.18" (58 px), a close "1,849,000" (52), a net buy
 *  "-123,456,789" (70). */
export const SIDE_COL_W = { date: 76, close: 76, flow: 84, wtiName: 104, wtiCode: 104, wtiPrice: 84 } as const;
const KR_INDEX = new Set(["KS11", "KQ11", "^KS11", "^KQ11"]);

export interface SideCell { text: string; color?: string }

export interface SideTable {
  title: string;
  columns: SideColumn[];
  rows: SideCell[][];
}

type SideRow = Record<string, unknown>;

const num = (v: unknown): number => {
  const n = Number(v);
  return Number.isFinite(n) ? n : 0;
};
const grouped = (n: number): string => Math.round(n).toLocaleString("en-US");
/** A stock's close is whole won; an index's (KOSPI, KOSDAQ) has two decimals. */
const closeText = (n: number): string =>
  Number.isInteger(n) ? grouped(n) : n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** Whether the server sends a side table for this chart (services/chart.side_data's rule): known before the chart
 *  loads, so the window opens at its width at once (docs/ui.md 8.219) instead of widening when the data arrives. */
export function expectsSide(ticker: string, market: string): boolean {
  if (market === "KOSPI" || market === "KOSDAQ") return true;
  if (market === "Index" && ["KS11", "KQ11", "^KS11", "^KQ11"].includes(ticker)) return true;
  return ticker === "CL=F";
}

/** null when there is nothing to show (a US stock, an empty reply). */
export function sideTable(ticker: string, rows: SideRow[] | null | undefined): SideTable | null {
  if (!rows?.length) return null;
  if (ticker === "CL=F" && "Contract" in rows[0]) {
    return {
      title: "선물 가격",
      columns: [{ key: "name", header: "종목명", align: "center", width: SIDE_COL_W.wtiName },
                { key: "code", header: "코드", align: "center", width: SIDE_COL_W.wtiCode },
                { key: "price", header: "가격", align: "right", width: SIDE_COL_W.wtiPrice }],
      rows: rows.map((r) => [
        { text: `WTI ${String(r.Contract ?? "")}` },
        { text: String(r.Symbol ?? "") },
        { text: `$${num(r.Close).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` },
      ]),
    };
  }
  // The same three groups for every stock (8.220): 투신 · 사모 came only from KIS, the fallback when Naver gives
  // nothing, and widened that stock's table by two columns. The unit is in the title: shares for a stock, 억원 for
  // KOSPI / KOSDAQ (Naver's index trend).
  const groups: [string, string][] = [["Foreigner", "외국인"], ["Institution", "기관"], ["Retail", "개인"]];
  const unit = KR_INDEX.has(ticker) ? "억원" : "주";
  return {
    title: `투자자별 순매수 (${unit}, 최근 ${rows.length}일)`,
    columns: [{ key: "date", header: "날짜", align: "center", width: SIDE_COL_W.date },
              { key: "close", header: "종가", align: "right", width: SIDE_COL_W.close },
              ...groups.map(([key, header]): SideColumn => ({ key, header, align: "right", width: SIDE_COL_W.flow }))],
    rows: rows.map((r) => [
      { text: String(r.Date ?? "").slice(0, 10) },
      { text: closeText(num(r.Close)) },
      ...groups.map(([key]): SideCell => {
        const v = num(r[key]);
        return { text: grouped(v), color: v > 0 ? T.PROFIT : v < 0 ? T.LOSS : undefined };
      }),
    ]),
  };
}
