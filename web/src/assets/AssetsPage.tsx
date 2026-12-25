// Total Asset (ported from the desktop's ui/assets_tab.py TradingRecordTab, docs/ui.md 8.44): the weekly table
// against KOSPI (the 구성 and 자금 groups in KRW or USD), the P/L breakdown by month and by stock, the
// 마감 갱신 of closed weeks that differ and the KIS cash check's rows (both on the alert line under the sub-tabs,
// docs/ui.md 8.188), and the 입출금 장부. The
// server computes the result (services/account.py AssetInputsJob, portfolio/assets_calc.py)
// every minute and after every ledger write; this page draws it.
import { useMemo, useState } from "react";
import { ApiError, call, errorText, LoginRequired, send, type Notice } from "../api";
import { amountColor, fixed, fmtAmount, fmtPct, pctColor } from "../numbers";
import * as T from "../theme";
import DataTable, { type Cell, type Column } from "../ui/DataTable";
import { noticeKey, useServerData } from "../useServerData";
import { alertParts } from "./alerts";
import CashCheckDialog from "./CashCheckDialog";
import "./assets.css";import ConfirmDialog from "../ui/ConfirmDialog";import AlertLine from "../ui/AlertLine";



interface Week {
  date: string; kospi: number | null; kospi_week: number | null; kospi_cum: number | null; total: number;
  week_change: number; week_flow: number; week_pl: number; week_twr: number | null; cum_pl: number; twr: number | null;
  excess: number | null; stocks: number; cash: number; cma: number; withdrawal: number; principal: number;
  principal_usd: number | null; fx: number | null; lead: boolean; note: string; warn: boolean; diff_tip: string;
}
interface Month { label: string; total_row: boolean; sum: number; [part: string]: number | string | boolean }
interface Stock { name: string; ticker: string; realized: number; unrealized: number; dividend: number; sum: number }
interface Diff { week: string; date: string; saved: number; now: number }
interface View {
  today: string; table: Week[]; months: Month[]; parts: string[]; stocks: Stock[]; rate_label: string;
  base_tip: string; pl_tip: string; diffs: Diff[]; diffs_token: string; missing: string[]; note: string;
}
interface Assets {
  version: number; updated_at: string | null; error: string; loaded: boolean; cash_pending: number; view: View | null;
}

/** The 마감 값 바꾸기 window's table: the week, the saved and the current total, the difference. */
const DIFF_COLS: Column<Diff>[] = [
  { key: "date", header: "주", align: "center", cell: (d) => ({ text: d.date }) },
  { key: "saved", header: "마감", cell: (d) => ({ text: fixed(d.saved) }) },
  { key: "now", header: "지금", cell: (d) => ({ text: fixed(d.now) }) },
  { key: "diff", header: "차이", cell: (d) => ({ text: fmtAmount(d.now - d.saved, true), color: amountColor(d.now - d.saved) }) },
];

/** The balances that add up to 총자산 (docs/ui.md 8.241). */
const PART_KEYS = ["stocks", "cash", "cma", "withdrawal"] as const;
const PART_HEAD: Record<string, string> = { stocks: "주식", cash: "예수금", cma: "CMA", withdrawal: "출금 누계" };
const MONTH_HEAD: Record<string, string> = {
  realized: "실현 손익", unrealized: "평가 손익 증감", dividend: "배당", interest: "예탁금 이자",
  cma_interest: "CMA 이자", other: "기타",
};

/** A signed amount cell: "" (plain) or "0" for a value that rounds to 0, else colored by its sign. */
function signedCell(v: number | null, plain = false): Cell {
  if (v === null || v === undefined) return { text: "-", className: "dash" };
  if (!Math.round(v)) return { text: plain ? "" : "0" };
  return { text: fmtAmount(v, true), color: plain ? undefined : amountColor(v) };
}
function pctCell(v: number | null, title?: string): Cell {
  return { text: fmtPct(v), color: pctColor(v), title };
}
function krw(v: number): Cell {
  return { text: fmtAmount(v, true), color: amountColor(v) };
}

