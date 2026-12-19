// The web app's shell: the login, then the tabs (Dashboard first, as the desktop app opened).
// The Trading Universe's rows come from GET /api/universe; the server's WebSocket says when
// a state changed (every minute's refresh, a write) and the page that shows it fetches again.
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { api, errorText, LoginRequired, watchServer, type Notice, type Row, type Universe } from "./api";
import { createGate } from "./requests";
import { loginErrorText } from "./ui/login";
import UniversePage from "./universe/UniversePage";
import { loadingMarkets, toggleMarket } from "./universe/markets";
import { retryText } from "./universe/retry";
import ErrorBoundary from "./ui/ErrorBoundary";
import { REFRESH_DOT, refreshState, refreshText } from "./ui/refresh";
import { dartLine } from "./ui/dart";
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

const RETRY_MS = 5000;

function Login({ onDone }: { onDone: () => void }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);       // set at once: an Enter pressed twice sends one login
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    try {
      await api.login(password);
      onDone();
    } catch (e) {
      // A 401 is the password, a 429 the lockout after wrong ones; anything else is not the password (ui/login.ts).
      setError(loginErrorText(e));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };
  return (
    <form className="login" onSubmit={submit}>
      <div className="login-title">Nexus Trading</div>
      <input type="password" autoFocus placeholder="비밀번호" value={password} onChange={(e) => setPassword(e.target.value)} />
      <button className="primary" type="submit" disabled={busy}>로그인</button>
      {error && <div className="login-error">{error}</div>}
    </form>
  );
}

/** One tab's page: mounted once opened, hidden (not removed) while another tab is shown. A
 *  drawing error stays inside it (ErrorBoundary). */
function TabPage({ on, label, children }: { on: boolean; label: string; children: React.ReactNode }) {
  return (
    <div className="tab-page" hidden={!on}>
      <ErrorBoundary label={label}>
        <Suspense fallback={<div className="center">불러오는 중...</div>}>{children}</Suspense>
      </ErrorBoundary>
    </div>
  );
}

/** The refresh status at the tab row's right end (the desktop's _build_refresh_status): the same
 *  place whatever tab is shown. The dot is read again every 15 s, so "late" shows without an update. */
function RefreshStatus({ updatedAt, error }: { updatedAt: string | null; error: string }) {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 15000);
    return () => window.clearInterval(timer);
  }, []);
  const [kind, tip] = refreshState(updatedAt, error, now);
  return (
    <span className="refresh-status" title={tip}>
      <span style={{ color: REFRESH_DOT[kind] }}>●</span>
      <span className="faint">{refreshText(updatedAt)}</span>
    </span>
  );
}

/** The DART auto collection's line (ui/dart.ts), left of the refresh time so that one stays put. */
/** `계정 ▾` at the header's right end (docs/ui.md 8.192): 로그아웃 in a menu, so it is not one stray click away.
 *  Enter / Space / ↓ open it on its item, Esc closes back to the button. */
function AccountMenu({ onLogout }: { onLogout: () => void }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLSpanElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const item = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    item.current?.focus();
    const away = (e: Event) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    window.addEventListener("mousedown", away);
    return () => window.removeEventListener("mousedown", away);
  }, [open]);
  return (
    <span className="menu-anchor account-menu" ref={box}>
      <button ref={button} className="account-btn" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((o) => !o)}
              onKeyDown={(e) => { if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); } }}>
        계정 ▾
      </button>
      {open && (
        <div className="row-menu toolbar-menu" role="menu" aria-label="계정"
             onKeyDown={(e) => {
               if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); setOpen(false); button.current?.focus(); }
               if (e.key === "Tab") setOpen(false);
             }}>
          <button ref={item} role="menuitem" className="menu-item" onClick={() => { setOpen(false); onLogout(); }}>
            <span className="menu-check" />로그아웃</button>
        </div>
      )}
    </span>
  );
}

function DartStatus({ notice }: { notice: Notice | undefined }) {
  const line = dartLine(notice);
  if (!line) return null;
  return (
    <span className="refresh-status" title={line.tip}>
      <span className={line.color ? undefined : "faint"} style={line.color ? { color: line.color } : undefined}>{line.text}</span>
    </span>
  );
}

function withStatus(cur: Highlights, ticker: string, status: string): Highlights {
  const next = { ...cur };
  if (status === "On" || status === "Tg") next[ticker] = status;
  else delete next[ticker];
  return next;
}

