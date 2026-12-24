// The Universe rows' status (docs/ui.md 1.7): custom_settings.json `highlights`, shown as
// the identity cell's left marker and fixed-size button (ported from the desktop's ui/delegates.py STATUS_BUTTON,
// STATUS_MARKER) and cycled by the button: - -> On (보유) -> Tg (관심) -> -.
import { ACCENT, ACCENT_BG, ACCENT_TEXT, LINE, PROFIT, SURFACE, TEXT_FAINT } from "../theme";

export type Status = "-" | "On" | "Tg";
export type Highlights = Record<string, "On" | "Tg">;

export interface StatusLook { label: string; fg: string; border: string; fill: string | null }

const LOOK: Record<Status, StatusLook> = {
  "-": { label: "", fg: TEXT_FAINT, border: LINE, fill: null },
  On: { label: "보유", fg: ACCENT_TEXT, border: ACCENT, fill: ACCENT_BG },
  Tg: { label: "관심", fg: SURFACE, border: ACCENT, fill: ACCENT },
};

export function statusOf(highlights: Highlights | undefined, ticker: string): Status {
  const s = highlights?.[ticker];
  return s === "On" || s === "Tg" ? s : "-";
}

/** The button's label and colours; an unknown state looks like none. A 주간 강세 stock (docs/ui.md 8.236) says so
 *  there with its weeks, "강세 3/4" as an outline in PROFIT; beside a saved status the weeks alone, "보유·3/4", in that
 *  status's colours (the 56 px button has no room for both words, 8.237). Shown only, never saved. */
export function statusLook(status: string, strong?: { count: number; weeks: number }): StatusLook {
  const look = LOOK[status as Status] ?? LOOK["-"];
  if (!strong) return look;
  const n = `${strong.count}/${strong.weeks}`;
  return look.label ? { ...look, label: `${look.label}·${n}` } : { label: `강세 ${n}`, fg: PROFIT, border: PROFIT, fill: null };
}

/** The left marker's colour: the accent for Held / Target, the grid line for none. */
export function markerColor(status: string): string {
  return status === "On" || status === "Tg" ? ACCENT : LINE;
}

/** The state after a click, as the server computes it (services.highlights.next_state). */
export function nextStatus(status: string): Status {
  return status === "-" || !(status in LOOK) ? "On" : status === "On" ? "Tg" : "-";
}
