// The 주간 등락 window (docs/ui.md 8.182): for one market, every week of the last three months side by side
// (oldest on the left, scrolled to the newest), each week's TOP_N risers on top and TOP_N fallers below.
// A cell shows the name and the week's return; hovering it shows the start (the week before's close),
// the close -- the combined KRX + NXT close for a stock NXT trades (services/weekly_movers.py) --,
// their difference and the return. ETF 제외 (on by default) leaves the ETFs / ETNs out. A click on a
// stock opens its MA chart.
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api, errorText, LoginRequired, type Row, type WeeklyMover, type WeeklyMovers as Movers } from "../api";
import { fixed, signColor, signed } from "../numbers";
import Modal from "../ui/Modal";
import { MARKETS } from "./markets";

const US_MARKETS = new Set(["NASDAQ 100", "S&P500"]);
/** The risers and fallers listed a week (services/weekly_movers.py TOP_N). */
export const TOP_N = 20;

type Week = Movers["weeks"][number];

/** "12.14~12.18" from ISO dates. */
export function weekLabel(start: string, end: string | null): string {
  const md = (d: string) => `${d.slice(5, 7)}.${d.slice(8, 10)}`;
  return end && end !== start ? `${md(start)}~${md(end)}` : md(start);
}

/** A price as the window writes it: won without decimals, dollars with two. */
export function closeText(v: number, usd: boolean): string {
  return usd ? `$${fixed(v, 2)}` : fixed(v);
}

/** The close minus the start, signed: "+1,250", "-$3.20". */
export function diffText(close: number, base: number, usd: boolean): string {
  const d = close - base;
  if (!usd) return signed(Math.round(d));
  const text = fixed(Math.abs(d), 2);
  return `${d < 0 && text !== "0.00" ? "-" : "+"}$${text}`;
}

/** The market the window shows: `current` while it is switched on, else the first one on (in display
 *  order); `current` when none is. */
export function activeMarket(markets: readonly string[], current: string): string {
  if (markets.includes(current)) return current;
  return MARKETS.find(([key]) => markets.includes(key))?.[0] ?? current;
}

/** A market's stocks among `rows` as one text (code and name, sorted), the server's rule
 *  (services/weekly_movers.py in_market): it changes when a stock comes or goes, not with the quotes. */
export function marketComposition(rows: readonly Row[], market: string): string {
  return rows.filter((r) => !r.is_index && r.ticker && (r.market === market || (r.also_in ?? []).includes(market)))
    .map((r) => `${r.ticker}\t${r.name ?? ""}`).sort().join("\n");
}

interface Tip { item: WeeklyMover; week: Week; x: number; y: number }

function TipBox({ tip, usd }: { tip: Tip; usd: boolean }) {
  const { item, week } = tip;
  const color = signColor(Math.round(item.ret * 100) / 100);
  // Kept inside the window: near the right or bottom edge it opens left / up.
  const style = { left: Math.min(tip.x + 14, window.innerWidth - 230), top: Math.min(tip.y + 14, window.innerHeight - 150) };
  return (
    <div className="wm-tip" style={style}>
      <div className="wm-tip-title">{item.name} <span className="muted">{item.ticker}</span></div>
      <div className="wm-tip-week">{weekLabel(week.start, week.end)}{week.partial ? " (진행 중)" : ""}</div>
      <dl>
        <dt>시작가</dt><dd>{closeText(item.base, usd)}</dd>
        <dt>종가</dt><dd>{closeText(item.close, usd)}</dd>
        <dt>차이</dt><dd style={{ color }}>{diffText(item.close, item.base, usd)}</dd>
        <dt>상승률</dt><dd style={{ color }}>{signed(item.ret, 2)}%</dd>
      </dl>
    </div>
  );
}

function Cell({ item, week, onOpen, onTip }: {
  item: WeeklyMover | undefined; week: Week; onOpen: (ticker: string) => void; onTip: (tip: Tip | null) => void;
}) {
  if (!item) return <td className="wm-cell wm-empty">-</td>;
  const pct = Math.round(item.ret * 10) / 10;
  const show = (e: React.MouseEvent) => onTip({ item, week, x: e.clientX, y: e.clientY });
  return (
    <td className="wm-cell" onClick={() => onOpen(item.ticker)} onMouseEnter={show} onMouseMove={show}
        onMouseLeave={() => onTip(null)}>
      <span className="wm-name">{item.name}</span>
      <span className="wm-ret" style={{ color: signColor(pct) }}>{signed(item.ret, 1)}%</span>
    </td>
  );
}

