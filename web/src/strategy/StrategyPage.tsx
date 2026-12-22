// Strategy › Trend Following (ported from the desktop's ui/trend_following_tab.py TrendFollowingTab, docs/ui.md 8.10):
// the run toolbar (전략: 추세추종 | 시장 | 기간 | 매매전략 | 중지 백테스트) with its status line (the
// summary or what to fix | 홀드아웃 포함 · 개발 구간만), the result head (basis, "다음 실행에
// 적용", 결과 지우기, 리포트 내려받기), the 비교 대상 / 상세 기준 / 표시 비용 row, six KPI cards, the
// target check, the NAV + drawdown chart and the result tabs (변형 비교, 전체 지표, 월별 수익률,
// 매매 내역, 경고). The run is the server's (src/server/strategy_state.py): one at a time, its
// progress in the "strategy" notice, its result shown on every device until the next run or
// 결과 지우기. Picking a run or a cost redraws from the result already received; nothing re-runs.
// A run past DEV_END opens the hold-out (trend_following.md 6-5, 9-23): 백테스트 first asks in a window that names
// the one-evaluation rule and the earlier openings (docs/ui.md 8.185), the server refuses it unconfirmed (428) and
// its load writes the ledger with the settings. Research only: nothing here places orders.
import type { EChartsCoreOption } from "echarts";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, call, errorText, LoginRequired, send, type Notice } from "../api";
import { todayKst } from "../time";
import * as T from "../theme";
import DataTable, { type Cell, type Column } from "../ui/DataTable";
import EChart from "../ui/EChart";
import { noticeKey, useServerData } from "../useServerData";
import ConditionsDialog from "./ConditionsDialog";
import {
  ALL_COSTS, basisText, comparisonRows, devOnly, drawdown, firstCost, fmtNum, fmtPct, fmtPp, fmtTarget, formKey,
  holdoutConfirmLines, includesHoldout, mddBadge, mddOk, meetsTargets, resultKey, runCosts, selectionAt, seriesColors, sharpeBadge,
  statusSummary, TARGET_MDD, targetText, toggled, validationErrors,
  type BadgeKind, type Detail, type Form, type HoldoutHistory, type Meta, type Run, type Selection, type StrategyView,
} from "./model";
import ConfirmDialog from "../ui/ConfirmDialog";
import { TradesDialog, TradesView } from "./TradesView";
import "./strategy.css";import { menuLabel } from "../ui/menu";
import MenuButton from "../ui/MenuButton";


const FORM_KEY = "nexus.strategy.form";
const RESULT_TABS = ["변형 비교", "전체 지표", "월별 수익률", "매매 내역"] as const;
const MONTHS = ["연도", ...Array.from({ length: 12 }, (_, i) => `${i + 1}월`), "연간"];
const TRADES_EMPTY = "백테스트를 실행하면 선택한 규칙의 매매 내역이 나옵니다";
const TRADES_EMPTY_BM = "벤치마크는 매매 내역이 없습니다. 전략 변형을 고르세요";

/** The form as saved: with the day it was saved on, so an end date that was "today" then is today now. */
type SavedForm = Form & { saved_today?: string };

/** The form as last left (this browser), checked against the choices; else the defaults with the window to today. */
function loadForm(meta: Meta, today: string): Form {
  const fresh: Form = { conditions: { ...meta.defaults, variant_ids: [] }, markets: ["KOSPI"], start: meta.dev_start, end: today };
  try {
    const saved = JSON.parse(localStorage.getItem(FORM_KEY) ?? "null") as SavedForm | null;
    if (!saved?.conditions) return fresh;
    const ids = meta.variants.map((v) => v.id);
    const markets = meta.markets.filter((m) => saved.markets?.includes(m));
    return {
      conditions: { ...meta.defaults, ...saved.conditions,
                    variant_ids: ids.filter((id) => saved.conditions.variant_ids?.includes(id)) },
      markets: markets.length ? markets : ["KOSPI"],
      start: saved.start || fresh.start,
      end: saved.end && saved.end !== saved.saved_today && saved.end <= today ? saved.end : today,
    };
  } catch {
    return fresh;
  }
}

function Badge({ kind, text, title }: { kind: BadgeKind; text: string; title?: string }) {
  return <span className={`badge ${kind}`} title={title}>{text}</span>;
}

const TARGET_SOURCE = "사용자 성과 기준 (Nexus README, 기준 H)";

