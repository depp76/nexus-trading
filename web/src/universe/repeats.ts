// The 주간 등락 window's repeat marks (docs/ui.md 8.184; code review/codex.md and gemini.md 2026-12-18, the user's
// choice of the recommended rule): a stock that made the same side of the ranking at least twice in the last four
// calendar weeks -- the newest week shown and the three before it, the running week included -- is marked in
// those weeks' cells, more strongly from three times. A riser counts only with a return above 0 and a faller
// only below 0 (the bottom 20 of a week where everything rose are no fallers), once a week. Pure functions,
// tested in repeats.test.ts.
import type { WeeklyMovers } from "../api";

type Week = WeeklyMovers["weeks"][number];
export type Side = "up" | "down";

export const WINDOW_WEEKS = 4;   // the newest week and the three before it, by the calendar
export const MIN_REPEATS = 2;    // marked from twice
export const STRONG_REPEATS = 3; // marked more strongly from three times

export interface Hit { start: string; rank: number; partial: boolean }

/** One stock's record on one side in the window. */
export interface Repeat {
  count: number;     // the window's weeks it made this side
  streak: number;    // the longest run of those weeks back to back
  hits: Hit[];       // oldest first
  partial: boolean;  // the running week is among them
}

export interface Repeats {
  window: string[];                      // the window's Mondays, oldest first (some may have no column)
  missing: string[];                     // the window's Mondays without a column
  up: Map<string, Repeat>;               // ticker -> record
  down: Map<string, Repeat>;
}

/** The ISO date `days` after the ISO date `day` (UTC arithmetic: no zone, no DST). */
export function addDays(day: string, days: number): string {
  const d = new Date(`${day}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

/** The records of the newest WINDOW_WEEKS calendar weeks of `weeks` (oldest first, as the server sends them). */
export function repeatsOf(weeks: readonly Week[]): Repeats {
  const empty: Repeats = { window: [], missing: [], up: new Map(), down: new Map() };
  if (!weeks.length) return empty;
  const newest = weeks.reduce((a, w) => (w.start > a ? w.start : a), weeks[0].start);
  const window = Array.from({ length: WINDOW_WEEKS }, (_, i) => addDays(newest, -7 * (WINDOW_WEEKS - 1 - i)));
  const byStart = new Map(weeks.map((w) => [w.start, w]));
  const out: Repeats = { window, missing: window.filter((d) => !byStart.has(d)), up: new Map(), down: new Map() };
  for (const start of window) {
    const week = byStart.get(start);
    if (!week) continue;
    for (const [side, list] of [["up", week.top], ["down", week.bottom]] as const) {
      const seen = new Set<string>();
      list.forEach((item, i) => {
        if (seen.has(item.ticker) || !(side === "up" ? item.ret > 0 : item.ret < 0)) return;
        seen.add(item.ticker);
        const book = out[side];
        const rec = book.get(item.ticker) ?? { count: 0, streak: 0, hits: [], partial: false };
        rec.hits.push({ start, rank: i + 1, partial: week.partial });
        rec.count = rec.hits.length;
        rec.partial ||= week.partial;
        book.set(item.ticker, rec);
      });
    }
  }
  for (const book of [out.up, out.down]) {
    for (const rec of book.values()) {
      let run = 0;
      rec.streak = 0;
      rec.hits.forEach((h, i) => {
        run = i > 0 && addDays(rec.hits[i - 1].start, 7) === h.start ? run + 1 : 1;
        rec.streak = Math.max(rec.streak, run);
      });
    }
  }
  return out;
}

/** The mark of a cell: 0 none, 1 twice, 2 three times or more -- only in the window's weeks, and only where the
 *  cell itself counts (the right sign). */
export function markOf(reps: Repeats, side: Side, start: string, ticker: string): 0 | 1 | 2 {
  const rec = reps[side].get(ticker);
  if (!rec || rec.count < MIN_REPEATS || !rec.hits.some((h) => h.start === start)) return 0;
  return rec.count >= STRONG_REPEATS ? 2 : 1;
}

/** "상승 3회 · 3주 연속 (이번 주 포함)"; "" for no record. */
export function repeatText(rec: Repeat | undefined, side: Side): string {
  if (!rec) return "";
  let text = `${side === "up" ? "상승" : "하락"} ${rec.count}회`;
  if (rec.streak >= 2) text += ` · ${rec.streak}주 연속`;
  if (rec.partial) text += " (이번 주 포함)";
  return text;
}

/** "11.23 8위 / 12.07 15위 / 12.14 3위" */
export function hitsText(rec: Repeat | undefined): string {
  return (rec?.hits ?? []).map((h) => `${h.start.slice(5, 7)}.${h.start.slice(8, 10)} ${h.rank}위`).join(" / ");
}
