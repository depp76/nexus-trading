// The web app's shell: the login, then the Trading Universe with its MA chart window.
// The rows come from GET /api/universe; the server's WebSocket says when they changed
// (every minute's refresh), and the page fetches them again.
import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { api, LoginRequired, watchUniverse, type Row, type Universe } from "./api";
import UniverseTable from "./universe/UniverseTable";
// The chart (ECharts) is loaded the first time a chart opens, not with the table.
const MaChart = lazy(() => import("./chart/MaChart"));

function Login({ onDone }: { onDone: () => void }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await api.login(password);
      onDone();
    } catch {
      setError("비밀번호가 맞지 않습니다");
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

function timeText(iso: string | null): string {
  return iso ? iso.slice(11, 16) : "-";
}

export default function App() {
  const [authed, setAuthed] = useState<boolean | null>(null);
  const [data, setData] = useState<Universe | null>(null);
  const [search, setSearch] = useState("");
  const [atrPeriod, setAtrPeriod] = useState(20);
  const [chartRow, setChartRow] = useState<Row | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await api.universe());
      setAuthed(true);
    } catch (e) {
      if (e instanceof LoginRequired) setAuthed(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  useEffect(() => {
    if (!authed) return;
    return watchUniverse((version) => {
      setData((cur) => { if (!cur || cur.version !== version) void load(); return cur; });
    }, () => setAuthed(false));
  }, [authed, load]);

  const loginRequired = useCallback(() => setAuthed(false), []);

  if (authed === null) return <div className="center">연결 중...</div>;
  if (!authed) return <Login onDone={() => void load()} />;

  const stocks = data?.rows.filter((r) => !r.is_index).length ?? 0;
  return (
    <div className="app">
      <header className="app-header">
        <span className="app-title">Nexus Trading</span>
        <nav className="tabs"><span className="tab on">Trading Universe</span></nav>
        <span className="spacer" />
        <button onClick={async () => { await api.logout(); setAuthed(false); }}>로그아웃</button>
      </header>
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
        <div className="center">서버가 Universe를 불러오는 중입니다...</div>
      ) : (
        <UniverseTable rows={data?.rows ?? []} atrPeriod={atrPeriod} quickFilter={search} onOpenChart={setChartRow} />
      )}
      <footer className="footer">
        <span>종목 {stocks.toLocaleString()}개</span>
        <span>최근 갱신 {timeText(data?.updated_at ?? null)}</span>
        {data?.error && <span className="footer-error">{data.error}</span>}
        <span className="spacer" />
        <span className="muted">행을 두 번 누르면 MA 차트</span>
      </footer>
      {chartRow && (
        <Suspense fallback={null}>
          <MaChart row={chartRow} onClose={() => setChartRow(null)} onLoginRequired={loginRequired} />
        </Suspense>
      )}
    </div>
  );
}
