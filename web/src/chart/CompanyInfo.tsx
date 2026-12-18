// The MA chart's 기업 정보 tab (src/ui/dialogs/stock_financials.py StockFinancialsTab, docs/ui.md
// 8.34, 8.98): one KOSPI / KOSDAQ stock's DART results and revenue by segment. The server builds
// every text and number (services/company_info.py, GET /api/company-info); the page lays them out
// as the desktop does -- the basis line, four KPI cards, then one 실적 card: the revenue / margin
// chart beside the results table (분기 | 연간), and under a rule the segment chart beside its
// table on the same periods (제품별 | 부문별). Hovering a chart marks its period in both tables.
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { EChartsCoreOption } from "echarts";
import { call, LoginRequired } from "../api";
import * as T from "../theme";
import EChart from "../ui/EChart";

type ColorName = "loss" | "profit" | "muted" | "empty" | "ok" | "warn" | null;
interface Cell { text: string; color: ColorName; tip?: string; align?: "left" | "center"; sub?: string }
interface Bar { value: number | null; loss: boolean; hatched: boolean; mark: string | null }
interface Segments {
  has_values: boolean; unit: string; headers: string[]; ticks: string[]; partial: boolean[];
  series: { name: string; color: number; values: (number | null)[] }[];
  rows: { name: string; color: number; cells: Cell[] }[];
  check: Cell[]; hover: string[][];
}
interface View {
  periods: { label: string; tip: string }[]; ticks: string[]; unit: string; chart_note: string;
  bars: Bar[]; margins: (number | null)[]; hover: string[][];
  table: { name: string; sub: boolean; cells: Cell[] }[];
  segments: Record<string, Segments>;
}
interface Info {
  status: "ok" | "empty" | "unsupported"; message: string; basis?: string; unit?: string;
  kpis?: { label: string; value: string; color: ColorName; help: string }[];
  levels?: string[]; level?: string | null; views?: Record<"q" | "y", View>;
}

const COLORS: Record<string, string> = {
  loss: T.LOSS, profit: T.PROFIT, muted: T.TEXT_MUTED, empty: T.TEXT_EMPTY, ok: T.OK, warn: T.WARN,
};
const color = (c: ColorName) => (c ? COLORS[c] : undefined);
const segColor = (i: number) => (i >= 0 ? T.SERIES_PALETTE[i % T.SERIES_PALETTE.length] : T.TEXT_EMPTY);
const BAR_COLOR = T.SERIES_PALETTE[6];       // revenue bars: a calm blue, not the PROFIT "gain" color
// The plot area at the same margins in both charts, so their periods sit one above the other.
const GRID = { left: 88, right: 66, top: 44, bottom: 50 };
const HATCH = { color: "rgba(58, 68, 82, 0.75)", dashArrayX: [1, 0], dashArrayY: [2, 4], rotation: -Math.PI / 4 };
const LEVEL_LABEL: Record<string, string> = { product: "제품별", segment: "부문별" };

const base = {
  backgroundColor: "transparent", animation: false,
  textStyle: { fontFamily: T.FONT_FAMILY, color: T.TEXT_MUTED, fontSize: 11 },
};
const axisLabel = { color: T.TEXT_MUTED, fontSize: 11, lineHeight: 15 };
const yAxis = (name: string, side: "left" | "right" = "left", tint = T.TEXT_MUTED) => ({
  type: "value", position: side, name, nameLocation: "middle", nameGap: side === "left" ? 64 : 44,
  nameTextStyle: { color: tint }, axisLabel: { color: tint, formatter: (v: number) => v.toLocaleString("en-US") },
  splitLine: { show: side === "left", lineStyle: { color: T.LINE_GRID } },
});
const tooltip = (lines: string[][]) => ({
  trigger: "axis", axisPointer: { type: "shadow", shadowStyle: { color: "rgba(198, 206, 218, 0.18)" } },
  backgroundColor: T.SURFACE, borderColor: T.LINE, textStyle: { color: T.TEXT, fontSize: 11 },
  formatter: (p: { dataIndex: number }[]) => (lines[p[0]?.dataIndex] ?? []).map(escape).join("<br/>"),
});

