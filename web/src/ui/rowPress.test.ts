// docs/ui.md 8.198: a long press on a DataTable row opens what its double-click opens.
import { describe, expect, it } from "vitest";
import { createRowPress } from "./rowPress";

function timers() {
  let next: (() => void) | null = null;
  return { t: { set: (f: () => void) => { next = f; return 1; }, clear: () => { next = null; } },
           run: () => { const f = next; next = null; f?.(); } };
}
const touch = (x: number, y: number) => ({ pointerType: "touch", clientX: x, clientY: y });

describe("row long press", () => {
  it("activates the pressed row", () => {
    const f = timers(), got: string[] = [];
    const rp = createRowPress<string>((r) => got.push(r), f.t);
    rp.down(touch(10, 10), "005930");
    f.run();
    expect(got).toEqual(["005930"]);
    expect(rp.fired()).toBe(true);
  });
  it("is cancelled by a scroll and by a mouse", () => {
    const f = timers(), got: string[] = [];
    const rp = createRowPress<string>((r) => got.push(r), f.t);
    rp.down(touch(10, 10), "A");
    rp.move(touch(10, 60));                 // the finger scrolled the table
    f.run();
    rp.down({ pointerType: "mouse", clientX: 0, clientY: 0 }, "B");
    f.run();
    expect(got).toEqual([]);
  });
});
