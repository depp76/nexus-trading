// The Python server's API (src/server/app.py). Every call sends the session cookie;
// a 401 means "log in again".
import type { StockNews } from "./chart/news";
import type { StockOpinions } from "./chart/reports";

export class LoginRequired extends Error {}

/** A refused request with the server's own words (a 422's `detail`: the entry dialog's message). */
export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

/** How long a request may take before it is given up (ms). Most answers come at once; a route
 *  that calls a slow outside service (Gemini, KIS, a first chart or DART load) gets longer. */
export const DEFAULT_TIMEOUT_MS = 30_000;
export const SLOW_TIMEOUT_MS = 180_000;
const SLOW_ROUTES = [
  "/api/stock-report", "/api/history/kis/", "/api/history/trades", "/api/universe/add", "/api/chart",
  "/api/company-info", "/api/atr-chart", "/api/ledger", "/api/cash-check/run",
];

/** The time limit of one request: SLOW_TIMEOUT_MS for the slow routes above, else DEFAULT_TIMEOUT_MS. */
export function timeoutFor(path: string): number {
  return SLOW_ROUTES.some((r) => path.startsWith(r)) ? SLOW_TIMEOUT_MS : DEFAULT_TIMEOUT_MS;
}

/** A failure as one line for the page: the server's words, or what the browser said. */
export function errorText(e: unknown): string {
  if (e instanceof DOMException && (e.name === "TimeoutError" || e.name === "AbortError")) return "응답 시간 초과";
  return e instanceof Error ? e.message : String(e);
}

/** True when a write may have reached the server without its answer reaching the page: no
 *  answer at all (the network, a time-out) or a proxy / server error. */
export function outcomeUnknown(e: unknown): boolean {
  if (e instanceof LoginRequired) return false;
  if (e instanceof ApiError) return e.status >= 500;
  return true;
}

/** An id for one save intent (the server saves a request_id once). crypto.randomUUID exists only
 *  in a secure context (https, localhost): the page over plain http on the tailnet uses getRandomValues. */
