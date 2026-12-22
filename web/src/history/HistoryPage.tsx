// Trading History (ported from the desktop's ui/history_tab.py TradingHistoryTab): the stock account -- its KPI
// strip, every lot newest buy first (held and sold together) with live prices, the month
// summary rows, the KIS 체결 조회 (a preview of the new executions, saved only on 추가) and
// 거래 추가. Trades are read-only (docs/ui.md 8.54): a double-click on a stock still held
// opens its MA chart.
import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError, call, errorText, LoginRequired, newRequestId, send, type Notice, type Row } from "../api";
import { amountColor, fixed, namedColor, pctColor, signed } from "../numbers";
import * as T from "../theme";
import DataTable, { type Cell, type Column } from "../ui/DataTable";
import { menuLabel } from "../ui/menu";
import MenuButton from "../ui/MenuButton";
import KpiStrip from "../ui/KpiStrip";
import Modal from "../ui/Modal";
import { noticeKey, useServerData } from "../useServerData";
import { todayIso } from "../assets/EntryDialog";
import { filterTrades, positionCells, stockFilterLabel, withMonthRows, type TableRow, type Trade, type Value } from "./rows";
import WeeklyView from "./WeeklyView";
import type { Mode as WeeklyMode } from "./weekly";
import "./history.css";import ConfirmDialog from "../ui/ConfirmDialog";import AlertLine from "../ui/AlertLine";
import FilterBar from "../ui/FilterBar";



interface Kpi { key: string; label: string; text: string; color: string | null; tooltip: string }
interface History {
  version: number; updated_at: string | null; error: string; message: string; loaded: boolean; kpis: Kpi[][];
  rows: Trade[]; held: string[]; kis_busy: boolean; preview_waiting: boolean; markets: string[];
}
interface PreviewRow {
  date: string; side: string; side_label: string; name: string; ticker: string; qty: number; price: number;
  amount: number; note: string; applied: boolean;
}
interface Preview {
  status: "preview" | "none" | "error" | "busy"; message: string; token?: string; head?: string; rows?: PreviewRow[];
  warnings?: string[]; applicable?: boolean; note?: string; cash_pending?: number;
}

const DASH: Cell = { text: "—", className: "dash" };
const LOADING: Cell = { text: "조회 중", className: "dash" };

function amount(v: number | null | undefined): Cell {
  return v === null || v === undefined ? DASH : { text: fixed(v) };
}
/** A percentage (5.3 for 5.3%): colored by the rate as shown, so "+0.0%" stays plain (docs/ui.md 8.73). */
function pct(v: Value): Cell {
  if (v === "loading") return LOADING;
  return v === null ? DASH : { text: `${signed(v, 1)}%`, color: pctColor(v / 100) };
}
/** An amount colored by the won shown, so "0" stays plain (8.73). */
function signedAmount(v: Value): Cell {
  if (v === "loading") return LOADING;
  return v === null ? DASH : { text: fixed(v), color: amountColor(v) };
}
function plain(v: Value): Cell {
  if (v === "loading") return LOADING;
  return v === null ? DASH : { text: fixed(v) };
}

/** The rows a KIS cash check left wait on Total Asset's 입출금 button (docs/ui.md 8.66). */
function cashNote(pending: number | undefined): string {
  return pending ? ` · 입출금 ${pending}건 확인 필요 (Total Asset의 입출금 버튼)` : "";
}

