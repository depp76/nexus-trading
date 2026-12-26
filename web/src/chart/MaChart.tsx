// The MA chart window (ported from the desktop's ui/dialogs/stock_ma*.py StockMaDialog): the price
// panel (close; MA20 / MA60 / MA200, the breakout channel and the market index by toggle), volume,
// divergence (MA20 / MA60 Div around 100) and RSI(14) in fixed slots (price 3 : 1 : 1 : 1), the
// held buys' stars, the period buttons (1Y on open), a shared crosshair and wheel / drag zoom.
// Opens on close + divergence, as the desktop did. Switching a line on or off keeps the zoom; a
// period button sets it.
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import * as echarts from "echarts";
import { api, errorText, LoginRequired, type Notice, type Row, type StockChart } from "../api";
import * as T from "../theme";
import { hasStockPages, type ChartPage } from "./pages";
import { startIndex } from "./period";
import { expectsSide, sideTable, type SideCell } from "./side";
import DataTable, { type Column } from "../ui/DataTable";
import { marketLabel } from "../universe/format";
import { useFontsVersion, withChartFont } from "../ui/fonts";
import { useModalLayer } from "../ui/Modal";
import { readZoom, withZoom, zoomKey } from "../ui/zoom";

// The 기업 정보 tab (DART, KOSPI / KOSDAQ stocks only), loaded the first time it opens.
const CompanyInfo = lazy(() => import("./CompanyInfo"));
// The 뉴스 tab (GET /api/news; KOSPI / KOSDAQ stocks), the same way.
const StockNews = lazy(() => import("./StockNews"));
// The 리포트 tab (GET /api/opinions; KOSPI / KOSDAQ stocks), the same way.
const StockReports = lazy(() => import("./StockReports"));
// 전략 점검 (strategy/signal_api.py through /api/universe/check; KOSPI / KOSDAQ stocks), the same way.
const StrategyCheck = lazy(() => import("./StrategyCheck"));

const PERIODS: [string, number | null][] = [
  ["1개월", 1], ["3개월", 3], ["6개월", 6], ["1년", 12], ["3년", 36], ["5년", 60], ["10년", 120], ["전체", null],
];
const TOGGLES: [string, string][] = [
  ["Close", "종가"], ["MA20", "MA20"], ["MA60", "MA60"], ["MA200", "MA200"], ["IDX", "시장지수"], ["CH", "돌파 채널"],
];
const MA_COLOR: Record<string, string> = { MA20: T.MA_RAMP.SMA20, MA60: T.MA_RAMP.SMA60, MA200: T.MA_RAMP.SMA200 };
const INDEX_COLOR = T.SERIES_PALETTE[1];
const BUY_COLOR = T.SERIES_PALETTE[5];

type Col = (number | string | null)[];

function numbers(col: Col | undefined): (number | null)[] | null {
  return col ? col.map((v) => (v === null || v === "" ? null : Number(v))) : null;
}

/** The market index rebased onto the close at the view's first bar (stock_ma_plot._rescale_price_lines). */
function rebased(index: (number | null)[], close: (number | null)[], at: number): (number | null)[] {
  let base = -1;
  for (let i = at; i < index.length; i++) if (index[i] && close[i]) { base = i; break; }
  if (base < 0) return index.map(() => null);
  const k = (close[base] as number) / (index[base] as number);
  return index.map((v) => (v === null ? null : v * k));
}

