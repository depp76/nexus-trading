// Total Asset's alert line under the sub-tabs (docs/ui.md 8.188, docs/Nexus_Trading_Tab_UX_Review.md A1): what needs
// a look -- closed weeks whose saved value differs from today's computation, KIS balance gaps not yet in the ledger --
// as text with its own action link, apart from the toolbar's buttons, which keep one shape.

export interface AlertPart { key: "reclose" | "cash"; text: string; action: string; title: string }

/** The line's parts, in order; empty when nothing needs a look (the line is then not drawn). */
export function alertParts(diffs: number, pending: number): AlertPart[] {
  const out: AlertPart[] = [];
  if (diffs > 0) {
    out.push({ key: "reclose", text: `마감한 주 ${diffs}건 값이 바뀜`, action: "검토",
               title: "마감한 주의 저장된 값이 지금 계산과 다릅니다. 확인하고 지금 값으로 바꿉니다." });
  }
  if (pending > 0) {
    out.push({ key: "cash", text: `입출금 ${pending}건 미기록`, action: "기록",
               title: "KIS 잔고가 장부와 다릅니다. 확인하고 기록합니다." });
  }
  return out;
}
