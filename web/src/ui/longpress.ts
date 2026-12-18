// A long press on a touch screen opens what a right click opens (docs/ui.md 8.191, docs/Nexus_Trading_Tab_UX_Review.md
// G3): phones and tablets have no right button. Touch and pen only -- a mouse keeps its right click --; a finger that
// moves more than MOVE_PX (a scroll) or lifts before HOLD_MS is no long press. Pure timing logic, the DOM is the caller's.

export const HOLD_MS = 550;
export const MOVE_PX = 10;

export interface PressPoint { pointerType: string; clientX: number; clientY: number }

/** `onLong(x, y)` once a touch has been held still for HOLD_MS. `fired()` says the press was long (the caller then
 *  swallows the click / context menu that follows). `timers` is injectable for the tests. */
export function createLongPress(onLong: (x: number, y: number) => void, timers: {
  set: (f: () => void, ms: number) => unknown; clear: (id: unknown) => void;
} = { set: (f, ms) => setTimeout(f, ms), clear: (id) => clearTimeout(id as number) }) {
  let timer: unknown = null;
  let start: PressPoint | null = null;
  let long = false;
  const cancel = () => { if (timer !== null) timers.clear(timer); timer = null; start = null; };
  return {
    down(p: PressPoint) {
      cancel();
      long = false;
      if (p.pointerType !== "touch" && p.pointerType !== "pen") return;
      start = p;
      timer = timers.set(() => { timer = null; long = true; onLong(p.clientX, p.clientY); }, HOLD_MS);
    },
    move(p: PressPoint) {
      if (start && Math.hypot(p.clientX - start.clientX, p.clientY - start.clientY) > MOVE_PX) cancel();
    },
    up() { cancel(); },
    fired() { return long; },
  };
}
