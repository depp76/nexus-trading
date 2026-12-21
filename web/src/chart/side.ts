// The MA chart's side table (docs/ui.md 8.217; the desktop's ui/dialogs/stock_ma_side.py, lost in the web port):
// a KR stock's or index's investor net buying (services/chart.side_data -> data.flows.fetch_investor_trend, newest
// first, shares) or WTI's futures curve. Pure: what the table shows, from the chart reply's `side` rows.
import * as T from "../theme";

export interface SideColumn {
  key: string;
  header: string;
  align: "center" | "right";
  /** Investor groups: drawn one width, signed in PROFIT / LOSS. */
  flow?: boolean;
}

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
      columns: [{ key: "name", header: "종목명", align: "center" }, { key: "code", header: "코드", align: "center" },
                { key: "price", header: "가격", align: "right" }],
      rows: rows.map((r) => [
        { text: `WTI ${String(r.Contract ?? "")}` },
        { text: String(r.Symbol ?? "") },
        { text: `$${num(r.Close).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` },
      ]),
    };
  }
  // 투신 · 사모 only when some row has them (Naver's stock trend has none; the desktop's rule).
  const details = rows.some((r) => num(r.InvestmentTrust) !== 0 || num(r.PrivateEquity) !== 0);
  const groups: [string, string][] = [["Foreigner", "외국인"], ["Institution", "기관"], ["Retail", "개인"]];
  if (details) groups.push(["InvestmentTrust", "투신"], ["PrivateEquity", "사모"]);
  return {
    title: `투자자별 순매수 (최근 ${rows.length}일)`,
    columns: [{ key: "date", header: "날짜", align: "center" }, { key: "close", header: "종가", align: "right" },
              ...groups.map(([key, header]): SideColumn => ({ key, header, align: "right", flow: true }))],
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
