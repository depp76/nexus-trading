// A table row's long press (docs/ui.md 8.198): on a touch screen, holding a row does what its double-click does
// (ui/DataTable onActivate: History's MA chart, Total Asset 종목별's jump to Trading History), as in the Universe
// table (8.191, where it opens the row menu). A finger that moves (a scroll) or lifts early does nothing.
import { createLongPress, type PressPoint } from "./longpress";

export function createRowPress<R>(onActivate: (row: R) => void, timers?: Parameters<typeof createLongPress>[1]) {
  let row: R | null = null;
  const lp = createLongPress(() => { if (row !== null) onActivate(row); }, timers);
  return {
    down(p: PressPoint, pressed: R) { row = pressed; lp.down(p); },
    move(p: PressPoint) { lp.move(p); },
    up() { lp.up(); },
    /** The press was long: the click and the browser menu after it are swallowed. */
    fired() { return lp.fired(); },
  };
}
