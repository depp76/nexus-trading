// The page font's readiness, for what measures text in JavaScript (code review/codex.md 2026-12-18 P1).
//
// The font is Windows' Malgun Gothic where it is installed, else the served Pretendard (styles.css): the
// wait asks for the first choice's faces and, when this machine has not got them (local() fails: the load
// is rejected), for the next one's -- so Windows never downloads Pretendard.
//
// The DOM redraws itself when a font arrives, but a canvas does not: an ECharts chart drawn before
// the font has loaded keeps the fallback face until its next redraw, and zrender keeps the text widths it
// measured per font name in a cache that cannot be cleared -- a redraw alone would still lay labels out
// with the fallback's widths. So charts (ui/EChart.tsx, chart/MaChart.tsx) wait for the font before their
// first draw, and the toolbar width (ui/toolbar.ts) is measured again. The wait ends when both weights have
// loaded, when loading fails, or after FONT_WAIT_MS (a slow link must not keep the charts blank). A font
// that arrives after that bumps the version again and is "late": the charts draw again under another
// family name (chartFont), a new key in zrender's width cache, so their text is measured afresh -- a
// redraw under the same name kept the widths measured in the fallback face (seen in the browser,
// 2026-12-18: a chart opened after a late load differed from a normal load until this).
import { useSyncExternalStore } from "react";
import { FONT_FAMILY } from "../theme";

/** The faces to wait for, in the order styles.css names the families: the first set that loads is used. */
export const FONT_CHOICES: string[][] = [
  ['400 9pt "Nexus UI"', '700 9pt "Nexus UI"'],          // Windows: Malgun Gothic Regular / Bold
  ["400 9pt Pretendard", "600 9pt Pretendard"],          // elsewhere: the served variable font
];
export const FONT_WAIT_MS = 3000;

export type FontOutcome = "loaded" | "failed" | "timeout" | "unsupported";

export interface FontGate {
  /** 0 while waiting; +1 at the end of the wait and again if the font arrives after a timeout. */
  version(): number;
  outcome(): FontOutcome | null;
  /** True once the font has loaded after the wait had already ended (a timeout). */
  late(): boolean;
  open(outcome: FontOutcome): void;
  subscribe(listener: () => void): () => void;
}

export function createFontGate(): FontGate {
  let version = 0;
  let outcome: FontOutcome | null = null;
  let late = false;
  const listeners = new Set<() => void>();
  return {
    version: () => version,
    outcome: () => outcome,
    late: () => late,
    open(next) {
      // The first outcome ends the wait; afterwards only a late load changes anything.
      if (outcome !== null && !(outcome === "timeout" && next === "loaded")) return;
      late = outcome === "timeout";
      outcome = next;
      version += 1;
      for (const listener of [...listeners]) listener();
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
  };
}

export const fontGate = createFontGate();

type FontLoader = Pick<FontFaceSet, "load"> | undefined;

/** Start the wait: called once by main.tsx. */
export function startFontGate(fonts: FontLoader = globalThis.document?.fonts, waitMs = FONT_WAIT_MS,
                              gate: FontGate = fontGate): void {
  if (!fonts) { gate.open("unsupported"); return; }
  const timer = setTimeout(() => gate.open("timeout"), waitMs);
  const tryFrom = (i: number): void => {
    if (i >= FONT_CHOICES.length) { clearTimeout(timer); gate.open("failed"); return; }
    Promise.all(FONT_CHOICES[i].map((face) => fonts.load(face))).then(
      () => { clearTimeout(timer); gate.open("loaded"); },
      () => tryFrom(i + 1),
    );
  };
  tryFrom(0);
}

/** The gate's version in a component: 0 means "do not draw text on a canvas yet". */
export function useFontsVersion(gate: FontGate = fontGate): number {
  return useSyncExternalStore(gate.subscribe, gate.version, gate.version);
}

// Not a font: a name no browser has, so it is skipped and the faces are the same; it only makes the
// font string -- zrender's cache key -- a new one.
export const LATE_FONT_TAG = '"nexus-font-late"';

/** The family charts are drawn in: theme FONT_FAMILY, or after a late load the same with LATE_FONT_TAG. */
export function chartFont(gate: FontGate = fontGate): string {
  return gate.late() ? `${FONT_FAMILY}, ${LATE_FONT_TAG}` : FONT_FAMILY;
}

/** `option` with every FONT_FAMILY value replaced by `family` (the option itself when they are equal:
 *  nothing is copied on a normal load). Plain objects and arrays only -- what an ECharts option is. */
export function withChartFont<T>(option: T, family: string = chartFont()): T {
  if (family === FONT_FAMILY) return option;
  const walk = (v: unknown): unknown => {
    if (v === FONT_FAMILY) return family;
    if (Array.isArray(v)) return v.map(walk);
    if (v && typeof v === "object" && Object.getPrototypeOf(v) === Object.prototype) {
      const out: Record<string, unknown> = {};
      for (const [k, x] of Object.entries(v)) out[k] = walk(x);
      return out;
    }
    return v;
  };
  return walk(option) as T;
}
