// The Trading Universe table (ported from the desktop's ui/universe_table.py StockTable, column spec
// ui/universe_columns.py COLUMNS): the same columns, numbers and heat colors. Since 2026-12-20 (docs/ui.md 8.208)
// the groups are named in a band over the headers, with a 2 px line of their nature (size and valuation / price
// indicators / quote and returns), and a group's edge is the table's only vertical line; a one-column group
// (종목 / 코드) is one header over both rows.
import { useEffect, useMemo, useRef } from "react";
import { AgGridReact } from "ag-grid-react";
import {
  AllCommunityModule,
  ModuleRegistry,
  themeQuartz,
  type CellClassParams,
  type CellStyle,
  type ColDef,
  type ColGroupDef,
  type ValueFormatterParams,
  type ValueGetterParams,
} from "ag-grid-community";
import type { Row } from "../api";
import * as T from "../theme";
import { atrBar, BarCell, IdentityCell, rangeBar, TrendCell, type IdentityContext } from "./cells";
import { createLongPress } from "../ui/longpress";
import type { Highlights } from "./status";
import { IDENTITY_MIN, identityWidth, othersWidth } from "./identityWidth";
import { NameTipBox, type NameTipHandle } from "./NameTip";
import type { StrongMap } from "./strength";
import {
  capEok, capText, changeBg, changeText, identitySearchText, modeOf, pbrColor, pbrText, perColor, priceText, priceValue, ratioTip, unitOf,
} from "./format";

ModuleRegistry.registerModules([AllCommunityModule]);

const gridTheme = themeQuartz.withParams({
  backgroundColor: T.SURFACE,
  oddRowBackgroundColor: T.ZEBRA,
  foregroundColor: T.TEXT,
  headerBackgroundColor: T.HDR_BG,
  headerTextColor: T.HEADER_TEXT,
  borderColor: T.LINE_GROUP,
  rowBorder: { color: T.LINE_GRID },
  // No line between the columns of a group: the group's edge (.group-start, styles.css) is the one vertical line.
  columnBorder: false,
  headerColumnBorder: false,
  headerRowBorder: { color: T.LINE_GRID },
  pinnedColumnBorder: { color: T.LINE_RULE },
  selectedRowBackgroundColor: T.ACCENT_BG,
  rowHoverColor: T.ROW_HOVER,
  accentColor: T.ACCENT,
  fontFamily: T.FONT_FAMILY,
  fontSize: 12,
  headerFontSize: T.HEADER_FONT_PX,
  headerFontWeight: T.HEADER_FONT_WEIGHT,
  // One table height on every tab (docs/ui.md 8.215): rows 24, column labels 22, the group band 22 -- as DataTable.
  rowHeight: 24,
  headerHeight: 22,          // the column labels; the group band above them is GROUP_HEADER_HEIGHT
  headerColumnResizeHandleColor: "transparent",   // the desktop header has the section border only
  cellHorizontalPadding: 6,
  spacing: 4,
  wrapperBorderRadius: 0,
});

const INDEX_ROW = { "index-row": (p: { data?: Row }) => !!p.data?.is_index };

const NUM: CellStyle = { textAlign: "right", fontVariantNumeric: "tabular-nums" };
const EMPTY = { color: T.TEXT_EMPTY };

function num(v: unknown): number | null {
  return v === null || v === undefined || Number.isNaN(Number(v)) ? null : Number(v);
}

/** A change column (Chg, 1W..6M): text, PROFIT/LOSS color and heat by its scale. */
function changeCol(field: string, header: string, scale: number, width = 58): ColDef<Row> {
  return {
    colId: field,
    headerName: header,
    width,
    minWidth: width,
    valueGetter: (p: ValueGetterParams<Row>) => num(p.data?.changes?.[field]),
    valueFormatter: (p: ValueFormatterParams<Row, number | null>) =>
      p.value === null || p.value === undefined ? "-" : changeText(p.value, modeOf(p.data!), unitOf(p.data!)),
    cellStyle: (p: CellClassParams<Row, number | null>) => {
      const v = p.value;
      if (v === null || v === undefined) return { ...NUM, ...EMPTY };
      const bg = changeBg(v, scale, modeOf(p.data!));
      return { ...NUM, color: T.fgFor(v), ...(bg ? { backgroundColor: bg } : {}) };
    },
  };
}

