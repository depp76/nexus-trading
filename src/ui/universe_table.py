"""ui/universe_table.py — StockTable, the Trading Universe watchlist table
(docs/ui.md 2): frozen identity column, group dividers, row actions, sort
state that survives reloads, incremental row updates and the toolbar /
range filters.

Moved out of ui/widgets.py (2026-11-15, code review #5); its column spec lives
in ui/universe_columns.py, its header in ui/table_headers.py and its cell
painters in ui/delegates.py.
"""
from PyQt6.QtWidgets import (
    QFrame, QTableWidget, QTableWidgetItem, QHeaderView, QMenu, QApplication, QAbstractItemView,
)
from PyQt6.QtCore import Qt, pyqtSignal, QRect, QTimer, QEvent, QItemSelectionModel
from PyQt6.QtGui import QColor, QFont, QPainter, QKeySequence
from PyQt6 import sip

from i18n import tr
from data_fetcher import ATR_PERIOD, atr_key
from ui.common import create_font, FONT_BODY, _EmptyHint
from ui.delegates import IdentityDelegate, NoFocusDelegate, RangeBarDelegate, TrendDelegate
from ui.universe_views import MARKETS, matches as view_matches
from ui.colors import fg_for, heatmap_bg, PROFIT, LOSS, FLAT, OK, WARN
from ui.theme import TEXT, TEXT_EMPTY, TEXT_FAINT, LINE_GROUP
from ui.table_items import NumericItem
from ui.table_headers import FilterableHeader
from ui.universe_columns import (
    COLUMNS, COL_IDENTITY, COL_CAP, COL_TPER, COL_FPER, COL_TPBR, COL_FPBR, COL_BETA, COL_ATR, COL_PRICE, COL_CHG, COL_RANGE52W,
    COL_MA20DIV, COL_MA60DIV, COL_TREND, GROUP_START_COLS, GROUP_LINE_W,
    _RANGE_FILTER_COLS, _MOMENTUM_COLS, _market_label, _fmt_change, _change_bg,
)

_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def _bounded_keys(ranges: dict) -> list:
    """The range keys a filter state actually bounds (a non-None end): the
    only column values ui.universe_views.matches() reads."""
    return [k for k, b in (ranges or {}).items()
            if b and any(x is not None for x in (list(b) + [None, None])[:2])]


def _reversal_code(item) -> int | None:
    """The row's one-day reversal level (data.indicators.reversal_pattern), or
    None: index rows, rows not in %, and rows it could not be judged on."""
    if item.get('is_index') or item.get('change_mode', 'pct') != 'pct':
        return None
    found = (item.get('changes') or {}).get('reversal')
    return found.get('code') if isinstance(found, dict) else None


def _reversal_tip(item) -> str:
    """The identity tooltip of a row with the reversal: the two sessions' figures (docs/ui.md 8.94)."""
    found = (item.get('changes') or {}).get('reversal')
    code = _reversal_code(item)
    if not code:
        return ""
    low = tr(" · 전일 저가 이탈", " · below the previous low") if code == 2 else ""
    return (tr(f"리버모어 반전 패턴{low} ({found['date']} vs {found['prev_date']})",
               f"Livermore reversal{low} ({found['date']} vs {found['prev_date']})")
            + "\n" + tr("고가", "High") + f" {found['high']:,.2f} > {found['prev_high']:,.2f}"
            + " · " + tr("종가", "Close") + f" {found['close']:,.2f} < {found['prev_close']:,.2f}"
            + " · " + tr("거래량", "Volume") + f" {found['volume']:,.0f} > {found['prev_volume']:,.0f}"
            + (" · " + tr("전일 저가", "Prev low") + f" {found['prev_low']:,.2f}" if code == 2 else ""))


def _price_value_and_text(item, mode):
    """(raw price, display text) for the Price cell: USD rows show their
    dollar price, yields a percent level, index/level rows two decimals and
    KRW equities whole won."""
    is_index = bool(item.get('is_index'))
    is_usd = (item.get('currency', '') == '$' and 'usd_price' in item)
    price_raw = float(item.get('usd_price', 0) if is_usd else item.get('price', 0))
    if mode == 'bp':
        price_text = f"{price_raw:.2f}%"
    elif is_usd:
        price_text = f"${price_raw:,.2f}"
    elif is_index or mode == 'abs':
        price_text = f"{price_raw:,.2f}"
    else:
        price_text = f"{int(price_raw):,}"
    return price_raw, price_text


def _fmt_range_end(v: float, item, mode: str) -> str:
    """One end of the 52W range bar: whole won for a KRW stock; for yields,
    levels, indices and USD prices two decimals below 100, one below 1,000 and
    none above, which is what the 112 px cell has room for (docs/ui.md 8.128)."""
    in_won = mode == 'pct' and not item.get('is_index') and item.get('currency') != '$'
    digits = 0 if in_won or v >= 1000 else 1 if v >= 100 else 2
    return f"{v:,.{digits}f}"


def trend_path(readings: list, mode: str) -> list:
    """The Trend cell's points: where the price stood 6 / 3 / 1 months and 2 / 1
    weeks ago (calendar, docs/ui.md 8.170; 120 .. 3 sessions until then) and now, left to right, against the price now (docs/ui.md
    8.129). `readings`: the changes in _MOMENTUM_COLS order (1W .. 6M, 8.170). A %
    change r puts the old price at 1 / (1 + r/100) of the current one; a bp or
    level change is the difference itself. None where there is no reading; a
    row without any has no "now" either."""
    def back(r):
        if r is None:
            return None
        if mode != 'pct':
            return -r
        return 1 / (1 + r / 100) if r > -100 else None
    past = [back(r) for r in reversed(readings)]
    now = 1.0 if mode == 'pct' else 0.0
    return past + [now if any(p is not None for p in past) else None]


def _usd_market_cap(item) -> float:
    """A US row's market cap in USD: `usd_market_cap`, else (rows cached before
    2026-11-18) the KRW cap converted back at the row's own price ratio."""
    usd = item.get('usd_market_cap')
    if usd is not None:
        return float(usd or 0)
    price, usd_price = float(item.get('price', 0) or 0), float(item.get('usd_price', 0) or 0)
    if price <= 0 or usd_price <= 0:
        return 0.0
    return float(item.get('market_cap', 0) or 0) * usd_price / price


def _fmt_usd_cap(usd: float) -> str:
    """Always billions with one decimal ($3,410.0B / $512.3B / $0.9B; user
    direction 2026-11-18, docs/ui.md 8.31), so the digits line up and compare
    like the Korean rows' whole 억 (was $3.41T / $512.3B / $850M)."""
    return f"${usd / 1e9:,.1f}B"


class _MarketCapItem(NumericItem):
    """The 시총 cell (2026-11-18, user direction; docs/ui.md 8.31). Sorting by
    cap with Korean and US rows on screen gives two blocks -- the Korean rows by
    their KRW cap, then the US rows by their USD cap -- in either direction,
    instead of one mixed list on the KRW-converted value. `_sort_key` is the
    cap in the row's own currency (KRW 억 / USD); `_filter_value` keeps the KRW
    cap in 억 for the 시총 range filter (one unit for every row, row_values).

    Qt sorts descending by calling `right < left`, so the block order is fixed
    by reading the header's current direction (every sort of this table goes
    through the header indicator: header clicks, load_data, setSortingEnabled)."""

    def __init__(self, text: str, value, group: int, krw_eok):
        super().__init__(text, value)
        self._group = group               # 0 Korean, 1 US
        self._filter_value = krw_eok

    def __lt__(self, other):
        other_group = getattr(other, "_group", None)
        if other_group is None or other_group == self._group:
            return super().__lt__(other)
        table = self.tableWidget()
        descending = (table is not None and
                      table.horizontalHeader().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder)
        return self._group > other_group if descending else self._group < other_group


