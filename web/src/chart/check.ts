// The 전략 점검 page's pure rules (ui/strategy_check_section.py): the verdict's colour and each
// condition row's badge.
import { LOSS, PROFIT } from "../theme";
import type { CheckRow } from "../api";

/** PROFIT for entry / hold, LOSS for exit, the plain text colour otherwise. */
export function verdictColor(verdict: string): string | undefined {
  return verdict === "entry" || verdict === "hold" ? PROFIT : verdict === "exit" ? LOSS : undefined;
}

export interface Badge { kind: "ok" | "fail" | "na"; text: string }

/** An entry row: 통과 / 미달; an exit row: 발생 (a hit is the bad news) / 없음; a row that does not
 *  apply: "-" -- unless it is a value-only row, which has no badge. */
export function rowBadge(row: CheckRow, isExit: boolean): Badge | null {
  if (row.ok === null) return row.value ? null : { kind: "na", text: "-" };
  if (isExit) return row.ok ? { kind: "fail", text: "발생" } : { kind: "na", text: "없음" };
  return row.ok ? { kind: "ok", text: "통과" } : { kind: "fail", text: "미달" };
}