function KpiCards({ run, target }: { run: Run | null; target: number }) {
  const m = run?.metrics;
  const judged = run?.kind === "strategy";
  const color = (x: number | null | undefined) => (typeof x === "number" && x !== 0 ? T.fgFor(x) : undefined);
  const cards: { key: string; label: string; help: string; value: string; color?: string; badge?: [BadgeKind, string] }[] = [
    { key: "sharpe", label: "Sharpe", help: `위험 1단위당 초과수익 · 목표 ≥ ${fmtTarget(target)}`, value: m ? fmtNum(m.sharpe) : "-",
      badge: m && judged ? sharpeBadge(m.sharpe, target) : undefined },
    { key: "mdd", label: "최대 낙폭", help: `고점 대비 최대 하락 · 목표 |MDD| ≤ ${TARGET_MDD * 100}%`, value: m ? fmtPct(m.mdd) : "-",
      color: m && typeof m.mdd === "number" && m.mdd < 0 ? T.LOSS : undefined, badge: m && judged ? mddBadge(m.mdd) : undefined },
    { key: "cagr", label: "CAGR", help: "연평균 수익률", value: m ? fmtPct(m.cagr) : "-", color: color(m?.cagr) },
    { key: "excess", label: "BM1 대비", help: "시장(KODEX 200TR) 대비 CAGR 차이", value: m ? fmtPp(m.bm1_excess_cagr) : "-",
      color: color(m?.bm1_excess_cagr) },
    { key: "vol", label: "변동성", help: "수익률 출렁임(연환산)", value: m ? fmtPct(m.vol) : "-" },
    { key: "trades", label: "매매 수", help: "기간 중 매매 횟수", value: m && m.n_trades !== null ? String(m.n_trades) : "-" },
  ];
  return (
    <div className="kpi-cards">
      {cards.map((c) => (
        <div className="kpi-card" key={c.key} title={c.help}>
          <div className="kpi-card-head"><span className="kpi-caption">{c.label}</span>
            {c.badge && <Badge kind={c.badge[0]} text={c.badge[1]} title={TARGET_SOURCE} />}</div>
          <div className="kpi-card-value" style={{ color: c.color }}>{c.value}</div>
          <div className="kpi-card-help">{c.help}</div>
        </div>
      ))}
    </div>
  );
}

function TargetCard({ run, target }: { run: Run | null; target: number }) {
  const [open, setOpen] = useState(false);
  const bench = run !== null && run.kind !== "strategy";
  const m = run?.metrics;
  const both = m && !bench ? meetsTargets(m, target) : null;
  const rows: [string, string, BadgeKind, string][] = [
    ["sharpe", `Sharpe ≥ ${fmtTarget(target)}`, ...(m && !bench ? sharpeBadge(m.sharpe, target) : ["na", bench ? "벤치마크" : "-"] as [BadgeKind, string])],
    ["mdd", `|MDD| ≤ ${TARGET_MDD * 100}% (전체 구간)`, ...(m && !bench ? mddBadge(m.mdd) : ["na", bench ? "벤치마크" : "-"] as [BadgeKind, string])],
    ["both", "두 목표 동시 충족 (H)", ...(bench ? ["na", "벤치마크"] : !m ? ["na", "-"] : both === null ? ["na", "값 없음"]
      : both ? ["ok", "✓ 충족"] : ["fail", "✕ 미충족"]) as [BadgeKind, string]],
  ];
  const short: Record<string, string> = { sharpe: "Sharpe", mdd: "MDD", both: "H" };
  const mark = (kind: BadgeKind, text: string) => (kind === "ok" ? "✓" : kind === "fail" ? "✕" : text === "벤치마크" ? text : "-");
  return (
    <div className="card target-card">
      <div className="target-head">
        <span className="kpi-caption">목표 점검</span>
        <span className="muted">{run ? `${run.id} · 비용 ${run.cost_mult}x` : "-"}</span>
        {rows.map(([key, , kind, text]) => (
          <Badge key={key} kind={kind} text={`${short[key]} ${mark(kind, text)}`} title={TARGET_SOURCE} />
        ))}
        <span className="faint" title="독립 검증은 Validation 리포트(NEX-59 등)에서 확인">E2·A5 앱에서 미실행</span>
        <span className="spacer" />
        <button className={open ? "on" : undefined} onClick={() => setOpen(!open)}
                title="판정 기준과 미실행 검증 안내를 펼칩니다">{open ? "접기" : "상세"}</button>
      </div>
      {open && (
        <div className="target-rows">
          {rows.map(([key, label, kind, text]) => (
            <div key={key} className="target-row"><span>{label}</span><Badge kind={kind} text={text} title={TARGET_SOURCE} /></div>
          ))}
          <div className="target-row"><span>강건성 (E2) · 미래정보 (A5)</span>
            <Badge kind="na" text="앱에서 미실행" title="독립 검증은 Validation 리포트(NEX-59 등)에서 확인" /></div>
        </div>
      )}
    </div>
  );
}

function SharpeBar({ value, bench, target }: { value: number | null; bench: boolean; target: number }) {
  const max = Math.max(1.6, target * 1.25);
  const w = value !== null && Number.isFinite(value) && value > 0 ? Math.min(value, max) / max : 0;
  return (
    <span className="sharpe-cell">
      <span className="sharpe-num" style={{ color: bench ? T.TEXT_MUTED : T.TEXT }}>{fmtNum(value)}</span>
      <span className="sharpe-track">
        <span className="sharpe-fill" style={{ width: `${w * 100}%`, background: bench ? T.TEXT_EMPTY : T.ACCENT }} />
        <span className="sharpe-tick" style={{ left: `${(target / max) * 100}%` }} />
      </span>
    </span>
  );
}

