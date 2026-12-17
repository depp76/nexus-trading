// The web app's shell: the login, then the tabs (Dashboard first, as the desktop opens).
// The Trading Universe's rows come from GET /api/universe; the server's WebSocket says when
// a state changed (every minute's refresh, a write) and the page that shows it fetches again.
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { api, LoginRequired, watchServer, type Notice, type Row, type Universe } from "./api";
import { createGate } from "./requests";
import UniverseTable from "./universe/UniverseTable";
import { loadingMarkets, MARKETS, rowsForMarkets, toggleMarket } from "./universe/markets";
import { retryText } from "./universe/retry";
import { nextStatus, statusOf, type Highlights } from "./universe/status";
import "./ui/ui.css";
// The chart (ECharts) is loaded the first time a chart opens, not with the table.
const MaChart = lazy(() => import("./chart/MaChart"));
// The other tabs' code is fetched apart from the table, and fetched ahead once logged in
// (preloadPages), so opening a tab shows no "loading" in between.
const loadDashboard = () => import("./dashboard/DashboardPage");
const loadAssets = () => import("./assets/AssetsPage");
const loadHistory = () => import("./history/HistoryPage");
const loadStrategy = () => import("./strategy/StrategyPage");
const DashboardPage = lazy(loadDashboard);
const AssetsPage = lazy(loadAssets);
const LedgerDialog = lazy(() => import("./assets/LedgerDialog"));
const HistoryPage = lazy(loadHistory);
const StrategyPage = lazy(loadStrategy);

function preloadPages(): void {
  for (const load of [loadDashboard, loadAssets, loadHistory, loadStrategy]) void load().catch(() => undefined);
}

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

