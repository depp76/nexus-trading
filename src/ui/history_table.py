"""ui/history_table.py — Cell factories and row rendering for the Trading History
table (split out of TradingHistoryTab on 2026-09-17)."""
from i18n import tr
from PyQt6.QtWidgets import QTableWidget, QTableWidgetItem, QLabel
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor

from ui.colors import PROFIT, LOSS, FLAT, QC_PROFIT, QC_LOSS
from ui.common import create_font, FONT_BODY, FONT_FAMILY_CSS
from ui.theme import LINE_GROUP, ACCENT_TEXT, SURFACE, ZEBRA, GRP_BG, TEXT, TEXT_MUTED, TEXT_FAINT, TEXT_EMPTY
from ui.table_items import ColSpec, NumericItem

# Numeric cells use the one app font too (right-aligned; see ui.common), built once.
_NUMERIC_FONT = create_font(FONT_BODY, style_name="Semilight")

# "-" -> a thin, muted em dash (docs/ui.md 3.3): closed rows' empty Position
# section and open rows' empty Sell section used to render as a bold "-",
# the same visual weight as a real value.
_DASH = "—"
_DASH_COLOR = TEXT_EMPTY

# ---------------------------------------------------------------------------
# Column spec (docs/ui.md issue #9 "섹션 구분선을 페인트 이벤트에서 직접
# 그린다": header labels, group/section colors and column-width minimums
# used to live in three unrelated places -- _COLS in history_tab.py, SECTIONS
# here, and a hand-aligned `mins` list in history_tab.py._fit_columns) that
# had to be kept in lock-step by hand. This is the one place now; SECTIONS
# (still consumed as-is by GroupedHeaderView/SectionTable) and the header
# label list are both derived from it.
#
# weight=None means a fixed-width column (docs/ui.md issue #8 already covers
# only the Company column flexing to fill the viewport -- see
# TradingHistoryTab._fit_columns -- the rest of this table's columns are
# genuinely fixed-content widths, unlike Universe's flex/weighted columns).
# scale is unused here (no heatmap-background columns in this table).
# ---------------------------------------------------------------------------

# Column-group labels: display only (GroupedHeaderView paints them; nothing
# compares them), so they are translated in place.
_G_TRADING = tr("거래", "Trading")
_G_BUY = tr("매수", "Buy")
_G_SELL = tr("매도", "Sell")
_G_POSITION = tr("보유", "Position")
_G_PAST = tr("과거 수익률", "Past")

COLUMNS = [
    ColSpec("company",    tr("종목", "Company"), 140, None, _G_TRADING,  None),  # flex-absorbing, see _fit_columns
    ColSpec("market",     tr("시장", "Market"),   62, None, _G_TRADING,  None),
    ColSpec("ticker",     tr("코드", "Ticker"),   64, None, _G_TRADING,  None),
    ColSpec("buy_date",   tr("날짜", "Date"),     84, None, _G_BUY,      None),
    ColSpec("buy_price",  tr("가격", "Price"),    78, None, _G_BUY,      None),
    ColSpec("buy_qty",    tr("수량", "Qty"),      55, None, _G_BUY,      None),
    ColSpec("buy_amount", tr("금액", "Amount"),   85, None, _G_BUY,      None),
    ColSpec("sell_date",  tr("날짜", "Date"),     84, None, _G_SELL,     None),
    ColSpec("sell_days",  tr("일수", "Days"),     40, None, _G_SELL,     None),
    ColSpec("sell_price", tr("가격", "Price"),    78, None, _G_SELL,     None),
    ColSpec("sell_qty",   tr("수량", "Qty"),      55, None, _G_SELL,     None),
    ColSpec("sell_amount",tr("금액", "Amount"),   85, None, _G_SELL,     None),
    ColSpec("sell_pl",    tr("손익", "P/L"),      85, None, _G_SELL,     None),
    ColSpec("sell_pl_pct",tr("손익(%)", "P/L(%)"), 70, None, _G_SELL,     None),
    ColSpec("pos_days",   tr("일수", "Days"),     40, None, _G_POSITION, None),
    ColSpec("pos_price",  tr("가격", "Price"),    78, None, _G_POSITION, None),
    ColSpec("pos_pl",     tr("손익", "P/L"),      85, None, _G_POSITION, None),
    ColSpec("pos_pl_pct", tr("손익(%)", "P/L(%)"), 70, None, _G_POSITION, None),
    # Calendar periods since 2026-12-15 (docs/ui.md 8.170; 5 / 10 / 20 sessions until then).
    ColSpec("p5",         tr("1주", "1W"),   70, None, _G_PAST,     None),
    ColSpec("p10",        tr("2주", "2W"),   70, None, _G_PAST,     None),
    ColSpec("p20",        tr("1개월", "1M"), 70, None, _G_PAST,     None),
]


