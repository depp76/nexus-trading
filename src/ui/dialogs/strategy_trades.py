"""ui/dialogs/strategy_trades.py — the closed trades of one Strategy › Trend
Following run (docs/ui.md 8.13).

`StrategyTradesView` is the list itself -- search box, exit-reason filter, a
sortable table and a summary line -- and is what both the result screen's
매매 내역 tab and `StrategyTradesDialog` (the larger, resizable popup) show, so
the two read the same: market, quantity, the amounts on both sides, net P&L and
costs in KRW next to the dates, prices, return and holding days. Prices and
amounts are KRW (US names converted at the day's USD/KRW, spec 9-25).
Read-only: nothing here changes the run.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QBrush, QColor, QGuiApplication
from PyQt6.QtWidgets import (
    QDialog, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QComboBox, QTableWidget,
    QTableWidgetItem, QHeaderView,
)

from i18n import tr
from ui.colors import fg_for
from ui.common import make_button, setup_table, install_table_keys, make_footer_label, SearchLineEdit
from ui.strategy_widgets import reason_label, fmt_price, trade_summary
from ui.table_items import NumericItem

_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
_CENTER = Qt.AlignmentFlag.AlignCenter

# (header, minimum width) -- the column order of the table, laid out like the
# Trading History grid (2026-11-18, docs/ui.md 8.13): the stock (name, market,
# ticker), then the buy side (date, price, qty, amount), then the sell side
# (date, days held, price, amount, P&L, return), then cost and exit reason.
# `fit_columns` widens a column to its contents; the name and reason columns
# are capped (tooltips carry the full text).
COLUMNS = [
    (tr("종목명", "Name"), 120), (tr("시장", "Market"), 56), (tr("티커", "Ticker"), 60),
    (tr("진입일", "Entry"), 84), (tr("매입가", "Buy Px"), 70), (tr("수량", "Qty"), 50),
    (tr("매입금액", "Buy Amt"), 84),
    (tr("청산일", "Exit"), 84), (tr("보유일", "Days"), 50), (tr("매도가", "Sell Px"), 70),
    (tr("매도금액", "Sell Amt"), 84), (tr("손익(원)", "P&L (KRW)"), 80), (tr("수익률", "Return"), 60),
    (tr("비용(원)", "Cost (KRW)"), 64), (tr("청산 사유", "Exit Reason"), 90),
]
COL_NAME, COL_TICKER, COL_ENTRY, COL_EXIT, COL_PNL, COL_REASON = 0, 2, 3, 7, 11, 14
_MAX_WIDTH = {COL_NAME: 200, COL_REASON: 140}
_PAD = 14                                   # cell padding beyond the text width
ALL_REASONS = tr("전체 사유", "All reasons")
EMPTY_TEXT = tr("이 변형은 기간 중 청산한 매매가 없습니다", "This variant closed no trades in the period")


def _text(text: str, align=_LEFT, tooltip: str = "") -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setTextAlignment(align)
    if tooltip:
        item.setToolTip(tooltip)
    return item


def _num(text: str, key: float, color=None) -> NumericItem:
    item = NumericItem(text, key)
    item.setTextAlignment(_RIGHT)
    if color is not None:
        item.setForeground(QBrush(QColor(color)))
    return item


class StrategyTradesView(QWidget):
    """Search + reason filter + table + summary line for a list of
    backtest.Trade objects. `on_activate(row, col)` runs on a double-click or
    Enter; `extra_widgets` go at the right end of the top line.

    `filters=False` (the result screen's 매매 내역 tab, user direction
    2026-11-16): no search box and no reason filter; the summary takes the
    top line with `extra_widgets` (자세히) at its right end. The popup keeps
    both filters."""

    def __init__(self, parent=None, *, empty_text: str = EMPTY_TEXT, on_activate=None, extra_widgets=(),
                 filters: bool = True):
        super().__init__(parent)
        self._trades: list = []
        self._names: dict = {}
        self._markets: dict = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        # Built either way so the filter code has one path; without filters
        # they are never shown and keep their "everything" value.
        self.search = SearchLineEdit()           # counts the IME syllable being composed
        self.search.setPlaceholderText(tr("종목명 또는 티커 검색", "Search name or ticker"))
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(260)
        self.search.searchTextChanged.connect(self._apply_filter)
        self.reason_combo = QComboBox()
        self.reason_combo.addItem(ALL_REASONS, "")
        self.reason_combo.currentIndexChanged.connect(self._apply_filter)
        self.summary_lbl = make_footer_label("")
        self.has_filters = filters
        if filters:
            bar.addWidget(self.search)
            bar.addWidget(self.reason_combo)
            bar.addStretch()
            for w in extra_widgets:
                bar.addWidget(w)
            root.addLayout(bar)
            # Summary on the line under the filter bar, above the table (docs/ui.md 8.17).
            root.addWidget(self.summary_lbl)
        else:
            self.search.hide()
            self.reason_combo.hide()
            bar.addWidget(self.summary_lbl, 1)
            for w in extra_widgets:
                bar.addWidget(w)
            root.addLayout(bar)

        self.table = setup_table(QTableWidget(0, len(COLUMNS)), empty_text=empty_text)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setHorizontalHeaderLabels([h for h, _ in COLUMNS])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        header.setSortIndicator(COL_EXIT, Qt.SortOrder.DescendingOrder)     # newest exit first
        if on_activate is not None:
            self.table.cellDoubleClicked.connect(on_activate)
        install_table_keys(self.table, on_activate=on_activate)   # Ctrl+C copies the selected rows as TSV
        root.addWidget(self.table, 1)
        self.fit_columns()

    # ------------------------------------------------------------------ data
    def set_trades(self, trades, names: dict | None = None, markets: dict | None = None):
        """Show `trades`; the search text, the reason filter (when that reason
        still occurs) and the sort column carry over."""
        self._trades = list(trades or [])
        self._names = dict(names or {})
        self._markets = dict(markets or {})
        reason = self.reason_combo.currentData() or ""
        self.reason_combo.blockSignals(True)
        try:
            self.reason_combo.clear()
            self.reason_combo.addItem(ALL_REASONS, "")
            for code in sorted({t.reason for t in self._trades}, key=reason_label):
                self.reason_combo.addItem(reason_label(code), code)
            self.reason_combo.setCurrentIndex(max(self.reason_combo.findData(reason), 0))
        finally:
            self.reason_combo.blockSignals(False)
        header = self.table.horizontalHeader()
        col, order = header.sortIndicatorSection(), header.sortIndicatorOrder()
        self.table.setSortingEnabled(False)
        self._fill()
        self.table.setSortingEnabled(True)
        self.table.sortItems(col, order)
        self.fit_columns()
        self._apply_filter()

    def trades(self) -> list:
        return list(self._trades)

    def _fill(self):
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(self._trades))
            for i, t in enumerate(self._trades):
                cost = t.cost.total
                buy_amt = t.entry_price * t.qty
                sell_amt = t.exit_price * t.qty
                name = self._names.get(t.ticker, "")
                cells = [                                   # in COLUMNS order
                    _text(name, tooltip=name),
                    _text(self._markets.get(t.ticker, ""), _CENTER),
                    _text(t.ticker),
                    _num(f"{t.entry_date:%Y-%m-%d}", t.entry_date.toordinal()),
                    _num(fmt_price(t.entry_price), t.entry_price),
                    _num(f"{t.qty:,}", t.qty),
                    _num(f"{buy_amt:,.0f}", buy_amt),
                    _num(f"{t.exit_date:%Y-%m-%d}", t.exit_date.toordinal()),
                    _num(str(t.holding_days), t.holding_days),
                    _num(fmt_price(t.exit_price), t.exit_price),
                    _num(f"{sell_amt:,.0f}", sell_amt),
                    _num(f"{t.pnl:+,.0f}", t.pnl, fg_for(t.pnl)),
                    _num(f"{t.ret_pct:+.1f}%", t.ret_pct, fg_for(t.ret_pct)),
                    _num(f"{cost:,.0f}", cost),
                    _text(reason_label(t.reason), tooltip=t.reason),
                ]
                cells[COL_ENTRY].setTextAlignment(_CENTER)
                cells[COL_EXIT].setTextAlignment(_CENTER)
                cells[COL_REASON].setData(Qt.ItemDataRole.UserRole, t.reason)
                # The trade's index in self._trades, so a (re-sorted) row finds
                # its Trade in O(1) (code review 2026-12-12 P2: the text-key
                # search made the filter O(n^2)).
                cells[COL_TICKER].setData(Qt.ItemDataRole.UserRole, i)
                for c, item in enumerate(cells):
                    self.table.setItem(i, c, item)
        finally:
            self.table.setUpdatesEnabled(True)

    # ---------------------------------------------------------------- widths
    def fit_columns(self):
        """Each column as wide as its header and its widest cell (at least the
        COLUMNS minimum; the name / reason columns capped)."""
        header = self.table.horizontalHeader()
        for c, (_, w_min) in enumerate(COLUMNS):
            w = max(w_min, header.sectionSizeHint(c),
                    self.table.sizeHintForColumn(c) + _PAD if self.table.rowCount() else 0)
            self.table.setColumnWidth(c, min(w, _MAX_WIDTH.get(c, w)))

    def columns_width(self) -> int:
        """The width the table needs to show every column without a horizontal
        scroll bar (the vertical bar's room included)."""
        t = self.table
        cols = sum(t.columnWidth(c) for c in range(t.columnCount()))
        vbar = t.verticalScrollBar().sizeHint().width()
        return cols + vbar + 2 * t.frameWidth()

    # ---------------------------------------------------------------- filter
    def _row_trade(self, row: int):
        """The Trade a (possibly re-sorted) table row shows."""
        item = self.table.item(row, COL_TICKER)
        i = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return self._trades[i] if isinstance(i, int) and 0 <= i < len(self._trades) else None

    def _apply_filter(self, *_):
        text = self.search.search_text().strip().lower()
        reason = self.reason_combo.currentData() or ""
        shown = []
        for row in range(self.table.rowCount()):
            ticker = self.table.item(row, COL_TICKER).text()
            name = self.table.item(row, COL_NAME).text()
            ok = (not text or text in ticker.lower() or text in name.lower()) and (
                not reason or self.table.item(row, COL_REASON).data(Qt.ItemDataRole.UserRole) == reason)
            self.table.setRowHidden(row, not ok)
            if ok:
                shown.append(self._row_trade(row))
        if not self._trades:
            self.summary_lbl.setText("")
            return
        line = trade_summary([t for t in shown if t is not None])
        if len(shown) != len(self._trades):
            line = tr(f"필터 {len(shown)}/{len(self._trades)}건 · ", f"Filtered {len(shown)}/{len(self._trades)} · ") + line
        self.summary_lbl.setText(line)

    def visible_rows(self) -> list[int]:
        return [r for r in range(self.table.rowCount()) if not self.table.isRowHidden(r)]

    def select_trade(self, ticker: str, exit_date=None) -> bool:
        """Select (and scroll to) the row of `ticker`'s trade closed on `exit_date` (any of its trades without one)."""
        for row in self.visible_rows():
            if self.table.item(row, COL_TICKER).text() != ticker:
                continue
            if exit_date is not None and self.table.item(row, COL_EXIT).text() != f"{exit_date:%Y-%m-%d}":
                continue
            self.table.selectRow(row)
            self.table.scrollToItem(self.table.item(row, 0))
            return True
        return False


class StrategyTradesDialog(QDialog):
    """The same list as the 매매 내역 tab in a larger window, opened wide
    enough for every column (no horizontal scroll bar) when the screen allows.
    `trades`: backtest.Trade objects; `names` / `markets`: ticker -> company
    name / market (blank when unknown)."""

    def __init__(self, title: str, trades: list, names: dict | None = None, markets: dict | None = None,
                 select_ticker: str | None = None, select_exit=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr(f"매매 내역 — {title}", f"Trades — {title}"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMaximizeButtonHint)

        root = QVBoxLayout(self)
        self.view = StrategyTradesView(self)
        root.addWidget(self.view, 1)
        note = QLabel(tr("가격·금액은 원화(미국 종목은 그날 USD/KRW로 환산). 손익은 비용 차감 후, "
                         "비용 = 매입분 몫 + 매도 비용. 머리글 클릭으로 정렬, Ctrl+C로 복사.",
                         "Prices and amounts in KRW (US names at that day's USD/KRW). P&L is net of costs; "
                         "cost = entry share + exit cost. Click a header to sort, Ctrl+C to copy."))
        note.setObjectName("faint")
        note.setWordWrap(True)
        root.addWidget(note)
        btns = QHBoxLayout()
        btns.addStretch()
        btns.addWidget(make_button(tr("닫기", "Close"), on_click=self.accept))
        root.addLayout(btns)

        # the view's parts under the names callers (and the tests) use
        self.table, self.search, self.reason_combo = self.view.table, self.view.search, self.view.reason_combo
        self.summary_lbl = self.view.summary_lbl
        self.visible_rows, self.select_trade, self._row_trade = (
            self.view.visible_rows, self.view.select_trade, self.view._row_trade)

        self.view.set_trades(trades, names, markets)
        self._fit_to_columns()
        if select_ticker:
            self.select_trade(select_ticker, select_exit)

    def wanted_width(self) -> int:
        m = self.layout().contentsMargins()
        return self.view.columns_width() + m.left() + m.right()

    def _fit_to_columns(self):
        """Open wide enough for every column, within the screen's free area."""
        screen = (self.parentWidget().screen() if self.parentWidget() is not None else None) \
            or QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else None
        w, h = self.wanted_width(), 720
        if avail is not None:
            w, h = min(w, avail.width() - 40), min(h, avail.height() - 60)
        self.resize(w, h)
