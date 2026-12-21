// docs/ui.md 8.212: a filtered DataTable takes its column widths from every row (sizeRows).
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import DataTable, { type Column } from "./DataTable";

interface R { id: number; name: string }
const COLS: Column<R>[] = [{ key: "name", header: "이름", cell: (r) => ({ text: r.name }) }];
const ALL: R[] = [{ id: 1, name: "짧음" }, { id: 2, name: "아주 긴 종목 이름" }];

describe("DataTable sizeRows", () => {
  it("draws every size row in a hidden tbody when the rows are a filter's part", () => {
    const html = renderToStaticMarkup(<DataTable columns={COLS} rows={[ALL[0]]} sizeRows={ALL} rowKey={(r) => r.id} />);
    expect(html).toContain('<tbody class="sizer" aria-hidden="true">');
    expect(html).toContain('<div class="sizer-cell">아주 긴 종목 이름</div>');
  });
  it("draws no sizer when nothing is filtered out", () => {
    const html = renderToStaticMarkup(<DataTable columns={COLS} rows={ALL} sizeRows={ALL} rowKey={(r) => r.id} />);
    expect(html).not.toContain("sizer");
  });
});