def _fmt_pbr(val: float) -> str:
    """A PBR in the 54 px cell: two decimals below 10x, one below 100x, none above
    (MCD's -581x, a near-zero negative equity)."""
    a = abs(val)
    return f"{val:.2f}" if a < 10 else f"{val:.1f}" if a < 100 else f"{val:.0f}"


def _index_ratio_tip(basis: dict, n: int, per: bool = False, forward: bool = False) -> str:
    """An index row's PBR (`per`: PER) tooltip: what the value is summed from.
    A `forward` one adds how much of the market its companies are and their
    trailing ratio, the one it compares with (docs/ui.md 8.131)."""
    market = basis.get("market", "")
    if per:
        text = tr(f"{market} {n}종목의 시총 합 ÷ 순이익 합 (적자 포함)",
                  f"Total market cap / total earnings of {n} {market} rows (losses included)")
    else:
        text = tr(f"{market} {n}종목의 시총 합 ÷ 자본 합", f"Total market cap / total book value of {n} {market} rows")
    share, same = basis.get("f_share"), basis.get("f_trailing")
    if forward and share is not None:
        text += tr(f"\n추정치가 있는 종목만: 시총의 {share:.0%}", f"\nOnly rows with an estimate: {share:.0%} of the cap")
        if same is not None:
            name, shown = ("tPER", f"{same:.1f}") if per else ("tPBR", _fmt_pbr(same))
            text += tr(f" · 같은 종목의 {name} {shown}", f" · {name} of the same rows {shown}")
    return text


def _empty_numeric_item():
    """A centred, muted "-" cell that sorts below every real value (a missing
    cap, PER or MA divergence)."""
    cell = NumericItem("-", float('-inf'))
    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
    cell.setForeground(QColor(TEXT_EMPTY))
    return cell



