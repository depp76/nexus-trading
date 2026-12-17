// The Python server's API (src/server/app.py). Every call sends the session cookie;
// a 401 means "log in again".

export class LoginRequired extends Error {}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, { credentials: "same-origin", ...init });
  if (res.status === 401) throw new LoginRequired();
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return (await res.json()) as T;
}

export type Changes = Record<string, unknown> & {
  "1d"?: number; "1w"?: number; "2w"?: number; "1m"?: number; "3m"?: number; "6m"?: number;
  "52w_high"?: number; "52w_low"?: number; ma20_div?: number; ma60_div?: number;
};

export type Row = Record<string, unknown> & {
  ticker: string;
  name?: string;
  market?: string;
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
  beta?: number | null;
  changes?: Changes;
};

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
}

export const api = {
  health: () => call<{ ok: boolean; loaded: boolean; version: number; error: string; retry: RetryStatus }>("/api/health"),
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
  chart: (ticker: string, market: string) =>
    call<StockChart>(`/api/chart?ticker=${encodeURIComponent(ticker)}&market=${encodeURIComponent(market)}`),
};

/** Calls `onNotice` with the version, the error text and the status of every {"type": "universe",
 *  "version": n, "error": text, "status": text} the server pushes (at the connect, and when one
 *  changes; the status changes with the network wait and every retry); reconnects after a drop. A refused session -- the server's close code 4401, or a 401 from /api/session when
 *  the connection dropped without one (a proxy answering the handshake itself) -- calls `onDenied`
 *  and ends the reconnecting. Returns the function that stops it. */
export function watchUniverse(onNotice: (version: number, error: string, status: string) => void,
                              onDenied: () => void, onHighlights?: () => void): () => void {
  let socket: WebSocket | null = null;
  let stopped = false;
  let retry: number | undefined;
  const open = () => {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    socket = new WebSocket(`${proto}://${location.host}/ws`);
    socket.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.type === "universe") onNotice(msg.version, msg.error ?? "", msg.status ?? "");
      else if (msg.type === "highlights") onHighlights?.();   // another browser pressed a status button
    };
    socket.onclose = (ev) => {
      if (stopped) return;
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
    socket?.close();
  };
}
