// The chart window's pages (MaChart.tsx), apart from it so a caller does not load ECharts to name one.
import type { Row } from "../api";

export type ChartPage = "chart" | "info" | "news" | "reports" | "check";

/** The pages beside the chart (기업 정보, 뉴스, 리포트, 전략 점검) are a KOSPI / KOSDAQ stock's. */
export function hasStockPages(row: Row): boolean {
  return !row.is_index && (row.market === "KOSPI" || row.market === "KOSDAQ");
}