function columns(hideStale: boolean): Column<TableRow>[] {
  const t = (row: TableRow) => (row as { trade: Trade }).trade;
  const col = (key: string, header: string, group: string, cell: (tr: Trade) => Cell,
               align: "left" | "center" | "right" = "right", width?: number): Column<TableRow> =>
    ({ key, header, group, align, width, cell: (row) => cell(t(row)) });
  const sold = (cell: (tr: Trade) => Cell) => (tr: Trade) => (tr.kind === "closed" ? cell(tr) : DASH);
  const pos = (pick: (p: ReturnType<typeof positionCells>) => Cell) => (tr: Trade) => pick(positionCells(tr, hideStale));
  const splitTip = (tr: Trade) => (tr.split && tr.split !== 1
    ? `분할 보정 ×${tr.split}: 기록은 ${fixed(tr.recorded_qty ?? 0)}주 @ ${fixed(tr.recorded_price ?? 0)}` : undefined);
  return [
    { ...col("company", "종목", "거래", (tr) => ({
      node: <span className="trade-name"><span className={`state-dot ${tr.kind}`} />{tr.company}
        <span className={`state-badge ${tr.kind}`}>{tr.kind === "open" ? "보유" : "매도"}</span></span>,
    }), "left", 190), headerTitle: "더블클릭 · Enter · 길게 누르기: 이평 차트 (보유 매수 ★, 매도한 거래의 매수 ▲ · 매도 ▼)" },
    col("market", "시장", "거래", (tr) => ({ text: tr.market }), "center"),
    col("ticker", "코드", "거래", (tr) => ({ text: tr.ticker }), "center"),
    col("buy_date", "날짜", "매수", (tr) => ({ text: tr.buy_date }), "center"),
    col("buy_price", "가격", "매수", (tr) => ({ text: fixed(tr.buy_price), title: splitTip(tr) })),
    col("buy_qty", "수량", "매수", (tr) => ({ text: fixed(tr.qty), title: splitTip(tr) })),
    col("buy_amount", "금액", "매수", (tr) => amount(tr.buy_amount)),
    col("sell_date", "날짜", "매도", sold((tr) => (tr.sell_date ? { text: tr.sell_date } : DASH)), "center"),
    col("sell_days", "일수", "매도", sold((tr) => amount(tr.days_held ?? 0))),
    col("sell_price", "가격", "매도", sold((tr) => amount(tr.sell_price ?? 0))),
    col("sell_qty", "수량", "매도", sold((tr) => amount(tr.sell_qty ?? 0))),
    col("sell_amount", "금액", "매도", sold((tr) => amount(tr.sell_amount ?? 0))),
    col("sell_pl", "손익", "매도", sold((tr) => signedAmount(tr.pl ?? 0))),
    col("sell_pl_pct", "손익(%)", "매도", sold((tr) => pct(tr.pl_pct ?? 0))),
    col("pos_days", "일수", "보유", pos((p) => plain(p.days))),
    col("pos_price", "가격", "보유", pos((p) => plain(p.price))),
    col("pos_pl", "손익", "보유", pos((p) => signedAmount(p.pl))),
    col("pos_pl_pct", "손익(%)", "보유", pos((p) => pct(p.plPct))),
    col("p5", "1주", "과거 수익률", pos((p) => pct(p.w1))),
    col("p10", "2주", "과거 수익률", pos((p) => pct(p.w2))),
    col("p20", "1개월", "과거 수익률", pos((p) => pct(p.m1))),
  ];
}

function MonthLine({ row }: { row: TableRow }) {
  if (row.type !== "month") return null;
  const s = row.summary;
  const field = (label: string, value: string, color: string = T.TEXT) => (
    <span className="month-field"><span className="muted">{label}</span> <b style={{ color }}>{value}</b></span>
  );
  return (
    <span className="month-line">
      <span className="month-name">{s.month}</span>
      {field("거래 수", String(s.trades))}
      {field("매수", fixed(s.buyAmount))}
      {field("손익", signed(s.pl), amountColor(s.pl) ?? T.FLAT)}
      {field("승률", s.winRate === null ? "—" : `${s.winRate.toFixed(0)}%`)}
    </span>
  );
}