function escape(s: string): string {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function resultsOption(v: View): EChartsCoreOption {
  const hasMargin = v.margins.some((m) => m !== null);
  return {
    ...base, grid: GRID, tooltip: tooltip(v.hover),
    legend: { top: 4, left: GRID.left, itemWidth: 12, itemHeight: 10, textStyle: { color: T.TEXT_MUTED },
              data: [{ name: "매출", itemStyle: { color: BAR_COLOR } }, { name: "영업적자", itemStyle: { color: T.LOSS } }] },
    xAxis: { type: "category", data: v.ticks, axisLabel, axisLine: { lineStyle: { color: T.LINE } }, axisTick: { show: false } },
    yAxis: [yAxis(v.unit), ...(hasMargin ? [yAxis("영업이익률 (%)", "right", T.ACCENT)] : [])],
    series: [
      {
        name: "매출", type: "bar", barWidth: "70%",
        data: v.bars.map((b) => b.value === null
          ? { value: b.mark ? 0 : null, label: b.mark ? { show: true, position: "insideBottom", rotate: 90, distance: 4,
                                                        formatter: b.mark, color: T.TEXT_MUTED, fontSize: 10 } : undefined }
          : { value: b.value, itemStyle: { color: b.loss ? T.LOSS : BAR_COLOR, ...(b.hatched ? { decal: HATCH } : {}) } }),
      },
      // The legend's second entry only: the loss color is set bar by bar above.
      { name: "영업적자", type: "bar", data: [] },
      ...(hasMargin ? [{
        name: "영업이익률", type: "line", yAxisIndex: 1, data: v.margins, connectNulls: false, symbol: "circle",
        symbolSize: 5, lineStyle: { color: T.ACCENT, width: 1.8 }, itemStyle: { color: T.ACCENT },
        markLine: { silent: true, symbol: "none", label: { show: false },
                    lineStyle: { color: T.ACCENT, type: [2, 3], opacity: 0.5, width: 0.8 }, data: [{ yAxis: 0 }] },
      }] : []),
    ],
  };
}

function segmentOption(s: Segments): EChartsCoreOption {
  return {
    ...base, grid: GRID, tooltip: tooltip(s.hover),
    legend: { top: 4, left: GRID.left, right: 8, type: "scroll", itemWidth: 12, itemHeight: 10,
              textStyle: { color: T.TEXT_MUTED, width: 110, overflow: "truncate" } },
    xAxis: { type: "category", data: s.ticks, axisLabel, axisLine: { lineStyle: { color: T.LINE } }, axisTick: { show: false } },
    yAxis: yAxis(s.unit),
    graphic: s.has_values ? [] : [{ type: "text", left: "center", top: "middle",
                                    style: { text: "이 보기에는 자료가 없습니다", fill: T.TEXT_EMPTY, fontSize: 12 } }],
    series: s.series.map((line) => ({
      name: line.name, type: "bar", itemStyle: { color: segColor(line.color) },
      data: line.values.map((v, i) => (v === null ? null : s.partial[i]
        ? { value: v, itemStyle: { color: segColor(line.color), opacity: 0.45, decal: HATCH } }
        : v)),
    })),
  };
}

/** A table of periods across, items down a frozen first column, opened at the newest period. */
function PeriodTable({ headers, rows, marked, tall }: {
  headers: { label: string; tip?: string }[];
  rows: { name: string; nameColor?: string; sub?: boolean; cells: Cell[] }[];
  marked: number | null; tall?: boolean;
}) {
  const wrap = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (wrap.current) wrap.current.scrollLeft = wrap.current.scrollWidth;      // the newest in view
  }, [headers]);
  return (
    <div className="fin-table-wrap" ref={wrap}>
      <table className={`fin-table ${tall ? "tall" : ""}`}>
        <thead>
          <tr>
            <th className="fin-name" />
            {headers.map((h, j) => <th key={j} title={h.tip || undefined} className={j === marked ? "marked" : ""}>{h.label}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className={r.sub ? "sub" : ""}>
              <th className="fin-name" title={r.name} style={{ color: r.nameColor }}>{r.sub ? `  ${r.name}` : r.name}</th>
              {r.cells.map((c, j) => (
                <td key={j} title={c.tip || undefined} className={`${c.align ? `al-${c.align}` : ""} ${j === marked ? "marked" : ""}`}
                    style={{ color: color(c.color) }}>
                  {c.text}{c.sub ? <div className="fin-sub">{c.sub}</div> : null}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function CompanyInfo({ ticker, onLoginRequired }: { ticker: string; onLoginRequired: () => void }) {
  const [info, setInfo] = useState<Info | null>(null);
  const [error, setError] = useState("");
  const [mode, setMode] = useState<"q" | "y">("q");
  const [level, setLevel] = useState<string | null>(null);
  const [marked, setMarked] = useState<number | null>(null);

  useEffect(() => {
    let live = true;
    call<Info>(`/api/company-info?ticker=${encodeURIComponent(ticker)}`).then(
      (got) => { if (live) { setInfo(got); setLevel(got.level ?? null); } },
      (e) => { if (!live) return; if (e instanceof LoginRequired) onLoginRequired(); else setError(e instanceof Error ? e.message : String(e)); },
    );
    return () => { live = false; };
  }, [ticker, onLoginRequired]);

  const view = info?.views?.[mode];
  const seg = view && level ? view.segments[level] : undefined;
  const resOpt = useMemo(() => (view ? resultsOption(view) : null), [view]);
  const segOpt = useMemo(() => (seg ? segmentOption(seg) : null), [seg]);

  if (error) return <div className="fin-message page-error">재무 데이터를 읽지 못했습니다 ({error})</div>;
  if (!info) return <div className="fin-message">재무 데이터를 불러오는 중…</div>;
  if (info.status !== "ok" || !view) return <div className="fin-message">{info.message}</div>;
  return (
    <div className="fin-page">
      <div className="fin-basis muted">{info.basis}</div>
      <div className="fin-kpis">
        {info.kpis!.map((k) => (
          <div key={k.label} className="fin-kpi" title={k.help}>
            <div className="kpi-caption">{k.label}</div>
            <div className="fin-kpi-value" style={{ color: color(k.color) }}>{k.value}</div>
            <div className="fin-kpi-help">{k.help}</div>
          </div>
        ))}
      </div>
      <div className="fin-card">
        <div className="fin-head">
          <span className="fin-title">실적</span>
          <span className="muted small">{info.unit}</span>
          {view.chart_note && <span className="muted small">{view.chart_note}</span>}
          <span className="spacer" />
          {(["q", "y"] as const).map((m) => (
            <button key={m} className={mode === m ? "seg on" : "seg"} onClick={() => { setMode(m); setMarked(null); }}>
              {m === "q" ? "분기" : "연간"}
            </button>
          ))}
        </div>
        <div className="fin-body">
          <EChart option={resOpt!} className="fin-chart" onAxis={setMarked} />
          <PeriodTable headers={view.periods} marked={marked}
                       rows={view.table.map((r) => ({ name: r.name, sub: r.sub, cells: r.cells }))} />
        </div>
        <div className="fin-rule" />
        <div className="fin-head">
          <span className="fin-title">사업부별</span>
          <span className="spacer" />
          {(info.levels ?? []).length > 1 && info.levels!.map((lv) => (
            <button key={lv} className={level === lv ? "seg on" : "seg"} onClick={() => setLevel(lv)}>{LEVEL_LABEL[lv] ?? lv}</button>
          ))}
        </div>
        {!seg ? (
          <div className="muted">사업부별 매출이 아직 없습니다.</div>
        ) : (
          <div className="fin-body">
            <EChart option={segOpt!} className="fin-chart" onAxis={setMarked} />
            <PeriodTable tall headers={seg.headers.map((label) => ({ label }))} marked={marked}
                         rows={[...seg.rows.map((r) => ({ name: r.name, nameColor: segColor(r.color), cells: r.cells })),
                                { name: "검산", nameColor: T.TEXT_MUTED, cells: seg.check.map((c) => ({ ...c, align: "center" as const })) }]} />
          </div>
        )}
      </div>
    </div>
  );
}