export function newRequestId(): string {
  if (typeof crypto.randomUUID === "function" && globalThis.isSecureContext) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export async function call<T>(path: string, init?: RequestInit): Promise<T> {
  // The time limit always holds; a caller's own signal (a dialog that closed) can end it sooner.
  const limit = AbortSignal.timeout(timeoutFor(path));
  const signal = init?.signal ? AbortSignal.any([init.signal, limit]) : limit;
  const res = await fetch(path, { credentials: "same-origin", ...init, signal });
  if (res.status === 401) throw new LoginRequired();
  if (!res.ok) {
    let detail = "";
    try {
      const body = await res.json();
      if (typeof body?.detail === "string") detail = body.detail;
    } catch {
      // Not JSON (a proxy's error page): the status line is all there is.
    }
    throw new ApiError(res.status, detail || `${res.status} ${res.statusText}`);
  }
  return (await res.json()) as T;
}

/** POST / PUT with a JSON body. */
export function send<T>(path: string, body: unknown = {}, method = "POST"): Promise<T> {
  return call<T>(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}

export type Changes = Record<string, unknown> & {
  "1d"?: number; "1w"?: number; "2w"?: number; "1m"?: number; "3m"?: number; "6m"?: number;
  "52w_high"?: number; "52w_low"?: number; ma20_div?: number; ma60_div?: number;
};

export type Row = Record<string, unknown> & {
  ticker: string;
  name?: string;
  market?: string;
  /** The indices a row of the US market is in ("S&P500", "NASDAQ 100"); none on a US stock the user added. */
  indices?: string[];
  price?: number;
  usd_price?: number;
  market_cap?: number;
  usd_market_cap?: number | null;
  currency?: string;
  is_index?: boolean;
  change_mode?: "pct" | "bp" | "abs";
  trailing_per?: number | null;
  forward_per?: number | null;
  trailing_pbr?: number | null;
  forward_pbr?: number | null;
  /** What an index row's PER / PBR stand on (services/index_valuation.py, docs/ui.md 8.245). */
  per_basis?: RatioBasis | null;
  pbr_basis?: RatioBasis | null;
  beta?: number | null;
  changes?: Changes;
};

/** Korea: summed from `n` / `fn` Universe stocks. The US ("yahoo"): an ETF's holdings, and `fn` constituents. */
export interface RatioBasis {
  source?: string; etf?: string | null; etf_day?: string | null; f_day?: string | null; n?: number; fn?: number;
}

/** The server's start and retries (server/state.py retry_status). */
export interface RetryStatus {
  waiting_for_network: boolean;
  waiting_since: string | null;
  failures: number;
  failed_parts: string[];
  /** Indices with no row while the others came: asked again alone (optional: an older server). */
  missing_indices?: string[];
  network_down: boolean;
  next_retry_at: string | null;
}

export interface Universe {
  rows: Row[];
  version: number;
  loaded: boolean;
  updated_at: string | null;
  error: string;
  markets: string[];
  progress: Record<string, [number, number]>;
  retry?: RetryStatus;
}

export interface ChartLine { key: string; label: string; dates: string[]; values: (number | null)[]; style: string }
export interface ChartBuy { date: string; price: number; qty: number }

export interface StockChart {
  ticker: string;
  market: string;
  error: string;
  frame: Record<string, (number | string | null)[]> | null;
  side: Record<string, unknown>[];
  overlays: ChartLine[];
  buys: ChartBuy[];
  /** The sold lots' buy and sell points (docs/ui.md 8.194); missing from an older server. */
  sold?: ChartTrade[];
}
export interface ChartTrade { side: "buy" | "sell"; date: string; price: number; qty: number }

/** A range condition's bounds, as typed: [min | null, max | null] (ui/universe_views.py). */
export type Bounds = [number | null, number | null];
export type Ranges = Record<string, Bounds>;
/** `us_index`: the part of the US market shown, "" for all of it (markets.ts US_INDICES). */
export interface UniversePrefs { atr_period: number; signals: { on: Ranges; off: Ranges }; us_index?: string }

export interface SignalPick { ticker: string; name: string; rank: number; tag: string; tip: string }
export interface SignalRun { variant: string; as_of: string; top: SignalPick[]; bottom: SignalPick[]; status: string }
/** One stock under one strategy variant (strategy/signal_api.py StockCheck). */
export interface CheckRow { label: string; ok: boolean | null; value: string }
export interface CheckMetric { label: string; value: string; help: string }
export interface StockCheck {
  variant_id: string; ticker: string; as_of: string | null; verdict: string; verdict_text: string;
  entry: CheckRow[]; exit: CheckRow[]; note: string; score: string; score_caption: string; score_hint: string;
  metrics: CheckMetric[];
}
/** GET /api/universe/check (services/strategy_check.py check_view). */
export interface StrategyCheckView {
  variants: { id: string; title: string }[]; variant: string; markets: string;
  check: StockCheck | null; needs_run: boolean; error: string;
}

export interface SignalsView {
  version: number; running: string; progress: string; error: string;
  runs: Record<string, SignalRun>;
  variants: { id: string; title: string; markets: string[] }[];
}

/** data.indicators.atr_history's dict (docs/ui.md 8.177) plus the row's currency and figure's date. */
export interface AtrHistory {
  dates: string[]; close: (number | null)[]; atr: (number | null)[]; pct: (number | null)[]; period: number;
  rank: { rank: number; n: number; date: string } | null; us: boolean; table_date?: string | null;
}

/** One stock of a week's risers / fallers (services/weekly_movers.py, docs/ui.md 8.182). */
export interface WeeklyMover { ticker: string; name: string; ret: number; base: number; close: number }

/** GET /api/universe/weekly-movers: the market's weeks from `from`, oldest first. */
export interface WeeklyMovers {
  market: string; from: string; stocks: number; missing: number; excluded: number; funds_unknown: boolean;
  weeks: { start: string; end: string | null; partial: boolean; count: number; top: WeeklyMover[]; bottom: WeeklyMover[] }[];
}

/** GET /api/universe/weekly-strength: each market's stocks that kept coming up among the risers (docs/ui.md 8.225). */
export interface StrongStock { ticker: string; count: number; hits: { start: string; end: string; rank: number; ret: number }[] }
export interface WeeklyStrength {
  weeks: number; top_n: number; /** `from` / `to`: the Monday and the Friday the finished weeks run between. */
  markets: Record<string, { from: string; to: string; stocks: StrongStock[]; funds_unknown: boolean }>;
}

export const api = {
  login: (password: string) =>
    call<{ ok: boolean }>("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
    }),
  /** Resolves with a valid session, throws LoginRequired without one. */
  session: () => call<{ ok: boolean }>("/api/session"),
  logout: () => call<{ ok: boolean }>("/api/logout", { method: "POST" }),
  universe: () => call<Universe>("/api/universe"),
  /** The rows' status {ticker: "On" | "Tg"} (custom_settings.json highlights, docs/ui.md 1.7). */
  highlights: () => call<Record<string, "On" | "Tg">>("/api/highlights"),
  /** The status button: the ticker's next state, saved by the server ("-" for none). */
  cycleHighlight: (ticker: string) =>
    call<{ ticker: string; status: "-" | "On" | "Tg" }>("/api/highlights/cycle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ticker }),
    }),
  /** The MA chart's 뉴스 tab (docs/ui.md 8.230). */
  news: (ticker: string, name: string, everything: boolean) =>
    call<StockNews>(`/api/news?ticker=${encodeURIComponent(ticker)}&name=${encodeURIComponent(name)}&everything=${everything}`),
  /** The MA chart's 리포트 tab (docs/ui.md 8.238). */
  opinions: (ticker: string) => call<StockOpinions>(`/api/opinions?ticker=${encodeURIComponent(ticker)}`),
  /** The nightly news-title collection on or off (docs/ui.md 8.228); the answer is the "news" notice. */
  setNewsCollect: (on: boolean) => send<Notice>("/api/news/collect", { on }),
  /** The market toggles: the server saves them and loads a market switched on (docs/ui.md 2.1). */
  setMarkets: (markets: string[]) =>
    call<{ markets: string[] }>("/api/universe/markets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ markets }),
    }),
  /** 종목 추가: the server fetches the stock, adds its row and saves it (custom_settings.json added). */
  addTicker: (market: string, ticker: string) =>
    send<{ ticker: string; name: string; market: string }>("/api/universe/add", { market, ticker }),
  /** 유니버스에서 제거 (custom_settings.json deleted). */
  removeTicker: (ticker: string) => send<{ ticker: string }>("/api/universe/remove", { ticker }),
  universePrefs: () => call<UniversePrefs>("/api/universe/prefs"),
  saveUniversePrefs: (prefs: Partial<UniversePrefs>) => send<UniversePrefs>("/api/universe/prefs", prefs),
  signals: () => call<SignalsView>("/api/universe/signals"),
  strategyCheck: (ticker: string, market: string, name: string, variant: string) =>
    call<StrategyCheckView>(`/api/universe/check?ticker=${encodeURIComponent(ticker)}&market=${encodeURIComponent(market)}`
      + `&name=${encodeURIComponent(name)}&variant=${encodeURIComponent(variant)}`),
  runSignals: (variant: string) => send<{ status: "started" | "running" | "cached" | "busy" }>("/api/universe/signals", { variant }),
  atrChart: (ticker: string, period: number) =>
    call<{ ticker: string; data: AtrHistory | null; error: string }>(
      `/api/atr-chart?ticker=${encodeURIComponent(ticker)}&period=${period}`),
  /** `etf`: keep the ETFs / ETNs (the window's ETF 제외 switched off). */
  weeklyMovers: (market: string, etf = false) =>
    call<WeeklyMovers>(`/api/universe/weekly-movers?market=${encodeURIComponent(market)}${etf ? "&etf=1" : ""}`),
  weeklyStrength: () => call<WeeklyStrength>("/api/universe/weekly-strength"),
  stockReport: (ticker: string) => send<{ ticker: string; name: string; text: string }>("/api/stock-report", { ticker }),
  chart: (ticker: string, market: string) =>
    call<StockChart>(`/api/chart?ticker=${encodeURIComponent(ticker)}&market=${encodeURIComponent(market)}`),
};