function buildOption(chart: StockChart, on: Set<string>, start: number): echarts.EChartsCoreOption {
  const f = chart.frame!;
  const dates = (f.Date as string[]).map((d) => String(d).slice(0, 10));
  const close = numbers(f.Close)!;
  const volume = numbers(f.Volume);
  const hasVol = !!volume && volume.some((v) => (v ?? 0) > 0);
  const div20 = numbers(f.MA20_Div), div60 = numbers(f.MA60_Div), rsi = numbers(f.RSI14);
  const grids = [
    { left: 78, right: 24, top: 16, height: "46%" },
    { left: 78, right: 24, top: "54%", height: "12%" },
    { left: 78, right: 24, top: "69%", height: "12%" },
    { left: 78, right: 24, top: "84%", height: "11%" },
  ];
  const axisLine = { lineStyle: { color: T.LINE } };
  const splitLine = { lineStyle: { color: T.LINE_GRID } };
  const label = { color: T.TEXT_MUTED, fontFamily: T.FONT_FAMILY, fontSize: 11 };
  // The lower panels' axis titles, as the desktop's set_ylabel (stock_ma_plot.py): rotated, left of the ticks.
  const title = (name: string) => ({
    name, nameLocation: "middle", nameRotate: 90, nameGap: 54,
    nameTextStyle: { color: T.TEXT_MUTED, fontFamily: T.FONT_FAMILY, fontSize: 10 },
  });
  const xAxis = grids.map((_, i) => ({
    type: "category", data: dates, gridIndex: i, boundaryGap: false, axisLine,
    // The monthly "yy.mm" axis (stock_ma_axis, docs/ui.md 8.120): a label where a month starts.
    axisLabel: i === 3 ? {
      ...label, hideOverlap: true,
      interval: (k: number, d: string) => k > 0 && dates[k - 1].slice(0, 7) !== d.slice(0, 7),
      formatter: (d: string) => `${d.slice(2, 4)}.${d.slice(5, 7)}`,
    } : { show: false },
    axisTick: { show: false }, splitLine: { show: false },
  }));
  const yAxis = [
    { gridIndex: 0, scale: true, position: "left", axisLabel: label, axisLine, splitLine },
    { gridIndex: 1, scale: true, ...title("거래량"), axisLabel: { ...label, formatter: (v: number) => (v >= 1e6 ? `${(v / 1e6).toFixed(0)}M` : `${v}`) }, axisLine, splitLine },
    { gridIndex: 2, scale: true, ...title("이격도 %"), axisLabel: label, axisLine, splitLine },
    { gridIndex: 3, min: 0, max: 100, interval: 30, ...title("RSI 14"), axisLabel: label, axisLine, splitLine },
  ];
  const line = (name: string, data: (number | null)[] | null, color: string, extra: object = {}, grid = 0) =>
    data && { name, type: "line", data, xAxisIndex: grid, yAxisIndex: grid, showSymbol: false, connectNulls: false,
              lineStyle: { color, width: 1.4 }, itemStyle: { color }, emphasis: { disabled: true }, ...extra };
  const series: object[] = [];
  if (on.has("Close")) series.push(line("종가", close, T.TEXT, { lineStyle: { color: T.TEXT, width: 1.7 }, z: 5 })!);
  for (const ma of ["MA20", "MA60", "MA200"])
    if (on.has(ma)) { const s = line(ma, numbers(f[`S${ma}`]), MA_COLOR[ma]); if (s) series.push(s); }
  if (on.has("IDX") && f.MarketIndex)
    series.push(line("시장지수", rebased(numbers(f.MarketIndex)!, close, start), INDEX_COLOR)!);
  if (on.has("CH"))
    for (const ov of chart.overlays) {
      const byDate = new Map(ov.dates.map((d, i) => [String(d).slice(0, 10), ov.values[i]]));
      series.push(line(ov.label, dates.map((d) => byDate.get(d) ?? null), T.TEXT_EMPTY,
                       { step: ov.style === "step" ? "end" : false, lineStyle: { color: T.TEXT_EMPTY, width: 1.2, type: "dashed" } })!);
    }
  if (chart.buys.length)
    series.push({
      name: "보유 매수", type: "scatter", symbol: "path://M50,0 L61,35 L98,35 L68,57 L79,91 L50,70 L21,91 L32,57 L2,35 L39,35 Z",
      symbolSize: 14, itemStyle: { color: BUY_COLOR }, z: 6,
      data: chart.buys.map((b) => [b.date, b.price, b.qty]),
      tooltip: { formatter: (p: { value: [string, number, number] }) => `${p.value[0]} 매수 ${p.value[2].toLocaleString()}주 @ ${p.value[1].toLocaleString()}` },
    });
  // A sold lot's buy (▲) and sell (▼), for Trading History's sold rows (docs/ui.md 8.194).
  for (const [side, name, symbol, color] of [["buy", "매도한 거래의 매수", "triangle", BUY_COLOR],
                                             ["sell", "매도", "path://M0,0 L100,0 L50,90 Z", T.WARN]] as const) {
    const marks = (chart.sold ?? []).filter((m) => m.side === side);
    if (!marks.length) continue;
    series.push({
      name, type: "scatter", symbol, symbolSize: 11, z: 6,
      itemStyle: { color: side === "buy" ? "transparent" : color, borderColor: color, borderWidth: 1.5 },
      data: marks.map((m) => [m.date, m.price, m.qty]),
      tooltip: { formatter: (p: { value: [string, number, number] }) =>
        `${p.value[0]} ${side === "buy" ? "매수(매도 완료)" : "매도"} ${p.value[2].toLocaleString()}주 @ ${p.value[1].toLocaleString()}` },
    });
  }
  if (hasVol)
    series.push({
      name: "거래량", type: "bar", xAxisIndex: 1, yAxisIndex: 1, barMaxWidth: 6,
      data: volume!.map((v, i) => ({ value: v, itemStyle: { color: i > 0 && (close[i] ?? 0) < (close[i - 1] ?? 0) ? T.LOSS : T.PROFIT, opacity: 0.55 } })),
    });
  series.push(line("Div(20)", div20, MA_COLOR.MA20, {}, 2)!, line("Div(60)", div60, T.MA_DIV60, {
    markLine: { silent: true, symbol: "none", data: [{ yAxis: 100 }], lineStyle: { color: T.TEXT_FAINT, type: "dashed" }, label: { show: false } },
  }, 2)!);
  if (rsi)
    series.push(line("RSI", rsi, T.ACCENT, {
      markLine: { silent: true, symbol: "none", label: { show: false },
                  data: [{ yAxis: 70, lineStyle: { color: T.PROFIT } }, { yAxis: 30, lineStyle: { color: T.LOSS } }],
                  lineStyle: { type: "dotted", opacity: 0.6 } },
    }, 3)!);
  return {
    backgroundColor: T.SURFACE,
    animation: false,
    textStyle: { fontFamily: T.FONT_FAMILY },
    grid: grids,
    xAxis,
    yAxis,
    axisPointer: { link: [{ xAxisIndex: "all" }], lineStyle: { color: T.TEXT_FAINT }, label: { backgroundColor: T.HDR_BG } },
    tooltip: {
      trigger: "axis", axisPointer: { type: "cross" }, backgroundColor: T.BG, borderColor: T.LINE,
      textStyle: { color: T.TEXT, fontSize: 12 },
      valueFormatter: (v: unknown) => (typeof v === "number" ? v.toLocaleString("en-US", { maximumFractionDigits: 2 }) : String(v ?? "-")),
    },
    dataZoom: [
      { type: "inside", xAxisIndex: [0, 1, 2, 3], startValue: start, endValue: dates.length - 1 },
    ],
    series: series.filter(Boolean),
  };
}