def _derive_sections(columns):
    """Groups consecutive same-`group` ColSpecs into GroupedHeaderView/
    SectionTable's (label, start_col, span, color) tuples."""
    sections = []
    start = 0
    cur = columns[0].group
    for i in range(1, len(columns) + 1):
        g = columns[i].group if i < len(columns) else None
        if g != cur:
            sections.append((cur, start, i - start, LINE_GROUP))
            start = i
            cur = g
    return sections


# Column groups of the history grid: (label, first column, span, separator colour).
# Shared by GroupedHeaderView (two-row header) and SectionTable (vertical rules).
SECTIONS = _derive_sections(COLUMNS)


class SectionTable(QTableWidget):
    """The history grid. It used to paint a colored vertical rule (green Buy,
    red Sell, accent Position) at each column group's edge; since docs/ui.md
    8.3 every table line is the one LINE_GROUP gray, which is what the grid
    line at that edge already is, so the group boundary lives in the
    two-row header only (as in Trading Universe)."""

    def __init__(self, sections=SECTIONS, parent=None):
        super().__init__(parent)
        self._secs = sections


def si(text, align=Qt.AlignmentFlag.AlignCenter):
    it = QTableWidgetItem(text)
    it.setTextAlignment(align)
    return it


# Numeric cells are NumericItems: a plain QTableWidgetItem aliases EditRole
# onto DisplayRole, so the old setData(EditRole, num) + setText(formatted)
# pair left the formatted string as the sort key -- harmless only while this
# grid keeps sorting off (see NumericItem's docstring in ui/table_items.py).
def ni(val, fmt="{:,.0f}"):
    it = NumericItem(fmt.format(val), float(val))
    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    it.setFont(_NUMERIC_FONT)
    return it


def pi(val: float):
    it = NumericItem(f"{val:+.1f}%", float(val))
    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    it.setFont(_NUMERIC_FONT)
    if val > 0:
        it.setForeground(QC_PROFIT)
    elif val < 0:
        it.setForeground(QC_LOSS)
    return it


def _signed_amount_item(val: float):
    """An amount cell (ni) colored PROFIT/LOSS by its sign: realized P/L,
    open-position P/L and the sold-today opportunity P/L."""
    it = ni(val)
    if val > 0:
        it.setForeground(QC_PROFIT)
    elif val < 0:
        it.setForeground(QC_LOSS)
    return it


def wi(val: float):
    it = NumericItem(f"{val:.1f}%", float(val))
    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    it.setFont(_NUMERIC_FONT)
    return it


def dash():
    it = QTableWidgetItem(_DASH)
    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
    it.setForeground(QColor(_DASH_COLOR))
    return it


def loading_item():
    it = QTableWidgetItem(tr("조회 중", "Loading"))
    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
    it.setForeground(QColor(TEXT_FAINT))
    return it


def _monthly_summary_label(rec: dict) -> QLabel:
    """One rich-text line for a month group-header row (docs/ui.md 3.4):
    month, trade count, buy amount, P/L, win rate. The P/L is
    build_monthly_rows' sum of realized P/L and the open lots' unrealized
    P/L, so it is labelled 손익 / P/L, not 실현 손익 (review_agy M13). Rendered as a
    QLabel spanning the whole row (see fill_table_rows) rather than per-
    column cells, so it's structurally not a data row -- nothing to sort or
    double-click-edit."""
    pl = rec.get("pl", 0.0)
    pl_color = PROFIT if pl > 0 else LOSS if pl < 0 else FLAT
    win_pct = rec.get("win_rate_pct")
    win_text = f"{win_pct:.0f}%" if win_pct is not None else "—"
    month_label = rec.get("buy_date", "")

    def field(label, value, color=TEXT):
        return (f'<span style="color:{TEXT_MUTED};">{label}</span> '
                f'<b style="color:{color};">{value}</b>')

    html = (
        f'<span style="font-weight:600; color:{ACCENT_TEXT};">{month_label}</span>'
        '&nbsp;&nbsp;&nbsp;' + field(tr("거래 수", "Trades"), rec.get("trade_count", 0)) +
        '&nbsp;&nbsp;&nbsp;' + field(tr("매수", "Buy"), f"{rec.get('buy_amount', 0.0):,.0f}") +
        '&nbsp;&nbsp;&nbsp;' + field(tr("손익", "P/L"), f"{pl:+,.0f}", pl_color) +
        '&nbsp;&nbsp;&nbsp;' + field(tr("승률", "Win rate"), win_text)
    )
    lbl = QLabel(html)
    lbl.setStyleSheet(f"background: {GRP_BG}; padding-left: 12px; {FONT_FAMILY_CSS} font-size: 9pt;")
    return lbl


