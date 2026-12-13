"""ui/history_tab.py — TradingHistoryTab (Phase 4 split)

Split out from: main.py (2026-08-29 feat/3-1-modularize, Phase 4)
Contains:
  TradingHistoryTab

The stock account's tab since 2026-12-04 (user direction, docs/ui.md 8.66):
its KPIs are the stock account only (주식 계좌 = 평가액 + 예수금, 예수금,
매입 원가, 평가액, 평가 손익); 총자산, 원금, 출금, the CMA and the ledger
moved to Total Asset, which also runs the cash check after a KIS 조회
(cash_check_requested).
"""
from i18n import tr
import logging
import math
import sqlite3
import time
import datetime as _dt

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout,
    QTableWidget, QHeaderView, QPushButton, QMessageBox, QDialog, QMenu,
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QSettings, QTimer

import trade_db
from data_fetcher import is_kr_code

from threads.account_threads import KisAccountThread, PositionPriceFetchThread
from threads.realtime import RealtimePriceThread
from ui.table_headers import GroupedHeaderView
from ui.dialogs import (
    TradeEntryDialog,
    StockTradeHistoryDialog,
    KisSyncDialog,
)
from portfolio.cash_flow_calc import KIS_START
from portfolio.kis_sync import plan_kis_import
from portfolio.split_calc import kis_split_corrections, recorded, set_split

logger = logging.getLogger(__name__)


from ui.common import (
    ThreadOwnerMixin,
    BTN_H, FooterBar, make_button, setup_table, TAB_MARGINS, TAB_SPACING,
    KPI_AMOUNT, KPI_PCT, KPI_SIGNED, KpiStrip, install_table_keys, clear_selection_on_outside_click,
    fix_toolbar_widths, register_toolbar_labels, retire_thread,
)
from ui.colors import PROFIT, LOSS
from portfolio.history_calc import compute_pl_fields, build_monthly_rows, opportunity_pct, summarize_positions
from ui.history_table import fill_table_rows, SectionTable, SECTIONS, COLUMNS
from ui.delegates import TradeStateDelegate


# ── Dashboard card styling / widget factories for TradingHistoryTab._build_ui ──
# docs/ui.md Phase 0 (section 6.2): inputs/combos/cards/the position-summary
# table used to carry their own hardcoded QSS here, fighting whatever the
# global stylesheet said. They now inherit ui/theme.py's QLineEdit/QComboBox/
# QFrame#DashboardCard/QTableWidget rules instead -- nothing left to set here.
_BTN_H = BTN_H   # inputs on the toolbar line up with the buttons


# What the price fetch writes on a record and the trades table does not hold.
_QUOTE_FIELDS = ("curr_price", "wk1", "wk2", "mth1")


def _is_quote(price) -> bool:
    """A usable real-time price: a finite number above 0 (0 / None / NaN is no quote)."""
    try:
        return math.isfinite(price) and price > 0
    except TypeError:
        return False


def _fmt_amount_text(text: str) -> str:
    """A saved amount with thousands commas ("1234" -> "1,234"); as it is when
    it does not read as a number."""
    try:
        return f"{int(float(text.replace(',', ''))):,}"
    except ValueError:
        return text


def _toolbar_hbox() -> QHBoxLayout:
    """One line of the controls row: 8px spacing, no margins."""
    row = QHBoxLayout()
    row.setSpacing(8)
    row.setContentsMargins(0, 0, 0, 0)
    return row


# Message boxes are titled with the tab name (docs/ui.md 8.5).
_TITLE = "Trading History"
# KIS 조회 with nothing imported yet: how far back to ask for executions (the recent TR covers ~3 months).
_KIS_FIRST_LOOKBACK_DAYS = 89
# Unattended KIS sync (user direction 2026-11-24, docs/ui.md 8.28): at most this
# often, on the global auto-update tick, executions are imported without the preview.
_KIS_AUTO_INTERVAL_S = 30 * 60
# A failed KIS 조회 at app start is tried again this much later, at most
# _KIS_START_RETRIES times (user direction 2026-12-03: KIS answers 500 now and
# then right after the start); after that the 30-minute cycle above takes over.
_KIS_START_RETRY_MS = 60_000
_KIS_START_RETRIES = 5
# Toolbar cycle buttons (user direction 2026-11-16, like the Universe
# 종목(전체) button): (value, label) in click order, the first is the default
# and shows unchecked. The values stay what the filter code compares.
# The 기간 (buy-date period) button and 종목별 요약 went on 2026-12-03 (user
# direction, docs/ui.md 8.46): Total Assets' 종목별 sub-tab covers P/L by stock.
# "buy" (was "status": closed then open, until 2026-12-02): every row by buy
# order, newest first, whether held or closed (user direction 2026-12-02).
# "매수월별" (was "월별" until 2026-12-03, docs/ui.md 8.51): the month rows group
# trades by the month they were bought, not the month the P/L happened --
# Total Assets' 손익 분해 is that one.
_GROUP_STATES = (("buy", tr("보기(매수순)", "View (By buy)")), ("month", tr("보기(매수월별)", "View (Buy month)")))
# Short labels (2026-11-16): "시세(30일 숨김)" (110px) set the toolbar width
# shared by all three tabs and pushed the Universe toolbar past 1440px; the
# tooltip spells the 30-day rule out.
_STALE_STATES = ((True, tr("시세(30일)", "Prices (30d)")), (False, tr("시세(전체)", "Prices (All)")))
_GROUP_GAP = 12      # between toolbar groups (docs/ui.md 8.17: 12~16px)


def _stock_key(rec) -> tuple:
    """Which stock a trade row is, for "종목 거래 이력": its ticker
    (case-insensitive), or its company name when it has no ticker."""
    ticker = str(rec.get("ticker") or "").strip().upper()
    return ("ticker", ticker) if ticker else ("company", rec.get("company", ""))


def _buy_order_key(row) -> tuple:
    """Sort key of a (kind, rec) table row: buy date, then the DB id (entry order)."""
    rec = row[1]
    rid = rec.get("id")
    return (rec.get("buy_date", ""), rid if isinstance(rid, int) else 0)