function weekColumns(view: View, usd: boolean): Column<Week>[] {
  const currency = usd ? "USD" : "KRW";
  const parts = `구성(${currency})`, money = `자금(${currency})`;
  /** An amount in the groups' currency: `inUsd` is its dollars, the won over the row's rate when left out. */
  const amount = (w: Week, won: number, signed = false, inUsd?: number | null): Cell => {
    if (!usd) return { text: fmtAmount(won, signed) };
    if (!w.fx) return { text: "-", className: "dash" };
    return { text: fmtAmount(inUsd === undefined ? won / w.fx : inUsd, signed, true) };
  };
  return [
    { key: "date", header: "날짜", align: "center", sort: (w) => w.date,
      cell: (w) => ({ text: w.date, title: w.diff_tip || w.note, color: w.warn ? T.WARN : undefined }) },
    { key: "kospi", header: "종가", group: "KOSPI", sort: (w) => w.kospi,
      cell: (w) => ({ text: w.kospi ? fixed(w.kospi) : "-" }) },
    { key: "kospi_week", header: "주간 %", group: "KOSPI", sort: (w) => w.kospi_week, cell: (w) => pctCell(w.kospi_week) },
    { key: "kospi_cum", header: "누적 %", group: "KOSPI", sort: (w) => w.kospi_cum,
      cell: (w) => pctCell(w.kospi_cum, view.base_tip) },
    { key: "total", header: "총자산(KRW)", sort: (w) => w.total,
      cell: (w) => ({ text: fmtAmount(w.total), title: w.diff_tip || undefined, color: w.diff_tip ? T.WARN : undefined }) },
    // Plain: a deposit moves it too, so its sign is no profit or loss (docs/ui.md 8.241).
    { key: "week_change", header: "총자산 증감", group: "주간", sort: (w) => w.week_change,
      headerTitle: "지난주 총자산과의 차이 = 손익 + 새로 넣은 원금. 출금해도 줄지 않습니다(출금 누계로 옮겨짐)",
      cell: (w) => signedCell(w.week_change, true) },
    { key: "week_pl", header: "손익", group: "주간", sort: (w) => w.week_pl, cell: (w) => signedCell(w.week_pl) },
    { key: "week_twr", header: "%", group: "주간", sort: (w) => w.week_twr, cell: (w) => pctCell(w.week_twr) },
    { key: "cum_pl", header: "손익", group: "누적", sort: (w) => w.cum_pl, cell: (w) => signedCell(w.cum_pl) },
    { key: "twr", header: "TWR", group: "누적", sort: (w) => w.twr, cell: (w) => pctCell(w.twr) },
    { key: "excess", header: "KOSPI 대비", group: "누적", sort: (w) => w.excess, cell: (w) => pctCell(w.excess, view.base_tip) },
    ...PART_KEYS.map((key): Column<Week> => ({
      key, header: PART_HEAD[key], group: parts, sort: (w) => w[key], cell: (w) => amount(w, w[key]),
    })),
    { key: "week_flow", header: "주간 입출금", group: money, sort: (w) => w.week_flow,
      cell: (w) => (Math.round(w.week_flow) ? amount(w, w.week_flow, true) : { text: "" }) },
    { key: "principal", header: "원금", group: money, sort: (w) => w.principal,
      headerTitle: "새로 넣은 돈의 누계. 출금했던 돈을 다시 넣으면 원금이 아니라 출금 누계가 줄어듭니다",
      cell: (w) => amount(w, w.principal, false, w.principal_usd) },
  ];
}