function comparisonColumns(target: number): Column<Run>[] {
  const muted = (r: Run) => (r.kind !== "strategy" ? T.TEXT_MUTED : undefined);
  return [
    { key: "id", header: "ID", align: "left", width: 50, cell: (r) => ({ text: r.id, color: muted(r), title: r.label }) },
    { key: "entry", header: "진입 규칙", align: "left", cell: (r) => ({ text: r.entry, color: muted(r) }) },
    { key: "cagr", header: "CAGR", width: 70, cell: (r) => ({ text: fmtPct(r.metrics.cagr),
      color: r.metrics.cagr ? T.fgFor(r.metrics.cagr) : undefined }) },
    { key: "vol", header: "Vol", width: 64, cell: (r) => ({ text: fmtPct(r.metrics.vol), color: muted(r) }) },
    { key: "sharpe", header: `Sharpe (| = ${fmtTarget(target)})`, width: 170, align: "left",
      cell: (r) => ({ node: <SharpeBar value={r.metrics.sharpe} bench={r.kind !== "strategy"} target={target} /> }) },
    { key: "mdd", header: "MDD", width: 70, cell: (r) => {
      const ok = mddOk(r.metrics.mdd);
      return { text: fmtPct(r.metrics.mdd), color: ok === null ? undefined : ok ? T.OK_TEXT : T.FAIL_TEXT };
    } },
    { key: "trades", header: "매매 수", width: 60, cell: (r) => ({ text: r.metrics.n_trades === null ? "-" : String(r.metrics.n_trades), color: muted(r) }) },
    { key: "excess", header: "BM1 대비 (%p)", width: 84, cell: (r) => (r.id === "BM1" ? { text: "-", color: T.TEXT_MUTED }
      : { text: fmtPp(r.metrics.bm1_excess_cagr).replace(/%p$/, ""),
          color: r.metrics.bm1_excess_cagr ? T.fgFor(r.metrics.bm1_excess_cagr) : undefined }) },
    { key: "h", header: "목표 (H)", width: 76, align: "center", cell: (r) => {
      const h = r.kind !== "strategy" ? null : meetsTargets(r.metrics, target);
      return { text: h === null ? "-" : h ? "✓" : "✕", color: h === null ? T.TEXT_MUTED : h ? T.OK_TEXT : T.FAIL_TEXT,
               title: r.kind === "strategy" ? targetText(target) : undefined };
    } },
  ];
}

function heatCell(v: number | null): Cell {
  if (v === null) return { text: "" };
  const bg = T.heatmapBg(v * 100, 10);
  return { node: <span className="heat" style={{ background: bg }}>{(v * 100).toFixed(1)}</span>, color: T.fgFor(v) };
}