def fill_table_rows(tbl, rows: list, *, hide_stale_closed: bool = True) -> list:
    """Render (kind, rec) rows into the unified history table; returns the
    per-row (kind, rec) list the tab keeps for a row's double-click.

    hide_stale_closed: docs/ui.md 3.5 -- when True, a closed position's
    Position/Past columns go blank once curr_days > 30 (a toolbar toggle in
    TradingHistoryTab now controls this instead of it being hardcoded).
    """
    n_rows = len(rows)
    cur_rows = tbl.rowCount()
    # Adjust row count without full reset when possible
    if cur_rows != n_rows:
        tbl.setRowCount(n_rows)

    n_cols = tbl.columnCount()

    row_data = []
    for r, (kind, rec) in enumerate(rows):
        row_data.append((kind, rec))  # the tab looks a double-clicked row up here

        if kind == "monthly":
            _fill_monthly_row(tbl, r, rec, n_cols)
            continue

        _clear_group_header(tbl, r)
        _fill_trade_row(tbl, r, kind, rec, hide_stale_closed)
        _paint_zebra(tbl, r, n_cols)
    return row_data


def _fill_monthly_row(tbl, r: int, rec: dict, n_cols: int) -> None:
    """A month group-header row: one QLabel spanning every column."""
    tbl.setSpan(r, 0, 1, n_cols)
    tbl.setItem(r, 0, QTableWidgetItem(""))  # keeps _row_data/row indexing simple; label does the drawing
    tbl.setCellWidget(r, 0, _monthly_summary_label(rec))


def _clear_group_header(tbl, r: int) -> None:
    """A row that was a group header on a previous render and is a normal
    trade row now (row count/position can be reused, see fill_table_rows'
    setRowCount) must drop its stale span/widget before being repopulated."""
    if tbl.columnSpan(r, 0) != 1:
        tbl.setSpan(r, 0, 1, 1)
    if tbl.cellWidget(r, 0) is not None:
        tbl.removeCellWidget(r, 0)


def _fill_trade_row(tbl, r: int, kind: str, rec: dict, hide_stale_closed: bool) -> None:
    """Every cell of one closed or open trade row, section by section."""
    is_closed = bool(rec.get("sell_date") or rec.get("sell_price"))
    _fill_trading_cells(tbl, r, rec, is_closed)
    _fill_buy_cells(tbl, r, rec)
    _fill_sell_cells(tbl, r, rec, is_closed)

    # _refresh_summary already sets curr_days = (today - sell_date).days for closed rows
    hide_past_info = hide_stale_closed and kind == "closed" and rec.get("curr_days", 0) > 30
    _fill_position_cells(tbl, r, kind, rec, hide_past_info)
    _fill_past_cells(tbl, r, rec, hide_past_info)