/** One tab's page: mounted once opened, hidden (not removed) while another tab is shown. */
function TabPage({ on, children }: { on: boolean; children: React.ReactNode }) {
  return (
    <div className="tab-page" hidden={!on}>
      <Suspense fallback={<div className="center">불러오는 중...</div>}>{children}</Suspense>
    </div>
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
  // The tabs opened so far: each stays mounted, hidden while another is shown, so going back
  // to one shows what it had at once -- a remount emptied the page, fetched again and drew it
  // twice (the flicker on a tab switch, 2026-12-17). Their notices keep them up to date.
  const [opened, setOpened] = useState<ReadonlySet<TabKey>>(() => new Set<TabKey>(["dashboard"]));
  const openTab = useCallback((key: TabKey) => {
    setTab(key);
    setOpened((cur) => (cur.has(key) ? cur : new Set(cur).add(key)));
  }, []);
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
  // The market toggles as pressed, until the server's rows say the same (null: the server's).
  const [pickedMarkets, setPickedMarkets] = useState<string[] | null>(null);
  const [marketsError, setMarketsError] = useState("");

  const signOut = useCallback(() => {
    gate.reset();
    shown.current = null;
    setHighlights({});
    setStatusError("");
    setPickedMarkets(null);
    setMarketsError("");
    setData(null);
    setChartRow(null);
    setLedgerOpen(false);
    setNotices({});
    setTab("dashboard");
    setOpened(new Set<TabKey>(["dashboard"]));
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
  useEffect(() => { if (authed) preloadPages(); }, [authed]);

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

  // A Dashboard index cell: that index row's MA chart, as a double-click on it in the Universe (docs/ui.md 8.119).
  const openIndexChart = (ticker: string): boolean => {
    const row = data?.rows.find((r) => r.is_index && r.ticker === ticker);
    if (!row) return false;
    setChartRow(row);
    return true;
  };

  const markets = pickedMarkets ?? data?.markets ?? [];

  const toggle = async (market: string) => {
    const next = toggleMarket(markets, market);
    if (next.join() === markets.join()) return;          // the last market stays on
    setPickedMarkets(next);
    try {
      await api.setMarkets(next);
      setMarketsError("");
    } catch (e) {
      if (e instanceof LoginRequired) { signOut(); return; }
      setPickedMarkets(null);
      setMarketsError(`시장 선택을 저장하지 못했습니다 (${errorText(e)})`);
    }
  };

  // The server's rows follow the toggles: the pressed state gives way to them.
  useEffect(() => {
    if (pickedMarkets && data && data.markets.join() === pickedMarkets.join()) setPickedMarkets(null);
  }, [data, pickedMarkets]);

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

  const shownRows = rowsForMarkets(data?.rows ?? [], markets);
  const stocks = shownRows.filter((r) => !r.is_index).length;
  // A market whose load failed waits for the retry (the footer says so): not "loading".
  const loading = data?.loaded ? loadingMarkets(data.rows, markets, data.retry?.failed_parts) : [];
  const retry = retryText(data?.retry);
  return (
    <div className="app">
      <header className="app-header">
        <span className="app-title">Nexus Trading</span>
        <span className="spacer" />
        <button onClick={() => void logout()}>로그아웃</button>
      </header>
      <nav className="tabs">
        {TABS.map(([key, label]) => (
          <button key={key} className={tab === key ? "tab on" : "tab"} onClick={() => openTab(key)}>{label}</button>
        ))}
      </nav>
      {opened.has("dashboard") && (
        <TabPage on={tab === "dashboard"}>
          <DashboardPage notices={notices} onLoginRequired={signOut} onOpenLedger={() => setLedgerOpen(true)}
                         onOpenIndex={openIndexChart} onOpenTab={openTab} />
        </TabPage>
      )}
      {opened.has("assets") && (
        <TabPage on={tab === "assets"}>
          <AssetsPage notices={notices} onLoginRequired={signOut} onOpenLedger={() => setLedgerOpen(true)}
                      onShowStock={(ticker) => { setStockFilter(ticker); openTab("history"); }} />
        </TabPage>
      )}
      {opened.has("history") && (
        <TabPage on={tab === "history"}>
          <HistoryPage notices={notices} onLoginRequired={signOut} onOpenChart={setChartRow} stockFilter={stockFilter}
                       onClearFilter={() => setStockFilter("")} />
        </TabPage>
      )}
      {opened.has("strategy") && (
        <TabPage on={tab === "strategy"}>
          <StrategyPage notices={notices} onLoginRequired={signOut} />
        </TabPage>
      )}
      {ledgerOpen && (
        <Suspense fallback={null}>
          <LedgerDialog onClose={() => setLedgerOpen(false)} onLoginRequired={signOut} />
        </Suspense>
      )}
      {opened.has("universe") && (<div className="tab-page" hidden={tab !== "universe"}>
        <div className="toolbar">
          <span className="market-toggles">
            {MARKETS.map(([key, label]) => (
              <button key={key} className={markets.includes(key) ? "seg on" : "seg"} aria-pressed={markets.includes(key)}
                      title={`${label}: 켜면 종목을 받아 표시합니다 (최소 한 시장 선택)`} onClick={() => void toggle(key)}>
                {label}
              </button>
            ))}
          </span>
          <input className="search" placeholder="종목명 · 코드 검색" value={search} onChange={(e) => setSearch(e.target.value)} />
          <label className="check">
            ATR 기간
            <select value={atrPeriod} onChange={(e) => setAtrPeriod(Number(e.target.value))}>
              <option value={14}>14일</option>
              <option value={20}>20일</option>
            </select>
          </label>
          <span className="spacer" />
          {loading.length > 0 && <span className="muted">{loading.map((m) => MARKETS.find(([k]) => k === m)?.[1] ?? m).join(" · ")} 불러오는 중...</span>}
        </div>
        {data && !data.loaded ? (
          <div className="center">
            {retry || (data.error ? `Universe를 불러오지 못했습니다 (${data.error}). 서버가 다시 시도합니다.` : "서버가 Universe를 불러오는 중입니다...")}
          </div>
        ) : (
          <UniverseTable rows={shownRows} atrPeriod={atrPeriod} quickFilter={search} onOpenChart={setChartRow}
            highlights={highlights} onCycleStatus={cycleStatus} />
        )}
        <footer className="footer">
          <span>종목 {stocks.toLocaleString()}개</span>
          <span>최근 갱신 {timeText(data?.updated_at ?? null)}</span>
          {retry ? <span className="footer-error">{retry}</span>
            : data?.error && <span className="footer-error">{data.error}</span>}
          {loadError && <span className="footer-error">서버 연결 끊김 ({loadError})</span>}
          {statusError && <span className="footer-error">{statusError}</span>}
          {marketsError && <span className="footer-error">{marketsError}</span>}
          <span className="spacer" />
          <span className="muted">행을 두 번 누르면 MA 차트</span>
        </footer>
      </div>)}
      {chartRow && (
        <Suspense fallback={null}>
          <MaChart row={chartRow} onClose={() => setChartRow(null)} onLoginRequired={signOut} />
        </Suspense>
      )}
    </div>
  );
}
