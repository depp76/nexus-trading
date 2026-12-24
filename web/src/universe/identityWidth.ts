// The 종목 / 코드 column's width (docs/ui.md 8.234). AG Grid's flex works on the scrolled columns only, never on a
// pinned one, so the column stood at its minimum in every window; it takes the room the others leave instead.
import type { ColDef, ColGroupDef } from "ag-grid-community";

export const IDENTITY_MIN = 230;
export const IDENTITY_MAX = 320;

/** The least width of every column but the identity one. */
export function othersWidth<T>(cols: readonly (ColDef<T> | ColGroupDef<T>)[]): number {
  return cols.reduce((sum, c) => {
    if ("children" in c) return sum + othersWidth<T>(c.children);
    return c.colId === "identity" ? sum : sum + (c.minWidth ?? c.width ?? 0);
  }, 0);
}

/** `total`: the room of all the columns, without the scrollbar. */
export function identityWidth(total: number, others: number): number {
  return Math.round(Math.max(IDENTITY_MIN, Math.min(IDENTITY_MAX, total - others)));
}
