// The tab row's refresh status (ported from the desktop's main.py _build_refresh_status and
// ui/common.py refresh_state; docs/ui.md 1.10, 8.4): a dot and "최근 갱신 HH:MM", in one place
// whatever tab is shown. Pure, tested in refresh.test.ts.
import { DANGER, OK, TEXT_EMPTY, WARN } from "../theme";
import { parseServerTime } from "../time";

export type RefreshKind = "waiting" | "failed" | "late" | "ok";

export const REFRESH_DOT: Record<RefreshKind, string> = { waiting: TEXT_EMPTY, failed: DANGER, late: WARN, ok: OK };

const INTERVAL_MS = 60_000;

/** (kind, tooltip) of the dot: a failure first, then no update yet, then no update for two minutes. */
export function refreshState(updatedAt: string | null | undefined, error: string, now: Date): [RefreshKind, string] {
  if (error) return ["failed", `갱신 실패: ${error}`];
  if (!updatedAt) return ["waiting", "첫 갱신을 기다리는 중"];
  const at = parseServerTime(updatedAt);      // the server's Korean time, whatever the browser's zone
  if (now.getTime() - at.getTime() > 2 * INTERVAL_MS) return ["late", "지연: 두 주기 넘게 갱신 없음"];
  return ["ok", "60초마다 갱신 중"];
}

/** "최근 갱신 HH:MM" (to the minute, docs/ui.md 8.179); "최근 갱신 -" before the first. */
export function refreshText(updatedAt: string | null | undefined): string {
  return `최근 갱신 ${updatedAt ? updatedAt.slice(11, 16) : "-"}`;
}
