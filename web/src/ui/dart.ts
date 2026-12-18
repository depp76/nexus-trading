// The DART auto collection's status line (server/dart_state.py, the "dart" notice; the desktop's
// header label, docs/ui.md 8.33). Shown only when the server collects (NEXUS_DART_SYNC=1).
import { DANGER, WARN } from "../theme";
import type { Notice } from "../api";

export interface DartLine { text: string; tip: string; color: string | undefined }

/** The line for the last "dart" notice, or null when there is nothing to show. The long limit
 *  line goes first in the tooltip. */
export function dartLine(notice: Notice | undefined): DartLine | null {
  if (!notice || !notice.enabled) return null;
  const text = String(notice.text ?? "");
  if (!text) return null;
  const tip = [notice.limit, notice.tip].map((t) => String(t ?? "")).filter(Boolean).join("\n");
  const color = notice.tone === "warn" ? WARN : notice.tone === "danger" ? DANGER : undefined;
  return { text, tip, color };
}
