// Trading History's 주간 수익률 sub-tab (docs/ui.md 8.221): every lot's weekly or cumulative return at the
// Friday close, one row a lot in buy order, the held lots first. The server computes it in the background
// (GET /api/history/weekly, the "weekly" notice); the page only draws it. The held lots end at the live price,
// asked again at every "history" notice (each minute a quote changes; docs/ui.md 8.227).
import { useEffect, useRef, useState, type ReactNode } from "react";
import { call, type Notice } from "../api";
import { noticeKey, useServerData } from "../useServerData";
import { basisText, cellBg, cellClass, cellTitle, finalKind, lotTitle, pctText, weekColumns, wonText, type Mode, type WeeklyLot,
         type WeeklyResult, type WeeklyState } from "./weekly";
import { amountColor, pctColor } from "../numbers";

function LotRow({ lot, mode, cols }: { lot: WeeklyLot; mode: Mode; cols: number[] }) {
  const last = lot.weeks[lot.weeks.length - 1];
  return (
    <tr>
      <td className="wr-sticky wr-seq">{lot.seq}</td>
      <td className="wr-sticky wr-name" title={lotTitle(lot)}>
        {lot.company}{lot.part && <span className="wr-part">{lot.part === "sold" ? " 매도분" : " 잔량"}</span>}
      </td>
      <td className="wr-sticky wr-date">{lot.buy_date}</td>
      {lot.weeks.length === 0 ? (
        <td className="wr-note" colSpan={cols.length}>{lot.note || "—"}</td>
      ) : cols.map((n) => {
        const w = lot.weeks[n - 1];
        if (!w) return <td key={n} className="wr-blank" />;
        const v = mode === "wk" ? w.wk : w.cum;
        return (
          <td key={n} className={cellClass(w)} style={{ background: cellBg(v, mode) }} title={cellTitle(lot, w)}>
            {pctText(v)}
          </td>
        );
      })}
      <td className="wr-final" title={last ? `${last.label}\n누적 손익 ${wonText(last.pl)}` : undefined}>
        {last && <>
          <span style={{ color: pctColor(last.cum) }}>{pctText(last.cum)}</span>
          <span className="wr-pl" style={{ color: amountColor(last.pl) }}>{wonText(last.pl)}</span>
          <span className="wr-kind">{finalKind(last)}</span>
        </>}
      </td>
    </tr>
  );
}

function Group({ title, lots, mode, cols }: { title: string; lots: WeeklyLot[]; mode: Mode; cols: number[] }): ReactNode {
  if (!lots.length) return null;
  return (
    <>
      <tr className="wr-group"><td colSpan={cols.length + 4}><span>{title} · {lots.length}건</span></td></tr>
      {lots.map((lot) => <LotRow key={`${lot.id}-${lot.part}`} lot={lot} mode={mode} cols={cols} />)}
    </>
  );
}

/** Where the weeks scroll (docs/ui.md 8.222): the table's own horizontal scrollbar spans the fixed columns
 *  too, so the table scrolls only vertically and a scrollbar of its own, between the fixed #-매수일 columns
 *  and 최종/현재, moves the weeks. */
interface Band { left: number; right: number; view: number; content: number }