export default function MaChart({ row, onClose, onLoginRequired, notices, signalVariant = "", firstPage = "chart" }: {
  row: Row; firstPage?: ChartPage; onClose: () => void; onLoginRequired: () => void;
  notices?: Record<string, Notice>;     // the server's notices: "signals" for 전략 점검's universe run
  signalVariant?: string;               // the Universe's pinned 전략 신호 variant: 전략 점검 starts on it
}) {
  const [chart, setChart] = useState<StockChart | null>(null);
  const [error, setError] = useState("");
  const [period, setPeriod] = useState<number | null>(12);
  const [on, setOn] = useState<Set<string>>(new Set(["Close"]));
  const box = useRef<HTMLDivElement>(null);
  const inst = useRef<echarts.ECharts | null>(null);
  // 차트 | 기업 정보 for a KOSPI / KOSDAQ stock, as the desktop's StockMaDialog (docs/ui.md 8.34).
  const hasInfo = hasStockPages(row);
  const [page, setPage] = useState<ChartPage>(hasInfo ? firstPage : "chart");

  useEffect(() => {
    let live = true;
    api.chart(row.ticker, row.market || "").then(
      (c) => { if (live) { setChart(c); setError(c.error || (c.frame ? "" : "데이터 없음")); } },
      (e) => { if (!live) return; if (e instanceof LoginRequired) onLoginRequired(); else setError(errorText(e)); },
    );
    return () => { live = false; };
  }, [row.ticker, row.market, onLoginRequired]);

  const dates = useMemo(() => (chart?.frame?.Date as string[] | undefined)?.map((d) => String(d).slice(0, 10)) ?? [], [chart]);
  const start = useMemo(() => startIndex(dates, period), [dates, period]);

  const fonts = useFontsVersion();          // ui/fonts.ts: draw once the font is there (or the wait is over)
  const shownKey = useRef("");               // the dates and the period on the canvas: the zoom is kept while they hold
  useEffect(() => {
    if (!box.current || !chart?.frame || !fonts) return;
    inst.current ??= echarts.init(box.current, undefined, { renderer: "canvas" });
    const option = buildOption(chart, on, start);
    const key = `${chart.ticker}@${zoomKey(option)}@${start}`;
    let next = withChartFont(option);
    if (key === shownKey.current) next = withZoom(next, readZoom(inst.current.getOption()));
    shownKey.current = key;
    inst.current.setOption(next, { notMerge: true });
    const resize = () => inst.current?.resize();
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, [chart, on, start, fonts]);

  useEffect(() => () => { inst.current?.dispose(); inst.current = null; shownKey.current = ""; }, []);
  // The canvas was hidden behind the other tab: its size again when it shows.
  useEffect(() => { if (page === "chart") inst.current?.resize(); }, [page]);

  // Escape closes this window, or a window opened over it first (ui/Modal.tsx).
  useModalLayer(onClose);

  const side = useMemo(() => (chart ? sideTable(chart.ticker, chart.side) : null), [chart]);
  const sideColumns = useMemo((): Column<SideCell[]>[] => (side?.columns ?? []).map((c, i) => ({
    key: c.key, header: c.header, align: c.align, width: c.width, cell: (r) => r[i],
  })), [side]);

  const toggle = (key: string) => setOn((prev) => {
    const next = new Set(prev);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });

  return (
    <div className="modal-back" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={expectsSide(row.ticker, row.market || "") ? "modal chart-modal with-side" : "modal chart-modal"}>
        <div className="chart-head">
          <span className="chart-title">{row.name || row.ticker}</span>
          <span className="identity-meta">{row.ticker} · {marketLabel(row.market)}</span>
          {hasInfo && (
            <span className="chart-pages">
              <button className={page === "chart" ? "seg on" : "seg"} onClick={() => setPage("chart")}>차트</button>
              <button className={page === "info" ? "seg on" : "seg"} onClick={() => setPage("info")}>기업 정보</button>
              <button className={page === "news" ? "seg on" : "seg"} onClick={() => setPage("news")}>뉴스</button>
              <button className={page === "reports" ? "seg on" : "seg"} onClick={() => setPage("reports")}>리포트</button>
              <button className={page === "check" ? "seg on" : "seg"} onClick={() => setPage("check")}>전략 점검</button>
            </span>
          )}
          <span className="spacer" />
          <button className="close" onClick={onClose}>닫기</button>
        </div>
        {page === "info" && (
          <Suspense fallback={<div className="chart-loading">불러오는 중...</div>}>
            <CompanyInfo ticker={row.ticker} onLoginRequired={onLoginRequired} />
          </Suspense>
        )}
        {page === "news" && (
          <Suspense fallback={<div className="chart-loading">불러오는 중...</div>}>
            <StockNews ticker={row.ticker} name={row.name || ""} onLoginRequired={onLoginRequired}
                  version={String((notices?.news?.last_run as { ended_at?: string } | null | undefined)?.ended_at ?? "")} />
          </Suspense>
        )}
        {page === "reports" && (
          <Suspense fallback={<div className="chart-loading">불러오는 중...</div>}>
            <StockReports ticker={row.ticker} name={row.name || ""} onLoginRequired={onLoginRequired} />
          </Suspense>
        )}
        {page === "check" && (
          <Suspense fallback={<div className="chart-loading">불러오는 중...</div>}>
            <StrategyCheck ticker={row.ticker} market={row.market || ""} name={row.name || ""} variant={signalVariant}
                           signals={notices?.signals} onLoginRequired={onLoginRequired} />
          </Suspense>
        )}
        {/* The chart's column (tools, then the canvas) beside the side table, whose top is level with the tools
            (docs/ui.md 8.220; the table started under them). The line toggles follow the periods, on the left. */}
        <div className="chart-body" hidden={page !== "chart"}>
          <div className="chart-main">
            <div className="chart-tools">
              {PERIODS.map(([label, months]) => (
                <button key={label} className={period === months ? "seg on" : "seg"} onClick={() => setPeriod(months)}>{label}</button>
              ))}
              <span className="chart-tools-sep" />
              {TOGGLES.map(([key, label]) => (
                <label key={key} className="check">
                  <input type="checkbox" checked={on.has(key)} onChange={() => toggle(key)} /> {label}
                </label>
              ))}
            </div>
            {error && <div className="chart-error">{error}</div>}
            {!chart && !error && <div className="chart-loading">불러오는 중...</div>}
            <div ref={box} className="chart-canvas" />
          </div>
          {side && (
            // The investor flows (KR) or WTI's futures curve beside the chart (docs/ui.md 8.217; the desktop's right panel).
            <div className="chart-side">
              <div className="chart-side-title">{side.title}</div>
              <DataTable columns={sideColumns} rows={side.rows} rowKey={(_r, i) => i} sortable={false} className="fit-content" />
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
