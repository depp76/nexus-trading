// The repeat marks' rule (docs/ui.md 8.184), with the cases of code review/codex.md and gemini.md 2026-12-18.
import { describe, expect, it } from "vitest";
import type { WeeklyMovers } from "../api";
import { addDays, hitsText, markOf, repeatsOf, repeatText } from "./repeats";

type Week = WeeklyMovers["weeks"][number];
const item = (ticker: string, ret: number) => ({ ticker, name: ticker, ret, base: 100, close: 100 + ret });
/** A week whose top / bottom put `ticker` at the given rank (1-based) with `ret`; fillers elsewhere. */
function week(start: string, opts: { up?: [string, number, number]; down?: [string, number, number]; partial?: boolean;
  allUp?: boolean } = {}): Week {
  const top = Array.from({ length: 20 }, (_, i) => item(`T${start}${i}`, 30 - i));
  const bottom = Array.from({ length: 20 }, (_, i) => item(`B${start}${i}`, opts.allUp ? 1 + i : -30 + i));
  if (opts.up) top[opts.up[1] - 1] = item(opts.up[0], opts.up[2]);
  if (opts.down) bottom[opts.down[1] - 1] = item(opts.down[0], opts.down[2]);
  return { start, end: addDays(start, 4), partial: !!opts.partial, count: 300, top, bottom };
}
const [W1, W2, W3, W4] = ["2026-11-23", "2026-11-30", "2026-12-07", "2026-12-14"];

describe("repeat marks", () => {
  it("counts the last four calendar weeks and marks from twice, strongly from three times", () => {
    const weeks = [week("2026-11-16", { up: ["A", 1, 50] }), week(W1, { up: ["A", 8, 20] }), week(W2),
      week(W3, { up: ["A", 15, 12] }), week(W4, { up: ["A", 3, 25] })];
    const reps = repeatsOf(weeks);
    expect(reps.window).toEqual([W1, W2, W3, W4]);
    const a = reps.up.get("A")!;
    expect([a.count, a.streak, a.partial]).toEqual([3, 2, false]);       // 11-16 is outside the window
    expect(hitsText(a)).toBe("11.23 8위 / 12.07 15위 / 12.14 3위");
    expect(repeatText(a, "up")).toBe("상승 3회 · 2주 연속");
    expect(markOf(reps, "up", W4, "A")).toBe(2);
    expect(markOf(reps, "up", W1, "A")).toBe(2);
    expect(markOf(reps, "up", "2026-11-16", "A")).toBe(0);              // only the window's weeks are marked
  });

  it("keeps the sides apart", () => {
    const reps = repeatsOf([week(W1, { up: ["A", 1, 10] }), week(W2, { down: ["A", 1, -10] }), week(W3),
      week(W4, { down: ["A", 2, -8] })]);
    expect(reps.up.get("A")!.count).toBe(1);
    expect(markOf(reps, "up", W1, "A")).toBe(0);
    expect(markOf(reps, "down", W4, "A")).toBe(1);
  });

  it("marks a stock missing from the newest week too (a pause after a run)", () => {
    const reps = repeatsOf([week(W1, { up: ["A", 1, 10] }), week(W2, { up: ["A", 2, 10] }), week(W3, { up: ["A", 3, 10] }), week(W4)]);
    expect(reps.up.get("A")).toMatchObject({ count: 3, streak: 3 });
    expect(markOf(reps, "up", W2, "A")).toBe(2);
  });

  it("does not reach past a week with no column", () => {
    // 11-23 and 12-14 only; 11-30 / 12-07 have no column and 11-16 is not pulled in.
    const reps = repeatsOf([week("2026-11-16", { up: ["A", 1, 10] }), week(W1, { up: ["A", 1, 10] }), week(W4, { up: ["A", 1, 10] })]);
    expect(reps.missing).toEqual([W2, W3]);
    expect(reps.up.get("A")).toMatchObject({ count: 2, streak: 1 });
    // Only the newest and one four weeks back: once, no mark.
    const far = repeatsOf([week("2026-11-16", { up: ["B", 1, 10] }), week(W4, { up: ["B", 1, 10] })]);
    expect(far.up.get("B")!.count).toBe(1);
  });

  it("flags the running week", () => {
    const reps = repeatsOf([week(W1, { up: ["A", 4, 10] }), week(W2), week(W3), week(W4, { up: ["A", 2, 9], partial: true })]);
    expect(repeatText(reps.up.get("A"), "up")).toBe("상승 2회 (이번 주 포함)");
    expect(markOf(reps, "up", W4, "A")).toBe(1);
  });

  it("does not count the bottom of a week where everything rose as fallers", () => {
    const reps = repeatsOf([week(W3, { down: ["A", 1, 0.5], allUp: true }), week(W4, { down: ["A", 1, 0.4], allUp: true })]);
    expect(reps.down.get("A")).toBeUndefined();
  });

  it("counts a stock once a week even when it is in both lists", () => {
    // A small market: the same rising stock in the top and the bottom 20 of two weeks.
    const reps = repeatsOf([week(W3, { up: ["A", 1, 5], down: ["A", 20, 5] }), week(W4, { up: ["A", 1, 5], down: ["A", 20, 5] })]);
    expect(reps.up.get("A")!.count).toBe(2);
    expect(reps.down.get("A")).toBeUndefined();
  });

  it("crosses a year and handles nothing", () => {
    expect(addDays("2026-12-28", 7)).toBe("2027-01-04");
    expect(repeatsOf([week("2027-01-04", { up: ["A", 1, 5] }), week("2026-12-28", { up: ["A", 1, 5] })]).up.get("A"))
      .toMatchObject({ count: 2, streak: 2 });
    expect(repeatsOf([]).window).toEqual([]);
    expect(repeatText(undefined, "up")).toBe("");
  });
});