/** MA20 / MA60 Div: price / MA x 100, heat around 100. */
function divCol(field: string, header: string, days: number): ColDef<Row> {
  return {
    colId: field,
    headerName: header,
    headerTooltip: `가격 ÷ ${days}일 이동평균. 100%는 이평선과 같은 값, 105%는 5% 위`,
    width: 64,          // 76 with "MA20 Div" in the header; "Div" is the band's now (8.208)
    minWidth: 64,
    valueGetter: (p) => {
      const v = num(p.data?.changes?.[field]);
      return v === null || v === 0 ? null : v;
    },
    valueFormatter: (p) => (p.value === null || p.value === undefined ? "-" : `${(p.value as number).toFixed(1)}%`),
    cellStyle: (p: CellClassParams<Row, number | null>) => {
      if (p.value === null || p.value === undefined) return { ...NUM, ...EMPTY };
      const diff = p.value - 100;
      const bg = T.heatmapBg(diff, 20);
      return { ...NUM, color: T.fgFor(diff), ...(bg ? { backgroundColor: bg } : {}) };
    },
  };
}

/** tPER / fPER / tPBR / fPBR / Beta. */
function ratioCol(field: string, header: string, text: (v: number) => string,
                  color?: (v: number) => string): ColDef<Row> {
  return {
    colId: field,
    headerName: header,
    width: 54,
    minWidth: 54,
    valueGetter: (p) => (field === "beta" && p.data?.is_index ? null : num(p.data?.[field])),
    valueFormatter: (p) => (p.value === null || p.value === undefined ? "-" : text(p.value as number)),
    tooltipValueGetter: (p) => ratioTip(p.data, field),
    cellStyle: (p: CellClassParams<Row, number | null>) => {
      if (p.value === null || p.value === undefined) return { ...NUM, ...EMPTY };
      return { ...NUM, color: color && !p.data?.is_index ? color(p.value) : T.TEXT };
    },
  };
}

const GROUP_HEADER_HEIGHT = 22;

function groupStart(col: ColDef<Row>): ColDef<Row> {
  return { ...col, cellClass: "group-start", headerClass: "group-start" };
}

type Nature = "nature-fund" | "nature-tech" | "nature-quote";

/** A named group: its band cell carries the nature line; its first column the group's edge. */
function group(headerName: string, nature: Nature, children: ColDef<Row>[]): ColGroupDef<Row> {
  const [first, ...rest] = children;
  return { headerName, headerClass: ["group-start", nature], marryChildren: true, children: [groupStart(first), ...rest] };
}

export function columnDefs(atrPeriod: number): (ColDef<Row> | ColGroupDef<Row>)[] {
  return [
    {
      colId: "identity",
      headerName: "종목 / 코드",
      // The hidden gestures, said where they apply (docs/ui.md 8.191).
      headerTooltip: "더블클릭 · Enter: 이평 차트\n우클릭 · ⋯ · 길게 누르기: 메뉴 (상태, 이평 차트, AI 종목 리포트, 목록에서 제거)\n상태 버튼: 없음 → 보유 → 관심",
      // The desktop's 150 px minimum plus the status button (56 + 6 px) and the marker: names
      // elided to two letters at 150 once the button was in (2026-12-17). Wider in a wide window: fitIdentity.
      minWidth: IDENTITY_MIN,
      pinned: "left",
      valueGetter: (p) => p.data?.name || p.data?.ticker,
      getQuickFilterText: (p) => identitySearchText(p.data),
      cellRenderer: IdentityCell,
    },
    // The order (docs/ui.md 8.246): what it costs and how it moved, where the price stands, how it swings, then the
    // company's size and valuation.
    group("시세", "nature-quote", [{
      colId: "price",
      headerName: "가격",
      width: 80,
      valueGetter: (p) => priceValue(p.data!),
      valueFormatter: (p) => priceText(p.data!),
      cellStyle: NUM,
    },
    changeCol("1d", "등락", 5)]),
    // Not "수익률 %": yields move in bp, the exchange rate, VIX and WTI in their own units.
    group("기간별 등락", "nature-quote", [
      changeCol("1w", "1주", 10),
      changeCol("2w", "2주", 10),
      changeCol("1m", "1개월", 10),
      changeCol("3m", "3개월", 10),
      changeCol("6m", "6개월", 10),
      {
        colId: "trend",
        headerName: "추세",
        headerTooltip: "6개월 · 3개월 · 1개월 · 2주 · 1주 전과 지금의 가격을 이은 선",
        minWidth: 80,
        flex: 1,
        valueGetter: (p) => num(p.data?.changes?.["6m"]) ?? -Infinity,
        cellRenderer: TrendCell,
      },
    ]),
    group("가격 위치", "nature-tech", [{
      colId: "range52w",
      headerName: "52주 범위",
      headerTooltip: "최근 52주 종가의 최저(0%)와 최고(100%) 사이에서 지금 가격의 위치",
      minWidth: 112,
      flex: 1.4,
      valueGetter: (p) => rangeBar(p.data!),
      cellRenderer: BarCell,
      comparator: (a, b) => (a?.pos ?? -1) - (b?.pos ?? -1),
    },
    divCol("ma20_div", "MA20", 20), divCol("ma60_div", "MA60", 60)]),
    group("민감도 · 변동성", "nature-tech", [
      { ...ratioCol("beta", "Beta", (v) => v.toFixed(2)),
        headerTooltip: "시장 지수가 1% 움직일 때 평균 몇 % 움직였는지 (최근 252거래일). 한국 종목은 자기 시장 지수, 미국은 S&P500 대비" },
      {
        colId: "atr",
        headerName: `ATR% 순위(${atrPeriod})`,
        headerTooltip: `가운데 숫자와 막대: 지금 ATR%가 최근 1년 중 몇 % 순위인지 (100% = 1년 중 가장 큼). 정렬과 필터도 이 순위 기준\n`
          + `양끝 숫자: 1년 중 가장 낮은 ATR%와 가장 높은 ATR%\nATR%(${atrPeriod}) = ${atrPeriod}일 평균 진폭 ÷ 종가 (Wilder 평활)\n`
          + "더블클릭: 1년 추이 (다른 칸의 더블클릭은 이평 차트)",
        minWidth: 92,
        flex: 1.1,
        valueGetter: (p) => atrBar(p.data!, atrPeriod),
        cellRenderer: BarCell,
        comparator: (a, b) => (a?.pos ?? -1) - (b?.pos ?? -1),
      },
    ]),
    group("규모 · 밸류에이션", "nature-fund", [{
      colId: "cap",
      headerName: "시총",
      width: 80,
      valueGetter: (p) => capEok(p.data!),
      valueFormatter: (p) => capText(p.data!),
      cellStyle: (p) => (p.value === null ? { ...NUM, ...EMPTY } : NUM),
    },
    ratioCol("trailing_per", "tPER", (v) => v.toFixed(1), perColor),
    ratioCol("forward_per", "fPER", (v) => v.toFixed(1)),
    ratioCol("trailing_pbr", "tPBR", pbrText, pbrColor),
    ratioCol("forward_pbr", "fPBR", pbrText)]),
  ];
}

