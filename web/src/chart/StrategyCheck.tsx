// The MA chart's 전략 점검 page (ported from the desktop's ui/strategy_check_section.py StrategyCheckSection; desktop removal
// stage A, 2026-12-18): pick a strategy variant and see this stock's conditions under it -- verdict,
// score line and metric cards when the variant has them, the entry conditions (통과 / 미달) and the
// exit conditions (발생 / 없음), a note. Everything comes from GET /api/universe/check
// (services/strategy_check.py), so a newly registered strategy shows up without touching this file.
// A variant ranked within the whole universe (C1-C3) needs today's Trading Universe 전략 신호 run of
// it: without one the page offers 계산, which starts that run (the same one the Universe shows), and
// asks again when the "signals" notice says it has ended.
import { useEffect, useRef, useState } from "react";
import { api, errorText, LoginRequired, type Notice, type StrategyCheckView } from "../api";
import { rowBadge, verdictColor } from "./check";
import "./check.css";

interface Props {
  ticker: string; market: string; name: string;
  variant: string;                        // the Universe's pinned variant, "" for the default
  signals: Notice | undefined;            // the server's "signals" notice (a universe run's progress)
  onLoginRequired: () => void;
}

export default function StrategyCheck({ ticker, market, name, variant: first, signals, onLoginRequired }: Props) {
  const [variant, setVariant] = useState(first);
  const [view, setView] = useState<StrategyCheckView | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [asked, setAsked] = useState("");          // the variant whose universe run this page asked for
  const [again, setAgain] = useState(0);           // ask again (a run that was already there: no notice comes)
  const seq = useRef(0);
  // The variant the server named for a request without one: its answer is already the view, so
  // taking that variant asks nothing more.
  const named = useRef<string | null>(null);
  const [starting, setStarting] = useState(false);    // a 계산 request not answered yet
  const startingRef = useRef(false);

  // A universe run that ended (the notice's version moves): ask again while one was needed.
  const signalsVersion = Number(signals?.version ?? 0);
  const running = String(signals?.running ?? "");
  const waitingRun = !!view?.needs_run;

  useEffect(() => {
    if (named.current !== null && named.current === variant) { named.current = null; return; }
    named.current = null;
    const mine = ++seq.current;
    setLoading(true);
    api.strategyCheck(ticker, market, name, variant).then(
      (got) => {
        if (mine !== seq.current) return;
        setView(got);
        setError("");
        setLoading(false);
        if (!variant && got.variant) { named.current = got.variant; setVariant(got.variant); }
      },
      (e) => {
        if (mine !== seq.current) return;
        if (e instanceof LoginRequired) { onLoginRequired(); return; }
        setError(errorText(e));
        setLoading(false);
      },
    );
    // A newer request or the page gone: this answer is dropped.
    return () => { if (seq.current === mine) seq.current += 1; };
    // signalsVersion counts only while a universe run is needed (a finished run answers it).
  }, [ticker, market, name, variant, waitingRun ? signalsVersion : 0, again, onLoginRequired]);

  const compute = async () => {
    if (!view || startingRef.current) return;      // a double click starts one run
    startingRef.current = true;
    setStarting(true);
    setAsked(view.variant);
    try {
      const got = await api.runSignals(view.variant);
      setError("");
      // Another browser's run ended just now: no "signals" notice will follow, so ask at once
      // (gemini.md 2026-12-18 P1).
      if (got.status === "cached") setAgain((n) => n + 1);
    } catch (e) {
      if (e instanceof LoginRequired) { onLoginRequired(); return; }
      setAsked("");
      setError(errorText(e));
    } finally {
      startingRef.current = false;
      setStarting(false);
    }
  };

  if (!view) {
    return <div className="fin-message">{error ? `전략 점검을 불러오지 못했습니다 (${error})` : "전략 점검을 불러오는 중…"}</div>;
  }
  if (!view.variants.length) return <div className="fin-message">이 종목의 시장에 맞는 매매전략이 없습니다.</div>;
  const check = view.check;
  // Whoever started it (this page, the Universe, another browser): the run of this variant is shown.
  const computing = running === view.variant;
  const runError = asked === view.variant && !running && signals?.error ? String(signals.error) : "";

  return (
    <div className="fin-page check-page">
      <div className="check-head">
        <span className="kpi-caption">매매전략</span>
        <select value={view.variant} onChange={(e) => { setAsked(""); setVariant(e.target.value); }}
                title="이 종목을 점검할 매매전략">
          {view.variants.map((v) => <option key={v.id} value={v.id}>{v.id} · {v.title}</option>)}
        </select>
        {check?.as_of && <span className="muted">{String(check.as_of).slice(0, 10)} 기준</span>}
        {loading && <span className="faint">계산 중…</span>}
      </div>
      {(error || view.error || runError) && <div className="page-error">{error || view.error || `계산 실패: ${runError}`}</div>}
      {view.needs_run && (
        <div className="fin-card check-run">
          <span className="muted">
            {computing ? `${view.markets} 종목 계산 중… ${String(signals?.progress ?? "")}`
              : "이 매매전략은 유니버스 전체 순위가 필요합니다. Trading Universe의 전략 신호 계산 결과를 씁니다."}
          </span>
          <span className="spacer" />
          <button onClick={() => void compute()} disabled={!!running || starting}
                  title={`Trading Universe의 ${view.markets} 종목 전체로 계산합니다`}>계산</button>
        </div>
      )}
      {check && (
        <>
          <div className="check-verdict" style={{ color: verdictColor(check.verdict) }}>{check.verdict_text}</div>
          {check.score && (
            <div className="check-score">
              <span className="kpi-caption">{check.score_caption}</span>
              <span className="check-score-value">{check.score}</span>
              <span className="muted">{check.score_hint}</span>
            </div>
          )}
          {check.metrics.length > 0 && (
            <div className="fin-kpis">
              {check.metrics.map((m) => (
                <div key={m.label} className="fin-kpi" title={m.help}>
                  <div className="kpi-caption">{m.label}</div>
                  <div className="fin-kpi-value">{m.value}</div>
                  <div className="fin-kpi-help">{m.help}</div>
                </div>
              ))}
            </div>
          )}
          <div className="check-lists">
            {([["진입 조건", check.entry, false], ["청산 조건", check.exit, true]] as const).map(([title, rows, isExit]) => (
              <div key={title} className="fin-card">
                <div className="fin-head"><span className="fin-title">{title}</span></div>
                {rows.map((r) => {
                  const badge = rowBadge(r, isExit);
                  return (
                    <div key={r.label} className="check-row">
                      <span className="check-label">{r.label}</span>
                      {r.value && <span className="muted">{r.value}</span>}
                      {badge && <span className={`check-badge ${badge.kind}`}>{badge.text}</span>}
                    </div>
                  );
                })}
              </div>
            ))}
          </div>
          {check.note && <div className="muted check-note">{check.note}</div>}
        </>
      )}
    </div>
  );
}