function useWeekScroll(deps: unknown[]) {
  const wrap = useRef<HTMLDivElement>(null);
  const table = useRef<HTMLTableElement>(null);
  const bar = useRef<HTMLDivElement>(null);
  const [band, setBand] = useState<Band>({ left: 0, right: 0, view: 0, content: 0 });
  useEffect(() => {
    const w = wrap.current, t = table.current;
    if (!w || !t) return;
    const measure = () => {
      const date = t.querySelector<HTMLElement>("th.wr-date");
      const final = t.querySelector<HTMLElement>("th.wr-final");
      const left = date ? date.offsetLeft + date.offsetWidth : 0;
      const right = (final?.offsetWidth ?? 0) + (w.offsetWidth - w.clientWidth);   // + the vertical scrollbar
      const next = { left, right, view: Math.max(w.clientWidth - left - (final?.offsetWidth ?? 0), 0),
                     content: Math.max(t.offsetWidth - left - (final?.offsetWidth ?? 0), 0) };
      setBand((b) => (b.left === next.left && b.right === next.right && b.view === next.view && b.content === next.content
        ? b : next));
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(w);
    ro.observe(t);
    // A sideways wheel (a trackpad, Shift + wheel) over the table moves the weeks too.
    const wheel = (e: WheelEvent) => {
      const dx = e.deltaX || (e.shiftKey ? e.deltaY : 0);
      if (!dx || !bar.current) return;
      bar.current.scrollLeft += dx;
      e.preventDefault();
    };
    w.addEventListener("wheel", wheel, { passive: false });
    return () => { ro.disconnect(); w.removeEventListener("wheel", wheel); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  const onBarScroll = () => { if (wrap.current && bar.current) wrap.current.scrollLeft = bar.current.scrollLeft; };
  return { wrap, table, bar, band, onBarScroll };
}

function WeeklyTable({ result, mode }: { result: WeeklyResult; mode: Mode }) {
  const cols = weekColumns(result);
  const { wrap, table, bar, band, onBarScroll } = useWeekScroll([result, mode]);
  const scrolls = band.content > band.view + 1;
  return (
    <div className="wr-frame">
    <div className="data-table-wrap wr-wrap" ref={wrap}>
      <table className="data-table wr-table" ref={table}>
        <thead>
          <tr>
            <th className="wr-sticky wr-seq">#</th>
            <th className="wr-sticky wr-name">종목명</th>
            <th className="wr-sticky wr-date">매수일</th>
            {cols.map((n) => <th key={n} className="wr-week">{n}주</th>)}
            <th className="wr-final" title="매도한 건은 매도 금액(수수료 · 세금 반영), 보유 중인 건은 현재가, 장이 열리지 않은 때는 최근 종가로 평가(매도 비용 미반영)">최종/현재</th>
          </tr>
        </thead>
        <tbody>
          <Group title="보유 중" lots={result.held} mode={mode} cols={cols} />
          <Group title="청산 완료" lots={result.closed} mode={mode} cols={cols} />
        </tbody>
      </table>
      {!result.held.length && !result.closed.length && <div className="data-table-empty">거래 기록이 없습니다</div>}
    </div>
    <div className="wr-hbar" ref={bar} onScroll={onBarScroll}
         style={{ marginLeft: band.left, marginRight: band.right, visibility: scrolls ? "visible" : "hidden" }}>
      <div style={{ width: band.content, height: 1 }} />
    </div>
    </div>
  );
}

/** The sub-tab: asks the server when it opens and whenever the trades or the result change. The server
 *  computes ahead (docs/ui.md 8.240); a GET starts a computation too when the result is out of date. */
export default function WeeklyView({ notices, mode, onLoginRequired }: {
  notices: Record<string, Notice>; mode: Mode; onLoginRequired: () => void;
}) {
  const key = `${noticeKey(notices.weekly)}|${noticeKey(notices.history)}`;
  const { data, error } = useServerData<WeeklyState>(() => call("/api/history/weekly"), key, onLoginRequired);
  const result = data?.result;
  const failed = Object.entries(result?.errors ?? {});
  return (
    <>
      {result ? <WeeklyTable result={result} mode={mode} /> : (
        <div className="center">
          {error ? `주간 수익률을 불러오지 못했습니다 (${error})`
            : data?.error ? `주간 수익률을 계산하지 못했습니다 (${data.error})` : "서버가 주간 수익률을 계산하는 중입니다..."}
        </div>
      )}
      <footer className="footer">
        <span>{result ? `보유 ${result.held.length}건 · 청산 ${result.closed.length}건` : ""}</span>
        <span>{result ? basisText(result) : ""}</span>
        <span className="muted">KRX 정규장 종가(수정 전) · 금요일 휴장이면 그 주의 마지막 거래일</span>
        {data?.running && <span className="muted">계산 중…</span>}
        {result && data?.error && <span className="footer-error">{data.error}</span>}
        {failed.length > 0 && (
          <span className="footer-error" title={failed.map(([t, why]) => `${t}: ${why}`).join("\n")}>
            가격 없음 {failed.length}종목</span>
        )}
        {error && <span className="footer-error">서버 연결 끊김 ({error})</span>}
      </footer>
    </>
  );
}