function KisDialog({ preview, onApply, onCancel, busy, error }: {
  preview: Preview; onApply: () => void; onCancel: () => void; busy: boolean;
  /** Why the last 추가 was refused ("" for none): shown in the window, not only in the footer. */
  error: string;
}) {
  // While 추가 is under way the window stays (a cancel then would race the save).
  const cancel = () => { if (!busy) onCancel(); };
  return (
    <Modal title="KIS 체결 반영" onClose={cancel} className="kis-dialog" footer={preview.applicable ? <>
      {error && <span className="lead page-error" title={error}>{error}</span>}
      <button disabled={busy} onClick={cancel}>취소</button>
      <button className="primary" disabled={busy} onClick={onApply}>{busy ? "추가 중..." : "추가"}</button>
    </> : <button disabled={busy} onClick={cancel}>닫기</button>}>
      <div>{preview.head}</div>
      <div className="data-table-wrap">
        <table className="data-table">
          <thead><tr>{["날짜", "구분", "종목명", "코드", "수량", "가격", "금액", "반영"].map((h) => <th key={h}>{h}</th>)}</tr></thead>
          <tbody>
            {preview.rows?.map((r, i) => (
              <tr key={i} className={r.applied ? undefined : "held-back"}>
                <td style={{ textAlign: "center" }}>{r.date}</td>
                <td style={{ textAlign: "center" }}>{r.side_label}</td>
                <td style={{ textAlign: "left" }}>{r.name}</td>
                <td style={{ textAlign: "center" }}>{r.ticker}</td>
                <td style={{ textAlign: "right" }}>{fixed(r.qty)}</td>
                <td style={{ textAlign: "right" }}>{fixed(r.price)}</td>
                <td style={{ textAlign: "right" }}>{fixed(r.amount)}</td>
                <td style={{ textAlign: "left" }} className="wrap" title={r.note}>{r.note}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {!preview.rows?.length && <div className="data-table-empty">새 체결이 없습니다</div>}
      </div>
      {!!preview.warnings?.length && (
        <div className="kis-warnings">{preview.warnings.map((w, i) => <div key={i}>• {w}</div>)}</div>
      )}
      <div className="faint">{preview.note}</div>
    </Modal>
  );
}

function AddTradeDialog({ markets, onClose, onLoginRequired, onSaved }: {
  markets: string[]; onClose: () => void; onLoginRequired: () => void; onSaved: (text: string) => void;
}) {
  const [values, setValues] = useState({ market: markets[0] ?? "KOSPI", ticker: "", buy_date: todayIso(), buy_price: "", qty: "", buy_amount: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);        // set at once: a fast second submit sees it before a re-render
  // The confirmed request whose answer did not come: the same fields sent again reuse its id,
  // so the server saves the buy once (code review/codex.md 2026-12-17 P0).
  const unanswered = useRef<{ fields: string; id: string } | null>(null);
  const set = (key: keyof typeof values) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setValues((v) => ({ ...v, [key]: e.target.value }));
  // The server's summary, asked before anything is saved, shown in the app's window (docs/ui.md 8.197) with the
  // fields it was asked for: 저장 saves those, whatever was typed since.
  const [check, setCheck] = useState<{ summary: string; values: typeof values } | null>(null);
  const guard = async (work: () => Promise<void>) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      await work();
    } catch (err) {
      if (err instanceof LoginRequired) onLoginRequired();
      else setError(err instanceof ApiError && err.status === 422 ? err.message : `거래를 저장하지 못했습니다 (${errorText(err)})`);
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    void guard(async () => {
      // The server checks the fields and looks the ticker up; nothing is saved without the confirmation.
      const got = await send<{ summary: string }>("/api/history/trades", { ...values, confirm: false });
      setCheck({ summary: got.summary, values: { ...values } });
    });
  };
  const save = (shown: typeof values) => {
    setCheck(null);
    void guard(async () => {
      const fields = JSON.stringify(shown);
      if (unanswered.current?.fields !== fields) unanswered.current = { fields, id: newRequestId() };
      await send("/api/history/trades", { ...shown, confirm: true, request_id: unanswered.current.id });
      unanswered.current = null;
      onSaved(`거래 추가: ${shown.ticker.toUpperCase()}`);
      onClose();
    });
  };
  const close = () => { if (!busyRef.current) onClose(); };
  return (
    <Modal title="거래 추가" onClose={close} className="entry-dialog">
      {check && (
        <ConfirmDialog title="거래 저장 확인" action="저장" onCancel={() => setCheck(null)} onConfirm={() => save(check.values)}>
          <div className="pre-line">{check.summary}</div>
        </ConfirmDialog>
      )}
      <form onSubmit={submit} className="dialog-body">
        <div className="form-grid">
          <label>시장:</label>
          <select value={values.market} onChange={set("market")}>
            {markets.map((m) => <option key={m} value={m}>{m === "US" ? "미국" : m}</option>)}
          </select>
          <label>종목코드:</label>
          <input autoFocus placeholder="종목코드 (예: 005930, QQQM)" value={values.ticker} onChange={set("ticker")} />
          <label>매수일:</label>
          <input type="date" max={todayIso()} value={values.buy_date} onChange={set("buy_date")} required />
          <label>매수가:</label>
          <input value={values.buy_price} onChange={set("buy_price")} inputMode="decimal" />
          <label>매수 수량:</label>
          <input value={values.qty} onChange={set("qty")} inputMode="decimal" />
          <label>매수 금액:</label>
          <input placeholder="비우면 자동 계산" value={values.buy_amount} onChange={set("buy_amount")} inputMode="decimal" />
        </div>
        <div className={error ? "form-hint error pre-line" : "form-hint"}>
          {error || "KIS 체결 조회가 가져오지 못하는 거래(예: 미국 주식)만 직접 추가합니다. 저장한 거래는 수정 · 삭제할 수 없습니다."}
        </div>
        <div className="dialog-foot">
          <button type="button" disabled={busy} onClick={close}>취소</button>
          <button type="submit" className="primary" disabled={busy}>{busy ? "확인 중..." : "저장"}</button>
        </div>
      </form>
    </Modal>
  );
}

export default function HistoryPage({ notices, onLoginRequired, onOpenChart, stockFilter, onClearFilter }: {
  notices: Record<string, Notice>; onLoginRequired: () => void; onOpenChart: (row: Row) => void;
  /** A ticker Total Asset's 종목별 asked for ("" for none): only its trades show. */
  stockFilter: string; onClearFilter: () => void;
}) {
  const { data, error, reload } = useServerData<History>(() => call("/api/history"), noticeKey(notices.history), onLoginRequired);
  const [byMonth, setByMonth] = useState(false);
  const [hideStale, setHideStale] = useState(true);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);        // one KIS request at a time, checked before any re-render
  const [kisError, setKisError] = useState("");
  const [note, setNote] = useState("");
  const [lastKis, setLastKis] = useState("");
  const [kisFail, setKisFail] = useState("");     // the last KIS 체결 조회's error, until the next one
  const [tab, setTab] = useState<"trades" | "weekly">("trades");     // docs/ui.md 8.221
  const [weeklyMode, setWeeklyMode] = useState<WeeklyMode>("wk");
  // Total Asset's 종목별 asks for one stock's trades: they are on 거래 내역.
  useEffect(() => { if (stockFilter) setTab("trades"); }, [stockFilter]);

  const cols = useMemo(() => columns(hideStale), [hideStale]);
  const rows = useMemo((): TableRow[] => {
    const shown = filterTrades(data?.rows ?? [], stockFilter, true);
    return byMonth ? withMonthRows(shown) : shown.map((trade) => ({ type: "trade", trade }));
  }, [data?.rows, stockFilter, byMonth]);
  // A stock filter keeps the columns as wide as the whole book makes them (docs/ui.md 8.212).
  const sizeRows = useMemo((): TableRow[] | undefined => (stockFilter
    ? (data?.rows ?? []).map((trade) => ({ type: "trade", trade })) : undefined), [data?.rows, stockFilter]);

  /** One KIS request at a time: a second while one is under way is ignored, and busy ends only
   *  with the request that set it. `onError` takes a failure first (true: handled). */
  const guard = async (work: () => Promise<void>, onError?: (e: unknown) => boolean) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    try {
      await work();
    } catch (e) {
      if (e instanceof LoginRequired) onLoginRequired();
      else if (e instanceof ApiError && e.status === 409) { setPreview(null); setNote("체결 목록이 바뀌었습니다. KIS 체결 조회를 다시 실행하세요."); }
      else if (!onError?.(e)) setNote(errorText(e));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };

  const kisQuery = () => guard(async () => {
    setKisFail("");
    setNote("KIS에서 예수금·체결 내역 조회 중...");
    const out = await send<Preview>("/api/history/kis/preview");
    setLastKis(`${new Date().toTimeString().slice(0, 5)} ${out.status === "preview" ? "새 체결 미리보기" : out.message}`);
    // An error is the alert line's (docs/ui.md 8.197, 8.200), not the footer's: the footer keeps outcomes.
    setNote(out.status === "preview" || out.status === "error" ? "" : out.message + cashNote(out.cash_pending));
    if (out.status === "preview") { setKisError(""); setPreview(out); }
    else if (out.status === "error") setKisFail(out.message);
    await reload();
  }, (e) => { setNote(""); setKisFail(errorText(e)); return true; });
  const kisApply = () => guard(async () => {
    setKisError("");
    const out = await send<{ message: string; cash_pending: number }>("/api/history/kis/apply", { token: preview!.token });
    setPreview(null);
    setNote(out.message + cashNote(out.cash_pending));
    await reload();
  }, (e) => {
    // A refusal (422) or KIS / the server unavailable (503), or no answer: said in the window, which stays.
    const text = e instanceof ApiError && (e.status === 422 || e.status === 503) ? e.message : `추가하지 못했습니다 (${errorText(e)})`;
    setKisError(text);
    setNote(text);
    return true;
  });
  const kisCancel = () => {
    if (busyRef.current) return;        // 추가 under way: its answer closes the window
    const token = preview?.token;
    setPreview(null);
    setKisError("");
    if (token) void guard(async () => { await send("/api/history/kis/cancel", { token }); });
  };

  const activate = (row: TableRow) => {
    if (row.type !== "trade") return;
    const tr = row.trade;
    // Held and sold rows alike open the MA chart; it marks the sold lots' buys and sells (docs/ui.md 8.194).
    if (tr.ticker) onOpenChart({ ticker: tr.ticker, name: tr.company || tr.ticker, market: tr.market || "" } as Row);
    else setNote("거래 기록은 수정할 수 없습니다 (키움 거래내역 대조 완료 · 이후는 KIS 체결 조회로 기록)");
  };

  const filterName = stockFilterLabel(data?.rows ?? [], stockFilter);
  if (!data) return <div className="center">{error ? `Trading History를 불러오지 못했습니다 (${error})` : "불러오는 중..."}</div>;
  const kpis = data.kpis.map((group) => group.map((c) => ({
    key: c.key, caption: c.label, value: c.text, color: namedColor(c.color), title: c.tooltip || undefined,
  })));
  const subtabs = (
    <div className="subtabs">
      <div className="subtab-bar">
        {([["trades", "거래 내역"], ["weekly", "주간 수익률"]] as const).map(([key, label]) => (
          <button key={key} className={tab === key ? "subtab on" : "subtab"} onClick={() => setTab(key)}>{label}</button>
        ))}
      </div>
      {tab === "weekly" && <>
        <span className="muted">건별 주간 · 누적 수익률 (금요일 종가 기준, 보유 중은 현재가)</span>
        <span className="spacer" />
        {([["wk", "주간 수익률"], ["cum", "누적 수익률"]] as const).map(([key, label]) => (
          <button key={key} className={weeklyMode === key ? "toolbar-btn on" : "toolbar-btn"} onClick={() => setWeeklyMode(key)}
                  title={key === "wk" ? "그 주의 수익률: 이번 주 기준일 평가액 ÷ 지난주 기준일 평가액 − 1 (첫 주는 매수 금액 대비)"
                                      : "매수 이후 누적 수익률: (평가액 − 매수 금액) ÷ 매수 금액"}>{label}</button>
        ))}
      </>}
    </div>
  );
  if (tab === "weekly") {
    return (
      <div className="page history-page">
        {subtabs}
        <WeeklyView notices={notices} mode={weeklyMode} onLoginRequired={onLoginRequired} />
      </div>
    );
  }
  return (
    <div className="page history-page">
      {subtabs}
      <div className="history-toolbar">
        <KpiStrip groups={kpis} cellWidth={112} />
        <span className="spacer" />
        {/* One menu for the order and the sold lots' price (docs/ui.md 8.189; was 보기(…) and 시세(…)). */}
        <MenuButton label={menuLabel("보기")} on={byMonth || !hideStale} ariaLabel="보기"
                    title={"정렬 — 매수순: 보유·매도 완료 구분 없이 최근 매수가 위 / 매수월별: 매수순 + 매수한 달의 요약 행"
                           + " (손익이 생긴 달은 Total Asset의 손익 분해)\n매도 후 현재가 — 30일간: 매도 후 30일이 지난 거래는 현재가를 숨김 / 계속 표시"}
                    groups={[
                      { label: "정렬", items: [{ key: "buy", label: "매수순", checked: !byMonth },
                                               { key: "month", label: "매수월별", checked: byMonth }] },
                      { label: "매도 후 현재가", items: [{ key: "30d", label: "30일간", checked: hideStale },
                                                        { key: "always", label: "계속 표시", checked: !hideStale }] },
                    ]}
                    onPick={(key) => {
                      if (key === "buy" || key === "month") setByMonth(key === "month");
                      else setHideStale(key === "30d");
                    }} />
        {/* KIS 체결 조회 (was KIS 체결 조회, docs/ui.md 8.193): "조회 중…" while it runs, its outcome in the tooltip too. */}
        <button className="toolbar-btn" disabled={busy || data.kis_busy} onClick={() => void kisQuery()}
                title={`KIS 계좌의 새 체결 내역과 예수금·CMA 잔고를 가져와 확인 후 반영합니다${lastKis ? `\n최근: ${lastKis}` : ""}`}>
          {busy || data.kis_busy ? "조회 중…" : "KIS 체결 조회"}</button>
        <button className="toolbar-btn primary" onClick={() => setAdding(true)} title="거래 추가 창을 엽니다">거래 추가</button>
      </div>
      {/* What needs a look, under the toolbar (docs/ui.md 8.200): a preview not confirmed, the last query's error. */}
      <AlertLine items={[
        { key: "preview", text: data.preview_waiting && !preview && !busy ? "확인하지 않은 KIS 체결 조회 미리보기가 있어 자동 반영을 미루는 중" : "",
          action: "다시 조회", onAction: () => void kisQuery(), disabled: data.kis_busy,
          title: "다른 창이나 브라우저에서 연 미리보기가 확인을 기다립니다. 다시 조회해 확인하거나 취소하세요" },
        { key: "kis", text: kisFail && `KIS 체결 조회 실패: ${kisFail}`, action: "다시 조회", onAction: () => void kisQuery(),
          disabled: busy || data.kis_busy },
      ]} />
      {/* Right over the table it filters (docs/ui.md 8.194, 8.200; was a "005930 ✕" button among the toolbar's). */}
      <FilterBar items={stockFilter ? [{ key: "stock", text: `${filterName} 거래만 표시 중`, action: "전체 보기",
                                         onAction: onClearFilter, title: `코드 ${stockFilter}` }] : []} />
      <DataTable columns={cols} rows={rows} sizeRows={sizeRows} sortable={false} onActivate={activate} className="history-table"
                 rowKey={(row, i) => (row.type === "trade" ? `t${row.trade.orig_key ?? row.trade.id ?? i}` : `m${row.summary.month}`)}
                 fullRow={(row) => (row.type === "month" ? <MonthLine row={row} /> : null)}
                 empty={data.loaded ? "거래 기록이 없습니다" : "서버가 거래 기록을 불러오는 중입니다..."} />
      <footer className="footer">
        <span>거래 {data.rows.length.toLocaleString()}건 · 보유 {data.held.length}종목</span>
        <span>최근 시세 {data.updated_at?.slice(11, 16) ?? "-"}</span>
        {data.error && <span className="footer-error">{data.error}</span>}
        {error && <span className="footer-error">서버 연결 끊김 ({error})</span>}
        <span className="spacer" />
        <span className="muted message" title={note || data.message}>{note || data.message}</span>
      </footer>
      {preview && <KisDialog preview={preview} busy={busy} error={kisError} onApply={() => void kisApply()} onCancel={kisCancel} />}
      {adding && (
        <AddTradeDialog markets={data.markets} onClose={() => setAdding(false)} onLoginRequired={onLoginRequired}
                        onSaved={(text) => { setNote(text); void reload(); }} />
      )}
    </div>
  );
}
