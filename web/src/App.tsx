// The web app's shell: the login, then the tabs (Dashboard first, as the desktop opens).
// The Trading Universe's rows come from GET /api/universe; the server's WebSocket says when
// a state changed (every minute's refresh, a write) and the page that shows it fetches again.
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { api, LoginRequired, watchServer, type Notice, type Row, type Universe } from "./api";
import { createGate } from "./requests";
import UniverseTable from "./universe/UniverseTable";
import { retryText } from "./universe/retry";
import { nextStatus, statusOf, type Highlights } from "./universe/status";
import "./ui/ui.css";
// The chart (ECharts) is loaded the first time a chart opens, not with the table.
const MaChart = lazy(() => import("./chart/MaChart"));
// The other tabs are loaded when first opened.
const DashboardPage = lazy(() => import("./dashboard/DashboardPage"));
const AssetsPage = lazy(() => import("./assets/AssetsPage"));
const LedgerDialog = lazy(() => import("./assets/LedgerDialog"));
const HistoryPage = lazy(() => import("./history/HistoryPage"));
const StrategyPage = lazy(() => import("./strategy/StrategyPage"));

const TABS = [["dashboard", "Dashboard"], ["universe", "Trading Universe"], ["history", "Trading History"],
              ["assets", "Total Asset"], ["strategy", "Strategy"]] as const;
type TabKey = (typeof TABS)[number][0];

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

const RETRY_MS = 5000;

function Login({ onDone }: { onDone: () => void }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await api.login(password);
      onDone();
    } catch (e) {
      // A 401 is the password; anything else (the server down, a proxy's 502) is not.
      setError(e instanceof LoginRequired ? "비밀번호가 맞지 않습니다" : `서버에 연결하지 못했습니다 (${errorText(e)})`);
    }
  };
  return (
    <form className="login" onSubmit={submit}>
      <div className="login-title">Nexus Trading</div>
      <input type="password" autoFocus placeholder="비밀번호" value={password} onChange={(e) => setPassword(e.target.value)} />
      <button className="primary" type="submit">로그인</button>
      {error && <div className="login-error">{error}</div>}
    </form>
  );
}

function withStatus(cur: Highlights, ticker: string, status: string): Highlights {
  const next = { ...cur };
  if (status === "On" || status === "Tg") next[ticker] = status;
  else delete next[ticker];
  return next;
}

function timeText(iso: string | null): string {
  return iso ? iso.slice(11, 16) : "-";
}