function chartOption(runs: Run[], sel: Selection, mult: number, showAll: boolean): EChartsCoreOption {
  const byId = new Map(runs.map((r) => [r.id, r]));
  const chosen = sel.ids.map((i) => byId.get(i)).filter((r): r is Run => !!r);
  const focus = byId.get(sel.focus) ?? chosen[chosen.length - 1];
  const colors = seriesColors(chosen.map((r) => r.id));
  const others = chosen.filter((r) => r !== focus);
  const pts = (r: Run, ys: (number | null)[]) => r.dates.map((d, i) => [d, ys[i]]);
  const navPct = (r: Run) => r.nav.map((v) => (v === null ? null : v * 100));
  const ddPct = (r: Run) => drawdown(r.nav).map((v) => (v === null ? null : v * 100));
  const series: object[] = [];
  const line = (r: Run, color: string, width: number, legend = true, z = 2) => ({
    name: legend ? r.id : `_${r.id}`, type: "line", symbol: "none", data: pts(r, navPct(r)), z, xAxisIndex: 0, yAxisIndex: 0,
    lineStyle: { color, width, type: r.kind !== "strategy" ? "dashed" : "solid" }, itemStyle: { color },
    emphasis: { disabled: true },
  });
  if (showAll) for (const r of runs) if (!(r.id in colors)) series.push({ ...line(r, T.TEXT_EMPTY, 0.9, false, 1), silent: true });
  for (const r of others) series.push(line(r, colors[r.id], 1.5));
  if (focus) series.push(line(focus, colors[focus.id], 2.4, true, 5));
  let low = -TARGET_MDD * 100;
  for (const r of others) {
    const dd = ddPct(r);
    for (const v of dd) if (v !== null && v < low) low = v;
    series.push({ name: `_dd_${r.id}`, type: "line", symbol: "none", data: pts(r, dd), xAxisIndex: 1, yAxisIndex: 1,
                  lineStyle: { color: colors[r.id], width: 0.9, type: r.kind !== "strategy" ? "dashed" : "solid" },
                  itemStyle: { color: colors[r.id] }, tooltip: { show: false }, emphasis: { disabled: true } });
  }
  if (focus) {
    const dd = ddPct(focus);
    for (const v of dd) if (v !== null && v < low) low = v;
    series.push({ name: `_dd_${focus.id}`, type: "line", symbol: "none", data: pts(focus, dd), xAxisIndex: 1, yAxisIndex: 1,
                  lineStyle: { color: T.LOSS, width: 0.8 }, itemStyle: { color: T.LOSS },
                  areaStyle: { color: T.LOSS, opacity: T.DRAWDOWN_ALPHA }, tooltip: { show: false }, emphasis: { disabled: true },
                  markLine: { silent: true, symbol: "none", label: { show: false },
                              lineStyle: { color: T.SERIES_TARGET, type: "dashed", width: 1 },
                              data: [{ yAxis: -TARGET_MDD * 100 }] } });
  }
  const axisLine = { lineStyle: { color: T.LINE } };
  const split = { lineStyle: { color: T.LINE, width: 0.6 } };
  const order = [focus?.id, ...others.map((r) => r.id)];
  return {
    backgroundColor: "transparent", animation: false, textStyle: { fontFamily: T.FONT_FAMILY },
    title: { text: `NAV (시작 = 100) · 비용 ${mult}x`, left: 4, top: 0, textStyle: { color: T.TEXT, fontSize: 12, fontWeight: "normal" } },
    legend: { top: 0, left: 180, data: chosen.map((r) => r.id), textStyle: { color: T.TEXT_MUTED, fontSize: 11 }, itemWidth: 16, itemHeight: 8 },
    tooltip: {
      trigger: "axis", backgroundColor: T.BG, borderColor: T.LINE, textStyle: { color: T.TEXT, fontSize: 12 },
      axisPointer: { type: "line", link: [{ xAxisIndex: "all" }], lineStyle: { color: T.TEXT_MUTED, type: "dashed" } },
      formatter: (items: { seriesName: string; value: [string, number | null]; color: string }[]) => {
        if (!items.length) return "";
        const named = items.filter((it) => !it.seriesName.startsWith("_dd_"));
        named.sort((a, b) => {
          const ia = order.indexOf(a.seriesName.replace(/^_/, "")), ib = order.indexOf(b.seriesName.replace(/^_/, ""));
          return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
        });
        const rowsHtml = named.filter((it) => it.value[1] !== null).map((it) =>
          `<span style="color:${it.color}">▬</span> <span style="color:${T.TEXT_MUTED}">${it.seriesName.replace(/^_/, "")}</span> <b>${(it.value[1] as number).toFixed(1)}</b>`);
        return [`<span style="color:${T.TEXT_MUTED}">${String(items[0].value[0]).slice(0, 10)}</span>`, ...rowsHtml].join("<br/>");
      },
    },
    axisPointer: { link: [{ xAxisIndex: "all" }] },
    grid: [{ left: 56, right: 16, top: 30, height: "58%" }, { left: 56, right: 16, top: "74%", bottom: 24 }],
    xAxis: [
      { type: "time", gridIndex: 0, axisLine, axisLabel: { show: false }, axisTick: { show: false }, splitLine: split },
      { type: "time", gridIndex: 1, axisLine, axisLabel: { color: T.TEXT_MUTED, hideOverlap: true }, splitLine: split },
    ],
    yAxis: [
      { type: "value", gridIndex: 0, scale: true, axisLabel: { color: T.TEXT_MUTED }, splitLine: split },
      { type: "value", gridIndex: 1, name: "낙폭 %", nameLocation: "middle", nameGap: 36, nameRotate: 90,
        nameTextStyle: { color: T.TEXT_MUTED, fontSize: 11 }, min: low * 1.15, max: 1, splitNumber: 2,
        axisLabel: { color: T.TEXT_MUTED, formatter: (v: number) => v.toFixed(0), showMaxLabel: false }, splitLine: split },
    ],
    series,
  };
}

