// A read-only data table in the desktop's look (ported from its ui/common.py setup_table, GroupedHeaderView):
// a sticky header of one or two rows (column groups over their columns), zebra rows, a sort on a
// header click (numbers by value, not by text), a row double-click / Enter, and rows that span
// every column (Trading History's month summary). Plain HTML: the tables here are a few hundred
// rows at most.
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createRowPress } from "./rowPress";

export interface Cell {
  text?: string;
  node?: ReactNode;
  color?: string;
  title?: string;
  bold?: boolean;
  className?: string;
}

export interface Column<R> {
  key: string;
  header: string;
  /** Columns next to each other with one group name share a header cell over them. */
  group?: string;
  align?: "left" | "center" | "right";
  width?: number;
  headerTitle?: string;
  cell: (row: R) => Cell;
  /** What the column sorts by; without it a header click does nothing. null sorts lowest. */
  sort?: (row: R) => number | string | null;
}

export interface Sort { key: string; desc: boolean }

/** `rows` in the order of `sort` (stable; null lowest, as the desktop's -inf sort key). */
export function sortRows<R>(rows: R[], columns: Column<R>[], sort: Sort | null): R[] {
  const col = sort && columns.find((c) => c.key === sort.key);
  if (!sort || !col?.sort) return rows;
  const value = col.sort;
  const cmp = (a: R, b: R) => {
    const x = value(a), y = value(b);
    if (x === y) return 0;
    if (x === null) return -1;
    if (y === null) return 1;
    return x < y ? -1 : 1;
  };
  const indexed = rows.map((row, i) => ({ row, i }));
  indexed.sort((a, b) => (sort.desc ? -cmp(a.row, b.row) : cmp(a.row, b.row)) || a.i - b.i);
  return indexed.map((x) => x.row);
}

/** The header's first row: [label, how many columns it spans] ("" for a column without a group). */
export function headerGroups<R>(columns: Column<R>[]): [string, number][] {
  const out: [string, number][] = [];
  for (const c of columns) {
    const name = c.group ?? "";
    const last = out[out.length - 1];
    if (last && name && last[0] === name) last[1] += 1;
    else out.push([name, 1]);
  }
  return out;
}

/** Which columns open a group (docs/ui.md 8.208): a grouped table draws its vertical lines only there. A column
 *  without a group is a group of its own. The first column opens none (the table's border is its edge). */
export function groupStarts<R>(columns: Column<R>[]): boolean[] {
  return columns.map((c, i) => {
    if (i === 0) return false;
    const prev = columns[i - 1];
    return !c.group || !prev.group || c.group !== prev.group;
  });
}