class TradingHistoryTab(ThreadOwnerMixin, QWidget):
    """Trading History tab - load from Excel and display closed/open positions."""
    # A KIS 조회 finished (docs/ui.md 8.43, 8.66): (the KisAccountThread result
    # with both balances, or None to read them again; the KR tickers whose
    # dividends to look for; unattended). Total Asset runs the cash check.
    cash_check_requested = pyqtSignal(object, list, bool)
    # 60 s price refresh result -> MainWindow's header refresh status (docs/ui.md 8.8)
    price_refresh_failed = pyqtSignal(str)
    price_refresh_ok = pyqtSignal()
    status_message = pyqtSignal(str)  # short-lived result text for the shown tab's footer row (docs/ui.md 8.47)
    progress_message = pyqtSignal(str)  # price-fetch progress for the header line; "" clears (8.56)
    # The tickers of the open positions, sorted, sent when that set changes:
    # Trading Universe marks them 보유 (docs/ui.md 8.48).
    held_tickers_changed = pyqtSignal(list)
    # A held stock's row double-clicked (docs/ui.md 8.138): ticker, name, market.
    # The Universe opens its MA chart.
    ma_chart_requested = pyqtSignal(str, str, str)
    trades_changed = pyqtSignal()      # a KIS import saved trades: Total Asset recomputes

    # Column headers/widths/section grouping all come from history_table.COLUMNS
    # now (docs/ui.md issue #9: this list, SECTIONS and _fit_columns's own
    # `mins` list used to be three places kept in sync by hand -- the Excel
    # header mapping this list used to mirror belongs in the importer only,
    # per that same issue's fix). Column order: Trading(3) | Buy(4) | Sell(7)
    # | Position(4) | Past(3).
    _COLS = [c.label for c in COLUMNS]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._closed_data  = []
        self._open_data    = []
        self._held_sent: list | None = None   # last held_tickers_changed payload
        self._current_path = ""
        self._price_thread: QThread | None = None
        # The running price fetch: its id and, per input index, the record it
        # was asked for with that record's company/ticker at the time
        # (review_codex.md C10; see _on_prices_ready).
        self._price_req_id = 0
        self._price_req: list = []
        # Split factors of the open lots (docs/ui.md 8.58, portfolio/split_calc.py):
        # orig_key -> factor the KIS balance settled (trade_db.trade_splits,
        # read at every load) and the price test's answers, kept across
        # reloads so a reload does not show recorded shares until prices return.
        self._kis_splits: dict = {}
        self._price_splits: dict = {}
        # orig_key -> a closed lot's split factor on its sell day (the price
        # test's, docs/ui.md 8.143), kept across reloads like _price_splits.
        self._sell_splits: dict = {}
        self._deposit_thread = None
        self._kis_dialog = None          # the last KIS 조회 preview (tests drive it)
        self._kis_preview_open = False   # a manual preview is waiting: the auto sync stays out
        self._kis_auto_last = None       # time.monotonic() of the last unattended sync start
        self._kis_startup = False        # the running KIS 조회 is the one at app start (no modal on failure)
        self._kis_start_retries = 0      # retries of a failed start-up KIS 조회 so far
        self._kis_retry_timer = QTimer(self)
        self._kis_retry_timer.setSingleShot(True)
        self._kis_retry_timer.setInterval(_KIS_START_RETRY_MS)
        self._kis_retry_timer.timeout.connect(self._retry_startup_kis_sync)
        self._row_data: list = []   # (kind, rec) per visible table row
        self._settings = QSettings("PortfolioManagement", "PortfolioManagement")
        self._settings_save_timer = QTimer(self)
        self._settings_save_timer.setSingleShot(True)
        self._settings_save_timer.setInterval(400)
        self._settings_save_timer.timeout.connect(self._flush_settings)
        self._build_ui()
        self._load_settings()

        # Real-time price refresh is driven solely by MainWindow's global 60s
        # auto-update timer (UniverseTab.auto_lightweight_tick ->
        # _start_realtime_price_update), so the "Auto Update" checkbox really
        # does stop KIS/Yahoo polling. This tab used to run its own unconditional
        # QTimer on top of that (roadmap 6-1b).
        self._rt_price_thread = None

    _SETTINGS_KEYS = ("principal", "deposit", "withdrawal", "cma", "cma_principal")
    # QSettings scope the app shipped with before roadmap 6-2f; read once so the
    # user does not lose the saved principal/deposit/withdrawal on upgrade.
    _LEGACY_SETTINGS_SCOPE = ("MyCompany", "PortfolioManager")

    def _migrate_legacy_settings(self):
        if any(self._settings.value(f"trading_history/{k}", "") for k in self._SETTINGS_KEYS):
            return
        legacy = QSettings(*self._LEGACY_SETTINGS_SCOPE)
        migrated = False
        for k in self._SETTINGS_KEYS:
            v = legacy.value(f"trading_history/{k}", "")
            if v:
                self._settings.setValue(f"trading_history/{k}", v)
                migrated = True
        if migrated:
            logger.info("Migrated Trading History settings from legacy QSettings scope")

    def _load_settings(self):
        self._migrate_legacy_settings()
        for key, edit in self._money_edits().items():
            value = self._settings.value(f"trading_history/{key}", "")
            if value and value != "-":
                edit.setText(_fmt_amount_text(str(value)))

    def _money_edits(self) -> dict:
        """QSettings key -> its field: 예수금 only since 2026-12-04 (the other
        keys of _SETTINGS_KEYS stay in QSettings, unread; docs/ui.md 8.66)."""
        return {"deposit": self._deposit_lbl}

    # ---UI construction ---
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(TAB_SPACING)
        root.setContentsMargins(*TAB_MARGINS)

        # docs/ui.md 8.4: toolbar -> KPI strip -> table -> footer. Here the
        # six stock-account figures sit inside the toolbar row, between the
        # view buttons and KIS 조회 / 거래 추가 (user direction 2026-12-04,
        # docs/ui.md 8.67): a row of their own under the buttons wasted the space.
        root.addLayout(self._build_controls_row())
        root.addWidget(self._build_history_table(), 1)   # stretch=1: fills the rest
        # Footer row: the short-lived result messages (docs/ui.md 8.47); it
        # takes no height while empty. Price-fetch progress ("loading current
        # prices", "waiting for Yahoo") goes to the header line instead (8.56).
        self._footer = FooterBar(hide_when_empty=True)
        root.addWidget(self._footer)

    def show_status_message(self, text: str) -> None:
        self._footer.show_message(text)

    def _build_kpi_strip(self) -> KpiStrip:
        """The stock account's KPI strip (docs/ui.md 8.66, 8.73): plain figures
        drawn by KpiStrip.set_value, as on Total Asset; 예수금 is what KIS 조회
        read, a label like the rest (an input field styled as text until 8.73)."""
        card = KpiStrip()
        self._kpi = card
        self._kpi_labels = card.cells  # key -> (value QLabel, sub QLabel)
        # 주식 계좌 (평가액 + 예수금) | 예수금 | 매입 원가 · 평가액 · 주식 손익 (8.66, 8.73:
        # named as on Total Asset, its % on the tooltip). 총자산, 원금, 총 손익,
        # the CMA and 출금 are Total Asset's.
        card.add("stock_account", tr("주식 계좌", "Stock Account"), sample=KPI_AMOUNT)
        card.add("deposit", tr("예수금", "Deposit"), sample=KPI_AMOUNT)
        self._deposit_lbl = card.cells["deposit"][0]
        self._deposit_lbl.setToolTip(tr("주식 계좌 예수금 (KIS 조회가 채웁니다)", "Stock account cash (filled by KIS Sync)"))
        card.add_divider()
        card.add("cost_basis", tr("매입 원가", "Cost Basis"), sample=KPI_AMOUNT)
        card.add("eval_total", tr("평가액", "Valuation"), sample=KPI_AMOUNT)
        card.add("pos_pl", tr("주식 손익", "Stock P/L"), sample=KPI_SIGNED)
        # Its rate in a cell of its own again (user direction 2026-12-04, docs/ui.md 8.74).
        card.add("pos_pl_pct", tr("주식 손익률", "Stock P/L %"), sample=KPI_PCT)
        # Figures only (user direction 2026-11-16): no line under any value.
        for _val, sub_lbl in self._kpi_labels.values():
            sub_lbl.hide()
        return card

    def _build_controls_row(self) -> QHBoxLayout:
        """The tab's one toolbar row (docs/ui.md 8.17, 8.67, 8.68): the KPI
        strip on the left, then the stock filter chip (only while Total
        Asset's 종목별 has narrowed the table), the two cycle buttons for
        grouping / the 30-day rule | KIS Sync and Add Trade (the primary)
        last. Every button has one width, so a cycle never resizes it. No
        search box since 2026-12-04 (user direction, 8.68)."""
        row = _toolbar_hbox()
        # The strip keeps its own width and the space left over goes between it
        # and the buttons (user direction 2026-12-04, docs/ui.md 8.72): stretched
        # over the row its six cells sat too far apart.
        row.addWidget(self._build_kpi_strip(), 0, Qt.AlignmentFlag.AlignTop)
        row.addStretch(1)
        row.addSpacing(_GROUP_GAP)
        # The stock filter (was the search box, 2026-11-16 ~ 2026-12-04): set
        # by show_stock_trades; the chip shows the code and clears it (8.68).
        self._stock_filter = ""
        self._stock_filter_exact = False     # show_stock_trades: the ticker itself, not a part of it
        self._filter_chip = make_button("", on_click=self.clear_stock_filter, tooltip=tr(
            "이 종목의 거래만 표시 중 -- 누르면 전체", "Showing this stock's trades only -- click for all"))
        self._filter_chip.hide()
        # Buttons at the top of the row, not centred on the taller KPI strip
        # (user direction 2026-12-04, docs/ui.md 8.69): they sit where every
        # other tab's toolbar buttons sit, so a tab switch does not move them.
        top = Qt.AlignmentFlag.AlignTop
        row.addWidget(self._filter_chip, 0, top)

        self._sort_by_date = False
        self._hide_stale_closed = True
        self._group_btn = self._cycle_button(
            _GROUP_STATES, tr("매수순: 보유·매도 완료 구분 없이 최근 매수가 위 / 매수월별: 매수순 + 매수한 달의 요약 행 "
                              "(손익이 생긴 달은 Total Asset의 손익 분해)",
                              "By buy: newest buys first, held or closed / By buy month: the same with a summary row "
                              "per month bought (P/L by the month it happened is Total Asset's P/L Breakdown)"),
            lambda: self._on_grouping_changed("buy" if self._sort_by_date else "month"))
        # docs/ui.md 3.5: the 30-day rule used to be hardcoded with no UI
        # trace of it, so a blank current-price cell had no explanation.
        self._stale_btn = self._cycle_button(
            _STALE_STATES, tr("시세(30일): 매도 후 30일이 지난 거래의 현재가 숨김 / 시세(전체): 모두 표시",
                              "Prices (30d): hide the current price of trades closed more than 30 days ago / Prices (All): show all"),
            lambda: self._on_stale_toggle_changed(not self._hide_stale_closed))
        for btn in (self._group_btn, self._stale_btn):
            row.addWidget(btn, 0, top)
        row.addSpacing(_GROUP_GAP)

        # KIS 조회 (was 예수금 조회; 2026-11-18, docs/ui.md 8.28): deposit + executed orders in one go.
        self._fetch_dep_btn = make_button(
            tr("KIS 조회", "KIS Sync"), on_click=self._fetch_kis_account,
            tooltip=tr("KIS 계좌의 예수금·CMA 잔고와 새 체결 내역을 가져와 확인 후 반영합니다",
                       "Fetch the KIS deposit, the CMA balance and new executions; applied after a review"))
        # No 다시 읽기 (Reload) button since 2026-11-18 (user decision, docs/ui.md 8.27): every
        # Trading Universe refresh runs _reload_current (MainWindow wires refresh_started),
        # this tab refreshes itself after its own edits, and portfolio.db is not edited
        # from outside the app.
        # Add Trade is the tab's one primary (docs/ui.md 8.1), last.
        self._add_trade_btn = make_button(tr("거래 추가", "Add Trade"), "primary", self._show_add_trade_dialog)
        # The rows a KIS cash check leaves for later wait on Total Asset's 입출금 button (8.66).
        row.addWidget(self._fetch_dep_btn, 0, top)
        row.addSpacing(_GROUP_GAP)
        row.addWidget(self._add_trade_btn, 0, top)
        self._unify_button_widths()
        self._sync_cycle_buttons()
        return row

    @staticmethod
    def _cycle_button(states, tooltip: str, on_click) -> QPushButton:
        btn = make_button(states[0][1], tooltip=tooltip, checkable=True)
        btn._cycle_labels = [label for _, label in states]
        btn.clicked.connect(lambda _checked: on_click())
        return btn

    def _unify_button_widths(self) -> None:
        """The one toolbar width shared with Universe and Total Assets
        (ui.common.toolbar_button_width; this tab's labels, every cycle label
        included, are registered at the bottom of this module)."""
        fix_toolbar_widths([self._group_btn, self._stale_btn,
                            self._fetch_dep_btn, self._add_trade_btn])

    def _sync_cycle_buttons(self) -> None:
        """Label and checked state of the two cycle buttons from the current
        filter state; checked = not the default, so a narrowed table shows."""
        for btn, states, value in ((self._group_btn, _GROUP_STATES, "month" if self._sort_by_date else "buy"),
                                   (self._stale_btn, _STALE_STATES, self._hide_stale_closed)):
            label = next((lbl for v, lbl in states if v == value), states[0][1])
            btn.setText(label)
            btn.setChecked(value != states[0][0])

    # ---Language switch (docs/ui.md 8.20): MainWindow rebuilds every tab in
    # the new language and carries this state over. Plain values only (the
    # ui classes themselves are re-imported).
    def export_state(self) -> dict:
        # The rebuilt tab reads principal/deposit/withdrawal from QSettings, so
        # an edit still inside the 400 ms debounce is written first (review_agy H17).
        self.flush_pending_settings()
        return {"by_month": self._sort_by_date,
                "hide_stale": self._hide_stale_closed, "search": self._stock_filter,
                "exact": self._stock_filter_exact,
                # The unattended KIS sync's spacing: without it the new window
                # queried KIS on its first tick (code review 2026-12-09).
                "kis_auto_last": self._kis_auto_last,
                # A failed start-up KIS 조회's retries (code review 2026-12-12 P2):
                # a retry waiting on its timer, or the start-up query itself
                # still running (the switch stops it), was dropped.
                "kis_start_retries": self._kis_start_retries,
                "kis_retry_pending": self._kis_retry_timer.isActive() or (
                    self._kis_startup and self._deposit_thread is not None and self._deposit_thread.isRunning())}

    def show_stock_trades(self, ticker: str) -> None:
        """Total Asset's 종목별 row asked for its trades (docs/ui.md 8.52): every
        buy and sell of `ticker`, held or closed; the filter chip brings the
        full list back (8.68). The ticker is matched whole, not as a part of
        a name or code (code review 2026-12-09: "ON" listed other stocks)."""
        self.set_stock_filter(ticker, exact=True)
        self.status_message.emit(tr(f"{ticker}의 거래만 표시 중 (필터 버튼을 누르면 전체)",
                                    f"Showing {ticker}'s trades only (click the filter button for all)"))

    def set_stock_filter(self, text: str, exact: bool = False) -> None:
        """Show only the trades whose company name or code contains `text`
        (case-insensitive), or with `exact` only those whose code is `text`
        (case-insensitive); "" shows every trade. The chip shows while set."""
        self._stock_filter = (text or "").strip()
        self._stock_filter_exact = exact
        self._filter_chip.setText(f"{self._stock_filter} ✕")
        self._filter_chip.setVisible(bool(self._stock_filter))
        self._apply_filter()

    def clear_stock_filter(self, _checked: bool = False) -> None:
        self.set_stock_filter("")

    def import_state(self, state: dict) -> None:
        self._stock_filter = state.get("search", "")
        self._stock_filter_exact = state.get("exact", False)
        if state.get("kis_auto_last") is not None:
            self._kis_auto_last = state["kis_auto_last"]
        self._kis_start_retries = state.get("kis_start_retries", self._kis_start_retries)
        if state.get("kis_retry_pending"):
            self._kis_retry_timer.start()
        self._filter_chip.setText(f"{self._stock_filter} ✕")
        self._filter_chip.setVisible(bool(self._stock_filter))
        self._hide_stale_closed = state["hide_stale"]
        self._on_grouping_changed("month" if state["by_month"] else "buy")

    def _on_grouping_changed(self, key: str):
        self._sort_by_date = key == "month"
        self._sync_cycle_buttons()
        self._apply_filter()

    def _on_stale_toggle_changed(self, hide: bool):
        self._hide_stale_closed = hide
        self._sync_cycle_buttons()
        self._apply_filter()

    def _build_history_table(self) -> QTableWidget:
        """The unified closed/open/monthly trade grid with the two-row grouped header."""
        tbl = self._table = SectionTable(SECTIONS)
        tbl.setColumnCount(len(self._COLS))
        # Zebra off: fill_table_rows paints its own stripes per item.
        setup_table(tbl, zebra=False, empty_text=tr("거래가 없습니다 -- 거래 추가로 기록하세요", "No trades yet -- Add Trade records one"))
        # Without this Qt opened its own cell editor on a double-click; what was
        # typed was never saved but stayed on screen (docs/ui.md 8.138).
        tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tbl.setSortingEnabled(False)
        tbl.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # Vertical bar always shown: with AsNeeded it came and went as the
        # toolbar filters changed the row count, the viewport width changed
        # by the bar's width and _fit_columns resized Company (2026-11-15).
        tbl.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)

        grouped_hdr = GroupedHeaderView(SECTIONS, self._COLS, tbl)
        grouped_hdr.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        grouped_hdr.setMinimumSectionSize(40)
        tbl.setHorizontalHeader(grouped_hdr)
        tbl.setItemDelegateForColumn(0, TradeStateDelegate(tbl))
        # Ctrl+C copies the selected trades, Enter acts like a double-click
        # (docs/ui.md 1.8 / 8.6; read-only since 8.54); month summary rows are not trades.
        install_table_keys(tbl, on_activate=self._on_cell_double_clicked, skip_row=self._is_summary_row)
        # Clicking or tabbing elsewhere drops the row highlight (it used to stay
        # on the last clicked trade until another row was clicked).
        clear_selection_on_outside_click(tbl, focus_root=self)
        tbl.cellDoubleClicked.connect(self._on_cell_double_clicked)
        # Right-click menu: the stock's trade history. Trades are never deleted
        # (user decision 2026-12-03, docs/ui.md 8.54: the menu's 거래 삭제 and the
        # Delete key were removed).
        tbl.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        tbl.customContextMenuRequested.connect(self._on_table_context_menu)
        return tbl

    def _is_summary_row(self, row: int) -> bool:
        return row < len(self._row_data) and self._row_data[row][0] == "monthly"

    def _selected_trade_records(self) -> list:
        """(kind, rec) for every selected row that is a real trade (month
        group-header rows are skipped)."""
        rows = sorted({idx.row() for idx in self._table.selectedIndexes()})
        return [self._row_data[r] for r in rows if r < len(self._row_data) and self._row_data[r][0] != "monthly"]

    def _on_table_context_menu(self, pos):
        targets = self._selected_trade_records()
        if not targets:
            return
        menu = QMenu(self._table)
        # The stock's trade history (2026-11-16): it used to open only from
        # the removed holdings combo (open rows) and Search button (closed rows).
        history_action = menu.addAction(tr("종목 거래 이력", "Stock Trade History"))
        history_action.setEnabled(len({_stock_key(rec) for _, rec in targets}) == 1)
        chosen = menu.exec(self._table.viewport().mapToGlobal(pos))
        if chosen is history_action:
            kind, rec = targets[0]
            self._show_stock_history(rec.get("company", ""), is_open=(kind == "open"),
                                     ticker=str(rec.get("ticker") or ""))

    def _fit_columns(self):
        """Set column widths to fill the viewport without horizontal scrolling
        -- min-widths come from history_table.COLUMNS (docs/ui.md issue #9)
        instead of a `mins` list hand-aligned to _COLS by comment. Only
        Company (col 0) flexes to fill the remaining space; every other
        column is a genuinely fixed-content width."""
        tbl = self._table
        viewport_w = tbl.viewport().width()
        if viewport_w <= 0:
            return

        fixed_total = sum(c.min_width for c in COLUMNS[1:])
        name_w = max(COLUMNS[0].min_width, viewport_w - fixed_total)

        # If everything doesn't fit, allow horizontal scroll instead of squeezing
        # (Allow horizontal scroll -> prevent text cutoff)
        tbl.setColumnWidth(0, name_w)
        for i, spec in enumerate(COLUMNS[1:], start=1):
            tbl.setColumnWidth(i, spec.min_width)


    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_columns()

    def showEvent(self, event):
        """Triggered when the tab becomes visible - ensures columns fill the viewport."""
        super().showEvent(event)
        QTimer.singleShot(0, self._fit_columns)

    # --- Load from SQLite (portfolio.db) ---
    def load_from_db(self):
        """Load all trade data from SQLite DB (portfolio.db)."
        This is the primary data source, replacing the old JSON files."""
        all_trades = trade_db.load_all_trades()
        try:
            self._kis_splits = trade_db.load_split_factors()
        except sqlite3.Error:
            logger.error("trade_splits read failed; the last split factors stay", exc_info=True)
        # A 60 s quote started before this reload must not overwrite the
        # fresh prices the full fetch below brings (review_agy M7).
        retire_thread(self, "_rt_price_thread")
        # The table stores no quote (trade_db loads curr_price as 0): the
        # records being replaced hand theirs over, so the KPIs do not fall
        # back to cost until the fetch below answers -- or for good when it
        # fails (code review 2026-12-12).
        quotes = self._quotes_by_key()
        self._closed_data = []
        self._open_data   = []
        for rec in all_trades:
            self._compute_pl_fields(rec)
            rec.update(quotes.get(rec.get("orig_key"), {}))
            if rec.get("sell_date") or rec.get("sell_price"):
                sell_price = rec.get("sell_price", 0.0)
                if rec.get("orig_key") in self._sell_splits:
                    rec["sell_split"] = self._sell_splits[rec["orig_key"]]
                if _is_quote(rec.get("curr_price", 0.0)) and sell_price > 0:
                    # Opportunity cost after selling, as _on_prices_ready sets it.
                    rec["curr_pl_pct"] = opportunity_pct(rec["curr_price"], sell_price, rec.get("sell_split", 1.0))
                self._closed_data.append(rec)
            else:
                self._open_data.append(rec)
                factor = self._split_of(rec)
                if factor != 1.0:
                    set_split(rec, factor)
        self._refresh_summary()
        self._apply_filter()
        self._start_price_fetch()

    def _reload_current(self):
        self.load_from_db()

    def _quotes_by_key(self) -> dict:
        """orig_key -> the quote fields the listed records hold (the current
        price and the period returns the price fetch filled), for the records
        a reload builds in their place. A quote is the market's price per
        current share, whatever the lot's split factor (set_split changes the
        lot's shares and buy price only), so it is carried as it is."""
        out: dict = {}
        for rec in self._open_data + self._closed_data:
            key = rec.get("orig_key")
            fields = {f: rec[f] for f in _QUOTE_FIELDS if f in rec and (
                _is_quote(rec[f]) if f == "curr_price" else rec[f])}
            if key is not None and fields:
                out[key] = fields
        return out

    def _split_of(self, rec: dict) -> float:
        """An open lot's split factor: KIS's, else the price test's, else 1 (8.58)."""
        key = rec.get("orig_key")
        if key in self._kis_splits:
            return self._kis_splits[key]
        return self._price_splits.get(key, 1.0)

    def _save_custom_trade(self, record) -> bool:
        """Persist a manually-added trade to the SQLite database."""
        try:
            saved_key = trade_db.upsert_trade(record)
            record["orig_key"] = saved_key
            return True
        except Exception as e:  # boundary: UI action; any DB failure is reported to the user
            logger.error("Failed to save trade to DB: %s", e, exc_info=True)
            QMessageBox.critical(
                self, _TITLE,
                tr(f"거래를 데이터베이스에 저장하지 못했습니다:\n{e}\n\n기록이 추가되지 않았습니다.", f"Failed to save trade to database:\n{e}\n\nThe record was not added.")
            )
            return False


    # ---Delegates to the split-out modules (kept so callers/tests are unchanged) ---
    @staticmethod
    def _compute_pl_fields(rec: dict) -> None:
        """See portfolio.history_calc.compute_pl_fields."""
        compute_pl_fields(rec)

    @staticmethod
    def _build_monthly_rows(all_rows: list) -> list:
        """See portfolio.history_calc.build_monthly_rows."""
        return build_monthly_rows(all_rows)

    # ---Real-time lightweight price fetch (1-min loop) ---
    def _start_realtime_price_update(self):
        if not self._open_data and not self._closed_data:
            return
        
        kr_tickers = set()
        us_tickers = set()
        
        # Open positions
        for r in self._open_data:
            ticker = r.get("ticker")
            if not ticker:
                continue
            market = r.get("market", "")
            if market in ("KOSPI", "KOSDAQ") or is_kr_code(ticker):
                kr_tickers.add(ticker)
            else:
                us_tickers.add(ticker)
                
        # Recently closed positions (Opportunity Cost tracking)
        for r in self._closed_data:
            if r.get("curr_days", 999) <= 30:
                ticker = r.get("ticker")
                if not ticker:
                    continue
                market = r.get("market", "")
                if market in ("KOSPI", "KOSDAQ") or is_kr_code(ticker):
                    kr_tickers.add(ticker)
                else:
                    us_tickers.add(ticker)
                
        if not kr_tickers and not us_tickers:
            return
            
        if self._rt_price_thread is not None and self._rt_price_thread.isRunning():
            return
            
        self._track_thread(RealtimePriceThread(list(kr_tickers), list(us_tickers)), '_rt_price_thread')
        self._rt_price_thread.failed.connect(self._on_realtime_failed)
        self._rt_price_thread.prices_fetched.connect(self._on_realtime_prices_fetched)
        self._rt_price_thread.status_message.connect(self.progress_message.emit)
        self._rt_price_thread.start()

    def _from_retired_rt_thread(self) -> bool:
        """True inside a slot run for a RealtimePriceThread that was retired
        after its signal was queued (review_agy H6); direct calls pass."""
        sender = self.sender()
        return sender is not None and sender is not self._rt_price_thread

    def _on_realtime_failed(self, message: str):
        if self._from_retired_rt_thread():
            return
        self.price_refresh_failed.emit(message)

    def _on_realtime_prices_fetched(self, prices_dict, complete: bool = True):
        """RealtimePriceThread.prices_fetched. Partial quotes are applied, but
        only a complete answer clears the failure indicator (review_codex.md C12)."""
        if not prices_dict or self._from_retired_rt_thread():
            return
        if complete:
            self.price_refresh_ok.emit()
            
        updated = False
        
        # Update open positions
        for r in self._open_data:
            ticker = r.get("ticker", "")
            if ticker in prices_dict:
                new_price = prices_dict[ticker]
                # A 0 is no quote; keep the last one (review 2026-11-23 #2).
                if _is_quote(new_price) and r.get("curr_price", 0.0) != new_price:
                    r["curr_price"] = new_price
                    updated = True

        # Update recently closed positions
        for r in self._closed_data:
            if r.get("curr_days", 999) <= 30:
                ticker = r.get("ticker", "")
                if ticker in prices_dict:
                    new_price = prices_dict[ticker]
                    # Same guard as the open positions: a 0 / NaN would turn the
                    # opportunity-cost % into -100% (reviews/gemini.md 2026-12-01).
                    if _is_quote(new_price) and r.get("curr_price", 0.0) != new_price:
                        r["curr_price"] = new_price
                        # Update curr_pl_pct for historical closed items (opportunity cost %)
                        sell_price = r.get("sell_price", 0.0)
                        if sell_price > 0:
                            r["curr_pl_pct"] = opportunity_pct(new_price, sell_price, r.get("sell_split", 1.0))
                        updated = True
                        
        if updated:
            self._refresh_summary()
            self._apply_filter(keep_view=True)       # a price update: the table stays where it was


    # ---Full price fetch for open positions ---
    def _start_price_fetch(self):
        """Launch a background thread to fetch current prices for open positions, and tickers for all."""
        if not self._open_data and not self._closed_data:
            return

        names      = []
        tickers    = []
        markets    = []
        buy_prices = []
        qtys       = []
        buy_amts   = []
        is_open    = []
        skip_fetch = []
        buy_dates, split_check = [], []
        
        for r in self._closed_data:
            days_since = 0
            if r.get("sell_date"):
                try:
                    sd = _dt.datetime.strptime(r["sell_date"], "%Y-%m-%d").date()
                    days_since = (_dt.date.today() - sd).days
                except (ValueError, TypeError):
                    logger.debug(
                        "days_since calculation failed for sell_date=%s", r.get("sell_date"), exc_info=True,
                    )

            names.append(r["company"])
            tickers.append(r.get("ticker", ""))
            markets.append(r.get("market", ""))
            
            skip_fetch.append(days_since > 30)
            
            # The sale is tested against its day's close for a split since
            # (8.143): the thread's "fill price" and day are the sale's here.
            buy_prices.append(r.get("sell_price", 0.0))
            buy_dates.append(r.get("sell_date", ""))
            split_check.append(bool(r.get("sell_date")) and r.get("sell_price", 0.0) > 0)
            qtys.append(0)
            buy_amts.append(0)
            is_open.append(False)
            
        for r in self._open_data:
            names.append(r["company"])
            tickers.append(r.get("ticker", ""))
            markets.append(r.get("market", ""))
            skip_fetch.append(False)
            # The recorded price: the thread tests it against the buy day's close (8.58).
            buy_prices.append(r.get("recorded_price", r["buy_price"]))
            buy_dates.append(r.get("buy_date", ""))
            split_check.append(r.get("orig_key") not in self._kis_splits)
            qtys.append(r["qty"])
            buy_amts.append(r["buy_amount"])
            is_open.append(True)

        self._price_req_id += 1
        self._price_req = [(r, r.get("company"), r.get("ticker", ""))
                           for r in self._closed_data + self._open_data]
        thread = self._track_thread(PositionPriceFetchThread(
            names, tickers, markets, buy_prices, qtys, buy_amts, is_open, skip_fetch,
            request_id=self._price_req_id, buy_dates=buy_dates, split_check=split_check,
        ), '_price_thread')
        thread.prices_ready.connect(self._on_prices_ready)
        thread.status_message.connect(self.progress_message.emit)
        self.progress_message.emit(tr("현재가 불러오는 중...", "Loading current prices..."))
        thread.start()

    def _on_prices_ready(self, results: list, request_id: int):
        """PositionPriceFetchThread.prices_ready. Each result dict has
        index (into the inputs of that run), curr_price, curr_pl, curr_pl_pct,
        ticker, market, name, wk1, wk2, mth1.

        Results are applied to the record each input came from, not to the
        same list position now (review_codex.md C10): a trade deleted, sold
        or split while the fetch ran used to shift the lists, so a late result
        wrote another trade's ticker, company and price. A result from an
        older run, for a record no longer listed, or for one whose company or
        ticker was edited since the request is dropped."""
        if request_id != self._price_req_id:
            return
        self.progress_message.emit("")
        closed_ids = {id(r) for r in self._closed_data}
        open_ids = {id(r) for r in self._open_data}
        updated = False

        for res in results:
            idx = res["index"]
            if not 0 <= idx < len(self._price_req):
                continue
            rec, company, ticker = self._price_req[idx]
            if rec.get("company") != company or rec.get("ticker", "") != ticker:
                continue
            is_closed = id(rec) in closed_ids
            if not is_closed and id(rec) not in open_ids:
                continue          # deleted (or the lists were reloaded) since the request

            if res.get("ticker"):
                rec["ticker"] = res.get("ticker")
            if res.get("market"):
                rec["market"] = res.get("market")
            if res.get("name"):
                rec["company"] = res.get("name")
            if is_closed and "split" in res:
                self._sell_splits[rec.get("orig_key")] = rec["sell_split"] = res["split"]
            if not is_closed and "split" in res and rec.get("orig_key") not in self._kis_splits:
                self._price_splits[rec.get("orig_key")] = res["split"]
                if res["split"] != rec.get("split", 1.0):
                    set_split(rec, res["split"])
            curr_price = res.get("curr_price", 0.0)
            # Open: curr_price only, P/L is calculated in _refresh_summary.
            # A failed quote (0) keeps the price the record already has
            # instead of dropping the lot back to cost (review 2026-11-23 #2).
            if curr_price > 0:
                rec["curr_price"] = curr_price
            if is_closed and _is_quote(rec.get("curr_price", 0.0)):
                # col 17 "Position P/L(%)" = change of the current price vs the
                # sell price in today's shares (opportunity cost after selling);
                # from the price the record holds, so a split factor that came
                # without a quote this time still corrects it.
                sell_price = rec.get("sell_price", 0.0)
                if sell_price > 0:
                    rec["curr_pl_pct"] = opportunity_pct(rec["curr_price"], sell_price, rec.get("sell_split", 1.0))
            for key in ("wk1", "wk2", "mth1"):
                if res.get(key, 0.0) != 0.0:
                    rec[key] = res[key]
            updated = True

        if updated:
            self._refresh_summary()
            self._apply_filter(keep_view=True)       # a price update: the table stays where it was

    # ---Input handler ---
    def _flush_settings(self):
        """Flush the money inputs to QSettings (called by debounce timer)."""
        for key, edit in self._money_edits().items():
            text = edit.text()
            self._settings.setValue(f"trading_history/{key}", "" if text == "-" else text)

    def flush_pending_settings(self) -> None:
        """Write a debounced principal/deposit/withdrawal edit now (language
        switch, app close: MainWindow.closeEvent); nothing when none is waiting."""
        if not self._settings_save_timer.isActive():
            return
        self._settings_save_timer.stop()
        self._flush_settings()
        self._settings.sync()

    def _on_deposit_changed(self, *args, **kwargs):
        """KIS 조회 filled 예수금: save it (debounced) and recompute the summary."""
        try:
            # Debounce: write settings 400 ms after the last keystroke
            self._settings_save_timer.start()
            self._refresh_summary()
        except Exception as e:  # boundary: Qt slot
            logger.error("Error in _on_deposit_changed: %s", e, exc_info=True)

    @staticmethod
    def _amount_of(edit) -> float:
        """The field's number; 0 when empty, unreadable or not finite ("nan" and
        "inf" parse as floats and would carry into Total Assets, reviews/gemini.md 2026-12-01)."""
        raw = edit.text().replace(',', '').strip()     # "-" (nothing read yet) is not a number: 0
        try:
            val = float(raw) if raw else 0.0
        except ValueError:
            return 0.0
        return val if math.isfinite(val) else 0.0

    def _get_deposit(self) -> float:
        return self._amount_of(self._deposit_lbl)

    def _kis_query_start(self) -> _dt.date:
        """First day to ask KIS for executions: the last imported order's day (an
        order may have filled more since; kis_imports keeps only the difference)
        or the earliest skipped sell still pending, whichever is earlier
        (review_codex.md 2026-11-20 #1), else _KIS_FIRST_LOOKBACK_DAYS back."""
        days = []
        for raw in (trade_db.last_kis_import_date(), trade_db.earliest_kis_pending_date()):
            if not raw:
                continue
            try:
                days.append(_dt.datetime.strptime(raw, "%Y-%m-%d").date())
            except ValueError:
                logger.warning("kis_imports/kis_pending: bad order date %r", raw)
        if days:
            return min(days)
        return _dt.date.today() - _dt.timedelta(days=_KIS_FIRST_LOOKBACK_DAYS)

    def _fetch_kis_account(self, startup: bool = False):
        """KIS 조회: deposit, holdings and executions off the UI thread (roadmap 6-1c).
        `startup` (run_startup_kis_sync): a failure goes to the footer row only."""
        if self._deposit_thread is not None and self._deposit_thread.isRunning():
            return
        if not startup:
            self._kis_retry_timer.stop()     # the user's own KIS 조회 replaces a pending retry
        self._kis_startup = startup
        self._fetch_dep_btn.setEnabled(False)
        self.status_message.emit(tr("KIS에서 예수금·체결 내역 조회 중...", "Fetching deposit and executions from KIS..."))
        self._track_thread(KisAccountThread(self._kis_query_start(), blank_markets=self._blank_market_tickers()),
                           '_deposit_thread')
        self._deposit_thread.finished.connect(self._on_kis_account_fetched)
        self._deposit_thread.start()

    def run_startup_kis_sync(self):
        """KIS 조회 once at app start (user direction 2026-12-02, docs/ui.md 8.28):
        the button's own flow (Deposit/CMA filled, preview when there are new
        executions), but a failure is reported on the footer row, not in a
        modal. It counts as the unattended sync's latest run, so the first
        auto-update tick does not query KIS again right after it."""
        self._kis_auto_last = time.monotonic()
        self._fetch_kis_account(startup=True)

    def _retry_startup_kis_sync(self):
        """The start-up KIS 조회 again, a minute after it failed."""
        self._kis_start_retries += 1
        self.run_startup_kis_sync()

    def _schedule_startup_retry(self) -> str:
        """Arm the next retry of a failed start-up KIS 조회; the footer text
        that says what happens next."""
        if self._kis_start_retries < _KIS_START_RETRIES:
            self._kis_retry_timer.start()
            return tr(" (1분 후 다시 시도)", " (retrying in 1 min)")
        return tr(" (KIS 조회 버튼으로 다시 시도)", " (retry with KIS Sync)")

    def auto_kis_sync_tick(self):
        """Global auto-update tick (MainWindow): import new KIS executions without
        the preview, at most every _KIS_AUTO_INTERVAL_S (user direction
        2026-11-24, docs/ui.md 8.28). Never while a KIS query runs or a manual
        preview is open; the Deposit field is left alone (KIS 조회 fills it)."""
        if self._kis_preview_open:
            return
        if self._deposit_thread is not None and self._deposit_thread.isRunning():
            return
        now = time.monotonic()
        if self._kis_auto_last is not None and now - self._kis_auto_last < _KIS_AUTO_INTERVAL_S:
            return
        self._kis_auto_last = now
        self._kis_startup = False
        self._fetch_dep_btn.setEnabled(False)
        self._track_thread(KisAccountThread(self._kis_query_start(), auto=True,
                                            blank_markets=self._blank_market_tickers()), '_deposit_thread')
        self._deposit_thread.finished.connect(self._on_kis_account_fetched)
        self._deposit_thread.start()

    def _plan_from_result(self, result: dict):
        """The import plan for a KisAccountThread result; raises sqlite3.Error.
        The KIS balance settles the open lots' split factors first (8.58), so
        the plan matches sells and checks holdings in current shares."""
        self._apply_kis_splits(result)
        imported = trade_db.load_kis_imports()
        # Lots shown in current shares by the price test alone: the plan must
        # not write that guess into the table (portfolio.kis_sync, code review
        # 2026-12-09).
        unsettled = {r.get("ticker", "") for r in self._open_data
                     if r.get("split", 1.0) != 1.0 and r.get("orig_key") not in self._kis_splits}
        # holdings_complete: False when the balance paging was cut off
        # (data.collectors.kis.fetch_account_balance); a result without the
        # key counts as complete.
        return plan_kis_import(result["executions"], imported, self._open_data, result.get("markets"),
                               result.get("holdings"), result.get("holdings_complete", True),
                               costs=result.get("costs"),     # KisAccountThread always sends it
                               unsettled=unsettled)

    def _apply_kis_splits(self, result: dict) -> None:
        """Save and apply the split factors the KIS balance shows
        (portfolio.split_calc.kis_split_corrections, docs/ui.md 8.58, 8.60); a ticker
        with fills in this query waits for a query without. The lots' own
        factors (the price test's answers so far, what KIS settled before) go
        along as evidence: a count that more than one split would explain is
        settled only with them. Factors the lots already show are saved
        without a message (they only stop depending on the price test).
        Raises sqlite3.Error."""
        skip = {e.get("ticker", "") for e in result.get("executions") or []}
        corrections = kis_split_corrections(self._open_data, result.get("holdings"),
                                            result.get("holdings_complete", True), skip,
                                            evidence={**self._price_splits, **self._kis_splits})
        corrections = {k: f for k, f in corrections.items() if self._kis_splits.get(k) != f}
        if not corrections:
            return
        trade_db.save_split_factors(corrections, "kis")
        self._kis_splits.update(corrections)
        changed: dict = {}
        for rec in self._open_data:
            key = rec.get("orig_key")
            if key in corrections and corrections[key] != rec.get("split", 1.0):
                set_split(rec, corrections[key])
                changed.setdefault(rec.get("ticker", ""), (rec.get("company", ""), set()))[1].add(corrections[key])
        logger.info("split factors from the KIS balance saved: %s", corrections)
        if not changed:
            return
        text = ", ".join(f"{name}({t}) " + " · ".join(f"×{f:g}" for f in sorted(fs))
                         for t, (name, fs) in sorted(changed.items()))
        self.status_message.emit(tr(f"KIS 잔고 기준 분할 보정: {text}", f"Splits from the KIS balance: {text}"))
        self._refresh_summary()
        self._apply_filter()

    # ---Blank market of a saved trade (docs/ui.md 8.55) ---
    def _blank_market_tickers(self) -> set:
        """KR tickers of saved trades whose market is blank."""
        return {r.get("ticker", "") for r in self._open_data + self._closed_data
                if not r.get("market") and is_kr_code(r.get("ticker", ""))}

    def _fill_blank_markets(self, markets: dict) -> None:
        """Fill the blank market of every saved KR trade `markets` knows
        (KisAccountThread looks them up with the executions). Only the market
        is written: the trades themselves stay read-only (8.54). A failed save
        leaves screen and DB as they were; the next KIS 조회 tries again."""
        targets = [r for r in self._open_data + self._closed_data
                   if not r.get("market") and is_kr_code(r.get("ticker", "")) and markets.get(r.get("ticker", ""))]
        if not targets:
            return
        # Written as recorded: a lot shown in current shares keeps its recorded ones (8.58).
        filled = [dict(recorded(r), market=markets[r["ticker"]]) for r in targets]
        try:
            trade_db.upsert_trades(filled)
        except (sqlite3.Error, ValueError):
            logger.error("filling blank markets failed", exc_info=True)
            return
        for rec, new in zip(targets, filled):
            rec["market"] = new["market"]
        logger.info("filled the blank market of %d trade(s): %s", len(filled),
                    ", ".join(sorted({f"{r['ticker']}={r['market']}" for r in filled})))
        self._refresh_summary()
        self._apply_filter()

    def _on_kis_auto_fetched(self, result: dict, err: str):
        """The unattended sync's reply: save the plan straight away, report on the
        footer row and in the log (no modal: nobody may be watching)."""
        if err or result.get("exec_error"):
            logger.warning("KIS auto sync failed: %s", err or result.get("exec_error"))
            self.status_message.emit(tr("KIS 자동 반영 실패 (다음 주기에 다시 시도)",
                                        "KIS auto sync failed (retrying next cycle)"))
            return
        # The deposit follows the account as the lots do: 주식 계좌 = 평가액 + 예수금
        # was off by every auto-imported buy or sell until a manual 조회 (review fable
        # 2026-12-13 money #1; 8.28's "예수금 칸은 바꾸지 않는다" predates the read-only
        # label of 8.73). An unreadable deposit keeps the old value.
        val = result.get("deposit")
        if isinstance(val, (int, float)) and math.isfinite(val):
            self._deposit_lbl.setText(f"{int(val):,}")
            self._on_deposit_changed()
        try:
            plan = self._plan_from_result(result)
        except sqlite3.Error:
            logger.error("KIS auto sync: kis_imports / trade_splits access failed", exc_info=True)
            return
        for w in plan.warnings:
            logger.warning("KIS auto sync: %s", w)
        held = sum(1 for r in plan.rows if not r.applied)
        if not plan.applicable:
            if held:
                self.status_message.emit(tr(f"KIS 자동 반영: 보류 {held}건 (다음 주기에 다시 확인)",
                                            f"KIS auto sync: {held} held (checked again next cycle)"))
            else:
                self._start_cash_check(None, unattended=True)
            return
        try:
            trade_db.apply_kis_import(plan.records, plan.imports, plan.skipped)
        except (sqlite3.Error, ValueError):
            logger.error("KIS auto sync save failed", exc_info=True)
            self.status_message.emit(tr("KIS 자동 반영: 저장 실패", "KIS auto sync: save failed"))
            return
        n = sum(1 for r in plan.rows if r.applied)
        logger.info("KIS auto sync: %d execution row(s) applied, %d held", n, held)
        self.load_from_db()
        self.trades_changed.emit()
        msg = tr(f"KIS 자동 반영: 체결 {n}건", f"KIS auto sync: {n} execution(s) applied")
        if held:
            msg += tr(f" · 보류 {held}건", f" · {held} held")
        if plan.warnings:
            msg += tr(f" · 경고 {len(plan.warnings)}건 (app.log)", f" · {len(plan.warnings)} warning(s) (app.log)")
        self.status_message.emit(msg)
        if not held:
            self._start_cash_check(None, unattended=True)

    def _on_kis_account_fetched(self, result: dict, err: str):
        # A reply queued by a thread retired since (review_agy H6) is dropped.
        sender = self.sender()
        if sender is not None and sender is not self._deposit_thread:
            return
        self._fetch_dep_btn.setEnabled(True)
        startup, self._kis_startup = self._kis_startup, False
        if not err:
            self._fill_blank_markets(result.get("markets") or {})
        if result.get("auto"):
            self._on_kis_auto_fetched(result, err)
            return
        if err:
            if startup:
                logger.warning("KIS sync at start failed: %s", err)
                self.status_message.emit(tr("시작 시 KIS 조회 실패", "KIS sync at start failed")
                                         + self._schedule_startup_retry())
                return
            self.status_message.emit(tr("KIS 조회 실패", "KIS fetch failed"))
            QMessageBox.critical(self, _TITLE, tr(f"KIS 계좌를 조회하지 못했습니다:\n{err}",
                                                  f"Failed to query the KIS account:\n{err}"))
            return
        val = result["deposit"]
        # Results on the footer row (docs/ui.md 8.4, 8.47), not a modal.
        if isinstance(val, (int, float)) and math.isfinite(val):
            self._deposit_lbl.setText(f"{int(val):,}")
            self._on_deposit_changed()
            deposit_msg = tr(f"계좌 예수금: {int(val):,} KRW (추정) -- 예수금에 입력했습니다",
                             f"Account deposit: {int(val):,} KRW (estimate) -- filled into Deposit")
        else:
            # KIS sent no readable deposit: keep what the field holds instead of
            # saving a 0 nobody reported (review_codex.md 2026-11-20 #3).
            val = float("nan")
            deposit_msg = tr("계좌 예수금을 읽지 못해 예수금 칸은 그대로 두었습니다",
                             "The account deposit was unreadable; Deposit was left as it was")
        if result.get("exec_error"):
            if startup:
                logger.warning("KIS sync at start: executions failed: %s", result["exec_error"])
                self.status_message.emit(deposit_msg + tr(" · 체결 내역 조회 실패", " · executions could not be fetched")
                                         + self._schedule_startup_retry())
                return
            self.status_message.emit(deposit_msg)
            QMessageBox.warning(self, _TITLE, tr(
                f"체결 내역을 조회하지 못했습니다:\n{result['exec_error']}",
                f"The executions could not be fetched:\n{result['exec_error']}"))
            return
        try:
            plan = self._plan_from_result(result)
        except sqlite3.Error as e:
            logger.error("kis_imports / trade_splits access failed", exc_info=True)
            QMessageBox.critical(self, _TITLE, tr(f"DB를 읽지 못했습니다:\n{e}", f"Could not read the DB:\n{e}"))
            return
        if not plan.rows and not plan.warnings:
            self.status_message.emit(deposit_msg + tr(" · 새 체결 없음", " · no new executions"))
            self._start_cash_check(result, unattended=startup)
            return
        dlg = KisSyncDialog(plan, val, self)
        self._kis_dialog = dlg               # tests drive it
        self._kis_preview_open = True        # the auto sync must not import the same orders meanwhile
        try:
            accepted = dlg.exec() == QDialog.DialogCode.Accepted
        finally:
            self._kis_preview_open = False
        if not accepted or not plan.applicable:
            self.status_message.emit(deposit_msg)
            return
        try:
            trade_db.apply_kis_import(plan.records, plan.imports, plan.skipped)
        except (sqlite3.Error, ValueError) as e:
            logger.error("KIS import save failed", exc_info=True)
            QMessageBox.critical(self, _TITLE, tr(f"체결 내역을 저장하지 못했습니다:\n{e}",
                                                  f"Could not save the executions:\n{e}"))
            return
        n = sum(1 for r in plan.rows if r.applied)
        self.load_from_db()          # one source of truth after a multi-row change
        self.trades_changed.emit()
        self.status_message.emit(deposit_msg + tr(f" · 체결 {n}건 반영", f" · {n} execution(s) applied"))
        if all(r.applied for r in plan.rows):
            self._start_cash_check(result, unattended=startup)

    # ---the cash check after a KIS 조회 (docs/ui.md 8.43): Total Asset's since 8.66 ---
    def _start_cash_check(self, balances: dict | None, unattended: bool) -> None:
        """Hand the KIS balances (None: Total Asset reads them) and the KR
        tickers whose dividends matter -- held, or sold since KIS_START -- to
        Total Asset, which compares them with the ledger (MainWindow wires
        cash_check_requested to TradingRecordTab.run_cash_check)."""
        tickers = sorted({r.get("ticker") for r in self._open_data + self._closed_data
                          if r.get("ticker") and is_kr_code(r["ticker"])
                          and (not r.get("sell_date") or r["sell_date"] >= KIS_START)})
        self.cash_check_requested.emit(balances, tickers, unattended)

    # ---Summary ---
    def held_tickers(self) -> list:
        """Sorted tickers of the open positions (no sell yet), blanks dropped."""
        return sorted({str(r.get("ticker") or "").strip().upper()
                       for r in self._open_data} - {""})

    def _refresh_summary(self):
        """Recompute the position aggregates (portfolio.history_calc.summarize_positions)
        and render the stock account's KPIs (docs/ui.md 8.66)."""
        deposit = self._get_deposit()
        agg = summarize_positions(self._open_data, self._closed_data, deposit=deposit, withdrawal=0.0, principal=0.0)
        held = self.held_tickers()
        if held != self._held_sent:
            self._held_sent = held
            self.held_tickers_changed.emit(held)

        # KpiStrip.set_value, as on Total Asset (8.73): every call sets the
        # color and the tooltip again, so a figure back at 0 loses its old
        # color; "-" when there is nothing to show.
        def color(v):
            return (PROFIT if v > 0 else LOSS) if round(v) else None
        set_kpi = self._kpi.set_value
        has_deposit = self._deposit_lbl.text().strip() not in ("", "-")
        held = bool(self._open_data)
        stock_account = agg["eval_total"] + deposit
        set_kpi("stock_account", f"{stock_account:,.0f}" if held or has_deposit else "-",
                tooltip=tr(f"평가액 {agg['eval_total']:,.0f} + 예수금 {deposit:,.0f} (KIS 예수금 + 현재가). "
                           "Total Asset의 주식 계좌는 장부로 다시 계산한 값이라 다를 수 있고, 차이는 KIS 조회의 대조가 알려 줍니다",
                           f"Valuation {agg['eval_total']:,.0f} + cash {deposit:,.0f} (KIS cash + current prices). "
                           "Total Asset's stock account is rebuilt from the ledger and can differ; KIS Sync's check "
                           "reports a gap"))
        pos_pl, cost = agg["pos_pl"], agg["cost_total"]
        if not held:
            for key in ("cost_basis", "eval_total", "pos_pl", "pos_pl_pct"):
                set_kpi(key, "-", tooltip=tr("보유 종목 없음", "No open positions"))
            return
        set_kpi("cost_basis", f"{cost:,.0f}", tooltip=tr("보유 종목 매입액", "Cost of the open positions"))
        set_kpi("eval_total", f"{agg['eval_total']:,.0f}", tooltip=tr("보유 종목 현재가 평가액", "Open positions at the current price"))
        set_kpi("pos_pl", f"{pos_pl:+,.0f}", color(pos_pl),
                tooltip=tr(f"평가액 − 매입 원가 {cost:,.0f}", f"Valuation − cost {cost:,.0f}"))
        rate = agg["pos_pl_pct"]
        # 8.73: colored by the rate as shown (to 0.1%), not by the amount -- a
        # few won on a large cost read "+0.0%" in the profit color.
        rate_color = (PROFIT if rate > 0 else LOSS) if round(rate, 1) else None
        set_kpi("pos_pl_pct", f"{rate:+.1f}%" if cost > 0 else "-", rate_color if cost > 0 else None,
                tooltip=tr(f"주식 손익 ÷ 매입 원가 {cost:,.0f}", f"Stock P/L ÷ cost {cost:,.0f}"))

    def _stock_history_rows(self, company: str, is_open: bool, ticker: str = ""):
        """(matches, total P/L, total buy, total sell) of one company's closed
        trades, or of its open lots valued at the current price. With a
        `ticker` the trades are that code's, whatever name each was entered
        under (code review 2026-12-12 P2: grouped by name, a renamed company's
        older trades were left out and two codes of one name mixed)."""
        key = _stock_key({"ticker": ticker, "company": company})

        def same(item) -> bool:
            return (_stock_key(item) == key if ticker.strip()
                    else item.get("company", "") == company)

        matches, total_pl, total_buy, total_sell = [], 0.0, 0.0, 0.0
        if not is_open:
            for item in self._closed_data:
                if same(item):
                    matches.append(item)
                    total_pl += float(item.get("pl", 0.0))
                    total_buy += float(item.get("buy_amount", 0.0))
                    total_sell += float(item.get("sell_amount", 0.0))
            return matches, total_pl, total_buy, total_sell
        for item in self._open_data:
            if not same(item):
                continue
            rec = item.copy()
            curr_price = float(rec.get("curr_price", 0.0))
            qty = float(rec.get("qty", 0.0))
            buy_amt = float(rec.get("buy_amount", 0.0))
            eval_amt = curr_price * qty
            # No quote yet: no P/L, as the lot's own row shows (its curr_pl is
            # 0 until a price lands); -buy_amt used to reach the Total row.
            pl = eval_amt - buy_amt if curr_price > 0 else 0.0
            rec.update(sell_date="Open", sell_price=curr_price, sell_qty=qty, sell_amount=eval_amt,
                       pl=pl, pl_pct=(pl / buy_amt * 100) if buy_amt > 0 else 0.0)
            matches.append(rec)
            total_pl += pl
            total_buy += buy_amt
            total_sell += eval_amt
        return matches, total_pl, total_buy, total_sell

    def _show_stock_history(self, company: str, is_open: bool, ticker: str = ""):
        """The table's "종목 거래 이력": closed trades of a closed row's stock,
        open lots (at the current price) of an open row's stock -- by ticker
        when the row has one, else by company name."""
        matches, total_pl, total_buy, total_sell = self._stock_history_rows(company, is_open, ticker)
        if not matches:
            self.status_message.emit(tr(f"'{company}'의 거래가 없습니다", f"No trades found for '{company}'"))
            return
        StockTradeHistoryDialog(company, matches, total_pl, total_buy, total_sell, self,
                                is_open_position=is_open).exec()

    # ---Filter / refresh ---
    def _apply_filter(self, *_, keep_view: bool = False):
        state = getattr(self, "_state_filter", "All")

        # docs/ui.md 3.3: the status filter narrows which rows show, never
        # which columns exist (Buy/Sell/Position/Past structure is fixed).
        closed_src = self._closed_data if state in ("All", "Closed") else []
        open_src = self._open_data if state in ("All", "Open") else []

        # The stock filter (the search box's rule, 2026-11-16; no box since
        # 2026-12-04, 8.68): company name or ticker contains the text,
        # case-insensitive; both open and closed rows.
        query = getattr(self, "_stock_filter", "").lower()
        # Total Asset's per-stock double-click (show_stock_trades) matches the
        # ticker whole, case-insensitive.
        if query:
            if getattr(self, "_stock_filter_exact", False):
                def hit(r):
                    return str(r.get("ticker", "")).strip().lower() == query
            else:
                def hit(r):
                    return query in str(r.get("company", "")).lower() or query in str(r.get("ticker", "")).lower()
            closed_src = [r for r in closed_src if hit(r)]
            open_src = [r for r in open_src if hit(r)]

        closed_rows = [("closed", r) for r in closed_src]
        open_rows   = [("open", r) for r in open_src]

        # Every row in buy order, newest first, held and closed together (user
        # direction 2026-12-02: a new buy used to land under every closed row).
        # Same buy day: the later-entered trade (higher DB id) first.
        rows = closed_rows + open_rows
        rows.sort(key=_buy_order_key, reverse=True)
        if getattr(self, "_sort_by_date", False):
            # A summary row after each calendar month's group (build_monthly_rows
            # groups rows by first-seen month, so the most recent month lands first).
            rows = self._build_monthly_rows(rows)
        self._fill_table(rows, keep_view=keep_view)

    # ---Table item helpers ---
    # ---Unified table fill ---
    def _fill_table(self, rows: list, keep_view: bool = False):
        """`keep_view`: keep the scroll position (a price update every 60 s
        sent the table back to the top; code review fable 2026-12-08 ui 4);
        otherwise, a new filter or grouping, start at the top."""
        tbl = self._table
        bars = (tbl.verticalScrollBar(), tbl.horizontalScrollBar())
        scroll = [bar.value() for bar in bars]
        tbl.setSortingEnabled(False)
        tbl.setUpdatesEnabled(False)
        try:
            self._row_data = fill_table_rows(
                tbl, rows, hide_stale_closed=getattr(self, "_hide_stale_closed", True),
            )
        finally:
            tbl.setUpdatesEnabled(True)
        self._fit_columns()
        if keep_view:
            for bar, value in zip(bars, scroll):
                bar.setValue(value)
        else:
            tbl.scrollToTop()

    # ---Trades are read-only (user decision 2026-12-03, docs/ui.md 8.54) ---
    # The Kiwoom-era rows were reconciled with the Kiwoom statements
    # (2026-11-24) and every trade since comes from the KIS 조회 with its real
    # fees and taxes, so a double-click or Enter no longer edits a cell: on a
    # stock still held it opens the MA chart (docs/ui.md 8.138), else it says
    # that trades are read-only. Rows are never deleted either (the trade log keeps
    # everything); a new trade the KIS 조회 cannot bring (a US stock) is still
    # added with 거래 추가.
    def _on_cell_double_clicked(self, row: int, col: int):
        if row >= len(self._row_data) or self._row_data[row][0] == "monthly":
            return
        rec = self._row_data[row][1]
        ticker = str(rec.get("ticker") or "").strip().upper()
        # By stock, not by lot: a sold lot of a stock still held opens it too.
        if ticker and ticker in self.held_tickers():
            name = rec.get("company") or ticker
            self.status_message.emit(tr(f"{name} ({ticker}) 이평 차트를 불러오는 중...",
                                        f"Loading the MA chart for {name} ({ticker})..."))
            self.ma_chart_requested.emit(ticker, name, rec.get("market") or "")
            return
        self.status_message.emit(tr(
            "거래 기록은 수정할 수 없습니다 (키움 거래내역 대조 완료 · 이후는 KIS 조회로 기록)",
            "Trades cannot be edited (Kiwoom records reconciled; later trades come from the KIS sync)"))

    def _show_add_trade_dialog(self):
        """Open TradeEntryDialog to add manual trade record."""
        dlg = TradeEntryDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_data:
            res = dlg.result_data
            buy_price = res["buy_price"]
            qty = res["qty"]
            buy_amount = res["buy_amount"]  # dialog already fills price*qty when blank
            
            sell_price = res["sell_price"]
            sell_qty = res["sell_qty"]
            sell_amount = res["sell_amount"]
            
            pl = sell_amount - buy_amount if (sell_amount > 0 and buy_amount > 0) else 0.0
            pl_pct = (pl / buy_amount * 100) if buy_amount > 0 else 0.0
            
            is_closed = bool(res["sell_date"] or res["sell_price"])
            
            try:
                bd = _dt.datetime.strptime(res["buy_date"], "%Y-%m-%d").date()
                if res["sell_date"]:
                    sd = _dt.datetime.strptime(res["sell_date"], "%Y-%m-%d").date()
                    days_held = (sd - bd).days
                    curr_days = 0
                else:
                    days_held = 0
                    curr_days = (_dt.date.today() - bd).days
            except (ValueError, TypeError, KeyError):
                days_held = 0
                curr_days = 0
                
            # No orig_key here on purpose: trade_db.upsert_trade() generates a
            # collision-free key inside the INSERT itself (roadmap 6-1e), and
            # _save_custom_trade() writes the returned key back into `record`.
            record = {
                "company":     res.get("company", ""),
                "market":      res.get("market", ""),
                "ticker":      res.get("ticker", ""),
                "buy_date":    res["buy_date"],
                "buy_price":   buy_price,
                "qty":         qty,
                "buy_amount":  buy_amount,
                "position_w":  0.0,
                "sell_date":   res["sell_date"],
                "days_held":   days_held,
                "sell_price":  sell_price,
                "sell_qty":    sell_qty,
                "sell_amount": sell_amount,
                "pl":          pl,
                "pl_pct":      pl_pct,
                "curr_days":   curr_days,
                "curr_price":  0.0,
                "curr_pl":     0.0,
                "curr_pl_pct": 0.0,
                "curr_pct_pl": 0.0,
                "wk1": 0.0, "wk2": 0.0, "mth1": 0.0,
                "is_custom":   True  # flag to indicate it's a manual entry if needed
            }
            
            if not self._save_custom_trade(record):
                return

            if is_closed:
                self._closed_data.append(record)
            else:
                self._open_data.append(record)
                
            self._refresh_summary()
            self._start_price_fetch()
            self._apply_filter()
            # Total Asset recomputes from the trades, as after a KIS import
            # (code review 2026-12-09: a hand-added trade never reached it).
            self.trades_changed.emit()


# Every label this tab's toolbar buttons can show (the shared toolbar width,
# ui.common.toolbar_button_width).
register_toolbar_labels(
    *(label for states in (_GROUP_STATES, _STALE_STATES) for _, label in states),
    tr("KIS 조회", "KIS Sync"),
    tr("거래 추가", "Add Trade"),
)
