// What a Dashboard cell does when clicked (docs/ui.md 8.190, docs/Nexus_Trading_Tab_UX_Review.md D1 · D2): only the
// cells with an action of their own -- an index its MA chart, the curve cell the yield curve, 원금 / 출금 the ledger.
// The strips themselves no longer change the tab; the section heads' links (Trading Universe ›, Total Asset ›) do.

export type CellAction = "chart" | "curve" | "ledger" | null;

export function marketCellAction(cell: { kind: string; key: string }): CellAction {
  if (cell.kind === "index") return "chart";
  if (cell.kind === "pair" && cell.key === "curve") return "curve";
  return null;
}

export function assetCellAction(cell: { ledger: boolean }): CellAction {
  return cell.ledger ? "ledger" : null;
}

/** The hover hint of a cell that acts (the ↗ beside it says it can be pressed). */
export const ACTION_HINT: Record<Exclude<CellAction, null>, string> = {
  chart: "누르면 이평 차트", curve: "누르면 금리 곡선", ledger: "누르면 입출금 장부",
};
