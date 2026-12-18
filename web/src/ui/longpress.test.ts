// docs/ui.md 8.191: a long press opens the row menu on a touch screen.
import { describe, expect, it } from "vitest";
import { createLongPress, HOLD_MS } from "./longpress";

function fakeTimers() {
  let next: (() => void) | null = null, ms = 0;
  return {
    t: { set: (f: () => void, wait: number) => { next = f; ms = wait; return 1; }, clear: () => { next = null; } },
    run: () => { const f = next; next = null; f?.(); },
    pending: () => next !== null,
    wait: () => ms,
  };
}
const at = (pointerType: string, x = 100, y = 100) => ({ pointerType, clientX: x, clientY: y });

describe("long press", () => {
  it("fires after holding a touch still", () => {
    const f = fakeTimers(), got: number[][] = [];
    const lp = createLongPress((x, y) => got.push([x, y]), f.t);
    lp.down(at("touch", 40, 50));
    expect(f.wait()).toBe(HOLD_MS);
    lp.move(at("touch", 45, 53));         // a small wobble keeps it
    f.run();
    expect(got).toEqual([[40, 50]]);
    expect(lp.fired()).toBe(true);
  });
  it("is not a long press for a mouse, a lift or a scroll", () => {
    const f = fakeTimers(), got: number[][] = [];
    const lp = createLongPress((x, y) => got.push([x, y]), f.t);
    lp.down(at("mouse"));
    expect(f.pending()).toBe(false);
    lp.down(at("touch"));
    lp.up();
    expect(f.pending()).toBe(false);
    lp.down(at("touch"));
    lp.move(at("touch", 100, 140));
    expect(f.pending()).toBe(false);
    expect(got).toEqual([]);
    expect(lp.fired()).toBe(false);
  });
});
