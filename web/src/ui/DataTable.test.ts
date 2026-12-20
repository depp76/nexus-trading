// DataTable's pure parts: the sort (numbers by value, none lowest, stable) and the grouped header.
import { describe, expect, it } from "vitest";
import { groupStarts, headerGroups, sortRows, type Column } from "./DataTable";

interface R { name: string; v: number | null }
const columns: Column<R>[] = [
  { key: "name", header: "이름", cell: (r) => ({ text: r.name }), sort: (r) => r.name },
  { key: "v", header: "값", group: "수치", cell: (r) => ({ text: String(r.v) }), sort: (r) => r.v },
  { key: "w", header: "배", group: "수치", cell: (r) => ({ text: String(r.v) }) },
  { key: "x", header: "기타", cell: () => ({ text: "" }) },
];
const rows: R[] = [{ name: "b", v: 10 }, { name: "a", v: null }, { name: "c", v: 9 }, { name: "d", v: 10 }];

describe("sortRows", () => {
  it("sorts numbers by value with none lowest and equal rows in their order", () => {
    expect(sortRows(rows, columns, { key: "v", desc: true }).map((r) => r.name)).toEqual(["b", "d", "c", "a"]);
    expect(sortRows(rows, columns, { key: "v", desc: false }).map((r) => r.name)).toEqual(["a", "c", "b", "d"]);
  });
  it("sorts text and leaves the rows alone without a sort or a sort value", () => {
    expect(sortRows(rows, columns, { key: "name", desc: false }).map((r) => r.name)).toEqual(["a", "b", "c", "d"]);
    expect(sortRows(rows, columns, null)).toBe(rows);
    expect(sortRows(rows, columns, { key: "w", desc: true })).toBe(rows);
  });
});

describe("headerGroups", () => {
  it("joins the neighbours of one group and leaves the others single", () => {
    expect(headerGroups(columns)).toEqual([["", 1], ["수치", 2], ["", 1]]);
  });
});

describe("groupStarts", () => {
  it("opens a group where the group changes and at every column without one, never at the first", () => {
    expect(groupStarts(columns)).toEqual([false, true, false, true]);
  });
  it("puts two ungrouped neighbours in groups of their own", () => {
    const two: Column<R>[] = [columns[0], columns[3], columns[0]];
    expect(groupStarts(two)).toEqual([false, true, true]);
  });
});