/** A notice the server pushes over /ws: {"type": "universe" | "assets" | "history" | "strategy", ...}. */
export type Notice = Record<string, unknown> & { type: string };

/** Without a notice for this long the socket is taken for dead and opened again: the server
 *  sends the Universe notice every minute, and a socket a sleeping laptop or a changed network
 *  left half open may never report its close. */
export const WATCHDOG_MS = 150_000;

/** Calls `onNotice` with every notice the server pushes (each state's at the connect, then
 *  whenever one changes); reconnects after a drop, and after WATCHDOG_MS without a notice. A
 *  frame that is not JSON is ignored. A refused session -- the server's close code 4401, or a 401
 *  from /api/session when the connection dropped without one (a proxy answering the handshake
 *  itself) -- calls `onDenied` and ends the reconnecting. Returns the function that stops it. */
export function watchServer(onNotice: (notice: Notice) => void, onDenied: () => void): () => void {
  let socket: WebSocket | null = null;
  let stopped = false;
  let retry: number | undefined;
  let watchdog: number | undefined;
  const arm = (ws: WebSocket) => {
    window.clearTimeout(watchdog);
    watchdog = window.setTimeout(() => {
      // Dead without a close: drop it (its own late close is ignored) and open a new one.
      if (stopped || socket !== ws) return;
      ws.onclose = null;
      ws.onmessage = null;
      ws.close();
      open();
    }, WATCHDOG_MS);
  };
  const open = () => {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    socket = ws;
    arm(ws);
    ws.onmessage = (ev) => {
      arm(ws);
      let msg: unknown;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;              // not a notice
      }
      if (msg && typeof (msg as Notice).type === "string") onNotice(msg as Notice);
    };
    ws.onclose = (ev) => {
      window.clearTimeout(watchdog);
      if (stopped || socket !== ws) return;
      if (ev.code === 4401) { stopped = true; onDenied(); return; }
      const again = () => { if (!stopped) retry = window.setTimeout(open, 5000); };
      api.session().then(again, (e) => {
        if (stopped) return;
        if (e instanceof LoginRequired) { stopped = true; onDenied(); } else again();
      });
    };
  };
  open();
  return () => {
    stopped = true;
    window.clearTimeout(retry);
    window.clearTimeout(watchdog);
    socket?.close();
  };
}