export default function App() {
  const [authed, setAuthed] = useState<boolean | null>(null);
  const [data, setData] = useState<Universe | null>(null);
  const [search, setSearch] = useState("");
  const [atrPeriod, setAtrPeriod] = useState(20);
  const [chartRow, setChartRow] = useState<Row | null>(null);
  const [tab, setTab] = useState<TabKey>("dashboard");
  // The last notice of each type the server sent ("universe", "assets", ...): the pages' cue to fetch.
  const [notices, setNotices] = useState<Record<string, Notice>>({});
  const [ledgerOpen, setLedgerOpen] = useState(false);
  // Total Asset's 종목별 double-click: Trading History shows that ticker's trades only.
  const [stockFilter, setStockFilter] = useState("");

  // Why the last request for the rows failed ("" when it did not), and how many have in a row.
  const [loadError, setLoadError] = useState("");
  const [failures, setFailures] = useState(0);
  // Answers are taken in the order the requests were sent, and never across a logout
  // (requests.ts): a GET still under way when the user logged out brought the table back,
  // and a slow answer could put older rows over newer ones.
  const gate = useRef(createGate()).current;
  // The version, the server's error text and its retry status of the rows shown; null: fetch at the next notice.
  const shown = useRef<{ version: number; error: string; status: string } | null>(null);
  // The notice's status as last heard: the answer to the GET it caused is shown under it.
  const heardStatus = useRef("");

  // The rows' status (docs/ui.md 1.7); asked at the login and when another browser changes one.
  const [highlights, setHighlights] = useState<Highlights>({});
  const [statusError, setStatusError] = useState("");

  const signOut = useCallback(() => {
    gate.reset();
    shown.current = null;
    setHighlights({});
    setStatusError("");
    setData(null);
    setChartRow(null);
    setLedgerOpen(false);
    setNotices({});
    setLoadError("");
    setFailures(0);
    setAuthed(false);
  }, [gate]);

  const load = useCallback(async () => {
    const ticket = gate.begin();
    try {
      const got = await api.universe();
      if (!ticket.take()) return;
      shown.current = { version: got.version, error: got.error, status: heardStatus.current };
      setData(got);
      setLoadError("");
      setFailures(0);
      setAuthed(true);
    } catch (e) {
      if (!ticket.live()) return;
      if (e instanceof LoginRequired) { signOut(); return; }
      if (!ticket.take()) return;
      shown.current = null;
      setLoadError(errorText(e));
      setFailures((n) => n + 1);
    }
  }, [gate, signOut]);

  useEffect(() => { void load(); }, [load]);

  // Until the first answer there is no WebSocket to say "ask again": ask every few seconds.
  useEffect(() => {
    if (authed !== null || !loadError) return;
    const timer = window.setTimeout(() => void load(), RETRY_MS);
    return () => window.clearTimeout(timer);
  }, [authed, loadError, failures, load]);

  const loadHighlights = useCallback(async () => {
    try {
      setHighlights(await api.highlights());
    } catch (e) {
      if (e instanceof LoginRequired) signOut();
    }
  }, [signOut]);

  useEffect(() => { if (authed) void loadHighlights(); }, [authed, loadHighlights]);

  const cycleStatus = useCallback(async (ticker: string) => {
    // Shown at once, then the server's answer (it saves custom_settings.json).
    setHighlights((cur) => withStatus(cur, ticker, nextStatus(statusOf(cur, ticker))));
    try {
      const got = await api.cycleHighlight(ticker);
      setHighlights((cur) => withStatus(cur, ticker, got.status));
      setStatusError("");
    } catch (e) {
      if (e instanceof LoginRequired) { signOut(); return; }
      setStatusError(`상태를 저장하지 못했습니다 (${errorText(e)})`);
      void loadHighlights();
    }
  }, [loadHighlights, signOut]);

  useEffect(() => {
    if (!authed) return;
    // A failure, a recovery or a retry changes the error text or the status without new rows: fetch for those too.
    return watchServer((notice) => {
      setNotices((prev) => ({ ...prev, [notice.type]: notice }));
      if (notice.type === "highlights") { void loadHighlights(); return; }   // another browser pressed a status button
      if (notice.type !== "universe") return;
      const version = notice.version as number;
      const error = (notice.error as string) ?? "";
      const status = (notice.status as string) ?? "";
      heardStatus.current = status;
      if (shown.current?.version !== version || shown.current.error !== error || shown.current.status !== status) {
        void load();
      }
    }, signOut);
  }, [authed, load, signOut, loadHighlights]);

  const logout = async () => {
    try {
      await api.logout();
    } catch {
      // The page forgets the rows either way; the cookie then ends with its 30 days.
    }
    signOut();
  };

  if (authed === null) {
    if (!loadError) return <div className="center">연결 중...</div>;
    return (
      <div className="center">
        <div className="connect-error">
          <div>서버에 연결하지 못했습니다 ({loadError})</div>
          <div className="muted">{RETRY_MS / 1000}초마다 다시 시도합니다</div>
          <button className="primary" onClick={() => void load()}>다시 시도</button>
        </div>
      </div>
    );
  }
  if (!authed) return <Login onDone={() => void load()} />;

  const stocks = data?.rows.filter((r) => !r.is_index).length ?? 0;
  const retry = retryText(data?.retry);
  return (
    <div className="app">
      <header className="app-header">
        <span className="app-title">Nexus Trading</span>
        <nav className="tabs">
          {TABS.map(([key, label]) => (
            <button key={key} className={tab === key ? "tab on" : "tab"} onClick={() => setTab(key)}>{label}</button>
          ))}
        </nav>
        <span className="spacer" />
        <button onClick={() => void logout()}>로그아웃</button>
      </header>
      <Suspense fallback={<div className="center">불러오는 중...</div>}>
        {tab === "dashboard" && (
          <DashboardPage notices={notices} onLoginRequired={signOut} onOpenLedger={() => setLedgerOpen(true)} />
        )}
        {tab === "assets" && (
          <AssetsPage notices={notices} onLoginRequired={signOut} onOpenLedger={() => setLedgerOpen(true)}
                      onShowStock={(ticker) => { setStockFilter(ticker); setTab("history"); }} />
        )}
        {tab === "history" && (
          <HistoryPage notices={notices} onLoginRequired={signOut} onOpenChart={setChartRow} stockFilter={stockFilter}
                       onClearFilter={() => setStockFilter("")} />
        )}
        {tab === "strategy" && <StrategyPage notices={notices} onLoginRequired={signOut} />}
        {ledgerOpen && <LedgerDialog onClose={() => setLedgerOpen(false)} onLoginRequired={signOut} />}
      </Suspense>
      {tab === "universe" && (<>
        <div className="toolbar">
          <input className="search" placeholder="종목명 · 코드 검색" value={search} onChange={(e) => setSearch(e.target.value)} />
          <label className="check">
            ATR 기간
            <select value={atrPeriod} onChange={(e) => setAtrPeriod(Number(e.target.value))}>
              <option value={14}>14일</option>
              <option value={20}>20일</option>
            </select>
          </label>
          <span className="spacer" />
          <span className="muted">{data?.markets.join(" · ")}</span>
        </div>
        {data && !data.loaded ? (
          <div className="center">
            {retry || (data.error ? `Universe를 불러오지 못했습니다 (${data.error}). 서버가 다시 시도합니다.` : "서버가 Universe를 불러오는 중입니다...")}
          </div>
        ) : (
          <UniverseTable rows={data?.rows ?? []} atrPeriod={atrPeriod} quickFilter={search} onOpenChart={setChartRow}
            highlights={highlights} onCycleStatus={cycleStatus} />
        )}
        <footer className="footer">
          <span>종목 {stocks.toLocaleString()}개</span>
          <span>최근 갱신 {timeText(data?.updated_at ?? null)}</span>
          {retry ? <span className="footer-error">{retry}</span>
            : data?.error && <span className="footer-error">{data.error}</span>}
          {loadError && <span className="footer-error">서버 연결 끊김 ({loadError})</span>}
          {statusError && <span className="footer-error">{statusError}</span>}
          <span className="spacer" />
          <span className="muted">행을 두 번 누르면 MA 차트</span>
        </footer>
      </>)}
      {chartRow && (
        <Suspense fallback={null}>
          <MaChart row={chartRow} onClose={() => setChartRow(null)} onLoginRequired={signOut} />
        </Suspense>
      )}
    </div>
  );
}