def _fill_trading_cells(tbl, r: int, rec: dict, is_closed: bool) -> None:
    """Col 0-2: Company (+ Open/Closed state marker+badge, TradeStateDelegate)."""
    company_item = si(rec["company"], Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    company_item.setData(Qt.ItemDataRole.UserRole, {"state": "Closed" if is_closed else "Open"})
    tbl.setItem(r, 0, company_item)
    tbl.setItem(r, 1, si(rec.get("market", ""), Qt.AlignmentFlag.AlignCenter))
    tbl.setItem(r, 2, si(rec.get("ticker", ""), Qt.AlignmentFlag.AlignCenter))


def _fill_buy_cells(tbl, r: int, rec: dict) -> None:
    """Col 3-6: Buy section."""
    tbl.setItem(r, 3, si(rec["buy_date"]))
    tbl.setItem(r, 4, ni(rec["buy_price"]))
    tbl.setItem(r, 5, ni(rec["qty"]))
    tbl.setItem(r, 6, ni(rec["buy_amount"]))
    if rec.get("split", 1.0) != 1.0:
        # An open lot shown in current shares after a split (docs/ui.md 8.58).
        tip = tr(f"분할 보정 ×{rec['split']:g}: 기록은 {rec['recorded_qty']:,.0f}주 @ {rec['recorded_price']:,.0f}",
                 f"Split ×{rec['split']:g}: recorded {rec['recorded_qty']:,.0f} @ {rec['recorded_price']:,.0f}")
        for c in (4, 5):
            tbl.item(r, c).setToolTip(tip)


def _fill_sell_cells(tbl, r: int, rec: dict, is_closed: bool) -> None:
    """Col 7-13: Sell section (dashes for an open row)."""
    if is_closed:
        tbl.setItem(r, 7,  si(rec.get("sell_date", "")) if rec.get("sell_date") else dash())
        tbl.setItem(r, 8,  ni(rec.get("days_held", 0)))
        tbl.setItem(r, 9,  ni(rec.get("sell_price", 0.0)))
        tbl.setItem(r, 10, ni(rec.get("sell_qty", 0.0)))
        tbl.setItem(r, 11, ni(rec.get("sell_amount", 0.0)))
        tbl.setItem(r, 12, _signed_amount_item(rec.get("pl", 0.0)))
        tbl.setItem(r, 13, pi(rec.get("pl_pct", 0.0)))
    else:
        for c in range(7, 14):
            tbl.setItem(r, c, dash())


def _fill_position_cells(tbl, r: int, kind: str, rec: dict, hide_past_info: bool) -> None:
    """Col 14-17: Position section (days, current price, P/L, P/L %)."""
    is_open_row = (kind == "open")
    curr_price  = rec.get("curr_price", 0)

    if hide_past_info:
        tbl.setItem(r, 14, dash())
    else:
        # 0 days (bought or sold today) shows as 0 too (user direction 2026-12-02);
        # a dash only when the dates did not parse and no count was set.
        days = rec.get("curr_days")
        tbl.setItem(r, 14, ni(days) if isinstance(days, (int, float)) else dash())

    if hide_past_info:
        tbl.setItem(r, 15, dash())
        tbl.setItem(r, 16, dash())
        tbl.setItem(r, 17, dash())
    elif curr_price > 0:
        tbl.setItem(r, 15, ni(curr_price))
        if is_open_row:
            pl_item, pct_item = _open_position_pl_items(rec)
        else:
            pl_item, pct_item = _closed_position_pl_items(rec)
        tbl.setItem(r, 16, pl_item)
        tbl.setItem(r, 17, pct_item)
    elif is_open_row:
        tbl.setItem(r, 15, loading_item())
        tbl.setItem(r, 16, loading_item())
        tbl.setItem(r, 17, loading_item())
    else:
        tbl.setItem(r, 15, dash())
        tbl.setItem(r, 16, dash())
        tbl.setItem(r, 17, dash())


def _open_position_pl_items(rec: dict) -> tuple:
    """(P/L, P/L %) cells of an open position with a current price."""
    return _signed_amount_item(rec.get("curr_pl", 0.0)), pi(rec.get("curr_pl_pct", 0.0))


def _closed_position_pl_items(rec: dict) -> tuple:
    """(P/L, P/L %) cells of a closed position with a current price.

    The P/L amount (col 16) is not displayed for a closed row, EXCEPT if it
    was sold today: then both cells show the P/L based on the current price
    (user request)."""
    if rec.get("curr_days") == 0:
        curr_price = rec.get("curr_price", 0.0)
        sell_price = rec.get("sell_price", 0.0)
        s_qty      = rec.get("sell_qty", 0.0)

        if curr_price > 0 and sell_price > 0:
            # Opportunity P/L for positions sold today: current price - sell price
            opp_pl = (curr_price - sell_price) * s_qty
            opp_pl_pct = (curr_price - sell_price) / sell_price * 100
            return _signed_amount_item(opp_pl), pi(opp_pl_pct)
    return dash(), pi(rec.get("curr_pl_pct", 0.0))


def _fill_past_cells(tbl, r: int, rec: dict, hide_past_info: bool) -> None:
    """Col 18-20: Past section (1W / 2W / 1M returns, docs/ui.md 8.170)."""
    if hide_past_info:
        tbl.setItem(r, 18, dash())
        tbl.setItem(r, 19, dash())
        tbl.setItem(r, 20, dash())
    else:
        tbl.setItem(r, 18, pi(rec["wk1"])  if rec["wk1"]  else dash())
        tbl.setItem(r, 19, pi(rec["wk2"])  if rec["wk2"]  else dash())
        tbl.setItem(r, 20, pi(rec["mth1"]) if rec["mth1"] else dash())


def _paint_zebra(tbl, r: int, n_cols: int) -> None:
    """Row background: one zebra stripe (docs/ui.md 3.7/issue #5) -- state
    used to be a second background channel (bg_open mint); that's the
    marker+badge's job now, so this is purely alternation."""
    bg = QColor(SURFACE if r % 2 == 0 else ZEBRA)
    for c in range(n_cols):
        it = tbl.item(r, c)
        if it:
            it.setBackground(bg)
