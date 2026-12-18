// The Dashboard (ported from the desktop's ui/dashboard_tab.py, docs/ui.md 8.76): the two market strips (Korea,
// the US) from the Universe's index rows, the asset KPI strips, the invested money's donut,
// the weekly wealth and the TWR / MWR / KOSPI chart from the Total Asset result. Read-only:
// the server builds every text (services/dashboard.py), the page draws them.
import { useEffect, useMemo, useState } from "react";
import type { EChartsCoreOption } from "echarts";
import { call, type Notice } from "../api";
import { fixed, fmtPct, namedColor, signed, signOf } from "../numbers";
import * as T from "../theme";
import EChart from "../ui/EChart";
import KpiStrip, { type KpiCell } from "../ui/KpiStrip";
import Modal from "../ui/Modal";
import { noticeKey, useServerData } from "../useServerData";
import { ACTION_HINT, assetCellAction, marketCellAction } from "./clicks";
import { eokText, monthLabel, windowStart, withdrawn } from "./series";
import "./dashboard.css";import AlertLine from "../ui/AlertLine";


interface Part { text: string; sign: number }
interface MarketCell {
  key: string; kind: "index" | "pair" | "blank"; label?: string; caption?: string;
  value?: string; sub?: string; sub_sign?: number; value_tip?: string; sub_tip?: string; tip?: string;
  parts?: Part[];
}
interface CurveLine { key: string; label: string; date: string; values: (number | null)[] }
interface Curve { tenors: string[]; spreads: Record<string, number | null>; lines: CurveLine[] }
interface AssetKpi { key: string; label: string; text: string; color: string | null; tooltip: string; ledger: boolean }
interface Composition {
  kind: "donut" | "zero" | "table" | "missing"; total: number | null; date: string | null;
  parts: { key: string; label: string; value: number; share: number | null }[];
}
interface AssetSeries { dates: string[]; securities: (number | null)[]; total: (number | null)[]; week_pl: (number | null)[] }
interface ReturnSeries { dates: string[]; twr: (number | null)[]; mwr: (number | null)[]; kospi: (number | null)[] }
interface Dashboard {
  market: { strips: MarketCell[][][]; curve: Curve | null; loaded: boolean; error: string; updated_at: string | null };
  assets: {
    wealth: AssetKpi[][]; perf: AssetKpi[][]; valued: string | null; has_result: boolean; loaded: boolean;
    error: string; updated_at: string | null; composition: Composition | null; assets: AssetSeries | null;
    returns: ReturnSeries | null;
  };
}

const DONUT_COLORS = [T.SERIES_PALETTE[0], T.SERIES_PALETTE[1], T.SERIES_PALETTE[2]];
const CURVE_STYLE: Record<string, { color: string; width: number; type: "solid" | "dashed" | "dotted" }> = {
  now: { color: T.ACCENT, width: 2.2, type: "solid" },
  m1: { color: T.SERIES_PALETTE[1], width: 1.4, type: "dashed" },
  m3: { color: T.SERIES_PALETTE[2], width: 1.4, type: "dashed" },
  m6: { color: T.SERIES_PALETTE[3], width: 1.2, type: "dotted" },
  y1: { color: T.TEXT_FAINT, width: 1.2, type: "dotted" },
};
const WINDOW_MONTHS = 24;

const base = {
  backgroundColor: "transparent",
  animation: false,
  textStyle: { fontFamily: T.FONT_FAMILY, color: T.TEXT_MUTED },
};
const tooltip = {
  trigger: "axis" as const, backgroundColor: T.BG, borderColor: T.LINE, textStyle: { color: T.TEXT, fontSize: 12 },
};
const axisLine = { lineStyle: { color: T.LINE } };
const split = { lineStyle: { color: T.LINE_GRID } };