export default function AssetsPage({ notices, onLoginRequired, onOpenLedger, onShowStock }: {
  notices: Record<string, Notice>; onLoginRequired: () => void; onOpenLedger: () => void;
  onShowStock: (ticker: string) => void;
}) {
  const { data, error, reload } = useServerData<Assets>(() => call("/api/assets"), noticeKey(notices.assets), onLoginRequired);
  const [tab, setTab] = useState<"week" | "pl" | "stock">("week");
  const [usd, setUsd] = useState(false);
  const [message, setMessage] = useState("");
  const [cashOpen, setCashOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [checking, setChecking] = useState(false);
  const [lastCheck, setLastCheck] = useState("");
  const view = data?.view ?? null;
  // The weeks newest first (user direction 2026-12-17; the server sends them oldest first, as
  // computed): the week in progress at the top, no scrolling to reach it.
  const weekRows = useMemo(() => (view ? [...view.table].reverse() : []), [view]);

  const weekCols = useMemo(() => (view ? weekColumns(view, usd) : []), [view, usd]);
  const monthCols = useMemo((): Column<Month>[] => view ? [
    { key: "label", header: "월", align: "center", cell: (m) => ({ text: m.label, bold: m.total_row }) },
    ...view.parts.map((p): Column<Month> => ({
      key: p, header: MONTH_HEAD[p] ?? p, cell: (m) => ({ ...krw(m[p] as number), bold: m.total_row }),
    })),
    { key: "sum", header: "합계", cell: (m) => ({ ...krw(m.sum), bold: m.total_row }) },
  ] : [], [view]);
  const stockCols = useMemo((): Column<Stock>[] => [
    { key: "name", header: "종목", align: "center", sort: (s) => s.name, cell: (s) => ({ text: s.name }),
      headerTitle: "더블클릭 · Enter · 길게 누르기 · 거래 보기 ›: Trading History에서 이 종목의 거래 보기" },
    { key: "ticker", header: "코드", align: "center", sort: (s) => s.ticker, cell: (s) => ({ text: s.ticker }) },
    { key: "realized", header: "실현 손익", sort: (s) => s.realized, cell: (s) => krw(s.realized) },
    { key: "unrealized", header: "평가 손익", sort: (s) => s.unrealized, cell: (s) => krw(s.unrealized) },
    { key: "dividend", header: "배당", sort: (s) => s.dividend, cell: (s) => krw(s.dividend) },
    { key: "sum", header: "합계", sort: (s) => s.sum, cell: (s) => krw(s.sum) },
  ], []);

  const act = async (what: string, work: () => Promise<string>) => {
    setBusy(true);
    try {
      setMessage(await work());
    } catch (e) {
      if (e instanceof LoginRequired) onLoginRequired();
      else setMessage(`${what} 실패 (${errorText(e)})`);
    } finally {
      setBusy(false);
    }
  };

  // 마감 값 바꾸기 (docs/ui.md 8.197): the window lists the weeks; the token is what it showed.
  const [recloseOpen, setRecloseOpen] = useState<{ diffs: Diff[]; token: string } | null>(null);
  const reclose = () => {
    if (view?.diffs.length) setRecloseOpen({ diffs: view.diffs, token: view.diffs_token });
  };
  const recloseNow = (shown: { diffs: Diff[]; token: string }) => {
    setRecloseOpen(null);
    void act("마감 갱신", async () => {
      // The token says what this confirmation showed: changed since, the server refuses (409).
      let out: { saved: number };
      try {
        out = await send<{ saved: number }>("/api/assets/snapshots",
          { weeks: shown.diffs.map((d) => d.week), token: shown.token });
      } catch (e) {
        if (!(e instanceof ApiError && e.status === 409)) throw e;
        await reload();
        return "마감 값이 그사이 다시 계산되었습니다. 바뀐 값을 확인한 뒤 다시 누르세요";
      }
      await reload();
      return `마감 값 ${out.saved}주 갱신`;
    });
  };

  // KIS 잔고 대조 (was KIS 잔고 확인, docs/ui.md 8.193): "조회 중…" while it runs, its outcome kept in its tooltip too.
  const runCheck = () => void act("KIS 잔고 대조", async () => {
    setChecking(true);
    try {
      const out = await send<{ error: string; pending: number; saved: number }>("/api/cash-check/run");
      const text = out.error ? `KIS 잔고 대조 실패 (${out.error})`
        : out.pending ? `입출금 ${out.pending}건 확인 필요`
        : (out.saved ? `이자 ${out.saved}건 자동 기록 · ` : "") + "입출금: 장부와 KIS 잔고가 일치합니다";
      setLastCheck(`${new Date().toTimeString().slice(0, 5)} ${text}`);
      if (out.error) return text;
      await reload();
      if (out.pending) setCashOpen(true);
      return text;
    } finally {
      setChecking(false);
    }
  });

  if (!data) return <div className="center">{error ? `Total Asset을 불러오지 못했습니다 (${error})` : "불러오는 중..."}</div>;
  const pending = data.cash_pending;
  const alerts = alertParts(view?.diffs.length ?? 0, pending);
  return (
    <div className="page assets-page">
      <div className="subtabs">
        <div className="subtab-bar">
          {([["week", "주간"], ["pl", "손익 분해"], ["stock", "종목별"]] as const).map(([key, label]) => (
            <button key={key} className={tab === key ? "subtab on" : "subtab"} onClick={() => setTab(key)}>{label}</button>
          ))}
        </div>
        <span className="muted">{view?.rate_label ?? "매매기준율: -"}</span>
        <span className="spacer" />
        <button className="toolbar-btn" disabled={busy} onClick={runCheck}
                title={`KIS의 예수금 · CMA 잔고를 읽어 입출금 장부와 맞춰 봅니다.${lastCheck ? `\n최근: ${lastCheck}` : ""}`}>
          {checking ? "조회 중…" : "KIS 잔고 대조"}</button>
        {/* The weekly table's only: hidden on the other sub-tabs, its place kept so no button moves (8.188). */}
        <button className={usd ? "toolbar-btn on" : "toolbar-btn"} onClick={() => setUsd((v) => !v)}
                style={{ visibility: tab === "week" ? "visible" : "hidden" }} aria-hidden={tab !== "week"}
                tabIndex={tab === "week" ? 0 : -1}
                title={`주간 표의 구성 · 자금 칸을 원화 ↔ 달러로 전환.\n누르면: ${usd ? "KRW" : "USD"}`}>
          구성 통화({usd ? "USD" : "KRW"})
        </button>
        <button className="toolbar-btn" onClick={onOpenLedger} title="입출금 장부 창을 엽니다">입출금 장부</button>
      </div>
      <AlertLine items={alerts.map((a) => ({ ...a, disabled: a.key === "reclose" && busy,
                                            onAction: a.key === "reclose" ? reclose : () => setCashOpen(true) }))} />
      {!view ? (
        <div className="center">
          {data.error ? `총자산을 계산하지 못했습니다 (${data.error}). 서버가 다시 시도합니다.` : "서버가 총자산을 계산하는 중입니다..."}
        </div>
      ) : tab === "week" ? (
        <DataTable columns={weekCols} rows={weekRows} rowKey={(w) => w.date} empty="기록이 없습니다" />
      ) : tab === "pl" ? (
        <div className="fit-wrap" title={view.pl_tip}>
          <DataTable columns={monthCols} rows={view.months} rowKey={(m) => m.label} sortable={false} className="fit-content" />
        </div>
      ) : (
        <div className="fit-wrap">
          <DataTable columns={stockCols} rows={view.stocks} rowKey={(s) => s.ticker + s.name} className="fit-content"
                     initialSort={{ key: "sum", desc: true }} onActivate={(s) => onShowStock(s.ticker)}
                     rowTitle={() => "더블클릭: Trading History에서 이 종목의 거래 보기"}
                     rowAction={{ label: "거래 보기 ›", run: (s) => onShowStock(s.ticker) }} />
        </div>
      )}
      <footer className="footer">
        <span>최근 계산 {data.updated_at?.slice(11, 16) ?? "-"}</span>
        {view?.note && <span className="footer-warn">{view.note}</span>}
        {data.error && <span className="footer-error">{data.error}</span>}
        {error && <span className="footer-error">서버 연결 끊김 ({error})</span>}
        <span className="spacer" />
        <span className="muted">{message}</span>
      </footer>
      {recloseOpen && (
        <ConfirmDialog title="마감 값 바꾸기" action="마감 값 바꾸기" danger busy={busy} className="reclose-dialog"
                       onCancel={() => setRecloseOpen(null)} onConfirm={() => recloseNow(recloseOpen)}>
          <div>마감한 주 {recloseOpen.diffs.length}개의 저장된 값이 지금 계산과 다릅니다. 지금 값으로 바꿉니다.</div>
          <DataTable columns={DIFF_COLS} rows={recloseOpen.diffs} rowKey={(d) => d.week} sortable={false} className="fit-content" />
        </ConfirmDialog>
      )}
      {cashOpen && (
        <CashCheckDialog onClose={() => { setCashOpen(false); void reload(); }}
                         onLoginRequired={onLoginRequired} onRecorded={setMessage} />
      )}
    </div>
  );
}
