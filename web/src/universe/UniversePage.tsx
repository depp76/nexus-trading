// The Trading Universe tab (ported from the desktop's ui/universe_tab.py UniverseTab): the toolbar -- search | the
// market toggles | the 종목 menu (전체 / 보유 / 관심 / 주간 강세, docs/ui.md 8.189, 8.225), 전략 신호 (the strategy pin and the range conditions, docs/ui.md 8.95) and the
// ATR period ····· 주간 등락, 종목 추가 (the primary action, right end; docs/ui.md 8.187) --, the table with
// its right-click menu (docs/ui.md 1.8) and the footer with the heat legend. The rows, the market
// toggles and the status are App's (the Dashboard reads them too); the rest is this page's.
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, errorText, LoginRequired, type Notice, type Ranges, type Row, type SignalsView, type Universe, type WeeklyStrength } from "../api";
import { hasStockPages, type ChartPage } from "../chart/pages";
import { createGate } from "../requests";
import { menuLabel } from "../ui/menu";
import MenuButton from "../ui/MenuButton";
import ConfirmDialog from "../ui/ConfirmDialog";
import AddTickerDialog from "./AddTickerDialog";
import ConditionsDialog from "./ConditionsDialog";
import { conditionCounts, describeRanges, rowPasses, STATUS_FILTERS } from "./filters";
import HeatLegend from "./HeatLegend";
import { MARKETS, rowsForMarkets, US_INDICES } from "./markets";
import { pinRows } from "./pins";
import SignalPanel from "./SignalPanel";
import StockReport from "./StockReport";
import { statusOf, type Highlights } from "./status";
import UniverseTable from "./UniverseTable";
import { removeConfirmText, removedText, removeFailedText } from "./removal";
import { STRONG, strengthKey, strengthPeriod, strongRows, type StrongMap } from "./strength";
import AlertLine from "../ui/AlertLine";
import FilterBar from "../ui/FilterBar";


// The ATR chart (ECharts) is loaded the first time one opens.
const AtrChart = lazy(() => import("./AtrChart"));
const WeeklyMovers = lazy(() => import("./WeeklyMovers"));

const ATR_PERIODS = [14, 20];
const STRENGTH_RETRY_MS = 60_000;

/** `next`, or the last map while it says the same: the quotes rebuild it every minute, and a new map redraws
 *  the identity cells. */
function useSameStrong(next: StrongMap): StrongMap {
  const kept = useRef(next);
  const text = (m: StrongMap) => JSON.stringify([...m]);
  if (kept.current !== next && text(kept.current) !== text(next)) kept.current = next;
  return kept.current;
}

interface Menu { row: Row; x: number; y: number }

/** The right-click menu (StockTable.contextMenuEvent). */
function RowMenu({ menu, status, onClose, onCycle, onChart, onNews, onReport, onRemove }: {
  menu: Menu; status: string; onClose: () => void; onCycle: () => void; onChart: () => void; onNews: () => void;
  onReport: () => void; onRemove: () => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const away = (e: Event) => { if (!box.current?.contains(e.target as Node)) onClose(); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("mousedown", away);
    window.addEventListener("wheel", away, { passive: true });
    window.addEventListener("keydown", esc);
    return () => {
      window.removeEventListener("mousedown", away);
      window.removeEventListener("wheel", away);
      window.removeEventListener("keydown", esc);
    };
  }, [onClose]);
  const toggleLabel = status === "On" ? "관심으로 표시" : status === "Tg" ? "보유/관심 해제" : "보유로 표시";
  const item = (label: string, act: () => void) => (
    <button className="menu-item" onClick={() => { onClose(); act(); }}>{label}</button>
  );
  // Kept inside the window: a click near the right or bottom edge opens it up / left.
  const style = { left: Math.min(menu.x, window.innerWidth - 190), top: Math.min(menu.y, window.innerHeight - 170) };
  return (
    <div className="row-menu" ref={box} style={style} onContextMenu={(e) => e.preventDefault()}>
      {item(toggleLabel, onCycle)}
      {item("이평 차트 보기", onChart)}
      {hasStockPages(menu.row) && item("주요 뉴스", onNews)}
      {item("AI 종목 리포트", onReport)}
      {/* An index row is no Universe member and could not be added back: no remove. */}
      {!menu.row.is_index && <><div className="menu-sep" />{item("목록에서 제거", onRemove)}</>}
    </div>
  );
}