// What a click opens: an index cell its MA chart (docs/ui.md 8.119), the curve cell the yield curve (8.172),
// 원금 / 출금 the ledger (8.77); nothing else (since 8.190 the strips do not change the tab: the section heads'
// links do). A cell that acts shows a frame and ↗ on hover (dashboard/clicks.ts).
function hinted(tip: string | undefined, action: keyof typeof ACTION_HINT): string {
  return tip ? `${tip}\n${ACTION_HINT[action]}` : ACTION_HINT[action];
}
function marketCells(groups: MarketCell[][], onCurve: () => void, onIndex: (ticker: string) => void): KpiCell[][] {
  return groups.map((group) => group.map((c): KpiCell => {
    if (c.kind === "blank") return { key: "", caption: "", value: "", blank: true };
    if (c.kind === "index")
      return {
        key: c.key, caption: c.caption ?? "", value: c.value, sub: c.sub, subColor: signOf(c.sub_sign ?? 0),
        title: hinted(c.tip, "chart"),
        valueTitle: c.value_tip, subTitle: c.sub_tip, onClick: () => onIndex(c.key),
      };
    const parts = c.parts ?? [];
    const acts = marketCellAction(c) === "curve";
    return {
      key: c.key, caption: c.caption ?? "", title: acts ? hinted(c.tip, "curve") : c.tip, valueTitle: c.value_tip,
      onClick: acts ? onCurve : undefined,
      value: parts.map((p, i) => (
        <span key={i}>{i > 0 && <span className="kpi-sep"> · </span>}<span style={{ color: signOf(p.sign) }}>{p.text}</span></span>
      )),
    };
  }));
}

function assetCells(groups: AssetKpi[][], onLedger: () => void): KpiCell[][] {
  return groups.map((group) => group.map((c): KpiCell => ({
    key: c.key, caption: c.label, value: c.text, color: namedColor(c.color),
    title: assetCellAction(c) ? hinted(c.tooltip, "ledger") : c.tooltip || undefined,
    onClick: assetCellAction(c) ? onLedger : undefined,
  })));
}

function donutOption(comp: Composition): EChartsCoreOption {
  return {
    ...base,
    tooltip: {
      trigger: "item", backgroundColor: T.BG, borderColor: T.LINE, textStyle: { color: T.TEXT, fontSize: 12 },
      formatter: (p: { name: string; value: number; percent: number }) => `${p.name}  ${fixed(p.value)}원 (${p.percent.toFixed(1)}%)`,
    },
    title: {
      text: eokText(comp.total), subtext: "투자 자산", left: "center", top: "38%",
      textStyle: { color: T.TEXT, fontSize: 17, fontWeight: "normal" }, subtextStyle: { color: T.TEXT_MUTED, fontSize: 11 },
    },
    series: [{
      type: "pie", radius: ["58%", "88%"], center: ["50%", "50%"], startAngle: 90, clockwise: true,
      itemStyle: { borderColor: T.SURFACE, borderWidth: 2 },
      label: { show: true, position: "inside", color: T.BG, fontSize: 11,
               formatter: (p: { percent: number }) => (p.percent >= 6 ? `${p.percent.toFixed(0)}%` : "") },
      data: comp.parts.map((p, i) => ({ name: p.label, value: p.value, itemStyle: { color: DONUT_COLORS[i] } })),
    }],
  };
}

function assetOption(s: AssetSeries): EChartsCoreOption {
  const eok = (v: number | null) => (v === null ? null : v / 1e8);
  const out = withdrawn(s.total, s.securities);
  return {
    ...base,
    grid: { left: 46, right: 14, top: 28, bottom: 26 },
    legend: { top: 0, right: 8, textStyle: { color: T.TEXT_MUTED, fontSize: 11 }, itemWidth: 14, itemHeight: 8 },
    tooltip: {
      ...tooltip,
      formatter: (items: { dataIndex: number }[] | { dataIndex: number }) => {
        // An axis tooltip with no series under the pointer brings an empty list.
        const i = (Array.isArray(items) ? items[0] : items)?.dataIndex;
        if (i === undefined || i < 0 || i >= s.dates.length) return "";
        const pl = s.week_pl[i];
        return [`<b>${s.dates[i]}</b>`, `총자산 ${eokText(s.total[i])}`, `증권 계좌 ${eokText(s.securities[i])}`,
                `출금 ${eokText(out[i])}`, pl === null ? "" : `주간 손익 ${signed(pl)}`].filter(Boolean).join("<br/>");
      },
    },
    xAxis: { type: "category", data: s.dates, boundaryGap: false, axisLine,
             axisLabel: { color: T.TEXT_MUTED, formatter: monthLabel, hideOverlap: true }, axisTick: { show: false } },
    yAxis: { type: "value", axisLabel: { color: T.TEXT_MUTED, formatter: (v: number) => `${v}억` }, splitLine: split },
    dataZoom: [{ type: "inside", startValue: windowStart(s.dates, WINDOW_MONTHS), endValue: s.dates.length - 1 }],
    series: [
      { name: "증권 계좌", type: "line", stack: "wealth", symbol: "none", data: s.securities.map(eok),
        lineStyle: { color: T.ACCENT, width: 1.4 }, itemStyle: { color: T.ACCENT }, areaStyle: { color: T.ACCENT, opacity: 0.55 } },
      { name: "출금", type: "line", stack: "wealth", symbol: "none", data: out.map(eok),
        lineStyle: { color: T.TEXT_FAINT, width: 1 }, itemStyle: { color: T.TEXT_FAINT }, areaStyle: { color: T.TEXT_FAINT, opacity: 0.35 } },
    ],
  };
}