export default function App() {
  const [authed, setAuthed] = useState<boolean | null>(null);
  const [data, setData] = useState<Universe | null>(null);
  const [chartRow, setChartRow] = useState<Row | null>(null);
  const [pinnedSignal, setPinnedSignal] = useState("");     // the Universe's pinned 전략 신호 variant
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
  // The same for the rows' status and the market toggles' answers.
  const highlightsGate = useRef(createGate()).current;
  const marketsGate = useRef(createGate()).current;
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
    // Every answer still under way is dropped (requests.ts), and nothing of this session stays.
    gate.reset();
    highlightsGate.reset();
    marketsGate.reset();
    shown.current = null;
    heardStatus.current = "";
    setStockFilter("");
    setPinnedSignal("");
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
  }, [gate, highlightsGate, marketsGate]);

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
    const ticket = highlightsGate.begin();
    try {
      const got = await api.highlights();
      if (ticket.take()) setHighlights(got);
    } catch (e) {
      if (e instanceof LoginRequired && ticket.live()) signOut();
    }
  }, [highlightsGate, signOut]);

  useEffect(() => { if (authed) void loadHighlights(); }, [authed, loadHighlights]);
  useEffect(() => { if (authed) preloadPages(); }, [authed]);

  const cycleStatus = useCallback(async (ticker: string) => {
    // Shown at once, then the server's answer (it saves custom_settings.json).
    setHighlights((cur) => withStatus(cur, ticker, nextStatus(statusOf(cur, ticker))));
    // In the same gate as the full reads: a later answer (a read or another press) is not undone by this one.
    const ticket = highlightsGate.begin();
    try {
      const got = await api.cycleHighlight(ticker);
      if (!ticket.take()) return;
      setHighlights((cur) => withStatus(cur, ticker, got.status));
      setStatusError("");
    } catch (e) {
      if (!ticket.live()) return;
      if (e instanceof LoginRequired) { signOut(); return; }
      // A later read or press has answered: its state stands, this failure says nothing about it.
      if (!ticket.take()) return;
      setStatusError(`상태를 저장하지 못했습니다 (${errorText(e)})`);
      void loadHighlights();
    }
  }, [highlightsGate, loadHighlights, signOut]);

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
    // A quick second press: only the last press's answer (or failure) counts.
    const ticket = marketsGate.begin();
    try {
      await api.setMarkets(next);
      if (!ticket.take()) return;
      setMarketsError("");
    } catch (e) {
      if (!ticket.live()) return;
      if (e instanceof LoginRequired) { signOut(); return; }
      if (!ticket.take()) return;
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
  // After the login the rows are read under the connecting screen, so a failure there shows and is retried
  // (code review/gemini.md 2026-12-19: on the login form it left the user with no message and no retry).
  if (!authed) return <Login onDone={() => { setLoadError(""); setAuthed(null); void load(); }} />;

  // A market whose load failed waits for the retry (the footer says so): not "loading".
  const loading = data?.loaded ? loadingMarkets(data.rows, markets, data.retry?.failed_parts) : [];
  const retry = retryText(data?.retry);
  return (
    <div className="app">
      {/* One header line (docs/ui.md 8.192): the title, the tabs, the DART and update status, the account menu. */}
      <nav className="tabs">
        <span className="app-title">Nexus Trading</span>
        {/* All one width, the widest tab's (EqualWidthTabBar). */}
        <div className="tab-strip">
          {TABS.map(([key, label]) => (
            <button key={key} className={tab === key ? "tab on" : "tab"} onClick={() => openTab(key)}>{label}</button>
          ))}
        </div>
        <span className="spacer" />
        <DartStatus notice={notices.dart} />
        <RefreshStatus updatedAt={data?.updated_at ?? null}
                       error={loadError ? `서버 연결 끊김 (${loadError})` : retry || data?.error || ""} />
        <AccountMenu onLogout={() => void logout()} />
      </nav>
      {opened.has("dashboard") && (
        <TabPage on={tab === "dashboard"} label="Dashboard">
          <DashboardPage notices={notices} onLoginRequired={signOut} onOpenLedger={() => setLedgerOpen(true)}
                         onOpenIndex={openIndexChart} />
        </TabPage>
      )}
      {opened.has("assets") && (
        <TabPage on={tab === "assets"} label="Total Asset">
          <AssetsPage notices={notices} onLoginRequired={signOut} onOpenLedger={() => setLedgerOpen(true)}
                      onShowStock={(ticker) => { setStockFilter(ticker); openTab("history"); }} />
        </TabPage>
      )}
      {opened.has("history") && (
        <TabPage on={tab === "history"} label="Trading History">
          <HistoryPage notices={notices} onLoginRequired={signOut} onOpenChart={setChartRow} stockFilter={stockFilter}
                       onClearFilter={() => setStockFilter("")} />
        </TabPage>
      )}
      {opened.has("strategy") && (
        <TabPage on={tab === "strategy"} label="Strategy">
          <StrategyPage notices={notices} onLoginRequired={signOut} />
        </TabPage>
      )}
      {ledgerOpen && (
        <ErrorBoundary label="입출금 장부" onClose={() => setLedgerOpen(false)}>
          <Suspense fallback={null}>
            <LedgerDialog onClose={() => setLedgerOpen(false)} onLoginRequired={signOut} />
          </Suspense>
        </ErrorBoundary>
      )}
      {opened.has("universe") && (
        <div className="tab-page" hidden={tab !== "universe"}>
          <ErrorBoundary label="Trading Universe">
            <UniversePage data={data} markets={markets} onToggleMarket={(m) => void toggle(m)} loading={loading} retry={retry}
              // The load's failure and retry are the page's alert line (docs/ui.md 8.200), not the footer's.
              errors={[loadError && `서버 연결 끊김 (${loadError})`, statusError, marketsError]
                .filter(Boolean)}
              highlights={highlights} onCycleStatus={cycleStatus} onOpenChart={setChartRow} notices={notices}
              onPinnedSignal={setPinnedSignal}
              onLoginRequired={signOut} />
          </ErrorBoundary>
        </div>
      )}
      {chartRow && (
        <ErrorBoundary label="이평 차트" onClose={() => setChartRow(null)}>
          <Suspense fallback={null}>
            <MaChart row={chartRow} onClose={() => setChartRow(null)} onLoginRequired={signOut}
                     notices={notices} signalVariant={pinnedSignal} />
          </Suspense>
        </ErrorBoundary>
      )}
    </div>
  );
}