export default function UniversePage(props: {
  data: Universe | null;
  markets: string[];
  onToggleMarket: (market: string) => void;
  loading: string[];
  retry: string;
  errors: string[];
  highlights: Highlights;
  onCycleStatus: (ticker: string) => void;
  onOpenChart: (row: Row, page?: ChartPage) => void;
  onPinnedSignal?: (variant: string) => void;   // the MA chart's 전략 점검 starts on the pinned variant
  notices: Record<string, Notice>;
  onLoginRequired: () => void;
}) {
  const { data, markets, highlights, onLoginRequired } = props;
  const [search, setSearch] = useState("");
  const [gridStocks, setGridStocks] = useState<number | null>(null);     // the stocks the grid shows after the search
  const [statusIdx, setStatusIdx] = useState(0);
  const [atrPeriod, setAtrPeriod] = useState(20);
  const [usIndex, setUsIndex] = useState("");       // the part of the US market shown (docs/ui.md 8.242)
  const [on, setOn] = useState<Ranges>({});
  const [off, setOff] = useState<Ranges>({});
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [panelOpen, setPanelOpen] = useState(false);
  const [conditionsOpen, setConditionsOpen] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [addMarket, setAddMarket] = useState("KOSPI");
  const [menu, setMenu] = useState<Menu | null>(null);
  // One function for the page's life: a new one makes the table refresh every identity cell (code review/gemini.md 2026-12-22).
  const openMenu = useCallback((row: Row, x: number, y: number) => setMenu({ row, x, y }), []);
  const [reportRow, setReportRow] = useState<Row | null>(null);
  const [atrRow, setAtrRow] = useState<Row | null>(null);
  const [removeRow, setRemoveRow] = useState<Row | null>(null);
  const [moversOpen, setMoversOpen] = useState(false);
  // 전략 신호: the variant pinned (or asked for) and the server's runs.
  const [pinned, setPinned] = useState<string | null>(null);
  const [signals, setSignals] = useState<SignalsView | null>(null);
  const asking = useRef(false);        // a run request not answered yet: its view is not in
  // The signals view is asked at every notice and after every run request: the newest answer wins.
  const signalsGate = useRef(createGate()).current;
  useEffect(() => () => signalsGate.reset(), [signalsGate]);
  // The last prefs save sent: an older save's failure does not roll a newer choice back.
  const prefsSeq = useRef(0);

  const fail = useCallback((e: unknown, what: string) => {
    if (e instanceof LoginRequired) { onLoginRequired(); return; }
    setError(`${what} (${errorText(e)})`);
  }, [onLoginRequired]);

  // The saved ATR period and conditions (custom_settings.json), again when another browser saves.
  const prefsNotice = props.notices["universe-prefs"];
  useEffect(() => {
    let live = true;
    api.universePrefs().then((p) => {
      if (!live) return;
      setAtrPeriod(p.atr_period);
      setUsIndex(p.us_index ?? "");
      setOn(p.signals.on);
      setOff(p.signals.off);
    }, (e) => { if (live) fail(e, "Universe 설정을 읽지 못했습니다"); });
    return () => { live = false; };
  }, [prefsNotice, fail]);

  const signalsNotice = props.notices.signals;
  const loadSignals = useCallback(async () => {
    const ticket = signalsGate.begin();
    try {
      const got = await api.signals();
      if (ticket.take()) setSignals(got);
    } catch (e) {
      if (ticket.live() && ticket.take()) fail(e, "전략 신호를 읽지 못했습니다");
    }
  }, [fail, signalsGate]);
  useEffect(() => { void loadSignals(); }, [signalsNotice, loadSignals]);

  // A run that ended without a result unpins with its error (UniverseTab._on_signals_finished).
  useEffect(() => {
    if (!pinned || !signals || asking.current) return;
    if (signals.runs[pinned] || signals.running === pinned) return;
    setPinned(null);
    if (signals.error) setError(`전략 신호 계산 실패: ${signals.error}`);
  }, [pinned, signals]);

  const onPinnedSignal = props.onPinnedSignal;
  useEffect(() => { onPinnedSignal?.(pinned ?? ""); }, [pinned, onPinnedSignal]);

  const pinnedRun = pinned ? signals?.runs[pinned] ?? null : null;
  useEffect(() => {
    if (pinnedRun) { setMessage(pinnedRun.status); setError(""); }
  }, [pinnedRun]);

  const pick = async (vid: string | null) => {
    setPanelOpen(false);
    if (vid === null) {
      if (pinned) setMessage("전략 신호 순서 해제, 기본 순서로 복원.");
      setPinned(null);
      return;
    }
    setPinned(vid);
    setError("");
    asking.current = true;
    let signedOut = false;
    try {
      const got = await api.runSignals(vid);
      if (got.status === "busy") { setPinned(null); setError("다른 전략 신호를 계산하는 중입니다"); }
      else if (got.status === "started" || got.status === "running") setMessage(`${vid} 전략 신호 계산 중...`);
    } catch (e) {
      setPinned(null);
      signedOut = e instanceof LoginRequired;
      fail(e, "전략 신호 계산 실패");
    } finally {
      asking.current = false;
      // After a 401 the page has signed out: nothing is asked again (code review/gemini.md 2026-12-19).
      if (!signedOut) await loadSignals();
    }
  };

  // Shown at once; a save that fails puts back what was there (unless a newer save came since).
  const saveConditions = async (nextOn: Ranges, nextOff: Ranges) => {
    const [prevOn, prevOff] = [on, off];
    const mine = ++prefsSeq.current;
    setOn(nextOn);
    setOff(nextOff);
    try {
      await api.saveUniversePrefs({ signals: { on: nextOn, off: nextOff } });
    } catch (e) {
      if (mine === prefsSeq.current && !(e instanceof LoginRequired)) { setOn(prevOn); setOff(prevOff); }
      fail(e, "조건을 저장하지 못했습니다");
    }
  };

  const chooseAtr = async (period: number) => {
    const prev = atrPeriod;
    const mine = ++prefsSeq.current;
    setAtrPeriod(period);
    try {
      await api.saveUniversePrefs({ atr_period: period });
    } catch (e) {
      if (mine === prefsSeq.current && !(e instanceof LoginRequired)) setAtrPeriod(prev);
      fail(e, "ATR 기간을 저장하지 못했습니다");
    }
  };

  const chooseUsIndex = async (index: string) => {
    const prev = usIndex;
    const mine = ++prefsSeq.current;
    setUsIndex(index);
    try {
      await api.saveUniversePrefs({ us_index: index });
    } catch (e) {
      if (mine === prefsSeq.current && !(e instanceof LoginRequired)) setUsIndex(prev);
      fail(e, "미국 지수 선택을 저장하지 못했습니다");
    }
  };

  const remove = async (row: Row) => {
    setRemoveRow(null);
    try {
      await api.removeTicker(row.ticker);
      setMessage(removedText(row));
    } catch (e) {
      fail(e, removeFailedText(row));
    }
  };

  const status = STATUS_FILTERS[statusIdx][0];
  const marketRows = useMemo(() => rowsForMarkets(data?.rows ?? [], markets, usIndex), [data, markets, usIndex]);
  // 주간 강세 (docs/ui.md 8.225): asked for once the rows are in and whenever strengthKey changes; a failure is asked
  // again after a minute, the last list kept meanwhile.
  const [strength, setStrength] = useState<WeeklyStrength | null>(null);
  const [strengthError, setStrengthError] = useState("");
  const [strengthTry, setStrengthTry] = useState(0);
  const strengthAsk = useMemo(() => (data?.loaded ? strengthKey(marketRows, markets, data.updated_at) : ""), [data, marketRows, markets]);
  useEffect(() => {
    if (!strengthAsk) return;
    let live = true;
    let timer: number | undefined;
    api.weeklyStrength().then(
      (got) => { if (live) { setStrength(got); setStrengthError(""); } },
      (e) => {
        if (!live) return;
        if (e instanceof LoginRequired) { onLoginRequired(); return; }
        setStrengthError(errorText(e));
        timer = window.setTimeout(() => setStrengthTry((n) => n + 1), STRENGTH_RETRY_MS);
      });
    return () => { live = false; window.clearTimeout(timer); };
  }, [strengthAsk, strengthTry, onLoginRequired]);
  const strong = useSameStrong(useMemo(() => strongRows(marketRows, strength, markets), [marketRows, strength, markets]));
  const strengthNote = status !== STRONG ? ""
    : strengthError ? `주간 강세를 계산하지 못했습니다 (${strengthError}). 1분 뒤 다시 시도합니다.`
      : !strength ? "주간 강세 계산 중..."
        : [strengthPeriod(strength, markets),
           markets.some((m) => strength.markets[m]?.funds_unknown) && "ETF 목록을 받지 못해 ETF가 섞여 있을 수 있습니다"]
          .filter(Boolean).join(" · ");
  const shownRows = useMemo(
    () => pinRows(marketRows, pinnedRun).filter((r) => rowPasses(r, status, highlights, on, atrPeriod, strong)),
    [marketRows, pinnedRun, status, highlights, on, atrPeriod, strong]);
  const counts = useMemo(() => (panelOpen ? conditionCounts(marketRows, { ...off, ...on }, atrPeriod) : {}),
    [panelOpen, marketRows, on, off, atrPeriod]);
  const stocks = marketRows.filter((r) => !r.is_index).length;
  const shownStocks = shownRows.filter((r) => !r.is_index).length;

  const nSignals = Object.keys(on).length + (pinned ? 1 : 0);
  const signalTip = [
    pinned && `전략: ${pinned} ${signals?.variants.find((v) => v.id === pinned)?.title ?? ""}`,
    Object.keys(on).length > 0 && `조건: ${describeRanges(on)}`,
    Object.keys(off).length > 0 && `꺼짐: ${describeRanges(off)}`,
  ].filter(Boolean).join("\n") || undefined;      // nothing on: the panel itself says what it does (docs/ui.md 8.235)
  const running = signals?.running ?? "";
  const progress = running ? `${running} 전략 신호 계산 중${signals?.progress ? `: ${signals.progress}` : "..."}` : "";

  return (
    <>
      <div className="toolbar">
        <input className="search" placeholder="종목명 또는 코드 검색" value={search} onChange={(e) => setSearch(e.target.value)} />
        <span className="toolbar-sep" />
        <span className="market-toggles">
          {MARKETS.map(([key, label]) => {
            const toggle = <button key={key} className={markets.includes(key) ? "toolbar-btn on" : "toolbar-btn"} aria-pressed={markets.includes(key)}
                    title={`${label}: 켜면 종목을 받아 표시합니다 (최소 한 시장 선택)`} onClick={() => props.onToggleMarket(key)}>
              {label}
            </button>;
            if (key !== "US") return toggle;
            // One control of two halves (docs/ui.md 8.242): the toggle, and which index of the market is shown. The
            // right half keeps its place while the market is off, so nothing beside it moves.
            const usOn = markets.includes("US");
            return (
              <span key={key} className="split-btn">
                {toggle}
                <MenuButton label={menuLabel(US_INDICES.find(([k]) => k === usIndex)?.[1] ?? "")} on={usOn && !!usIndex}
                            disabled={!usOn} ariaLabel="표시할 미국 지수"
                            title={usOn ? "미국 종목을 지수별로 봅니다 (직접 추가한 종목은 늘 표시)" : "미국을 켜면 지수를 고를 수 있습니다"}
                            groups={[{ items: US_INDICES.map(([k, name]) => ({ key: k, label: name, checked: k === usIndex })) }]}
                            onPick={(k) => { if (k !== usIndex) void chooseUsIndex(k); }} />
              </span>
            );
          })}
        </span>
        <span className="toolbar-sep" />
        <MenuButton label={menuLabel(`종목: ${STATUS_FILTERS[statusIdx][2] ?? STATUS_FILTERS[statusIdx][1]}`)} on={!!status} ariaLabel="표시할 종목"
                    title="주간 강세: 최근 4주 중 2주 이상 상승 상위 30, 하락 하위 30 없음, MA60 위 (ETF 제외)"
                    groups={[{ items: STATUS_FILTERS.map(([key, label]) => ({ key, label, checked: key === status })) }]}
                    onPick={(key) => setStatusIdx(Math.max(0, STATUS_FILTERS.findIndex(([k]) => k === key)))} />
        <span className="signal-anchor">
          <button className={nSignals ? "toolbar-btn signal-btn on" : "toolbar-btn signal-btn"} title={signalTip}
                  onClick={() => setPanelOpen((o) => !o)}>
            {nSignals ? `전략 신호 (${nSignals})` : "전략 신호"}
          </button>
          {panelOpen && (
            <SignalPanel variants={signals?.variants ?? []} current={pinned} busy={!!running} on={on} off={off}
              counts={counts} onPick={(vid) => void pick(vid)} onConditions={(a, b) => void saveConditions(a, b)}
              onAdd={() => { setPanelOpen(false); setConditionsOpen(true); }} onClose={() => setPanelOpen(false)} />
          )}
        </span>
        {/* The ATR period as a menu like 종목 (docs/ui.md 8.199): chosen, saved on the server as before. */}
        <MenuButton label={menuLabel(`ATR ${atrPeriod}일`)} ariaLabel="ATR 기간"
                    title="ATR% 열 · 필터 · 차트의 기간"
                    groups={[{ items: ATR_PERIODS.map((p) => ({ key: String(p), label: `${p}일`, checked: p === atrPeriod })) }]}
                    onPick={(k) => { if (Number(k) !== atrPeriod) void chooseAtr(Number(k)); }} />
        <span className="spacer" />
        {props.loading.length > 0 && (
          <span className="muted">{props.loading.map((m) => MARKETS.find(([k]) => k === m)?.[1] ?? m).join(" · ")} 불러오는 중...</span>
        )}
        <button className="toolbar-btn" title="켜 둔 시장마다 최근 3개월의 주간 등락률 상위 · 하위 30종목을 주차별로 봅니다"
                onClick={() => setMoversOpen(true)}>
          주간 등락
        </button>
        <button className="toolbar-btn primary" title="유니버스에 없는 종목을 시장과 코드로 하나 추가합니다" onClick={() => setAddOpen(true)}>
          종목 추가
        </button>
      </div>
      {/* The rows' load failing or retried, under the toolbar (docs/ui.md 8.200); the server retries by itself. */}
      {data?.loaded && <AlertLine items={[{ key: "load", text: props.retry || (data.error ? `Universe 일부를 불러오지 못했습니다 (${data.error}). 서버가 다시 시도합니다.` : "") }]} />}
      {/* What narrows the table, right over it (docs/ui.md 8.200): the pinned 전략 신호 order (was a chip in the
          toolbar, 8.195). A column sort unpins too. A search or the 종목 filter adds no line here (8.210): the table
          keeps its place, and the footer's `종목 n / m개` gives the count. */}
      <FilterBar items={[
        ...(pinnedRun ? [{ key: "pin", text: `${pinnedRun.variant} 전략 신호 순서로 고정 중`, action: "고정 해제",
                           onAction: () => void pick(null),
                           title: "Top / Bottom 종목이 표 맨 위에 있습니다. 열 머리를 눌러 정렬해도 풀립니다." }] : []),
      ]} />
      {data && !data.loaded ? (
        <div className="center">
          {props.retry || (data.error ? `Universe를 불러오지 못했습니다 (${data.error}). 서버가 다시 시도합니다.` : "서버가 Universe를 불러오는 중입니다...")}
        </div>
      ) : (
        <UniverseTable rows={shownRows} atrPeriod={atrPeriod} quickFilter={search} onOpenChart={props.onOpenChart}
          onShownStocks={setGridStocks}
          strong={strong} highlights={highlights} onCycleStatus={props.onCycleStatus}
          onContextMenu={openMenu}
          onOpenAtr={setAtrRow}
          orderKey={pinnedRun ? `${pinnedRun.variant} ${pinnedRun.as_of}` : ""}
          onUserSorted={() => { if (pinned) { setPinned(null); setMessage("전략 신호 순서 해제 (열 정렬)."); } }} />
      )}
      <footer className="footer">
        <span>종목 {(gridStocks ?? shownStocks) === stocks ? stocks.toLocaleString()
          : `${(gridStocks ?? shownStocks).toLocaleString()} / ${stocks.toLocaleString()}`}개</span>
        {strengthNote && <span className={strengthError ? "footer-error" : "muted"}>{strengthNote}</span>}
        {progress ? <span className="muted footer-msg">{progress}</span>
          : message && <span className="muted footer-msg" title={message}>{message}</span>}
        {[...props.errors, error].filter(Boolean).map((e) => <span key={e} className="footer-error">{e}</span>)}
        <span className="spacer" />
        <HeatLegend />
      </footer>
      {menu && (
        <RowMenu menu={menu} status={statusOf(highlights, menu.row.ticker)} onClose={() => setMenu(null)}
          onCycle={() => props.onCycleStatus(menu.row.ticker)} onChart={() => props.onOpenChart(menu.row)}
          onNews={() => props.onOpenChart(menu.row, "news")}
          onReport={() => setReportRow(menu.row)} onRemove={() => setRemoveRow(menu.row)} />
      )}
      {removeRow && (
        <ConfirmDialog title="목록에서 제거" action="목록에서 제거" danger onCancel={() => setRemoveRow(null)}
                       onConfirm={() => void remove(removeRow)}>
          <div>{removeConfirmText(removeRow)}</div>
        </ConfirmDialog>
      )}
      {addOpen && (
        <AddTickerDialog market={addMarket} onClose={() => setAddOpen(false)} onLoginRequired={onLoginRequired}
          onAdded={(market, text) => { setAddMarket(market); setAddOpen(false); setMessage(text); setError(""); }} />
      )}
      {conditionsOpen && (
        <ConditionsDialog conditions={{ ...off, ...on }} onClose={() => setConditionsOpen(false)}
          onSave={(next) => {
            // New or edited conditions come back ticked; untouched unticked ones stay unticked.
            const a: Ranges = {}, b: Ranges = {};
            for (const [k, v] of Object.entries(next)) {
              const old = off[k];
              (old && old[0] === v[0] && old[1] === v[1] ? b : a)[k] = v;
            }
            setConditionsOpen(false);
            void saveConditions(a, b);
            setPanelOpen(true);
          }} />
      )}
      {reportRow && <StockReport row={reportRow} onClose={() => setReportRow(null)} onLoginRequired={onLoginRequired} />}
      {moversOpen && (
        <Suspense fallback={null}>
          <WeeklyMovers markets={markets} rows={data?.rows ?? []} onOpenChart={props.onOpenChart}
            onClose={() => setMoversOpen(false)} onLoginRequired={onLoginRequired} />
        </Suspense>
      )}
      {atrRow && (
        <Suspense fallback={null}>
          <AtrChart row={atrRow} period={atrPeriod} onClose={() => setAtrRow(null)} onLoginRequired={onLoginRequired} />
        </Suspense>
      )}
    </>
  );
}