function returnOption(s: ReturnSeries): EChartsCoreOption {
  const line = (name: string, data: (number | null)[], color: string, width: number, type = "solid") => ({
    name, type: "line", symbol: "none", connectNulls: false, data, lineStyle: { color, width, type }, itemStyle: { color },
  });
  return {
    ...base,
    grid: { left: 46, right: 14, top: 28, bottom: 26 },
    legend: { top: 0, right: 8, textStyle: { color: T.TEXT_MUTED, fontSize: 11 }, itemWidth: 14, itemHeight: 8 },
    tooltip: { ...tooltip, valueFormatter: (v: unknown) => (typeof v === "number" ? `${signed(v, 1)}%` : "-") },
    xAxis: { type: "category", data: s.dates, boundaryGap: false, axisLine,
             axisLabel: { color: T.TEXT_MUTED, formatter: monthLabel, hideOverlap: true }, axisTick: { show: false } },
    yAxis: { type: "value", axisLabel: { color: T.TEXT_MUTED, formatter: (v: number) => `${v}%` }, splitLine: split },
    dataZoom: [{ type: "inside", startValue: windowStart(s.dates, WINDOW_MONTHS), endValue: s.dates.length - 1 }],
    series: [line("TWR", s.twr, T.PROFIT, 2), line("MWR", s.mwr, T.SERIES_PALETTE[3], 1.6),
             line("KOSPI", s.kospi, T.TEXT_FAINT, 1.4, "dashed")],
  };
}

function curveOption(curve: Curve): EChartsCoreOption {
  return {
    ...base,
    grid: { left: 46, right: 20, top: 36, bottom: 30 },
    legend: { top: 0, textStyle: { color: T.TEXT_MUTED, fontSize: 11 } },
    tooltip: { ...tooltip, valueFormatter: (v: unknown) => (typeof v === "number" ? `${v.toFixed(2)}%` : "-") },
    xAxis: { type: "category", data: curve.tenors, axisLine, axisLabel: { color: T.TEXT_MUTED } },
    yAxis: { type: "value", scale: true, splitLine: split,
             axisLabel: { color: T.TEXT_MUTED, formatter: (v: number) => `${v.toFixed(1)}%` } },
    series: curve.lines.map((l) => {
      const style = CURVE_STYLE[l.key] ?? CURVE_STYLE.y1;
      return { name: `${l.label} (${l.date})`, type: "line", data: l.values, connectNulls: true,
               symbol: l.key === "now" ? "circle" : "none", symbolSize: 5,
               lineStyle: style, itemStyle: { color: style.color }, z: l.key === "now" ? 5 : 2 };
    }),
  };
}

