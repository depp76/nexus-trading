// docs/ui.md 8.246: the table's column groups, and the conditions dialog in the same order.
import { describe, expect, it } from "vitest";
import type { ColDef, ColGroupDef } from "ag-grid-community";
import type { Row } from "../api";
import { RANGE_FIELDS } from "./filters";
import { columnDefs } from "./UniverseTable";

const cols = columnDefs(14);
const ids = (c: ColDef<Row> | ColGroupDef<Row>) => ("children" in c ? c.children.map((x) => (x as ColDef<Row>).colId) : [c.colId]);

describe("columnDefs", () => {
  it("puts the quote first and the valuation last", () => {
    expect(cols.map((c) => [c.headerName, ...ids(c)])).toEqual([
      ["종목 / 코드", "identity"],
      ["시세", "price", "1d"],
      ["기간별 등락", "1w", "2w", "1m", "3m", "6m", "trend"],
      ["가격 위치", "range52w", "ma20_div", "ma60_div"],
      ["민감도 · 변동성", "beta", "atr"],
      ["규모 · 밸류에이션", "cap", "trailing_per", "forward_per", "trailing_pbr", "forward_pbr"],
    ]);
  });
  it("sorts ATR% by its rank, not by the figures at the bar's ends", () => {
    const atr = cols.flatMap((c) => ("children" in c ? (c.children as ColDef<Row>[]) : [c])).find((c) => c.colId === "atr")!;
    expect(atr.headerName).toBe("ATR% 순위(14)");
    // A skewed year: 2% stands a quarter of the way from 1% to 5%, yet above 80% of the days.
    const row: Row = { ticker: "A", changes: { atr14: { rank: 0.8, low: 1, high: 5, pct: 2 } } as Row["changes"] };
    const value = (atr.valueGetter as (p: { data: Row }) => { pos: number; posLabel: string })({ data: row });
    expect([value.pos, value.posLabel]).toEqual([0.8, "80%"]);
  });
  it("lists the conditions in the table's order", () => {
    const order: Record<string, string> = { "1d": "chg", "1w": "w1", "2w": "w2", "1m": "m1", "3m": "m3", "6m": "m6", ma20_div: "ma20div",
      ma60_div: "ma60div", trailing_per: "tper", forward_per: "fper", trailing_pbr: "tpbr", forward_pbr: "fpbr" };
    const shown = cols.flatMap(ids).filter((id) => id !== "identity" && id !== "price" && id !== "trend").map((id) => order[id!] ?? id);
    expect(RANGE_FIELDS.filter((f) => !f.choices).map((f) => f.key)).toEqual(shown);
  });
});