export default function StrategyPage({ notices, onLoginRequired }: {
  notices: Record<string, Notice>; onLoginRequired: () => void;
}) {
  const notice = notices.strategy as (Notice & { version: number; running: boolean; progress: string }) | undefined;
  const { data: meta, error: metaError } = useServerData(() => call<Meta>("/api/strategy/meta"), "", onLoginRequired);
  const { data: view, error: viewError, reload } = useServerData(
    () => call<StrategyView>("/api/strategy"), noticeKey(notice ? { v: notice.version } : null), onLoginRequired);

  const [form, setForm] = useState<Form | null>(null);
  const [rangeNote, setRangeNote] = useState("");
  const [dialog, setDialog] = useState(false);
  const [status, setStatus] = useState("");
  const [stopError, setStopError] = useState("");    // shown over the progress while the run goes on
  const [mult, setMult] = useState<number | null>(null);
  const [sel, setSel] = useState<Selection | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [tab, setTab] = useState(0);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [tradesOpen, setTradesOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  // The hold-out confirmation window (docs/ui.md 8.185): the ledger's openings, or why they could not be read.
  const [resetOpen, setResetOpen] = useState(false);     // 결과 지우기 asks in the app's window first (docs/ui.md 8.197)
  const [confirm, setConfirm] = useState<{ history: HoldoutHistory | null; error: string; loading: boolean } | null>(null);
  const holdoutAsk = useRef(0);      // the latest hold-out ledger read; an older answer is dropped

  // Today in Seoul, read at every render (the tab may stay open for days; a notice re-renders it
  // every minute), not the server's meta.today of the day the tab opened.
  const today = todayKst();
  const formToday = useRef(today);       // the day the form's end date was last checked on
  useEffect(() => { if (meta && !form) { formToday.current = today; setForm(loadForm(meta, today)); } }, [meta, form, today]);
  // A new day: an end date left at the old today moves to the new one.
  useEffect(() => {
    if (!form || formToday.current === today) return;
    const was = formToday.current;
    formToday.current = today;
    if (form.end === was) setForm({ ...form, end: today });
  }, [form, today]);
  useEffect(() => {
    if (!form) return;
    try {
      localStorage.setItem(FORM_KEY, JSON.stringify({ ...form, saved_today: formToday.current } satisfies SavedForm));
    } catch {
      // Storage full or switched off (a private window): the form just is not remembered.
    }
  }, [form]);

  const result = view?.result ?? null;
  const running = notice?.running ?? view?.running ?? false;
  const target = view?.target_sharpe ?? 1.0;
  const order = useMemo(() => meta?.variants.map((v) => v.id) ?? [], [meta]);
  const createdAt = result?.created_at ?? "";

  // A new result: the cost first shown and the first selection (populate / set_cost).
  useEffect(() => {
    // The first row picked is the first in the variants' own order, which comes with `meta`.
    if (!result || !meta) { setMult(null); setSel(null); setDetail(null); return; }
    const m = firstCost(result.runs);
    setMult(m);
    setSel(m === null ? null : selectionAt(comparisonRows(result.runs, m, order), null));
    setTab(0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [createdAt, !meta]);

  const rows = useMemo(() => (result && mult !== null ? comparisonRows(result.runs, mult, order) : []), [result, mult, order]);
  const focusRun = rows.find((r) => r.id === sel?.focus) ?? null;

  // The focused run's monthly returns and trades.
  useEffect(() => {
    if (!result || !focusRun) { setDetail(null); return; }
    let live = true;
    call<Detail>(`/api/strategy/run?id=${encodeURIComponent(focusRun.id)}&cost=${focusRun.cost_mult}`)
      .then((d) => { if (live) setDetail(d); })
      .catch((e) => { if (e instanceof LoginRequired) onLoginRequired(); else if (live) setDetail(null); });
    return () => { live = false; };
  }, [createdAt, focusRun?.id, focusRun?.cost_mult, onLoginRequired]); // eslint-disable-line react-hooks/exhaustive-deps

  const pickCost = (m: number) => {
    if (!result) return;
    const at = comparisonRows(result.runs, m, order);
    if (!at.length) return;
    setMult(m);
    setSel((prev) => selectionAt(at, prev));
  };

  const option = useMemo(() => (result && sel && mult !== null ? chartOption(rows, sel, mult, showAll) : null),
    [result, rows, sel, mult, showAll]);

  const onSelectRow = useCallback((key: string | number, e: React.MouseEvent) => {
    const id = String(key);
    setSel((prev) => {
      if (!prev) return prev;
      if (e.ctrlKey || e.metaKey) {
        if (prev.ids.includes(id)) return prev.ids.length > 1 ? toggled(prev, id, false) : prev;
        return { ids: [...prev.ids, id], focus: id };
      }
      if (e.shiftKey) {
        const ids = rows.map((r) => r.id);
        const a = ids.indexOf(prev.focus), b = ids.indexOf(id);
        // The focus row gone from the list: the click alone (at least one row stays selected).
        if (a < 0 || b < 0) return { ids: [id], focus: id };
        const span = ids.slice(Math.min(a, b), Math.max(a, b) + 1);
        return { ids: span, focus: id };
      }
      return { ids: [id], focus: id };
    });
  }, [rows]);

  if (metaError && !meta) return <div className="center">전략 정보를 불러오지 못했습니다 ({metaError})</div>;
  if (!meta || !form) return <div className="center">불러오는 중...</div>;

  const errors = validationErrors(form);
  const holdout = includesHoldout(form.end, meta.dev_end);
  const summary = Object.keys(errors).length ? Object.values(errors).join(" · ") : rangeNote || statusSummary(form, meta.cost_choices);
  const summaryRole = Object.keys(errors).length ? "field-error" : rangeNote ? "warn" : "muted";
  const pending = !!result && formKey(form, order) !== resultKey(result, target, order);
  const basis = basisText(result, mult, target, sel?.focus ?? null);
  const costs = result ? runCosts(result.runs) : [];
  const allCosts = [...new Set([...ALL_COSTS, ...costs])].sort((a, b) => a - b);
  const sortedRuns = result ? [...result.runs].sort((a, b) => a.cost_mult - b.cost_mult
    || Number(a.kind !== "strategy") - Number(b.kind !== "strategy") || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0)) : [];
  const firstBm = rows.find((r) => r.kind !== "strategy")?.id;
  const warnings = result?.warnings ?? [];

  const setDates = (start: string, end: string) => { setRangeNote(""); setForm({ ...form, start, end }); };
  const toggleMarket = (m: string) => {
    const on = form.markets.includes(m);
    if (on && form.markets.length === 1) return;     // at least one market stays selected
    const next = on ? form.markets.filter((x) => x !== m) : [...form.markets, m];
    setForm({ ...form, markets: meta.markets.filter((x) => next.includes(x)) });
  };

  /** 백테스트: inside the development window it runs; past it the confirmation window opens first (8.185). */
  const askRun = async () => {
    if (Object.keys(errors).length || running) return;
    if (!holdout) { void run(false); return; }
    // An answer after the window was closed (or opened again) does not open it again (code review/gemini.md 2026-12-19).
    const ask = ++holdoutAsk.current;
    const current = () => holdoutAsk.current === ask;
    setConfirm({ history: null, error: "", loading: true });
    try {
      const history = await call<HoldoutHistory>("/api/strategy/holdout");
      if (current()) setConfirm((cur) => (cur ? { history, error: "", loading: false } : cur));
    } catch (e) {
      if (e instanceof LoginRequired) { setConfirm(null); onLoginRequired(); return; }
      if (current()) setConfirm((cur) => (cur ? { history: null, error: errorText(e), loading: false } : cur));
    }
  };
  const run = async (holdoutConfirmed: boolean) => {
    if (Object.keys(errors).length || running) return;
    setConfirm(null);
    setBusy(true);
    try {
      await send("/api/strategy/run", { conditions: form.conditions, markets: form.markets, start: form.start, end: form.end,
                                        holdout_confirmed: holdoutConfirmed });
      setStatus("");
      setStopError("");
    } catch (e) {
      if (e instanceof LoginRequired) onLoginRequired();
      else if (e instanceof ApiError && e.status === 428) setStatus("홀드아웃 포함 실행은 확인 창에서 승인해야 합니다");
      else setStatus(e instanceof ApiError && e.status === 409 ? "다른 백테스트가 실행 중입니다" : `실행 실패: ${errorText(e)}`);
    } finally {
      setBusy(false);
    }
  };
  const stop = async () => {
    try {
      await send("/api/strategy/cancel");
      setStopError("");
    } catch (e) {
      if (e instanceof LoginRequired) onLoginRequired();
      else setStopError(`중지 실패: ${errorText(e)}`);
    }
  };
  const reset = async () => {
    setResetOpen(false);
    if (!result || running) return;
    try {
      await send("/api/strategy/clear");
      await reload();
    } catch (e) {
      if (e instanceof LoginRequired) onLoginRequired();
      else setStatus(`결과 지우기 실패: ${errorText(e)}`);
    }
  };
  const save = async () => {
    try {
      const res = await fetch("/api/strategy/report", { credentials: "same-origin", signal: AbortSignal.timeout(60_000) });
      if (res.status === 401) { onLoginRequired(); return; }
      if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
      const disp = res.headers.get("content-disposition") ?? "";
      const name = decodeURIComponent(/filename\*=UTF-8''([^;]+)/.exec(disp)?.[1] ?? "trend_following.md");
      const url = URL.createObjectURL(await res.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = name;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);      // Safari starts the download after the click returns
      setStatus(`리포트 내려받음: ${name}`);
    } catch (e) {
      setStatus(`내려받기 실패: ${errorText(e)}`);
    }
  };

  const footer = running ? (stopError || notice?.progress || view?.progress || "실행 중...") : status || view?.message || "준비됨";
  const footerError = running ? !!stopError : !!view?.error;

  return (
    <div className="page strategy-page">
      <div className="card run-card">
        <div className="run-toolbar">
          {/* One strategy only: plain text until there are two to choose from (docs/ui.md 8.193, S1). */}
          <span className="strategy-name" title="백테스트할 전략 (전략이 둘 이상이 되면 고르는 상자가 됩니다)">전략: 추세추종</span>
          <span className="group">
            {meta.markets.map((m) => (
              <button key={m} className={form.markets.includes(m) ? "toolbar-btn on" : "toolbar-btn"} disabled={running}
                      title={`${m} 종목을 백테스트 유니버스에 넣습니다 (여러 시장은 원화 시가총액 합산 순위, 최소 한 시장 선택).`}
                      onClick={() => toggleMarket(m)}>{m}</button>
            ))}
          </span>
          <span className="group">
            <span>기간</span>
            <input type="date" value={form.start} max={today} disabled={running} className={errors.period ? "invalid" : undefined}
                   onChange={(e) => setDates(e.target.value, form.end)} />
            <span>~</span>
            <input type="date" value={form.end} max={today} disabled={running} className={errors.period ? "invalid" : undefined}
                   title={`${meta.dev_end} 이후는 홀드아웃 구간입니다 (trend_following.md 6-5). 넘기면 홀드아웃을 포함해 실행하고 결과에 표시합니다.`}
                   onChange={(e) => setDates(form.start, e.target.value)} />
          </span>
          <button className={errors.rules ? "toolbar-btn invalid" : "toolbar-btn"} disabled={running} onClick={() => setDialog(true)}
                  title="규칙(A0~A5, B, C1~C3)과 종목·보유·비용·평가 조건을 고릅니다">매매전략</button>
          <span className="spacer" />
          <button className="toolbar-btn" disabled={!running} onClick={() => void stop()}>중지</button>
          <button className="toolbar-btn primary" disabled={!!Object.keys(errors).length || running || busy}
                  title={`${Object.keys(errors).length ? `${Object.values(errors).join(" · ")}\n\n` : ""}trend_following.md ${meta.spec_version} 기준 연구용 백테스트: 선택한 변형을 BM1–BM4와 비용 시나리오로 비교합니다.`}
                  onClick={() => void askRun()}>백테스트</button>
        </div>
        <div className="status-line">
          <span className={`status-summary ${summaryRole}`} title={summary}>{summary}</span>
          <span className="holdout" style={{ visibility: holdout ? "visible" : "hidden" }}>
            <span className="warn" title={`${meta.dev_end} 이후는 홀드아웃 구간입니다 (trend_following.md 6-5).`}>홀드아웃 포함</span>
            <button className="link" disabled={running} title={`종료일을 개발 구간 끝(${meta.dev_end})으로 맞춥니다`}
                    onClick={() => { const d = devOnly(form, meta.dev_start, meta.dev_end); setForm(d.form); setRangeNote(d.note); }}>
              개발 구간만</button>
          </span>
        </div>
      </div>

      {/* One result line (docs/ui.md 8.216; was the result head over the selector row): the selector on the left, the
          result's basis and its buttons on the right. Hidden parts keep their room (8.11-16): the cards below never move. */}
      <div className="result-line">
        <span className="selector-part" style={{ visibility: rows.length ? "visible" : "hidden" }}>
          <span className="muted" title="차트·비교표에 함께 그릴 실행. 버튼으로 추가·제외(마지막 하나는 남음), 비교표에서는 Ctrl/Shift 클릭.">비교 대상</span>
          <span className="segs">
            {rows.map((r) => (
              <button key={r.id} title={r.label}
                      className={`seg ${sel?.ids.includes(r.id) ? "on" : ""} ${sel?.focus === r.id ? "focus" : ""} ${r.id === firstBm ? "gap" : ""}`}
                      onClick={() => sel && setSel(toggled(sel, r.id, !sel.ids.includes(r.id)))}>{r.id}</button>
            ))}
          </span>
          <span className="muted" title="KPI 카드·목표 점검·월별 수익률·매매 내역이 보여 줄 실행 (버튼의 진한 테두리)">상세 기준</span>
          {/* A menu like the toolbars' (docs/ui.md 8.199), its label's own width in this line of segments. */}
          <MenuButton compact label={menuLabel(sel?.focus ?? "-")} ariaLabel="상세 기준"
                      title="KPI 카드·목표 점검·월별 수익률·매매 내역이 보여 줄 실행 (버튼의 진한 테두리)"
                      groups={[{ items: (sel?.ids ?? []).map((id) => ({ key: id, label: id, checked: id === sel?.focus })) }]}
                      onPick={(id) => sel && setSel({ ...sel, focus: id })} />
          <span className="muted" title="결과를 보여 줄 비용 배수(실행 비용에 포함된 것만 고를 수 있음)">표시 비용</span>
          <span className="segs">
            {allCosts.map((m) => (
              <button key={m} className={`seg ${mult === m ? "on" : ""}`} disabled={!costs.includes(m)} onClick={() => pickCost(m)}>{m}x</button>
            ))}
          </span>
        </span>
        <span className="result-part" style={{ visibility: basis ? "visible" : "hidden" }}>
          <span className="basis" title={basis}>{basis}</span>
          {pending && <span className="warn" title="실행 설정이 표시 중인 결과와 다릅니다">다음 실행에 적용</span>}
          <button className="toolbar-btn" disabled={!result || running} onClick={() => setResetOpen(true)}
                  title="표시 중인 결과를 지웁니다 (시장·기간·매매전략은 유지)">결과 지우기</button>
          <button className="toolbar-btn" disabled={!result} onClick={() => void save()} title="표시 중인 결과를 마크다운 파일(.md)로 내려받습니다">리포트 내려받기</button>
        </span>
      </div>

      <KpiCards run={focusRun} target={target} />
      <TargetCard run={focusRun} target={target} />

      <div className="card chart-box">
        <label className="check show-all" title="이 비용의 다른 변형과 벤치마크도 회색 가는 선으로 그립니다">
          <input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} /> 전체 표시
        </label>
        {option ? <EChart option={option} className="strategy-chart" /> : (
          <div className="chart-empty">백테스트를 실행하면 선택한 규칙의 NAV와 낙폭을 BM1과 함께 그립니다</div>
        )}
      </div>

      <div className="result-tabs">
        <div className="subtab-bar">
          {RESULT_TABS.map((label, i) => (
            <button key={label} className={tab === i ? "subtab on" : "subtab"} onClick={() => setTab(i)}>{label}</button>
          ))}
          <button className={tab === 4 ? "subtab on" : "subtab"} style={{ color: warnings.length ? T.WARN : undefined }}
                  onClick={() => setTab(4)}>경고 ({warnings.length})</button>
        </div>
        <div className="result-body">
          {tab === 0 && (
            <DataTable columns={comparisonColumns(target)} rows={rows} rowKey={(r) => r.id} sortable={false}
                       selected={new Set(sel?.ids ?? [])} onSelect={onSelectRow}
                       empty="백테스트를 실행하면 규칙과 벤치마크를 비교합니다" />
          )}
          {tab === 1 && (
            <DataTable columns={(result?.summary_headers ?? []).map((h, c): Column<Run> => ({
              key: `c${c}`, header: h, align: c >= 2 ? "right" : "left",
              cell: (r) => ({ text: r.summary[c], color: r.kind === "benchmark" ? T.TEXT_MUTED : undefined, title: c === 0 ? r.label : undefined }),
            }))} rows={sortedRuns} rowKey={(r) => `${r.id}-${r.cost_mult}`} sortable={false}
                       empty="백테스트를 실행하면 성과표가 채워집니다" />
          )}
          {tab === 2 && (
            <DataTable columns={MONTHS.map((h, c): Column<Detail["years"][number]> => ({
              key: `m${c}`, header: h, align: c === 0 ? "left" : "right", width: c === 13 ? 80 : 58,
              cell: (y) => (c === 0 ? { text: String(y.year) } : heatCell(c === 13 ? y.total : y.months[c - 1])),
            }))} rows={detail?.years ?? []} rowKey={(y) => y.year} sortable={false}
                       empty="백테스트를 실행하면 선택한 규칙의 월별 수익률(%)이 나옵니다" />
          )}
          {tab === 3 && (
            <TradesView trades={detail?.trades ?? []} filters={false}
                        empty={focusRun && focusRun.kind !== "strategy" ? TRADES_EMPTY_BM : TRADES_EMPTY}
                        onOpen={() => detail?.trades.length && setTradesOpen(true)}
                        extra={<button disabled={!detail?.trades.length} onClick={() => setTradesOpen(true)}
                                       title="매매 내역을 큰 창으로 엽니다 (종목 검색 · 청산 사유 필터 포함)">자세히</button>} />
          )}
          {tab === 4 && (
            <div className="warnings">{warnings.length ? warnings.map((w, i) => <div key={i}>• {w}</div>) : "경고 없음."}</div>
          )}
        </div>
      </div>

      <footer className="footer">
        <span className={footerError ? "footer-error" : undefined}>{footer}</span>
        {viewError && <span className="footer-error">서버 연결 끊김 ({viewError})</span>}
      </footer>
      <div className="card banner muted">
        연구·백테스트용이며 투자 권유가 아닙니다. 현재 구성 종목(생존 편향)과 trend_following.md 4-1의 비용 가정을 쓰며, 주문은 내지 않습니다.
      </div>

      {confirm && (() => {
        const t = holdoutConfirmLines(form, meta.dev_end, confirm.history, confirm.error);
        return (
          <ConfirmDialog title="홀드아웃 포함 실행" action="홀드아웃 포함 실행" danger className="holdout-confirm"
                         busy={confirm.loading || running || busy} onCancel={() => setConfirm(null)} onConfirm={() => void run(true)}>
            <div>{t.what}</div>
            {t.rule.map((line) => <div key={line} className="muted">{line}</div>)}
            <div className={t.pastWarn ? "warn" : "muted"}>{confirm.loading ? "이전 실행 기록을 읽는 중..." : t.past}</div>
          </ConfirmDialog>
        );
      })()}
      {resetOpen && (
        <ConfirmDialog title="결과 지우기" action="결과 지우기" danger onCancel={() => setResetOpen(false)} onConfirm={() => void reset()}>
          <div>표시 중인 백테스트 결과를 지웁니다 (시장 · 기간 · 매매전략은 유지).</div>
          <div className="muted">리포트를 내려받지 않은 결과는 다시 실행해야 볼 수 있습니다.</div>
        </ConfirmDialog>
      )}
      {dialog && (
        <ConditionsDialog meta={meta} value={form.conditions} onClose={() => setDialog(false)} onLoginRequired={onLoginRequired}
                          onApply={(c) => { setForm({ ...form, conditions: c }); setDialog(false); }} />
      )}
      {tradesOpen && detail && focusRun && (
        <TradesDialog title={`${focusRun.id} · 비용 ${focusRun.cost_mult}x · ${focusRun.label}`} trades={detail.trades}
                      onClose={() => setTradesOpen(false)} />
      )}
    </div>
  );
}
