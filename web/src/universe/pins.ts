// The 전략 신호 pin (UniverseTab._sort_all_data, docs/ui.md 8.95): a variant's Top rows first in
// rank order, then its Bottom rows, then everything else in the server's order; a pinned row
// carries `signal_tag` (the identity cell's meta: "C1 상위 1") and `signal_tip` (the figure the
// list is ordered by). Pure, tested in pins.test.ts.
import type { Row, SignalRun } from "../api";

export function pinRows(rows: readonly Row[], run: SignalRun | null): Row[] {
  if (!run) return rows as Row[];
  const order = new Map<string, [number, number, string, string]>();
  run.top.forEach((p) => order.set(p.ticker, [0, p.rank, p.tag, p.tip]));
  run.bottom.forEach((p) => order.set(p.ticker, [1, p.rank, p.tag, p.tip]));
  const pinned: [Row, [number, number, string, string]][] = [];
  const rest: Row[] = [];
  for (const r of rows) {
    const o = order.get(r.ticker);
    if (o && !r.is_index) pinned.push([{ ...r, signal_tag: o[2], signal_tip: o[3] }, o]);
    else rest.push(r);
  }
  pinned.sort((a, b) => a[1][0] - b[1][0] || a[1][1] - b[1][1]);
  return [...pinned.map((p) => p[0]), ...rest];
}