export default function WeeklyMovers({ markets, rows, onOpenChart, onClose, onLoginRequired }: {
  markets: string[]; rows: Row[]; onOpenChart: (row: Row) => void; onClose: () => void; onLoginRequired: () => void;
}) {
  const shown = MARKETS.filter(([key]) => markets.includes(key));
  const [picked, setMarket] = useState(shown[0]?.[0] ?? "KOSPI");
  // A market switched off (here or in another browser) gives way to the first one on
  // (code review/codex.md 2026-12-18 P1).
  const market = activeMarket(markets, picked);
  // Asked again when the market's stocks change -- its load ending while the window is open, a stock
  // added or removed --, not at every minute's quotes.
  const members = useMemo(() => marketComposition(rows, market), [rows, market]);
  const [noEtf, setNoEtf] = useState(true);
  const [data, setData] = useState<Movers | null>(null);
  const [error, setError] = useState("");
  const [tip, setTip] = useState<Tip | null>(null);
  const scroller = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let live = true;
    setData(null);
    setError("");
    setTip(null);
    api.weeklyMovers(market, !noEtf).then(
      (got) => { if (live) setData(got); },
      (e) => {
        if (!live) return;
        if (e instanceof LoginRequired) { onLoginRequired(); return; }
        setError(errorText(e));
      });
    return () => { live = false; };
  }, [market, members, noEtf, onLoginRequired]);

  // The newest week in view.
  useLayoutEffect(() => {
    const el = scroller.current;
    if (el) el.scrollLeft = el.scrollWidth;
  }, [data]);

  const usd = US_MARKETS.has(market);
  const open = (ticker: string) => {
    const row = rows.find((r) => r.ticker === ticker);
    if (row) { setTip(null); onOpenChart(row); }
  };
  const weeks = data?.weeks ?? [];
  const ranks = Array.from({ length: TOP_N }, (_, i) => i);
  const section = (label: string, pick: (w: Week) => WeeklyMover[], mark: string) => (
    <>
      <tr className="wm-section"><th className="wm-rank">{label}</th><td colSpan={weeks.length} /></tr>
      {ranks.map((i) => (
        <tr key={`${mark}${i}`}>
          <th className="wm-rank">{mark}{i + 1}</th>
          {weeks.map((w) => <Cell key={w.start} item={pick(w)[i]} week={w} onOpen={open} onTip={setTip} />)}
        </tr>
      ))}
    </>
  );

  let caption = "";
  if (data) {
    caption = `${data.from} 이후 주간(그 주 마지막 종가 ÷ 전주 마지막 종가) 등락률 · 종목 ${data.stocks.toLocaleString()}개`;
    if (data.excluded) caption += ` (ETF · ETN ${data.excluded.toLocaleString()}개 제외)`;
    if (data.missing) caption += ` · 일봉 없음 ${data.missing}개 제외`;
    if (!usd) caption += " · NXT 거래 종목은 NXT 포함 종가";
  }

  return (
    <Modal title={`주간 등락 상위 · 하위 ${TOP_N}`} className="wm-dialog" onClose={onClose}
           footer={<><span className="lead">종목에 마우스를 올리면 시작가 · 종가 · 차이 · 상승률, 누르면 이평 차트</span>
             <button onClick={onClose}>닫기</button></>}>
      <div className="wm-head">
        {shown.map(([key, label]) => (
          <button key={key} className={key === market ? "seg on" : "seg"} aria-pressed={key === market} onClick={() => setMarket(key)}>
            {label}
          </button>
        ))}
        <button className={noEtf ? "seg on wm-etf" : "seg wm-etf"} aria-pressed={noEtf}
                title="켜면 ETF와 ETN을 빼고 주식만 순위에 넣습니다" onClick={() => setNoEtf((v) => !v)}>
          ETF 제외
        </button>
        {caption && <span className="muted wm-caption" title={caption}>{caption}</span>}
        {data?.funds_unknown && noEtf && <span className="footer-error">ETF 목록을 받지 못해 ETF가 섞여 있을 수 있습니다</span>}
      </div>
      {!data ? <div className="center">{error ? `불러오지 못했습니다 (${error})` : "주간 등락률 계산 중..."}</div>
        : weeks.length === 0 ? <div className="center">표시할 주가 없습니다</div>
        : (
          <div className="wm-scroll" ref={scroller} onScroll={() => setTip(null)}>
            <table className="wm-table">
              <thead>
                <tr>
                  <th className="wm-rank">주차</th>
                  {weeks.map((w) => (
                    <th key={w.start} className="wm-week" title={`${w.count.toLocaleString()}개 종목 중`}>
                      {weekLabel(w.start, w.end)}{w.partial && <div className="wm-partial">진행 중</div>}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {section("상승 상위", (w) => w.top, "▲")}
                {section("하락 상위", (w) => w.bottom, "▼")}
              </tbody>
            </table>
          </div>
        )}
      {tip && <TipBox tip={tip} usd={usd} />}
    </Modal>
  );
}
