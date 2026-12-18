// The ATR% chart window (ported from the desktop's ui/dialogs/atr_chart.py, docs/ui.md 8.177): a double-click on a
// stock's ATR% cell shows the last year of ATR(n) / close x100 as a line, the year's 80% rank
// level (where the cell turns WARN) and the latest value; the tooltip names the session's date,
// ATR(n)%, close and ATR(n). Loaded with ECharts the first time one opens.
import { useEffect, useMemo, useState } from "react";
import type * as echarts from "echarts";
import { api, errorText, LoginRequired, type AtrHistory, type Row } from "../api";
import * as T from "../theme";
import EChart from "../ui/EChart";
import Modal from "../ui/Modal";

/** atr_chart.rank_level: the lowest figure whose rank (figures below it over n - 1) is >= `rank`. */
export function rankLevel(pct: readonly number[], rank = 0.8): number | null {
  const n = pct.length;
  if (n < 2) return null;
  const ordered = [...pct].sort((a, b) => a - b);
  for (let i = 1; i < n; i++) {
    if (ordered[i] !== ordered[i - 1] && i / (n - 1) >= rank) return ordered[i];
  }
  return null;
}

/** "12.34%", "-" for no figure (a gap the server sent as null). */
function pctText(v: number | null | undefined): string {
  return typeof v === "number" && Number.isFinite(v) ? `${v.toFixed(2)}%` : "-";
}

function money(v: number | null | undefined, us: boolean): string {
  if (typeof v !== "number" || !Number.isFinite(v)) return "-";
  return us ? `$${v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
    : Math.round(v).toLocaleString("en-US");
}

function option(d: AtrHistory): echarts.EChartsCoreOption {
  const p = d.period;
  const dates = d.dates.map((x) => String(x).slice(0, 10));
  const level = rankLevel(d.pct.filter((v): v is number => typeof v === "number" && Number.isFinite(v)));
  const label = { color: T.TEXT_MUTED, fontFamily: T.FONT_FAMILY, fontSize: 11 };
  const last = d.pct.length - 1;
  return {
    backgroundColor: "transparent",
    textStyle: { fontFamily: T.FONT_FAMILY },
    grid: { left: 56, right: 60, top: 24, bottom: 32 },
    tooltip: {
      trigger: "axis", backgroundColor: T.SURFACE, borderColor: T.TEXT_FAINT, textStyle: { color: T.TEXT, fontSize: 12 },
      formatter: (params: { dataIndex: number }[]) => {
        const i = params[0]?.dataIndex ?? 0;
        return [dates[i] ?? "", `ATR(${p})%  ${pctText(d.pct[i])}`, `주가  ${money(d.close[i], d.us)}`,
                `ATR(${p})  ${money(d.atr[i], d.us)}`].join("<br/>");
      },
    },
    xAxis: {
      type: "category", data: dates, boundaryGap: false, axisLine: { lineStyle: { color: T.LINE } },
      axisLabel: { ...label, formatter: (v: string) => `${v.slice(2, 4)}.${v.slice(5, 7)}`,
                   interval: (i: number) => i === 0 || dates[i].slice(5, 7) !== dates[i - 1].slice(5, 7) },
    },
    yAxis: {
      type: "value", scale: true, splitLine: { lineStyle: { color: T.LINE_GRID } },
      axisLabel: { ...label, formatter: (v: number) => `${v.toFixed(1)}%` },
    },
    series: [{
      type: "line", data: d.pct, showSymbol: false, lineStyle: { color: T.ACCENT, width: 1.4 }, itemStyle: { color: T.ACCENT },
      markLine: level === null ? undefined : {
        silent: true, symbol: "none", lineStyle: { color: T.WARN, type: "dashed", width: 0.9 },
        label: { formatter: `80% 분위 ${level.toFixed(2)}%`, color: T.WARN, position: "insideStartTop", fontSize: 11 },
        data: [{ yAxis: level }],
      },
      // The latest figure, when there is one.
      markPoint: last < 0 || typeof d.pct[last] !== "number" ? undefined : {
        symbol: "circle", symbolSize: 7, itemStyle: { color: T.ACCENT },
        label: { show: true, position: "right", color: T.TEXT, fontSize: 11, formatter: pctText(d.pct[last]) },
        data: [{ coord: [dates[last], d.pct[last]] }],
      },
    }],
  };
}

export default function AtrChart({ row, period, onClose, onLoginRequired }: {
  row: Row; period: number; onClose: () => void; onLoginRequired: () => void;
}) {
  const [data, setData] = useState<AtrHistory | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    setData(null);
    setError("");
    api.atrChart(row.ticker, period).then(
      (got) => {
        if (!live) return;
        if (got.data?.pct?.length) setData(got.data); else setError(got.error || "데이터 없음");
      },
      (e) => {
        if (!live) return;
        if (e instanceof LoginRequired) { onLoginRequired(); return; }
        setError(errorText(e));
      });
    return () => { live = false; };
  }, [row.ticker, period, onLoginRequired]);
  const opt = useMemo(() => (data ? option(data) : null), [data]);
  const rank = data?.rank;
  let caption = "";
  if (data && rank) {
    caption = `ATR(${data.period}) / 종가 · ${rank.date} 기준 최근 ${rank.n}거래일 중 ${(rank.rank * 100).toFixed(0)}% 위치`;
    if (data.table_date && data.table_date !== rank.date) caption += ` · 표는 ${data.table_date} 기준`;
  }
  return (
    <Modal title={`ATR%(${period}) — ${row.name || row.ticker} (${row.ticker})`} className="atr-dialog" onClose={onClose}
           footer={<button onClick={onClose}>닫기</button>}>
      {caption && <div className="muted">{caption}</div>}
      {opt ? <EChart option={opt} className="atr-chart" />
        : <div className="center">{error || `ATR%(${period}) 불러오는 중`}</div>}
    </Modal>
  );
}
