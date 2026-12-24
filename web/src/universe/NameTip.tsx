// The identity cell's box (docs/ui.md 8.234): the whole name when the cell cuts it, with the pinned 전략 신호 figure
// and the 주간 강세 weeks. Drawn like the 주간 등락 window's box (.wm-tip), at once, under the row. It keeps its own
// state, so moving over the rows does not render the table again.
import { forwardRef, useImperativeHandle, useState } from "react";
import type { Row } from "../api";
import { PROFIT } from "../theme";
import { marketLabel } from "./format";
import type { Strong } from "./strength";

export interface NameTip {
  ticker: string; name: string; meta: string;
  /** The figure a pinned run orders the row by. */
  signal?: string;
  /** "주간 3/4", only where a pinned run's tag took its place in the cell. */
  weekly?: string;
  hits: Strong["hits"];
}

/** What the box says about a row; null when the cell already shows it all (`cut`: the name ends in "…"). */
export function nameTip(row: Row, strong: Strong | undefined, cut: boolean): NameTip | null {
  const signal = (row.signal_tip as string | undefined) || undefined;
  if (!cut && !signal && !strong) return null;
  // The weeks are ranks within one market, which may be the other one of a name in two.
  const market = strong ? strong.market : marketLabel(row.market);
  return {
    ticker: row.ticker, name: row.name || row.ticker, meta: [row.ticker, market].filter(Boolean).join(" · "),
    signal, weekly: row.signal_tag && strong ? strong.tag : undefined, hits: strong?.hits ?? [],
  };
}

const GAP = 4;
const ROOM = 180;      // the tallest box: a pinned figure, the tag and four weeks

/** Under the row, above it where the window ends: the name itself is never covered. */
export function tipPlace(cell: { left: number; top: number; bottom: number }, windowHeight: number) {
  return windowHeight - cell.bottom < ROOM
    ? { left: cell.left, bottom: windowHeight - cell.top + GAP }
    : { left: cell.left, top: cell.bottom + GAP };
}

export interface NameTipHandle { show: (tip: NameTip, cell: DOMRect) => void; hide: () => void }

export const NameTipBox = forwardRef<NameTipHandle>(function NameTipBox(_, ref) {
  const [at, setAt] = useState<{ tip: NameTip; cell: DOMRect } | null>(null);
  useImperativeHandle(ref, () => ({
    // Asked at every pointer move: the same row at the same place draws nothing.
    show: (tip, cell) => setAt((was) => (was && was.tip.ticker === tip.ticker && was.cell.top === cell.top ? was : { tip, cell })),
    hide: () => setAt(null),
  }), []);
  if (!at) return null;
  const { tip, cell } = at;
  return (
    <div className="wm-tip name-tip" style={tipPlace(cell, window.innerHeight)}>
      <div className="wm-tip-title">{tip.name}</div>
      <div className="name-tip-meta">{tip.meta}</div>
      {tip.signal && <div className="name-tip-part">{tip.signal}</div>}
      {tip.hits.length > 0 && (
        <div className="name-tip-part">
          {tip.weekly && <div style={{ color: PROFIT }}>{tip.weekly}</div>}
          <div className="name-tip-hits">
            {tip.hits.map((h) => [
              <span key={`${h.week} w`}>{h.week}</span>,
              <span key={`${h.week} n`}>{h.rank}위</span>,
              <span key={`${h.week} r`}>{h.ret}</span>,
            ])}
          </div>
        </div>
      )}
    </div>
  );
});