export default function DataTable<R>({
  columns, rows, rowKey, initialSort = null, sortable = true, onActivate, empty, fullRow, rowTitle, className = "",
  selected, onSelect, rowAction, sizeRows,
}: {
  columns: Column<R>[];
  rows: R[];
  rowKey: (row: R, index: number) => string | number;
  initialSort?: Sort | null;
  sortable?: boolean;
  onActivate?: (row: R) => void;
  empty?: string;
  /** A row drawn as one cell over every column; null for an ordinary row. */
  fullRow?: (row: R) => ReactNode | null;
  rowTitle?: (row: R) => string | undefined;
  className?: string;
  selected?: Set<string | number>;
  onSelect?: (key: string | number, e: React.MouseEvent) => void;
  /** A link shown just right of the hovered row (docs/ui.md 8.194: Total Asset 종목별 `거래 보기 ›`), the same
   *  action as its double-click, so it is not hidden. Outside the last cell: no column is added, nothing covered. */
  rowAction?: { label: string; run: (row: R) => void };
  /** The rows the column widths are taken from when `rows` is a filter's part of them (docs/ui.md 8.212): drawn in
   *  a tbody of zero-height rows, so a filter leaves every column as wide as without it. */
  sizeRows?: R[];
}) {
  const [sort, setSort] = useState<Sort | null>(initialSort);
  // A long press on a touch screen is the double-click (docs/ui.md 8.198).
  const activateRef = useRef(onActivate);
  activateRef.current = onActivate;
  const press = useMemo(() => createRowPress<R>((row) => activateRef.current?.(row)), []);
  // A press still held when the table goes away fires nothing (code review/gemini.md 2026-12-19).
  useEffect(() => () => press.up(), [press]);
  const shown = useMemo(() => (sortable ? sortRows(rows, columns, sort) : rows), [rows, columns, sort, sortable]);
  const groups = useMemo(() => headerGroups(columns), [columns]);
  const grouped = groups.some(([name]) => name);
  const starts = useMemo(() => (grouped ? groupStarts(columns) : columns.map(() => false)), [columns, grouped]);
  const startOf = (c: Column<R>) => starts[columns.indexOf(c)];
  const click = (c: Column<R>) => {
    if (!sortable || !c.sort) return;
    setSort((s) => (s?.key === c.key ? { key: c.key, desc: !s.desc } : { key: c.key, desc: true }));
  };
  const head = (c: Column<R>, rowSpan?: number) => (
    <th key={c.key} rowSpan={rowSpan} title={c.headerTitle} style={{ width: c.width, minWidth: c.width }}
        className={[sortable && c.sort ? "sortable" : "", startOf(c) ? "group-start" : ""].join(" ").trim() || undefined}
        onClick={() => click(c)}>
      {c.header}{sort?.key === c.key && sortable ? <span className="sort-mark">{sort.desc ? " ▼" : " ▲"}</span> : null}
    </th>
  );
  let at = 0;
  return (
    <div className={`data-table-wrap ${className}${rowAction ? " with-row-action" : ""}`}>
      <table className={grouped ? "data-table grouped" : "data-table"}>
        <thead>
          {grouped && (
            <tr>
              {groups.map(([name, span], i) => {
                const first = columns[at];
                at += span;
                // A column without a group is one header cell over both rows (날짜, 총자산).
                return name
                  ? <th key={`g${i}`} colSpan={span} className={startOf(first) ? "group group-start" : "group"}>{name}</th>
                  : head(first, 2);
              })}
            </tr>
          )}
          <tr>{columns.filter((c) => !grouped || c.group).map((c) => head(c))}</tr>
        </thead>
        <tbody>
          {shown.map((row, r) => {
            const key = rowKey(row, r);
            const full = fullRow?.(row);
            if (full !== null && full !== undefined)
              return <tr key={key} className="full-row"><td colSpan={columns.length}>{full}</td></tr>;
            return (
              <tr key={key} title={rowTitle?.(row)} className={selected?.has(key) ? "selected" : undefined}
                  // Enter on a focused row is the double-click too (8.198), as in the Universe table.
                  tabIndex={onActivate ? 0 : undefined}
                  onKeyDown={onActivate && ((e) => { if (e.key === "Enter") { e.preventDefault(); onActivate(row); } })}
                  onPointerDown={onActivate && ((e) => press.down(e, row))}
                  onPointerMove={onActivate && ((e) => press.move(e))}
                  onPointerUp={onActivate && (() => press.up())}
                  onPointerCancel={onActivate && (() => press.up())}
                  onContextMenu={onActivate && ((e) => { if (press.fired()) e.preventDefault(); })}
                  onClick={onSelect && ((e) => { if (!press.fired()) onSelect(key, e); })}
                  onDoubleClick={onActivate && (() => onActivate(row))}>
                {columns.map((c, ci) => {
                  const cell = c.cell(row);
                  const last = rowAction && ci === columns.length - 1;
                  return (
                    <td key={c.key} title={cell.title}
                        className={[cell.className ?? "", last ? "has-row-action" : "", starts[ci] ? "group-start" : ""].join(" ").trim() || undefined}
                        style={{ textAlign: c.align ?? "right", color: cell.color, fontWeight: cell.bold ? 500 : undefined }}>
                      {cell.node ?? cell.text}
                      {last && (
                        <button className="link row-action" onDoubleClick={(e) => e.stopPropagation()}
                                onClick={(e) => { e.stopPropagation(); rowAction.run(row); }}>{rowAction.label}</button>
                      )}
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
        {sizeRows && sizeRows !== rows && (
          <tbody className="sizer" aria-hidden="true">
            {sizeRows.map((row, r) => {
              if (fullRow?.(row) != null) return null;
              return (
                <tr key={rowKey(row, r)}>
                  {columns.map((c, ci) => {
                    const cell = c.cell(row);
                    return (
                      <td key={c.key} className={[cell.className ?? "", starts[ci] ? "group-start" : ""].join(" ").trim() || undefined}
                          style={{ fontWeight: cell.bold ? 500 : undefined }}>
                        <div className="sizer-cell">{cell.node ?? cell.text}</div>
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        )}
      </table>
      {!shown.length && empty && <div className="data-table-empty">{empty}</div>}
    </div>
  );
}