# ---------------------------------------------------------------------------
# StockTable  — main universe table with filters and action buttons
# ---------------------------------------------------------------------------
class StockTable(QTableWidget):
    """Trading Universe watchlist table (docs/ui.md 2). Holds every
    watchlist row -- equities plus the index/yield/commodity rows, which
    format their price and changes by change_mode (see _fmt_change).

    Per-row actions used to be three QPushButtons wired via
    add_action_buttons()/setCellWidget(); that's gone (docs/ui.md's own
    issue #7: 900 button widgets for 300 rows, always-visible Delete risking
    misclicks). What replaced it:
      - status button: painted inline by IdentityDelegate at one fixed size
        (blank / Port / Target); a click on it cycles the status
        (toggle_requested, user direction 2026-09-29), as does the context
        menu entry
      - MA chart: double-click or Enter/Return on a row (ma_chart_requested)
      - ATR% chart: double-click on a stock's ATR% cell (atr_chart_requested, docs/ui.md 8.177)
      - Delete: context menu, still confirmed by the caller (delete_requested)
      - AI Stock Report: context menu (ai_report_requested, unchanged)
      - Ctrl+C: copies the selected rows as TSV
    """
    user_sorted = pyqtSignal()         # a header click chose a sort column (not load_data's own re-apply)
    sort_cleared = pyqtSignal()        # a third click on the sorted column cleared the sort (docs/ui.md 8.168)
    ai_report_requested = pyqtSignal(str)  # emitted with the row's ticker (roadmap 2-1)
    ma_chart_requested = pyqtSignal(str)   # emitted with the row's ticker
    atr_chart_requested = pyqtSignal(str)  # the row's ticker; a double-click on its ATR% cell (8.177)
    delete_requested = pyqtSignal(str)     # emitted with the row's ticker
    toggle_requested = pyqtSignal(str)     # emitted with the row's ticker

    # 28 px, not the app-wide TABLE_ROW_H (24): the 52W Range cell draws two
    # lines -- the bar, then the low / % / high labels under it -- which do
    # not fit in 24 px (user report 2026-10-25; docs/ui.md 8.2 exception).
    ROW_HEIGHT = 28

    def __init__(self):
        super().__init__()
        self.setColumnCount(len(COLUMNS))
        self.setHorizontalHeaderLabels([c.label for c in COLUMNS])
        # The ATR% column's period, 14 or 20 sessions (the toolbar's choice, docs/ui.md 8.181).
        self.atr_period = ATR_PERIOD
        # Table font: Malgun Gothic Semilight 9pt (set appropriate size to prevent text cutoff)
        self.setFont(create_font(FONT_BODY, style_name="Semilight"))
        # Same family as text cells (one app font); built once per table
        # instance rather than per cell.
        self._numeric_font = create_font(FONT_BODY, style_name="Semilight")
        # Frame, grid and header lines come from ui/theme.py's table rules
        # (docs/ui.md 8.2). Only the right side differs: paintEvent draws it,
        # because the last column's own grid line already sits on the
        # viewport's last pixel and a frame border there would make 2 px.
        self.setStyleSheet("QTableWidget { border-right: none; }")
        self._empty_hint = _EmptyHint(self, tr("아직 불러온 종목이 없습니다 -- 유니버스를 받는 중이거나 다음 자동 갱신 때 받습니다",
                                                  "No stocks loaded yet -- the universe is being fetched or comes "
                                                  "with the next auto-update"))
        # Default delegate for the plain text columns: no focus frame on the
        # clicked cell (2026-11-25); the columns below override it.
        self._plain_delegate = NoFocusDelegate(self)
        self.setItemDelegate(self._plain_delegate)
        self._identity_delegate = IdentityDelegate(self)
        self._range_delegate = RangeBarDelegate(self)
        self._trend_delegate = TrendDelegate(self)
        self.setItemDelegateForColumn(COL_IDENTITY, self._identity_delegate)
        self.setItemDelegateForColumn(COL_RANGE52W, self._range_delegate)
        self.setItemDelegateForColumn(COL_ATR, self._range_delegate)        # the same bar (8.167)
        self.setItemDelegateForColumn(COL_TREND, self._trend_delegate)
        # Use filterable header
        self._filter_header = FilterableHeader(Qt.Orientation.Horizontal, self)
        self._filter_header.divider_cols = GROUP_START_COLS
        self._filter_header.right_edge = True
        self._filter_header.setFont(create_font(FONT_BODY, QFont.Weight.Bold))
        self._filter_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.setHorizontalHeader(self._filter_header)
        # Sort state the user last chose, so load_data() can reapply it after
        # a full reload instead of always resetting to insertion order
        # (docs/ui.md 1.8/1.9). -1 means "no sort / insertion order".
        self._sort_col = -1
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._loading = False    # True inside load_data, whose indicator re-apply is not a user sort
        self._filter_header.sortIndicatorChanged.connect(self._on_sort_indicator_changed)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        # docs/ui.md 1.8: row selection + keyboard navigation + Ctrl+C, in
        # place of the old NoSelection/NoFocus (which blocked both).
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAlternatingRowColors(True)
        self.setSortingEnabled(True)
        # A third click on the sorted column clears the sort (docs/ui.md 8.168):
        # ascending -> descending -> none. Qt only drops the arrow and leaves the
        # rows where they are, so sort_cleared has the tab redraw its data order.
        self._filter_header.setSortIndicatorClearable(True)
        # docs/ui.md 1.5: don't force-fit columns into the viewport -- once
        # min-widths exceed it, a real horizontal scrollbar should appear
        # instead of silently shrinking every column below its floor.
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # Vertical bar always shown so the viewport width -- and with it every
        # flex column's width -- does not change when search / status /
        # market filters show fewer rows than fit (2026-11-15).
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.doubleClicked.connect(self._on_row_activated)
        # Status-button clicks must not move focus, selection or the current
        # cell (user report 2026-11-20). Qt hands click focus to the table
        # before mousePressEvent runs, so the widget that had focus is
        # remembered here and given it back; _status_press swallows the
        # rest of that press (move/release), whose stale press position
        # would otherwise drag-select rows.
        self._status_press = False
        self._mouse_focus_pending = False
        self._focus_before = None
        app = QApplication.instance()
        if app is not None:
            app.focusChanged.connect(self._on_app_focus_changed)

        self._build_frozen_column()
        # A manual header drag on column 0 bypasses _stretch_columns, so the
        # overlay needs its own hook to stay the same width as the column.
        self._filter_header.sectionResized.connect(self._on_section_resized)
        self.verticalHeader().setDefaultSectionSize(self.ROW_HEIGHT)
        self._frozen.verticalHeader().setDefaultSectionSize(self.ROW_HEIGHT)

    def paintEvent(self, event):
        """Default cell painting, then a vertical divider on the left edge of
        each column group (GROUP_START_COLS). Drawn over the viewport so it
        covers delegate-painted and plain cells alike and follows horizontal
        scrolling via columnViewportPosition."""
        super().paintEvent(event)
        vp = self.viewport()
        painter = QPainter(vp)
        h = vp.height()
        for col in GROUP_START_COLS:
            if self.isColumnHidden(col):
                continue
            x = self.columnViewportPosition(col)
            if 0 <= x < vp.width():
                # The grid line sits on the previous column's last pixel
                # (x - 1); the divider replaces it there.
                painter.fillRect(x - GROUP_LINE_W + GROUP_LINE_W // 2, 0, GROUP_LINE_W, h, QColor(LINE_GROUP))
        # Right outer edge: one pixel on the viewport's last column, which is
        # also where the last column's grid line falls when the columns fill
        # the viewport (so the two coincide rather than stacking).
        painter.fillRect(vp.width() - 1, 0, 1, h, QColor(LINE_GROUP))
        painter.end()

    def _build_frozen_column(self):
        """Pins the Name column on horizontal scroll (docs/ui.md 1.5:
        identifier column stays visible) via a second, borderless
        QTableWidget mirroring column 0's content, overlaid on the main
        viewport's left edge. QTableWidget has no shared-model
        frozen-column support the way QTableView does, so this duplicates
        Qt's "Frozen Column Example" pattern at the item level.

        It covers only the data rows, not the header: the header cell
        (sort click, filter-icon painting) is left alone rather than adding
        a second click-passthrough layer to reason about, so clicking
        "Name" to sort still works exactly as before.
        """
        self._frozen = QTableWidget(self)
        self._frozen.setColumnCount(1)
        self._frozen.horizontalHeader().setVisible(False)
        self._frozen.verticalHeader().setVisible(False)
        self._frozen.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self._frozen.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._frozen.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._frozen.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._frozen.setAlternatingRowColors(True)
        self._frozen.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._frozen.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._frozen.setFont(self.font())
        self._frozen.setFrameShape(QFrame.Shape.NoFrame)
        self._frozen.setStyleSheet(f"QTableWidget {{ border: none; border-right: 1px solid {LINE_GROUP}; }}")
        # Purely a visual mirror -- never the target of a click/hover, so
        # every real interaction (row selection, context menu, sort) still
        # reaches the main table underneath it.
        self._frozen.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._frozen.setItemDelegateForColumn(0, self._identity_delegate)
        self.verticalScrollBar().valueChanged.connect(self._frozen.verticalScrollBar().setValue)

    def _reposition_frozen(self):
        header_h = self.horizontalHeader().height()
        col_w = self.columnWidth(0)
        self._frozen.setGeometry(
            self.frameWidth(),
            header_h + self.frameWidth(),
            col_w,
            self.viewport().height(),
        )
        # The overlay's own column must track the main table's column 0
        # width too; left at QTableWidget's 100px default, the overlay paints
        # the identity cell at 100px and blank viewport for the rest of its
        # width -- which reads as a gap between Name and Price.
        self._frozen.setColumnWidth(0, col_w)
        self._frozen.raise_()

    def _on_section_resized(self, logical, _old, _new):
        if logical == 0:
            self._reposition_frozen()

    def _sync_frozen_column(self, hidden_only=False):
        """Mirror column 0's cell content and row-hidden state into the
        frozen overlay. Called after anything that reorders or (un)hides
        rows -- load_data()'s sort reapply, apply_col_filters()'s row-hide
        pass and update_changed_rows() (its setSortingEnabled(True) re-sorts
        by the current indicator without emitting sortIndicatorChanged, so a
        price change under a Price/Chg sort moves rows the overlay would
        otherwise not follow). IdentityDelegate reads Qt.ItemDataRole.UserRole,
        so that has to be copied along with the display text.

        Only the rows whose mirror differs are written (a 60 s tick changes a
        few rows, a search keystroke only hidden states; perf review
        2026-12-12), with the overlay's repaints held until the end.
        `hidden_only` (apply_col_filters, which changes nothing else) copies
        just the hidden states, so a 60 s tick's update + re-filter makes one
        full pass, not two."""
        frozen = self._frozen
        if hidden_only and frozen.rowCount() == self.rowCount():
            frozen.setUpdatesEnabled(False)
            try:
                for row in range(self.rowCount()):
                    hidden = self.isRowHidden(row)
                    if frozen.isRowHidden(row) != hidden:
                        frozen.setRowHidden(row, hidden)
            finally:
                frozen.setUpdatesEnabled(True)
            return
        role = Qt.ItemDataRole.UserRole
        frozen.setUpdatesEnabled(False)
        try:
            if frozen.rowCount() != self.rowCount():
                frozen.setRowCount(self.rowCount())
            for row in range(self.rowCount()):
                src = self.item(row, 0)
                if src is None:
                    continue
                text, align, payload = src.text(), src.textAlignment(), src.data(role)
                mirror = frozen.item(row, 0)
                if (mirror is None or mirror.text() != text or mirror.textAlignment() != align
                        or mirror.data(role) != payload):
                    mirror = QTableWidgetItem(text)
                    mirror.setTextAlignment(align)
                    mirror.setData(role, payload)
                    frozen.setItem(row, 0, mirror)
                hidden = self.isRowHidden(row)
                if frozen.isRowHidden(row) != hidden:
                    frozen.setRowHidden(row, hidden)
        finally:
            frozen.setUpdatesEnabled(True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Guard against re-entrant calls: setColumnWidth() inside _stretch_columns
        # triggers another resizeEvent, which would create an infinite feedback loop
        # causing the viewport to oscillate left/right during scrolling.
        if getattr(self, '_resizing', False):
            return
        self._resizing = True
        try:
            self._stretch_columns()
        finally:
            self._resizing = False

    def showEvent(self, event):
        super().showEvent(event)
        self._stretch_columns()

    def _status_button_ticker_at(self, pos):
        """Ticker whose identity-cell status button is under `pos` (viewport
        coordinates), else None. x < columnWidth(0) is column 0 whatever the
        horizontal scroll: the frozen overlay paints column 0 there and is
        transparent to mouse events, so this is what the user sees clicked."""
        col_w = self.columnWidth(COL_IDENTITY)
        if pos.x() >= col_w:
            return None
        row = self.rowAt(pos.y())
        if row < 0:
            return None
        cell = QRect(0, self.rowViewportPosition(row), col_w, self.rowHeight(row))
        if not IdentityDelegate.status_button_rect(cell).contains(pos):
            return None
        data = self._row_identity(row)
        return data["ticker"] if data else None

    def _on_app_focus_changed(self, old, now):
        if now is self:
            self._focus_before = old

    def focusInEvent(self, event):
        self._mouse_focus_pending = event.reason() == Qt.FocusReason.MouseFocusReason
        super().focusInEvent(event)

    def _status_button_press(self, event):
        """Handle a left press/double-click on a status button: cycle the
        row's status and leave focus, selection and current cell as they
        were. Returns False when the press is not on a status button."""
        gained_focus, self._mouse_focus_pending = self._mouse_focus_pending, False
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        ticker = self._status_button_ticker_at(event.pos())
        if ticker is None:
            return False
        self._status_press = True
        if gained_focus:
            self._restore_focus()
        self.toggle_requested.emit(ticker)
        event.accept()
        return True

    def _restore_focus(self):
        """Give focus back to the widget that had it before this click; with
        none (or it is gone), hand it to the parent as _drop_focus does."""
        prev = self._focus_before
        self._focus_before = None
        if prev is not None and not sip.isdeleted(prev) and prev.isVisible() and prev.isEnabled():
            prev.setFocus(Qt.FocusReason.OtherFocusReason)
            return
        parent = self.parentWidget()
        if parent is None:
            self.clearFocus()
            return
        if parent.focusPolicy() == Qt.FocusPolicy.NoFocus:
            parent.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        parent.setFocus(Qt.FocusReason.OtherFocusReason)

    def selectionCommand(self, index, event=None):
        """Mouse clicks never select a row, so a single click on a cell
        (market cap, price ...) leaves the row's color unchanged (user report
        2026-11-25). Keyboard selection (arrows, Shift+arrows, Ctrl+A) still
        works, and Ctrl+C copies it (docs/ui.md 1.8)."""
        if event is not None and event.type() in (
                QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                QEvent.Type.MouseButtonDblClick, QEvent.Type.MouseMove):
            return QItemSelectionModel.SelectionFlag.NoUpdate
        return super().selectionCommand(index, event)

    def mousePressEvent(self, event):
        """A left click on a row's status button cycles that row's status
        (toggle_requested); every other click behaves as before."""
        if self._status_button_press(event):
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        """Two quick clicks on the status button advance it twice instead of
        opening the MA chart (the second press arrives as this event)."""
        if self._status_button_press(event):
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        if self._status_press:
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._status_press:
            self._status_press = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _row_identity(self, row):
        """The (ticker, status) UserRole payload for a view row, or None.
        Reads it straight from the clicked/activated row's own cell rather
        than an index into the data list passed to load_data(), so it stays
        correct after the user re-sorts a column (setSortingEnabled(True)
        means visual row order != load order)."""
        item = self.item(row, COL_IDENTITY)
        if item is None:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data or not data.get("ticker"):
            return None
        return data

    def contextMenuEvent(self, event):
        """Right-click menu (docs/ui.md 1.8): the per-row action buttons
        this table used to have (Tg/MA/Del) live here now, plus the
        pre-existing AI Stock Report action."""
        row = self.rowAt(event.pos().y())
        if row < 0:
            return
        data = self._row_identity(row)
        if data is None:
            return
        ticker = data["ticker"]

        menu = QMenu(self)
        status = data.get("status", "-")
        toggle_label = {"On": tr("관심으로 표시", "Set as Target"),
                        "Tg": tr("보유/관심 해제", "Clear Held/Target")}.get(status, tr("보유로 표시", "Mark as Held"))
        toggle_action = menu.addAction(toggle_label)
        ma_action = menu.addAction(tr("이평 차트 보기", "View MA Chart"))
        report_action = menu.addAction(tr("AI 종목 리포트", "AI Stock Report"))
        # An index row is no universe member (the Dashboard reads it) and could
        # not be added back once removed: no remove action (code review 2026-12-12 P2).
        delete_action = None
        if data.get("market") != "Index":
            menu.addSeparator()
            delete_action = menu.addAction(tr("유니버스에서 제거...", "Remove from Universe..."))

        chosen = menu.exec(event.globalPos())
        if chosen is toggle_action:
            self.toggle_requested.emit(ticker)
        elif chosen is ma_action:
            self.ma_chart_requested.emit(ticker)
        elif chosen is report_action:
            self.ai_report_requested.emit(ticker)
        elif delete_action is not None and chosen is delete_action:
            self.delete_requested.emit(ticker)

    def _on_row_activated(self, index):
        """Double-click opens the MA chart (docs/ui.md 1.8), replacing the
        old per-row 📈 button; on a stock's ATR% cell it opens that
        figure's one-year chart instead (8.177). A cell without the figure
        (an index row, under a year of bars) still opens the MA chart."""
        data = self._row_identity(index.row())
        if data is not None:
            cell = self.item(index.row(), COL_ATR) if index.column() == COL_ATR else None
            if cell is not None and cell.data(Qt.ItemDataRole.UserRole):
                self.atr_chart_requested.emit(data["ticker"])
            else:
                self.ma_chart_requested.emit(data["ticker"])
        # No selection / current cell / focus left behind by the double-click
        # (user direction 2026-11-17). Deferred so the double-click's own
        # release cannot reselect the row. Enter keeps them (keyboard use).
        QTimer.singleShot(0, self._drop_focus)

    def _drop_focus(self):
        """Clear the selection and current cell and hand keyboard focus to the
        parent (the Universe tab, given ClickFocus): with no focus widget the
        window would re-focus the table on reactivation (the MA chart
        closing), and Qt then makes the first row current again."""
        try:
            self.clearSelection()
            self.setCurrentIndex(self.model().index(-1, -1))
            parent = self.parentWidget()
            if parent is None:
                self.clearFocus()
                return
            if parent.focusPolicy() == Qt.FocusPolicy.NoFocus:
                parent.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
            parent.setFocus(Qt.FocusReason.OtherFocusReason)
        except RuntimeError:        # the table is already gone
            return

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            self._copy_selection_tsv()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            row = self.currentRow()
            data = self._row_identity(row) if row >= 0 else None
            if data is not None:
                self.ma_chart_requested.emit(data["ticker"])
                return
        super().keyPressEvent(event)

    def _copy_selection_tsv(self):
        """Ctrl+C: copy the selected rows as tab-separated text, one line
        per row, in on-screen column order (docs/ui.md 1.8)."""
        rows = sorted({idx.row() for idx in self.selectedIndexes()})
        if not rows:
            return
        lines = []
        for row in rows:
            identity = self._row_identity(row) or {}
            cells = [identity.get("name", ""), identity.get("meta", "")]
            for col in range(1, self.columnCount()):
                if self.isColumnHidden(col):
                    continue
                item = self.item(row, col)
                text = item.text() if item else ""
                bar = item.data(Qt.ItemDataRole.UserRole) if item is not None and not text else None
                if isinstance(bar, dict) and "pos_label" in bar:
                    # A bar cell (52W Range, ATR%) has no text: its low / rank / high
                    # (code review fable 2026-12-15 UI 2).
                    text = f"{bar['low']} / {bar['pos_label']} / {bar['high']}"
                cells.append(text)
            lines.append("\t".join(cells))
        QApplication.clipboard().setText("\n".join(lines))

    def _stretch_columns(self):
        """Assigns every visible column's width from COLUMNS: fixed columns
        (weight=None) get their min_width outright; flexible columns share
        the remaining viewport width by weight, floored at their own
        min_width (docs/ui.md 1.5) instead of one flat constant. Once the
        min-width floor of the visible columns exceeds the viewport, widths
        simply stop shrinking below it and a horizontal scrollbar appears
        (ScrollBarAsNeeded) rather than columns being squeezed unreadable.
        Hidden columns (docs/ui.md 2.5 group toggle) are excluded from the
        budget entirely, so hiding a group hands its space to what remains.
        """
        if self.rowCount() == 0:
            return

        # Full viewport width: the old 0.99 factor left a ~1% empty strip at
        # the right edge on every width. The re-entrancy guards (_resizing,
        # _last_col_widths) are what actually stop resize feedback loops.
        vp_w = self.viewport().width()
        if vp_w <= 0:
            return

        fixed_total = 0
        flex_specs = []  # (col, spec) for visible, flexible columns
        for col, spec in enumerate(COLUMNS):
            if self.isColumnHidden(col):
                continue
            if spec.weight is None:
                fixed_total += spec.min_width
            else:
                flex_specs.append((col, spec))

        # A flexible column whose share falls below its min_width is held at the
        # floor and the rest is shared again among the others: flooring alone
        # overran the viewport by what the floors added (6 px at 1400 px once the
        # ATR% Rank column came, docs/ui.md 8.167) and showed a scrollbar while
        # every min_width still fitted.
        floored = set()
        while True:
            free = [(col, spec) for col, spec in flex_specs if col not in floored]
            flex_w = vp_w - fixed_total - sum(spec.min_width for col, spec in flex_specs if col in floored)
            total_weight = sum(spec.weight for _, spec in free) or 1.0
            unit = flex_w / total_weight if free else 0.0
            below = {col for col, spec in free if spec.weight * unit < spec.min_width}
            if not below:
                break
            floored |= below

        new_widths = {}
        for col, spec in enumerate(COLUMNS):
            if spec.weight is None:
                new_widths[col] = spec.min_width
        for col, spec in flex_specs:
            new_widths[col] = spec.min_width if col in floored else max(spec.min_width, int(spec.weight * unit))

        # Rounding residual - absorb into the identity column (index 0),
        # when visible, using exact arithmetic to prevent per-frame pixel
        # drift that causes the viewport to oscillate.
        if not self.isColumnHidden(0):
            used = sum(w for c, w in new_widths.items() if not self.isColumnHidden(c))
            residual = vp_w - used
            new_widths[0] = max(COLUMNS[0].min_width, new_widths[0] + residual)

        # Skip redundant setColumnWidth calls when nothing has changed.
        # Each setColumnWidth() fires an internal geometry update that can
        # re-trigger resizeEvent, so avoiding no-op calls breaks the loop.
        if getattr(self, '_last_col_widths', None) != new_widths:
            self._last_col_widths = new_widths
            for col, w in new_widths.items():
                self.setColumnWidth(col, w)

        self._reposition_frozen()

    def _on_sort_indicator_changed(self, col, order):
        self._sort_col = col
        self._sort_order = order
        if not self._loading:
            if col >= 0:
                self.user_sorted.emit()
            else:
                self.sort_cleared.emit()
        # A live header click reaches here through Qt's own internal
        # sortIndicatorChanged handling, not through load_data()/
        # apply_col_filters(), so the frozen overlay needs its own resync
        # hook for this path. Whether Qt's own reorder has already run by
        # the time this slot fires depends on connection order, which shifts
        # every time load_data() cycles setSortingEnabled() (confirmed by
        # trial: it's fired both before and after depending on how many
        # reloads preceded it) -- not something to rely on. Deferring to the
        # next event-loop tick sidesteps that entirely: by then every slot
        # for this emission, in whatever order, has finished.
        QTimer.singleShot(0, self._sync_frozen_column)

    def sort_state(self) -> tuple[int, int]:
        """The user's column sort as plain values (column, Qt.SortOrder value;
        -1 = the data order), carried over a language switch."""
        return self._sort_col, self._sort_order.value

    def set_sort_state(self, col: int, order: int) -> None:
        """Restore a sort_state(); the next load_data() applies it."""
        self._sort_col = col
        self._sort_order = Qt.SortOrder(order)

    def reset_sort(self):
        """Forget the user's column sort so the next load_data() shows the
        data order again (the Universe tab pins its Trend Score rows that way)."""
        self._sort_col = -1
        self._sort_order = Qt.SortOrder.AscendingOrder

    def load_data(self, data, highlights=None):
        if highlights is None:
            highlights = {}

        self.setUpdatesEnabled(False)  # UI Batch Repaint Optimization
        self._loading = True
        try:
            self.setSortingEnabled(False)
            self.clearContents()
            if self.rowCount() != len(data):
                self.setRowCount(len(data))

            for row, item in enumerate(data):
                self._populate_row(row, item, highlights)

            # MA20 buttons are added externally after load_data via add_ma20_button
            # Reapply whatever sort the user last chose (docs/ui.md 1.8: sort
            # state must survive a data refresh) instead of always resetting
            # to insertion order (Index-KOSPI-KOSDAQ-NASDAQ-S&P500, by market
            # cap) -- that reset is still what happens the first time, since
            # _sort_col starts at -1. setSortingEnabled(True) internally
            # triggers Qt's sortByColumn() using whatever the header's
            # indicator is at that moment, so the indicator must be
            # positioned BEFORE re-enabling sorting, not after.
            self._filter_header.setSortIndicator(self._sort_col, self._sort_order)
            self.setSortingEnabled(True)
            self._stretch_columns()
            self._sync_frozen_column()
        finally:
            self._loading = False
            self.setUpdatesEnabled(True)

    def selected_tickers(self) -> list:
        """The tickers of the selected rows, current row first."""
        rows = sorted({i.row() for i in self.selectedIndexes()})
        cur = self.currentRow()
        if cur in rows:
            rows.remove(cur)
            rows.insert(0, cur)
        out = []
        for row in rows:
            data = self._row_identity(row)
            if data is not None:
                out.append(data["ticker"])
        return out

    def reselect(self, tickers: list) -> None:
        """Select `tickers`' rows again after a reload (the first one current),
        without scrolling (code review fable 2026-12-15 UI 1)."""
        rows = self._ticker_to_row()
        found = [rows[t] for t in tickers if t in rows]
        if not found:
            return
        sel = self.selectionModel()
        sel.clearSelection()
        flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
        for row in found:
            sel.select(self.model().index(row, 0), flags)
        sel.setCurrentIndex(self.model().index(found[0], 0), QItemSelectionModel.SelectionFlag.NoUpdate)

    def _ticker_to_row(self) -> dict:
        """Ticker -> current view row, read fresh off the identity column's
        UserRole payload.

        Built on demand rather than incrementally maintained: with
        setSortingEnabled(True), a header click reorders items via Qt's own
        internal sort machinery, and there is no documented, reliable hook to
        patch an incremental cache in lock-step with that reorder. A fresh
        scan costs one QTableWidgetItem.data() read per row (a few hundred
        for this table) -- negligible next to the cell rebuild it's guarding,
        so it can never go stale.
        """
        mapping = {}
        for row in range(self.rowCount()):
            data = self._row_identity(row)
            if data is not None:
                mapping[data["ticker"]] = row
        return mapping

    def update_row_status(self, ticker: str, status: str):
        """Repaints just the identity cell's badge/marker for one ticker
        (docs/ui.md 1.7), in place of the old add_action_buttons() call that
        used to rebuild the Tg/MA/Del cell widgets after a status toggle."""
        self.update_row_statuses({ticker: status})

    def update_row_statuses(self, statuses: dict):
        """update_row_status() for several tickers ({ticker: status}) with one
        row scan and one overlay sync (Trading History's held tickers mark
        many rows at once: one call per ticker scanned the table each time).
        The cells are looked up as items, not rows: the status write can move
        a row when the table is sorted by the identity column."""
        if not statuses:
            return
        cells = {}
        for row in range(self.rowCount()):
            item = self.item(row, COL_IDENTITY)
            data = self._row_identity(row)
            if data is not None and data["ticker"] in statuses:
                cells[data["ticker"]] = item
        if not cells:
            return
        for ticker, item in cells.items():
            data = dict(item.data(Qt.ItemDataRole.UserRole) or {})
            data["status"] = statuses[ticker]
            item.setData(Qt.ItemDataRole.UserRole, data)
        self.viewport().update()
        self._sync_frozen_column()

    def update_changed_rows(self, data, changed_rows, highlights=None):
        """Incremental counterpart to load_data(): re-renders only the rows
        named in `changed_rows` (indices into `data`), instead of rebuilding
        every row's ~20 columns from scratch.

        Used by the 60s lightweight auto-refresh (UniverseLightweightFetchThread),
        which only ever changes price/changes (and the PER that follows the
        price) for a subset of tickers -- name, market, ticker and market cap
        never change on that path. Rebuilding
        every cell of every row on every tick regardless (as load_data() does)
        means tens of thousands of QTableWidgetItem allocations a minute for a
        few-hundred-row universe, for cells whose displayed value didn't move.

        `changed_rows` indices are positions in `data`, NOT view rows: with
        setSortingEnabled(True), a user sort reorders the displayed rows, so
        data index != screen row (docs/ui.md 1.9). Each changed item is
        therefore looked up by ticker to find where it currently sits on
        screen, instead of writing straight into `data`'s row number.
        """
        if not changed_rows:
            return
        if highlights is None:
            highlights = {}

        row_of_ticker = self._ticker_to_row()

        self.setUpdatesEnabled(False)
        try:
            self.setSortingEnabled(False)
            for data_idx in changed_rows:
                if not (0 <= data_idx < len(data)):
                    continue
                item = data[data_idx]
                view_row = row_of_ticker.get(item.get('ticker'))
                if view_row is None or not (0 <= view_row < self.rowCount()):
                    continue
                self._populate_row(view_row, item, highlights)
            self.setSortingEnabled(True)
            self._sync_frozen_column()
        finally:
            self.setUpdatesEnabled(True)

    def _populate_row(self, row, item, highlights):
        """Renders every cell of one row from the 19-column spec
        (docs/ui.md 2.2). Index/yield/commodity rows share the table with
        equities; change_mode picks the price/change formatting and the
        cap/PER/PBR cells show "-" where the concept does not apply (an equity
        index row has a PER and PBR summed from its market's rows, ui.index_valuation)."""
        mode = item.get('change_mode', 'pct')       # 'pct' | 'bp' (yields) | 'abs' (VIX/WTI levels)
        price_raw, price_text = _price_value_and_text(item, mode)
        changes = item.get('changes', {})

        self._set_identity_cell(row, item, highlights, mode)
        self._set_price_cells(row, price_text, price_raw, changes, mode)
        self._set_cap_cell(row, item)
        self._set_range_cell(row, item, price_raw, changes, mode)
        self._set_per_cells(row, item)
        self._set_pbr_cells(row, item)
        self._set_beta_cell(row, item)
        self._set_atr_cell(row, item, changes)
        self._set_ma_div_cell(row, COL_MA20DIV, changes.get("ma20_div"))
        # COL_MA60DIV: MA60 Div (MA50 Div re-added 2026-09-22, moved to MA60 on 2026-11-18 with the
        # strategy's trend line; price/MA60*100, mirrors the MA20 Div cell). A cached row from before
        # has no "ma60_div" and shows "-" until the refresh recomputes it.
        self._set_ma_div_cell(row, COL_MA60DIV, changes.get("ma60_div"))
        trend_points = self._set_momentum_cells(row, changes, mode)
        self._set_trend_cell(row, trend_points, mode)

    def _set_identity_cell(self, row, item, highlights, mode):
        """col 0: identity (name + "ticker · market" meta + status badge) --
        see IdentityDelegate. Sorts by name (DisplayRole), same as the old
        dedicated Name column did."""
        ticker = item.get('ticker', '')
        status = highlights.get(ticker, "-")
        identity_item = QTableWidgetItem(item.get('name', ticker))
        identity_item.setData(Qt.ItemDataRole.UserRole, {
            "ticker": ticker,
            "name": item.get('name', ticker),
            "market": item.get('market', ''),
            # A pinned 전략 신호 row shows only its short tag ("A0 상위 3") next
            # to the name, so the name keeps the room (user direction
            # 2026-11-16); ticker and market move to the tooltip.
            "meta": item['signal_tag'] if item.get('signal_tag')
                    else f"{ticker} · {_market_label(item.get('market', ''))}",
            "status": status,
            "mode": mode,
            "reversal": _reversal_code(item),
        })
        tip = _reversal_tip(item)
        if tip:
            identity_item.setToolTip(tip)
        if item.get('signal_tag'):
            # The pinned row's ticker, market and figure (RS, 52w-high
            # proximity or weekly score) on the tooltip (2026-11-16).
            tip = f"{ticker} · {_market_label(item.get('market', ''))} · {item['signal_tag']}"
            identity_item.setToolTip(tip + (f" · {item['signal_tip']}" if item.get('signal_tip') else ""))
        self.setItem(row, COL_IDENTITY, identity_item)

    def _set_price_cells(self, row, price_text, price_raw, changes, mode):
        """COL_PRICE and COL_CHG."""
        # COL_PRICE: Price -- NumericItem (see its docstring: setData(EditRole)
        # + setText() alone would silently make this column sort as text).
        price_item = NumericItem(price_text, price_raw)
        price_item.setTextAlignment(_RIGHT)
        price_item.setFont(self._numeric_font)
        self.setItem(row, COL_PRICE, price_item)

        # COL_CHG: Chg -- day-over-day change (data/cache.py's _CHANGE_KEYS has
        # a "1d" entry: against the previous session, the 1W .. 6M columns by calendar, 8.170).
        self._set_change_cell(row, COL_CHG, changes.get("1d"), mode)

    def _set_change_cell(self, row, col, val, mode):
        """One change cell (Chg, 1W~6M); a muted "-" for a change that could
        not be computed (None), which no range filter matches -- 0 is a price
        that did not move (docs/ui.md 8.128)."""
        if val is None:
            cell = _empty_numeric_item()
        else:
            val = float(val)
            cell = NumericItem(_fmt_change(val, mode), val)
            cell.setTextAlignment(_RIGHT)
            if val != 0 or col == COL_CHG:
                cell.setForeground(fg_for(val))
            bg = _change_bg(val, COLUMNS[col].scale, mode) if val != 0 else None
            if bg is not None:
                cell.setBackground(bg)
        cell.setFont(self._numeric_font)
        self.setItem(row, col, cell)

    def _set_cap_cell(self, row, item):
        """COL_CAP: Cap (market_cap is in KRW; 100,000,000 = 100M KRW). Index,
        yield and commodity rows have no market cap, and one the sources gave
        none for (0: an added ETF) shows the same "-", which no range filter
        matches (docs/ui.md 8.129). US rows show their cap in
        dollars ($3,410.0B, user direction 2026-11-18, docs/ui.md 8.31) with the
        KRW figure on the tooltip and sort by it, as a block after the Korean
        rows (_MarketCapItem); the 시총 range filter stays in KRW 억 for all."""
        cap_eok = None
        if not item.get('is_index'):
            try:
                cap = int(item.get('market_cap', 0))
                cap_eok = cap // 100_000_000 if cap > 0 else None
            except (TypeError, ValueError, OverflowError):
                pass
        if cap_eok is None:
            cap_item = _empty_numeric_item()
        else:
            is_usd = item.get('currency', '') == '$' and 'usd_price' in item
            usd = _usd_market_cap(item) if is_usd else 0.0
            if usd > 0:
                cap_item = _MarketCapItem(_fmt_usd_cap(usd), usd, 1, cap_eok)
                cap_item.setToolTip(tr(f"약 {cap_eok:,}억 원 (USD/KRW 환산)", f"about {cap_eok:,} x100M KRW (at USD/KRW)"))
            else:
                cap_item = _MarketCapItem(f"{cap_eok:,}", cap_eok, 0, cap_eok)
            cap_item.setTextAlignment(_RIGHT)
        cap_item.setFont(self._numeric_font)
        self.setItem(row, COL_CAP, cap_item)

    def _set_range_cell(self, row, item, price_raw, changes, mode):
        """COL_RANGE52W: 52W Range bar (docs/ui.md 2.3) -- replaces the old separate
        52W High/High Diff/Low/Low Diff columns. UserRole is left unset
        (RangeBarDelegate paints nothing) when there's no valid range yet."""
        low = float(changes.get("52w_low", 0.0) or 0.0)
        high = float(changes.get("52w_high", 0.0) or 0.0)
        if high > low > 0:
            pos = max(0.0, min(1.0, (price_raw - low) / (high - low)))
            color = PROFIT if pos > 0.8 else LOSS if pos < 0.25 else FLAT
            range_item = NumericItem("", pos)
            range_item.setData(Qt.ItemDataRole.UserRole, {
                "low": _fmt_range_end(low, item, mode), "high": _fmt_range_end(high, item, mode),
                "pos": pos, "pos_label": f"{pos * 100:.0f}%", "color": color,
            })
        else:
            range_item = NumericItem("", -1.0)
        self.setItem(row, COL_RANGE52W, range_item)

    def set_atr_period(self, period: int) -> None:
        """Show the ATR% column for `period` sessions (14 or 20, docs/ui.md 8.181):
        its header now; its cells at the next load_data, which the caller runs."""
        self.atr_period = period
        header = self.horizontalHeaderItem(COL_ATR)
        if header is not None:
            header.setText(f"ATR%({period})")

    def _set_atr_cell(self, row, item, changes):
        """COL_ATR: where the ATR(period) / close of the latest settled session ranks in
        the last year (data.indicators.atr_percentile, docs/ui.md 8.167), drawn as
        the 52W Range bar: the year's lowest and highest ATR% at the ends, the
        marker and the middle label at the rank. A high rank is volatility, not a
        direction, so it is WARN, not PROFIT/LOSS; a low one faint. Sorts and
        filters by the rank; no bar for index rows or without a year of bars.
        `atr_period` picks the figure (8.181): changes[atr_key(period)]."""
        period = self.atr_period
        atr = None if item.get('is_index') else changes.get(atr_key(period))
        if not atr:
            self.setItem(row, COL_ATR, NumericItem("", -1.0))
            return
        rank = max(0.0, min(1.0, float(atr["rank"])))
        color = WARN if rank >= 0.8 else TEXT_FAINT if rank <= 0.2 else TEXT
        cell = NumericItem("", rank)
        cell.setData(Qt.ItemDataRole.UserRole, {
            "low": f"{atr['low']:.1f}%", "high": f"{atr['high']:.1f}%",
            "pos": rank, "pos_label": f"{rank * 100:.0f}%", "color": color,
        })
        n, pct, day = atr.get("n", 0), atr["pct"], atr.get("date", "")
        cell.setToolTip(tr(f"ATR({period}) {pct:.2f}% ({day} 기준) · 최근 {n}거래일 중 {rank * 100:.0f}% 위치\n"
                           f"1년 범위 {atr['low']:.2f}% ~ {atr['high']:.2f}%",
                           f"ATR({period}) {pct:.2f}% (as of {day}) · {rank * 100:.0f}% rank in the last {n} sessions\n"
                           f"Year's range {atr['low']:.2f}% to {atr['high']:.2f}%"))
        self.setItem(row, COL_ATR, cell)

    def _set_per_cells(self, row, item):
        """COL_TPER / COL_FPER: tPER / fPER. tPER's color is a cheap/expensive value
        judgment (docs/ui.md mockup: green <12x, warning-red >60x), a
        different axis from the PROFIT/LOSS up/down convention, so it
        intentionally does not reuse those two colors. A negative PER (a
        loss-making company, shown as is since 2026-11-20) is warning-red too,
        never the "cheap" green. An index row's cells say in a tooltip how many
        of its market's rows the value is summed from (docs/ui.md 8.130)."""
        basis = item.get('per_basis') if item.get('is_index') else None
        for col, key, n_key in ((COL_TPER, 'trailing_per', 'n'), (COL_FPER, 'forward_per', 'fn')):
            val = item.get(key)
            if val is not None:
                cell = NumericItem(f"{val:.1f}", float(val))
                cell.setTextAlignment(_RIGHT)
                cell.setFont(self._numeric_font)
                if col == COL_TPER and not item.get('is_index'):     # the scale is a stock's (8.131)
                    color = WARN if val < 0 or val > 60 else OK if val < 12 else TEXT
                    cell.setForeground(QColor(color))
                year = item.get('eps_forward_annual')
                if col == COL_FPER and year:
                    cell.setToolTip(tr(f"추정 EPS: Naver 연간 재무의 {year} 추정치 (종목 요약에는 없음)",
                                       f"EPS estimate: {year} in Naver's annual table (none on its summary page)"))
                if basis:
                    cell.setToolTip(_index_ratio_tip(basis, basis.get(n_key, 0), per=True, forward=n_key == 'fn'))
            else:
                cell = _empty_numeric_item()
            self.setItem(row, col, cell)

    def _set_pbr_cells(self, row, item):
        """COL_TPBR / COL_FPBR: tPBR / fPBR (2026-11-30). tPBR is colored like
        tPER, a cheap/expensive judgment: green below 1x, warning-red above 5x
        or negative (negative equity). An index row's cells say in a tooltip
        how many of its market's rows the value is summed from."""
        basis = item.get('pbr_basis') if item.get('is_index') else None
        for col, key, n_key in ((COL_TPBR, 'trailing_pbr', 'n'), (COL_FPBR, 'forward_pbr', 'fn')):
            val = item.get(key)
            if val is not None:
                cell = NumericItem(_fmt_pbr(val), float(val))
                cell.setTextAlignment(_RIGHT)
                cell.setFont(self._numeric_font)
                if col == COL_TPBR and not item.get('is_index'):
                    cell.setForeground(QColor(WARN if val < 0 or val > 5 else OK if val < 1 else TEXT))
                if basis:
                    cell.setToolTip(_index_ratio_tip(basis, basis.get(n_key, 0), forward=n_key == 'fn'))
            else:
                cell = _empty_numeric_item()
                us_index = bool(basis) and basis.get("market") in ("NASDAQ 100", "S&P500")
                if col == COL_FPBR and (us_index or item.get("currency") == "$" and not item.get("is_index")):
                    cell.setToolTip(tr("미국 종목은 추정 BPS를 주는 곳이 없어 계산하지 않습니다",
                                       "Not calculated: no source gives a book value estimate for US stocks"))
            self.setItem(row, col, cell)

    def _set_beta_cell(self, row, item):
        """COL_BETA: the stock's beta to its market's index (data.market.attach_betas,
        docs/ui.md 8.166); the tooltip names the index and the sessions. A "-" for
        index rows, a listing too young and a cached row from before the column."""
        val = None if item.get('is_index') else item.get('beta')
        if val is None:
            cell = _empty_numeric_item()
        else:
            cell = NumericItem(f"{val:.2f}", float(val))
            cell.setTextAlignment(_RIGHT)
            cell.setFont(self._numeric_font)
            index = MARKETS.get(item.get('market', ''), item.get('market', ''))
            n = item.get('beta_n') or 0
            cell.setToolTip(tr(f"{index} 지수 대비 베타 · 최근 {n}거래일 일간 수익률",
                               f"Beta to the {index} index · daily returns of the last {n} sessions"))
        self.setItem(row, COL_BETA, cell)

    def _set_ma_div_cell(self, row, col, raw):
        """COL_MA20DIV / COL_MA60DIV: the price/MA*100 divergence ratio,
        heatmapped around 100; a muted "-" when the ratio is missing (0)."""
        div = float(raw or 0.0)
        if div != 0.0:
            diff = div - 100.0
            ma_item = NumericItem(f"{div:.1f}%", div)
            ma_item.setTextAlignment(_RIGHT)
            ma_item.setFont(self._numeric_font)
            ma_item.setForeground(fg_for(diff))
            bg = heatmap_bg(diff, COLUMNS[col].scale)
            if bg is not None:
                ma_item.setBackground(bg)
        else:
            ma_item = _empty_numeric_item()
        self.setItem(row, col, ma_item)

    def _set_momentum_cells(self, row, changes, mode) -> list:
        """momentum: 1W / 2W / 1M / 3M / 6M (calendar, docs/ui.md 8.170). Returns the
        readings in column order for the Trend sparkline, None where missing."""
        trend_points = []
        for col, key in _MOMENTUM_COLS:
            val = changes.get(key)
            trend_points.append(None if val is None else float(val))
            self._set_change_cell(row, col, val, mode)
        return trend_points

    def _set_trend_cell(self, row, trend_points, mode):
        """COL_TREND: Trend -- the price path the five momentum readings
        (_MOMENTUM_COLS) tell of, oldest to now (trend_path, TrendDelegate).
        Sorts by the 6M reading, a row without one below every other; colored
        by the longest reading it has."""
        known = [p for p in trend_points if p is not None]
        last = trend_points[-1] if trend_points else None
        trend_item = NumericItem("", float('-inf') if last is None else last)
        trend_item.setData(Qt.ItemDataRole.UserRole, {
            "points": trend_path(trend_points, mode),
            "color": PROFIT if known and known[-1] >= 0 else LOSS,
        })
        self.setItem(row, COL_TREND, trend_item)

    def row_values(self, row, keys=None) -> dict:
        """One view row as the plain dict ui.universe_views.matches() takes:
        identity fields plus each range-filterable column's stored value
        (None where the cell has no value: "-" cells, no 52W range yet).
        `keys` limits the column values read to those range keys (the ones a
        filter state bounds, _bounded_keys); None reads every column."""
        data = self._row_identity(row) or {}
        values = {}
        cols = _RANGE_FILTER_COLS.items() if keys is None else \
            [(k, _RANGE_FILTER_COLS[k]) for k in keys if k in _RANGE_FILTER_COLS]
        for key, col in cols:
            item = self.item(row, col)
            # _filter_value when a cell sorts on something else (US caps sort in USD, filter in KRW 억).
            v = getattr(item, "_filter_value", getattr(item, "_sort_key", None)) if item is not None else None
            if v is None or v == float('-inf') or (col in (COL_RANGE52W, COL_ATR) and v < 0):
                v = None
            values[key] = v
        values["reversal"] = data.get("reversal")      # no column: carried in the identity payload
        return {
            "market": data.get("market", ""), "status": data.get("status", ""),
            "name": data.get("name", ""), "ticker": data.get("ticker", ""),
            "mode": data.get("mode", "pct"), "values": values,
        }

    def all_row_values(self) -> list:
        return [self.row_values(r) for r in range(self.rowCount())]

    def apply_col_filters(self, text_filter="", status="", market="ALL", ranges=None):
        """Apply the toolbar's market filter, status filter, text search and
        the Filters panel's numeric ranges (docs/ui.md 2.6 / 8.9). Called by
        UniverseTab.filter_table(). `market` is one of "ALL"/"KOSPI"/"KOSDAQ"
        (docs/ui.md 2.1: toolbar buttons, Market is not a column); `status`
        is "" (no filter), "On" (Held) or "Tg" (Target); `ranges` is
        {column key: [lo, hi]} in the units the panel shows. Every row goes
        through ui.universe_views.matches(), the same test the saved views'
        counts use."""
        state = {"market": market, "status": status, "search": text_filter, "ranges": ranges or {}}
        self._filter_header.set_active_filter_cols(
            {_RANGE_FILTER_COLS[k] for k, b in state["ranges"].items()
             if k in _RANGE_FILTER_COLS and b and any(x is not None for x in b)})

        # Only the columns a range bounds are read (matches() looks at no other
        # value; a name search reads none; perf review 2026-12-12).
        keys = _bounded_keys(state["ranges"])
        # Sorting stays on: hiding rows does not reorder them, and the table
        # is already in its sort order (load_data / update_changed_rows /
        # header clicks sort it), so the old off/on toggle only re-sorted
        # every row on each search keystroke (perf review 2026-12-12).
        self.setUpdatesEnabled(False)  # suppress repaints while toggling row visibility
        try:
            for row in range(self.rowCount()):
                hide = not view_matches(self.row_values(row, keys), state)
                if self.isRowHidden(row) != hide:
                    self.setRowHidden(row, hide)
        finally:
            # Hiding rows changes nothing else the overlay mirrors; a content
            # change syncs where it happens (load_data, update_changed_rows,
            # update_row_statuses, the deferred sync after a header click).
            self._sync_frozen_column(hidden_only=True)
            self.setUpdatesEnabled(True)