function CompositionCard({ comp }: { comp: Composition | null }) {
  const option = useMemo(() => (comp?.kind === "donut" ? donutOption(comp) : null), [comp]);
  if (!comp || comp.kind === "missing") return <div className="chart-empty">Total Asset 계산을 기다리는 중</div>;
  if (comp.kind === "zero") return <div className="chart-empty">투자 자산 없음</div>;
  return (
    <div className="donut-box">
      {option ? <EChart option={option} className="donut" /> : (
        <div className="chart-empty small">음수 잔고가 있어 비중을 그리지 않습니다</div>
      )}
      <table className="legend-table">
        <tbody>
          {comp.parts.map((p, i) => (
            <tr key={p.key}>
              <td><span className="swatch" style={{ background: DONUT_COLORS[i] }} />{p.label}</td>
              <td className="num">{fixed(p.value)}</td>
              <td className="num faint">{p.share === null ? "" : fmtPct(p.share).replace("+", "")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// The strips' cell widths, one step larger than the desktop's 132 / 118 with the larger type (dashboard.css).
const MARKET_CELL_W = 138;
const ASSET_CELL_W = 138;

export default function DashboardPage({ notices, onLoginRequired, onOpenLedger, onOpenIndex, onOpenTab }: {
  notices: Record<string, Notice>; onLoginRequired: () => void; onOpenLedger: () => void;
  /** Opens the index row's MA chart; false when the Universe has no such row yet. */
  onOpenIndex: (ticker: string) => boolean;
  onOpenTab: (tab: "universe" | "assets") => void;
}) {
  const key = noticeKey([notices.universe, notices.assets]);
  const { data, error } = useServerData<Dashboard>(() => call("/api/dashboard"), key, onLoginRequired);
  const [curveOpen, setCurveOpen] = useState(false);
  const [message, setMessage] = useState("");
  useEffect(() => {
    if (!message) return;
    const timer = window.setTimeout(() => setMessage(""), 5000);
    return () => window.clearTimeout(timer);
  }, [message]);
  const assets = data?.assets;
  const assetOpt = useMemo(() => (assets?.assets?.dates.length ? assetOption(assets.assets) : null), [assets?.assets]);
  const returnOpt = useMemo(() => (assets?.returns?.dates.length ? returnOption(assets.returns) : null), [assets?.returns]);
  const curveOpt = useMemo(() => (data?.market.curve ? curveOption(data.market.curve) : null), [data?.market.curve]);
  if (!data) return <div className="center">{error ? `Dashboard를 불러오지 못했습니다 (${error})` : "불러오는 중..."}</div>;
  const openCurve = () => data.market.curve && setCurveOpen(true);
  const openIndex = (ticker: string) => {
    if (!onOpenIndex(ticker)) setMessage("시세를 아직 받지 못해 차트를 열 수 없습니다");
  };
  const waiting = assets && !assets.loaded
    ? (assets.error ? `총자산을 계산하지 못했습니다 (${assets.error}). 서버가 다시 시도합니다.` : "서버가 총자산을 계산하는 중입니다...")
    : "";
  return (
    <div className="page dashboard">
      <div className="section-head">
        <span className="section-title">시장</span>
        <span className="status">
          {/* The last update is the tab row's (App RefreshStatus), the same place on every tab. */}
          {!data.market.loaded && "서버가 Universe를 불러오는 중입니다..."}
          {/* In the alert line's shape (docs/ui.md 8.200), still in the section's head. */}
          <AlertLine inline items={[{ key: "market", text: data.market.error }, { key: "message", text: message }]} />
        </span>
        <button className="link section-link" onClick={() => onOpenTab("universe")}>Trading Universe ›</button>
      </div>
      {data.market.strips.map((groups, i) => (
        <KpiStrip key={i} groups={marketCells(groups, openCurve, openIndex)} cellWidth={MARKET_CELL_W} className="market-strip" />
      ))}
      <div className="section-head">
        <span className="section-title">자산</span>
        <span className="status">
          {/* No time of its own: the server recomputes the assets at every minute's :00 with the
              Universe (server/app.py assets_loop), so the tab row's 최근 갱신 covers this section. */}
          {waiting}
          {waiting && (assets?.loaded && assets.error || error) && " "}
          <AlertLine inline items={[{ key: "assets", text: assets?.loaded ? assets.error : "" },
                                    { key: "conn", text: error && `서버 연결 끊김 (${error})` }]} />
        </span>
        <button className="link section-link" onClick={() => onOpenTab("assets")}>Total Asset ›</button>
      </div>
      {assets && <KpiStrip groups={assetCells(assets.wealth, onOpenLedger)} cellWidth={ASSET_CELL_W} />}
      {assets && <KpiStrip groups={assetCells(assets.perf, onOpenLedger)} cellWidth={ASSET_CELL_W} />}
      <div className="dash-charts">
        <div className="chart-card narrow">
          <div className="chart-card-title">투자 자산 구성</div>
          <CompositionCard comp={assets?.composition ?? null} />
        </div>
        <div className="chart-card">
          <div className="chart-card-title">주간 자산 (증권 계좌 + 출금)</div>
          {assetOpt ? <EChart option={assetOpt} /> : <div className="chart-empty">{waiting || "기록 없음"}</div>}
        </div>
        <div className="chart-card">
          <div className="chart-card-title">누적 수익률 (TWR · MWR · KOSPI)</div>
          {returnOpt ? <EChart option={returnOpt} /> : <div className="chart-empty">{waiting || "기록 없음"}</div>}
        </div>
      </div>
      {curveOpen && curveOpt && (
        <Modal title="미국 국채 금리 곡선" onClose={() => setCurveOpen(false)} className="curve-modal"
               footer={<button onClick={() => setCurveOpen(false)}>닫기</button>}>
          <EChart option={curveOpt} />
        </Modal>
      )}
    </div>
  );
}