export default function UniverseTable(props: {
  rows: Row[];
  atrPeriod: number;
  quickFilter: string;
  onOpenChart: (row: Row) => void;
  highlights: Highlights;
  onCycleStatus: (ticker: string) => void;
  /** The 주간 강세 stocks, named on the identity cell's status button (docs/ui.md 8.225, 8.236). */
  strong?: StrongMap;
  /** A right click on a row (the desktop's context menu, docs/ui.md 1.8). */
  onContextMenu?: (row: Row, x: number, y: number) => void;
  /** A double-click on a stock's ATR% cell: that figure's one-year chart (docs/ui.md 8.177). */
  onOpenAtr?: (row: Row) => void;
  /** A header click sorted the table (UniverseTab._on_user_sorted: a pinned run gives way). */
  onUserSorted?: () => void;
  /** Changes when a run is pinned or unpinned: the column sort is cleared, so the pinned order shows. */
  orderKey?: string;
  /** The stocks (index rows left out) the grid shows after its search box, whenever that changes (docs/ui.md 8.200). */
  onShownStocks?: (n: number) => void;
}) {
  const onShown = props.onShownStocks;
  const countShown = () => {
    let n = 0;
    grid.current?.api?.forEachNodeAfterFilter((node) => { if (node.data && !node.data.is_index) n += 1; });
    onShown?.(n);
  };
  const cols = useMemo(() => columnDefs(props.atrPeriod), [props.atrPeriod]);
  const grid = useRef<AgGridReact<Row>>(null);
  const tipBox = useRef<NameTipHandle>(null);
  const hideTip = () => tipBox.current?.hide();
  // The 종목 / 코드 column takes what the others leave (docs/ui.md 8.234), until the user sets a width.
  const userSized = useRef(false);
  const others = useMemo(() => othersWidth(cols), [cols]);
  const fitIdentity = () => {
    const api = grid.current?.api;
    const now = api?.getColumn("identity")?.getActualWidth();
    if (!api || !now || userSized.current) return;
    const { left, right } = api.getHorizontalPixelRange();     // the scrolled columns' part: no scrollbar, no pinned column
    if (right <= left) return;                                  // the tab is hidden
    const width = identityWidth(right - left + now, others);
    if (width !== now) api.setColumnWidths([{ key: "identity", newWidth: width }]);
  };
  // The status and the 주간 강세 tag are not in the rows: the identity cells read it from the context, and are
  // redrawn when they change.
  const onMenu = props.onContextMenu;
  const context = useMemo<IdentityContext>(
    () => ({ highlights: props.highlights, onCycle: props.onCycleStatus, onMore: onMenu, strong: props.strong,
      onTip: (tip, cell) => (tip && cell ? tipBox.current?.show(tip, cell) : tipBox.current?.hide()) }),
    [props.highlights, props.onCycleStatus, onMenu, props.strong],
  );
  // A long press on a touch screen opens the right-click menu (docs/ui.md 8.191); the row is the one under the finger.
  const onMenuRef = useRef(onMenu);
  onMenuRef.current = onMenu;
  const rowsRef = useRef(props.rows);
  rowsRef.current = props.rows;
  const press = useRef<{ ticker: string | null; lp: ReturnType<typeof createLongPress> } | null>(null);
  if (!press.current) {
    const state = { ticker: null as string | null, lp: null as unknown as ReturnType<typeof createLongPress> };
    state.lp = createLongPress((x, y) => {
      const row = rowsRef.current.find((r) => r.ticker === state.ticker);
      if (row) onMenuRef.current?.(row, x, y);
    });
    press.current = state;
  }
  // A press still held when the table goes away opens no menu (code review/gemini.md 2026-12-19).
  useEffect(() => () => press.current?.lp.up(), []);
  useEffect(() => {
    grid.current?.api?.refreshCells({ columns: ["identity"], force: true });
  }, [context]);
  // UniverseTab._apply_signal_order: the data order shows (the user's column sort is dropped).
  useEffect(() => {
    if (props.orderKey === undefined) return;
    grid.current?.api?.applyColumnState({ defaultState: { sort: null } });
    grid.current?.api?.ensureIndexVisible(0, "top");
  }, [props.orderKey]);
  return (
    <div className="grid-wrap"
         onPointerDown={(e) => {
           hideTip();
           press.current!.ticker = (e.target as HTMLElement).closest("[row-id]")?.getAttribute("row-id") ?? null;
           press.current!.lp.down(e);
         }}
         onPointerMove={(e) => press.current!.lp.move(e)}
         onPointerUp={() => press.current!.lp.up()}
         onPointerCancel={() => press.current!.lp.up()}
         // The long press already opened the menu: the browser's own context menu after it is not wanted.
         onContextMenuCapture={(e) => { if (press.current!.lp.fired()) e.preventDefault(); }}>
      <AgGridReact<Row>
        ref={grid}
        context={context}
        theme={gridTheme}
        rowData={props.rows}
        columnDefs={cols}
        groupHeaderHeight={GROUP_HEADER_HEIGHT}
        // KOSPI, KOSDAQ ...: the reference rows set apart from the stocks (8.208).
        rowClassRules={INDEX_ROW}
        getRowId={(p) => p.data.ticker}
        defaultColDef={{ sortable: true, resizable: true, suppressMovable: true, sortingOrder: ["desc", "asc", null] }}
        quickFilterText={props.quickFilter}
        animateRows={false}
        // The scrollbar's room is kept when a filter leaves few rows: without it the flex columns widened by its width
        // on 전체 -> 보유 / 관심 and back (docs/ui.md 8.211).
        alwaysShowVerticalScroll
        suppressCellFocus={false}
        preventDefaultOnContextMenu
        enableBrowserTooltips
        onGridSizeChanged={fitIdentity}
        onColumnResized={(e) => {
          if (e.finished && e.column?.getColId() === "identity" && e.source !== "api" && e.source !== "flex") userSized.current = true;
        }}
        onBodyScroll={hideTip}
        onCellContextMenu={(e) => {
          hideTip();
          const ev = e.event as MouseEvent | null;
          if (e.data && ev) props.onContextMenu?.(e.data, ev.clientX, ev.clientY);
        }}
        onCellDoubleClicked={(e) => {
          // Two quick clicks on the status button are two state changes, not a chart.
          const target = (e.event?.target ?? null) as HTMLElement | null;
          if (!e.data || target?.closest(".status-btn")) return;
          hideTip();
          // On a stock's ATR% cell: that figure's chart; a cell without it opens the MA chart.
          if (e.column.getColId() === "atr" && e.value && props.onOpenAtr) props.onOpenAtr(e.data);
          else props.onOpenChart(e.data);
        }}
        onCellKeyDown={(e) => {
          const key = (e.event as KeyboardEvent | null)?.key;
          if (key === "Enter" && e.data) { hideTip(); props.onOpenChart(e.data); }
        }}
        onModelUpdated={() => { hideTip(); countShown(); }}
        onSortChanged={(e) => { if (e.source === "uiColumnSorted") props.onUserSorted?.(); }}
        overlayNoRowsTemplate="표시할 종목이 없습니다"
      />
      <NameTipBox ref={tipBox} />
    </div>
  );
}
