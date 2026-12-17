"""ui/universe_tab.py — UniverseTab (Phase 5 split)

Split out from: main.py MainWindow (2026-08-29 feat/3-1-modularize, Phase 5)
Contains:
  UniverseTab — "Trading Universe" tab: watchlist table, ticker add/search
  controls, and all market-data-refresh orchestration that used to
  live directly on MainWindow.

Cross-tab communication (mirrors the TradingHistoryTab pattern from Phase 4):
  status_text_changed — this tab's own footer line (footer_lbl) under the
    table (docs/ui.md 8.4; it used to be MainWindow's shared footer row).
  sync_time_changed — MainWindow's header refresh status (dot + last time).
  status_message — short-lived result text; MainWindow shows it in the
    current tab's footer row (show_status_message, docs/ui.md 8.47).
  progress_message — the 60 s refresh's fetch progress; MainWindow shows it
    in the header beside the refresh time (docs/ui.md 8.56).
  No refresh button (user direction 2026-12-02): the app start runs the full
  refresh, a market switched on is fetched on its own, and the 60 s tick
  (auto_update_tick) updates prices -- or runs the full refresh again when
  there are no rows, the last one failed or the day has changed.

  refresh_started — emitted whenever refresh_data() runs, so MainWindow can
    also reload the Trading History tab (mirrors the original unconditional
    call to trading_history_tab._reload_current() inside refresh_data()).
  auto_lightweight_tick — emitted when the 60s auto-timer takes the
    lightweight-update path, so MainWindow can also trigger the Trading
    History tab's realtime price update (mirrors the original call to
    trading_history_tab._start_realtime_price_update()).
"""
import copy
import json
import logging
import os
from collections import Counter
from datetime import datetime, timedelta

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QMessageBox, QComboBox,
)
from PyQt6.QtCore import Qt, pyqtSignal, QTimer

import paths
from paths import CUSTOM_SETTINGS_FILE
from data_fetcher import ATR_PERIOD, ATR_PERIODS, INDEX_TICKERS, atr_key, is_kr_code, merge_market_betas, use_market_beta
from threads.fetch_threads import GeminiStockReportThread
from threads.universe_threads import (
    SingleStockFetchThread,
    AllDataFetchThread,
    AtrHistoryThread,
    IndexMembersThread,
    DEFAULT_UNIVERSE_MARKETS,
    UNIVERSE_MARKET_SIZES,
    UniverseLightweightFetchThread,
)
from threads.strategy_threads import SignalPicksThread, CANCELLED_MESSAGE
from strategy import signal_api
from ui.universe_table import StockTable
from services.index_valuation import INDEX_MEMBERS, MIN_MEMBERS, apply_index_valuation, member_count
from ui.heat_legend import HeatLegend
from ui.filter_popups import SignalPanel
from ui.universe_views import (
    MARKETS, count_matches, describe_ranges, market_list, migrate_market_keys,
    normalize as normalize_view,
)
from i18n import tr
from ui.dialogs.stock_report import show_stock_report_result
from ui.dialogs.add_ticker import AddTickerDialog
from ui.dialogs.signal_conditions import SignalConditionsDialog
from ui.ma_chart import StockMaLauncherMixin

logger = logging.getLogger(__name__)


from ui.common import (
    _MARKET_ORDER, SearchLineEdit,
    atomic_save_json,
    safe_load_json,
    ThreadOwnerMixin,
    retire_thread,
    stale_sender,
    make_button,
    FooterBar,
    TAB_MARGINS,
    TAB_SPACING,
    fix_toolbar_widths,
    register_toolbar_labels,
)

# Message boxes are titled with the tab name (docs/ui.md 8.5).
_TITLE = "Trading Universe"


def _part_label(part: str) -> str:
    """Display name of a fetch part / row market in status lines: the index
    rows' "Indices"/"Index" key in the UI language, market names as-is."""
    if part in ("Indices", "Index"):
        return tr("지수", part)
    if part == "Unknown":
        return tr("기타", part)
    return part


class UniverseTab(StockMaLauncherMixin, ThreadOwnerMixin, QWidget):
    """Trading Universe tab: watchlist table + ticker add/search controls."""

    status_text_changed = pyqtSignal(str)  # -> this tab's footer_lbl
    sync_time_changed = pyqtSignal(str)    # -> MainWindow's header refresh status
    refresh_failed = pyqtSignal(str)       # -> MainWindow's header refresh status (reason)
    status_message = pyqtSignal(str)       # -> the shown tab's footer row (docs/ui.md 8.47)
    progress_message = pyqtSignal(str)     # fetch progress -> the header line (8.56)
    refresh_started = pyqtSignal()         # -> MainWindow also reloads Trading History tab
    auto_lightweight_tick = pyqtSignal()   # -> MainWindow also triggers Trading History realtime update
    index_rows_changed = pyqtSignal(list)  # -> the Dashboard's market cards (docs/ui.md 8.76)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.all_data = []
        # all_data rows a tick changed while another tab was in front (docs/ui.md 8.160)
        self._pending_rows: set = set()
        self.market_status = {}
        # Markets switched on in the toolbar: both what a refresh fetches and
        # which rows show (docs/ui.md 2.1). Restored from custom_settings.json
        # once it is loaded; KOSPI + KOSDAQ by default, the US ones off.
        self._markets = set(DEFAULT_UNIVERSE_MARKETS)
        self._markets_pending = False     # a market was switched on while a fetch ran
        # Markets a market-toggle fetch failed on, or that a language switch
        # cut short: the 60 s tick fetches them again while they are on and
        # have no rows, _FULL_RETRY_S after the last failure (None = at once).
        self._market_retry = set()
        self._market_fetch_failed_at = None
        self._full_running = False        # a full refresh (refresh_data) is running
        self._full_ok_day = None          # the day of the last full refresh that had no failure
        self._full_started_at = None      # when the last full refresh started (the retry spacing)
        self._added_refresh_failed = False    # the refresh that re-fetches the user-added tickers had a failure
        # Members of the index markets that are switched off, for the index
        # rows' PER / PBR only (docs/ui.md 8.131), and when each is next due.
        self._index_members = {}
        self._index_members_due = {}
        self._status_filter_idx = 0      # index into _STATUS_FILTER_STATES
        self._add_market = "KOSPI"       # last market picked in the Add Ticker dialog
        self._ranges = {}                # 전략 신호 panel, ticked conditions: column key -> [lo, hi] (docs/ui.md 8.9, 8.95)
        self._ranges_off = {}            # its unticked conditions: kept bounds that do not filter
        self._signal_popup = None        # the 전략 신호 panel last opened (SignalPanel)
        self._signal_running = False     # a strategy run is computing: the panel's radios are disabled
        # ticker -> (group 0=Top/1=Bottom, rank, tag, tooltip) of the pinned
        # "전략 신호" run; empty = default order (see _sort_all_data).
        self._signal_order = {}
        # "전략 신호" (user direction 2026-11-16): the strategy variant whose
        # Top / Bottom lists the button pins (the last one picked; nothing is
        # pinned at start, "선택 안 함" is checked).
        self._signal_variant = signal_api.default_variant()
        self._last_picks = None
        # Universe runs by variant id (strategy.signal_api.SignalCache), shared
        # with the MA chart's "전략 점검": a run here shows there, a "계산"
        # there is reused here. Valid for the day; a refresh with new prices clears it.
        self._signal_cache = signal_api.SignalCache()
        # User-added tickers re-fetched after a full refresh (on_finished_all)
        # each arrive on their own thread; rendering once, a beat after the
        # last one lands, instead of a full table rebuild per ticker.
        self._startup_render_timer = QTimer(self)
        self._startup_render_timer.setSingleShot(True)
        self._startup_render_timer.setInterval(150)
        self._startup_render_timer.timeout.connect(self._render_startup_batch)
        self._build_ui()
        self.load_custom_settings()
        self._markets = self._saved_markets()
        self._sync_market_buttons()
        self._restore_signals()
        self._restore_atr_period()
        self._update_signal_button()

        # Try to load cached universe data to make startup instant, but always refresh to latest afterwards.
        cached = safe_load_json(paths.UNIVERSE_CACHE_FILE, default=None)
        if cached:
            # Rows saved before a market-key rename (NASDAQ 100 -> 100) take
            # the current key; the next save writes it back.
            cached, _ = migrate_market_keys(cached)
            # A ticker deleted after the cache was written stays deleted, the
            # rows take the default order and a Top/Bottom tag a pinned run
            # left in the cache goes -- nothing is pinned at start; the sort
            # strips signal_tag / signal_tip (code review 2026-12-09).
            deleted = self._deleted_tickers()
            self.all_data = [x for x in cached if x.get("ticker", "") not in deleted]
            self._sort_all_data()
            self._reload_table()
            self.filter_table()
            self.update_total_status(prefix=tr("저장된 유니버스를 불러왔습니다. 데이터 갱신 중...",
                                                    "Loaded cached universe. Refreshing data..."))

    def _build_ui(self):
        universe_layout = QVBoxLayout(self)
        universe_layout.setContentsMargins(*TAB_MARGINS)
        universe_layout.setSpacing(TAB_SPACING)

        # Toolbar (docs/ui.md 8.4): filters and search on the left, actions on
        # the right, the primary action last. Widgets take the app font and
        # the theme's input/button heights; no per-widget font.
        bar = QHBoxLayout()
        self._build_filter_bar(bar)
        self._unify_button_widths()

        universe_layout.addLayout(bar)

        self._build_table(universe_layout)
        self._build_footer(universe_layout)

    def _build_filter_bar(self, bar: QHBoxLayout) -> None:
        """The toolbar: search and 종목 추가, market toggles, status filter,
        then 전략 신호 (strategies and conditions in one panel), then the stretch."""
        self.search_input = SearchLineEdit()     # counts the IME syllable being composed
        self.search_input.setPlaceholderText(tr("종목명 또는 코드 검색", "Search name or ticker"))
        self.search_input.setMinimumWidth(180)
        self.search_input.setMaximumWidth(260)
        self.search_input.searchTextChanged.connect(self.filter_table)
        bar.addWidget(self.search_input)
        # 종목 추가 right of the search box (user direction 2026-11-16): you
        # search for a name first and add it when it is not in the universe.
        self.add_ticker_btn = make_button(tr("종목 추가", "Add Ticker"), on_click=self._on_add_ticker_clicked)
        self.add_ticker_btn.setToolTip(tr("유니버스에 없는 종목을 시장과 코드로 하나 추가합니다",
                                          "Add one name that is not in the universe, by market and ticker"))
        bar.addWidget(self.add_ticker_btn)

        self._build_market_buttons(bar)

        # Status filter: one button cycling 종목(전체) -> 종목(보유) -> 종목(관심)
        # (user direction 2026-11-16; a bare "전체" next to the market toggles
        # read as "all markets"). 전체 = unchecked, 보유/관심 = checked; the
        # width fits the longest label, so a click never resizes it.
        self.tg_filter_btn = self._filter_button(self._STATUS_FILTER_STATES[0][1])
        self.tg_filter_btn.setToolTip(tr("표시할 종목: 전체 → 보유 → 관심",
                                         "Rows shown: All -> Held -> Target"))
        self.tg_filter_btn.clicked.connect(self._on_status_filter_clicked)
        bar.addWidget(self.tg_filter_btn)

        # 전략 신호: the strategy lists and the range conditions in one panel
        # (user direction 2026-12-06, docs/ui.md 8.95; 신호 포착 was its own
        # button beside it until then, 8.64).
        bar.addSpacing(self._GROUP_GAP)
        self._build_signal_button(bar)
        bar.addSpacing(self._GROUP_GAP)
        self._build_atr_period_combo(bar)

        bar.addStretch()

    def _build_market_buttons(self, bar: QHBoxLayout) -> None:
        # Markets (docs/ui.md 2.1): KOSPI/KOSDAQ/NASDAQ/S&P500 toggles, any
        # combination, at least one. A market that is on is fetched by a
        # refresh and shown; switching one on after a refresh fetches just
        # that market (user direction 2026-11-14; replaced the single-choice
        # ALL/KOSPI/KOSDAQ filter). Index rows always show. Every toolbar
        # button shares one width (_unify_button_widths, 2026-11-16).
        bar.addSpacing(self._GROUP_GAP)
        self._market_buttons = {}
        for m, label in MARKETS.items():
            btn = self._filter_button(label.replace("&", "&&"), checked=(m in DEFAULT_UNIVERSE_MARKETS))
            if m in self._US_INDEX_MARKETS:
                btn.setToolTip(tr(f"{label}: 켜면 지수 구성 종목을 받아 표시합니다 (최소 한 시장 선택).",
                                  f"{label}: when on, fetches and shows the index's constituents "
                                  "(at least one market stays on)."))
            else:
                btn.setToolTip(tr(f"{label}: 켜면 상위 {UNIVERSE_MARKET_SIZES[m]}종목을 받아 표시합니다 "
                                  "(최소 한 시장 선택).",
                                  f"{label}: when on, fetches and shows its top {UNIVERSE_MARKET_SIZES[m]} names "
                                  "(at least one market stays on)."))
            btn.clicked.connect(lambda checked, mk=m: self._on_market_toggled(mk, checked))
            bar.addWidget(btn)
            self._market_buttons[m] = btn
        bar.addSpacing(self._GROUP_GAP)   # markets | status filter

    def _build_signal_button(self, bar: QHBoxLayout) -> None:
        """전략 신호 (docs/ui.md 8.95): opens SignalPanel -- a strategy variant
        whose Top / Bottom lists are pinned to the top of the table (user
        direction 2026-11-16; was "추세 점수", the C1 row only) and the range
        conditions that filter it (8.9). Checked while either is on."""
        self.signal_btn = make_button(tr("전략 신호", "Signals"), checkable=True, on_click=self._open_signal_panel)
        bar.addWidget(self.signal_btn)
        # No refresh button (user direction 2026-12-02): the 60 s tick refreshes.

    def _build_atr_period_combo(self, bar: QHBoxLayout) -> None:
        """ATR 기간 (user direction 2026-12-16, docs/ui.md 8.181): the ATR%
        column's period, 14 or 20 sessions. The column, its filter and the
        chart a double-click opens follow it; both figures are computed with
        each row's changes, so a switch reads nothing new."""
        self.atr_period_combo = QComboBox()
        for period in ATR_PERIODS:
            self.atr_period_combo.addItem(tr(f"ATR {period}일", f"ATR {period}D"), period)
        self.atr_period_combo.setCurrentIndex(ATR_PERIODS.index(ATR_PERIOD))
        self.atr_period_combo.setToolTip(tr("ATR% 열의 기간: 14일 또는 20일 (Wilder 평활). 필터와 더블클릭 차트도 이 기간을 씁니다",
                                            "The ATR% column's period: 14 or 20 sessions (Wilder smoothing). "
                                            "Its filter and the double-click chart use it too"))
        self.atr_period_combo.activated.connect(self._on_atr_period_chosen)
        bar.addWidget(self.atr_period_combo)

    def _restore_atr_period(self) -> None:
        """The period saved in custom_settings.json ("atr_period"); anything
        else is the default. The ATR_PERIODS entry it equals is what is used:
        a hand-edited 14.0 equals 14 but made the key "atr14.0" (codex
        2026-12-16 #6 of 8.181)."""
        saved = self.custom_settings.get("atr_period", ATR_PERIOD)
        self._apply_atr_period(next((p for p in ATR_PERIODS
                                     if not isinstance(saved, bool) and p == saved), ATR_PERIOD))

    def _apply_atr_period(self, period: int) -> None:
        self.atr_period_combo.setCurrentIndex(ATR_PERIODS.index(period))
        self.table.set_atr_period(period)

    def _on_atr_period_chosen(self, index: int) -> None:
        """The combo's pick: saved, the column redrawn and the filter run again
        on the new figure. Open ATR charts keep the period they show until
        the next double-click."""
        period = self.atr_period_combo.itemData(index)
        if period == self.table.atr_period:
            return
        self._apply_atr_period(period)
        self.custom_settings["atr_period"] = period
        self.save_custom_settings()
        if self.all_data:
            self._reload_table()
            self.filter_table()

    def _build_table(self, universe_layout: QVBoxLayout) -> None:
        self.table = StockTable()
        self.table.ai_report_requested.connect(self._on_ai_report_requested)
        self.table.ma_chart_requested.connect(self._on_ma_chart_requested)
        self.table.atr_chart_requested.connect(self._on_atr_chart_requested)
        self.table.delete_requested.connect(self.delete_stock)
        self.table.user_sorted.connect(self._on_user_sorted)
        self.table.sort_cleared.connect(self._on_sort_cleared)
        self.table.toggle_requested.connect(self.toggle_stock)

        universe_layout.addWidget(self.table, 1)

    def _build_footer(self, universe_layout: QVBoxLayout) -> None:
        # Footer: this tab's lasting status line (load/progress/Trend Score
        # results). It used to be MainWindow's shared footer row, visible on
        # every tab though only this tab wrote to it (docs/ui.md 8.4).
        # One row since 2026-12-03 (docs/ui.md 8.47): the short-lived messages
        # of the old window status bar and the DART limit line
        # (add_footer_widget) sit beside it, so the table gets that height.
        self.footer_bar = FooterBar()
        self.footer_lbl = self.footer_bar.label
        self.status_text_changed.connect(self.footer_bar.setText)
        # Heatmap legend, always visible under the table (docs/ui.md 1.2).
        self.heat_legend = HeatLegend()
        self.footer_bar.add_widget(self.heat_legend)
        universe_layout.addWidget(self.footer_bar)

    def add_footer_widget(self, widget) -> None:
        """A widget in the footer row, before the heat legend (MainWindow: the DART limit line)."""
        row = self.footer_bar.layout()
        row.insertWidget(row.indexOf(self.heat_legend), widget, 0,
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def show_status_message(self, text: str) -> None:
        self.footer_bar.show_message(text)

    _FILTER_BTN_W = 80
    _GROUP_GAP = 12   # between toolbar groups (docs/ui.md 8.17: 12~16px)
    # What a US toggle brings: an index's constituents, not a number of names.
    _US_INDEX_MARKETS = ("NASDAQ 100", "S&P500")
    # (highlight status to show, button label): "" = no status filter. The
    # status values are the ones custom_settings.json stores ("On" = Held,
    # "Tg" = Target; docs/ui.md 1.7).
    _STATUS_FILTER_STATES = (("", tr("종목(전체)", "Stocks (All)")), ("On", tr("종목(보유)", "Stocks (Held)")),
                             ("Tg", tr("종목(관심)", "Stocks (Target)")))

    @classmethod
    def _filter_button(cls, text: str, checked: bool = False) -> QPushButton:
        # checked state: ui/theme.py's QPushButton:checked rule
        return make_button(text, width=cls._FILTER_BTN_W, checkable=True, checked=checked)

    def _unify_button_widths(self) -> None:
        """Give every toolbar button the one width shared with the History
        and Total Assets toolbars (ui.common.toolbar_button_width; user
        direction 2026-11-16): the widest label any of them can show, so no
        label change resizes a button. This tab's labels are registered at
        the bottom of this module."""
        fix_toolbar_widths([*self._market_buttons.values(), self.tg_filter_btn,
                            self.add_ticker_btn, self.signal_btn])

    # ---Markets (docs/ui.md 2.1) ---
    def selected_markets(self) -> list:
        return [m for m in MARKETS if m in self._markets]

    def _saved_markets(self) -> set:
        saved = market_list(self.custom_settings.get("markets"))
        return set(DEFAULT_UNIVERSE_MARKETS) if saved == "ALL" else set(saved)

    def _sync_market_buttons(self):
        for m, btn in self._market_buttons.items():
            btn.setChecked(m in self._markets)

    def _on_market_toggled(self, market: str, checked: bool):
        if not checked and self._markets == {market}:
            self._market_buttons[market].setChecked(True)     # at least one market stays on
            return
        self.set_markets(self._markets | {market} if checked else self._markets - {market})

    def set_markets(self, markets, refilter: bool = True):
        """Switch the markets on/off: remembered in custom_settings.json; a
        market switched off drops its rows (user-added tickers stay, hidden),
        one switched on is fetched unless its rows are already here."""
        picked = market_list(markets)
        markets = set(DEFAULT_UNIVERSE_MARKETS) if picked == "ALL" else set(picked)
        removed = self._markets - markets
        self._markets = markets
        self._sync_market_buttons()
        self.custom_settings["markets"] = self.selected_markets()
        self.save_custom_settings()
        if removed:
            self.all_data = self._rows_for_markets(self.all_data)
            self._sort_all_data()
            self._reload_table()
            self._save_universe_cache()
        if refilter:
            self.filter_table()
        self._fetch_missing_markets()
        self._fetch_index_members()

    def _fetch_missing_markets(self, only=None):
        """Fetch the switched-on markets that have no rows yet (only those
        rows, no indices); `only` limits it to those markets. Waits for a
        running full refresh, which calls this again for the markets switched
        on while it ran (a market that refresh itself failed to load is not
        retried here); a second switch while one fetch runs is picked up when
        it ends."""
        if self._full_running:
            return
        running = getattr(self, "_market_fetch_thread", None)
        if running is not None and running.isRunning():
            self._markets_pending = True
            return
        missing = [m for m in self._missing_markets() if only is None or m in only]
        if not missing:
            return
        for m in missing:
            self.market_status[m] = tr("대기", "Waiting")
        self._market_fetching = list(missing)
        thread = AllDataFetchThread(markets=missing, include_indices=False)
        self._track_thread(thread, "_market_fetch_thread")
        thread.market_progress.connect(self.on_market_progress)
        thread.failed.connect(self._on_market_fetch_failed)
        thread.finished_all.connect(self._on_markets_fetched)
        thread.start()

    def _missing_markets(self) -> list:
        """The switched-on markets with no rows of their own; a user-added
        ticker alone does not make its market "loaded"."""
        added = self._added_tickers()
        present = {x.get("market") for x in self.all_data if x.get("ticker") not in added}
        return [m for m in self.selected_markets() if m not in present]

    def _running_market_fetch(self) -> list:
        """The markets the market-toggle fetch now running is loading."""
        running = getattr(self, "_market_fetch_thread", None)
        return list(getattr(self, "_market_fetching", [])) if running is not None and running.isRunning() else []

    def _on_market_fetch_failed(self, reason: str, parts: list):
        if stale_sender(self, "_market_fetch_thread"):
            return
        self._market_retry |= {p for p in parts if p in MARKETS}     # the tick retries them (auto_update_tick)
        self._market_fetch_failed_at = datetime.now()
        shown = ", ".join(_part_label(p) for p in parts)
        self.status_text_changed.emit(tr(f"{shown}을(를) 불러오지 못했습니다 ({reason}).",
                                         f"Could not load {shown} ({reason})."))
        self.refresh_failed.emit(tr(f"시장 받기: {reason}", f"market fetch: {reason}"))

    def _deleted_tickers(self) -> set:
        """The tickers removed from the universe (custom_settings "deleted"),
        less the index rows: those are no universe members -- the Dashboard's
        market cards read them -- and the row menu no longer offers to remove
        one, so an index removed before (the KOSPI card showed "-" with no
        way back) comes back with the next refresh (code review 2026-12-12 P2)."""
        index_tickers = {ticker for ticker, _color in INDEX_TICKERS.values()}
        return set(self.custom_settings.get("deleted", [])) - index_tickers

    def _added_tickers(self) -> set:
        return {x.get("ticker") for x in self.custom_settings.get("added", [])}

    def _rows_for_markets(self, rows: list) -> list:
        """The rows the switched-on markets keep: index rows, rows of an
        on-market, and user-added tickers (hidden while their market is off).
        A row of an off-market that also belongs to an on-market (`also_in`:
        AAPL in NASDAQ 100 and S&P500) moves under that market instead of
        going."""
        added = self._added_tickers()
        out = []
        for x in rows:
            market = x.get("market")
            if market == "Index" or market in self._markets:
                out.append(x)
                continue
            other = next((m for m in MARKETS if m in self._markets and m in x.get("also_in", ())), None)
            if other is not None:
                x["also_in"] = [market] + [m for m in x.get("also_in", []) if m not in (market, other)]
                x["market"] = other
                use_market_beta(x, other)           # the beta against the index of its new market (8.166)
                out.append(x)
            elif x.get("ticker") in added:
                out.append(x)
        return out

    def _on_markets_fetched(self, data: list):
        """Rows of markets switched on after a refresh, merged in place. A
        name that is already here records the new market in `also_in`."""
        if stale_sender(self, "_market_fetch_thread"):
            return      # retired by a full refresh (review_agy H6/H8)
        # This fetch is over even if its QThread has not quite returned from
        # run() yet (a queued finished_all can arrive first): forget it, so a
        # market switched on meanwhile is fetched below instead of waiting on
        # it forever. The object stays in _tracked_threads for shutdown.
        self._market_fetch_thread = None
        self._market_fetching = []
        deleted = self._deleted_tickers()
        by_ticker = {x.get("ticker"): x for x in self.all_data}
        for x in data:
            old = by_ticker.get(x.get("ticker"))
            market = x.get("market")
            if old is not None and old.get("market") not in ("Index", market):
                if market not in old.get("also_in", []):
                    old.setdefault("also_in", []).append(market)
                merge_market_betas(old, x)
        have = set(by_ticker)
        new = [x for x in data if x.get("market") in self._markets
               and x.get("ticker") not in deleted and x.get("ticker") not in have]
        if new:
            self.all_data.extend(new)
            self._sort_all_data()
            self._reload_table()
            self.filter_table()
            self._save_universe_cache()
            self.update_total_status(prefix=tr(f"{len(new)}행을 불러왔습니다.", f"Loaded {len(new)} rows."))
        self._market_retry &= set(self._missing_markets())     # loaded ones need no retry
        if self._markets_pending:
            self._markets_pending = False
            self._fetch_missing_markets()

    @property
    def _status_filter(self) -> str:
        return self._STATUS_FILTER_STATES[self._status_filter_idx][0]

    def _on_status_filter_clicked(self):
        """Advance the status filter: 종목(전체) -> 종목(보유) -> 종목(관심) -> 종목(전체)."""
        self._set_status_filter((self._status_filter_idx + 1) % len(self._STATUS_FILTER_STATES))
        self.filter_table()

    def _set_status_filter(self, idx: int):
        self._status_filter_idx = idx
        status, label = self._STATUS_FILTER_STATES[idx]
        self.tg_filter_btn.setText(label)
        self.tg_filter_btn.setChecked(bool(status))   # override the click's own toggle

    @staticmethod
    def _read_custom_settings():
        """The saved settings: {} when there is no file, None when the file is
        there but cannot be read or is not a JSON object. Read through
        safe_load_json (what tests replace); a strict parse only tells an
        empty answer from an unreadable file."""
        data = safe_load_json(CUSTOM_SETTINGS_FILE, default={})
        if data and not isinstance(data, dict):
            return None
        if data or not os.path.exists(CUSTOM_SETTINGS_FILE):
            return data or {}
        try:
            with open(CUSTOM_SETTINGS_FILE, encoding="utf-8") as f:
                ok = isinstance(json.load(f), dict)
        except (OSError, ValueError):
            ok = False
        return {} if ok else None

    def load_custom_settings(self):
        """Read custom_settings.json. An unreadable file (a hand edit left a
        trailing comma) is never replaced by the defaults (review fable
        2026-12-13 ui #1: the next save wrote them over it): a re-read keeps the
        settings in memory, and at start the file is set aside as
        custom_settings.json.corrupt-<time> before the defaults are used."""
        data = self._read_custom_settings()
        if data is None:
            if getattr(self, "custom_settings", None) is not None:
                return                       # a re-read: what is in memory stands
            bad = f"{CUSTOM_SETTINGS_FILE}.corrupt-{datetime.now():%Y%m%d_%H%M%S}"
            try:
                os.replace(CUSTOM_SETTINGS_FILE, bad)
                logger.warning("custom_settings.json is unreadable; kept as %s, starting from the defaults", bad)
            except OSError:
                logger.warning("custom_settings.json is unreadable and could not be set aside", exc_info=True)
            data = {}
        self.custom_settings = {"added": [], "deleted": [], "highlights": {}}
        if data:
            data, renamed = migrate_market_keys(data)   # NASDAQ 100 -> 100 (2026-12-10)
            self.custom_settings.update(data)
            if renamed:
                self.save_custom_settings()
            # Column-group and density toggles were removed on 2026-09-19
            # (user direction); drop their saved state so it does not linger.
            # The saved views were removed on 2026-11-19 (docs/ui.md 8.9);
            # user views are no longer read.
            for stale in ("column_groups", "density", "views"):
                self.custom_settings.pop(stale, None)
            # Migration: old array "highlighted" -> dict "highlights"
            if isinstance(self.custom_settings.get("highlighted"), list):
                hl_dict = self.custom_settings.setdefault("highlights", {})
                for t in self.custom_settings["highlighted"]:
                    hl_dict[t] = "Tg"
                del self.custom_settings["highlighted"]
                self.save_custom_settings()

    def save_custom_settings(self):
        try:
            atomic_save_json(CUSTOM_SETTINGS_FILE, self.custom_settings)
        except Exception:  # kept broad: best-effort save; atomic_save_json re-raises whatever failed
            logger.warning("Failed to save custom_settings.json", exc_info=True)

    # ---Index PER / PBR of switched-off markets (docs/ui.md 8.131) ---
    _INDEX_MEMBERS_S = 3600         # members are fetched again after an hour,
    _INDEX_MEMBERS_RETRY_S = 600    # or after ten minutes when that failed

    def _value_indices(self) -> list:
        """apply_index_valuation over the rows here; a market that is switched
        off -- or on with its rows still loading -- counts by the members
        fetched for it. A leftover of an off market (a user-added ticker, a
        NASDAQ 100 name that is also in the S&P 500) never stands for the index."""
        members = {}
        for m in INDEX_MEMBERS.values():
            if m not in self._markets:
                members[m] = self._index_members.get(m, [])
            # Counted as the valuation counts them (`also_in` too): by `market`
            # alone, NASDAQ 100 switched on beside S&P 500 had ~15 rows and was
            # valued from the members fetched while it was off, which no tick
            # updates (review fable 2026-12-13 ui #2).
            elif member_count(self.all_data, m) < MIN_MEMBERS and self._index_members.get(m):
                members[m] = self._index_members[m]
        return apply_index_valuation(self.all_data, members)

    def _fetch_index_members(self):
        """Fetch the members of the switched-off index markets that are due."""
        running = getattr(self, "_index_members_thread", None)
        if running is not None and running.isRunning():
            return          # the next tick picks up what is still due
        now = datetime.now()
        due = [m for m in INDEX_MEMBERS.values()
               if m not in self._markets and now >= self._index_members_due.get(m, now)]
        if not due:
            return
        for m in due:
            self._index_members_due[m] = now + timedelta(seconds=self._INDEX_MEMBERS_RETRY_S)
        thread = IndexMembersThread(due)
        self._track_thread(thread, "_index_members_thread")
        thread.finished_all.connect(self._on_index_members)
        thread.start()

    def _on_index_members(self, fetched: dict):
        if stale_sender(self, "_index_members_thread"):
            return
        self._index_members_thread = None       # over, even if run() has not quite returned
        for m, rows in fetched.items():
            if rows:                            # a failed market keeps its last members
                self._index_members[m] = rows
                self._index_members_due[m] = datetime.now() + timedelta(seconds=self._INDEX_MEMBERS_S)
        changed = self._value_indices()
        if changed:
            self.table.update_changed_rows(self.all_data, set(changed), self.custom_settings.get("highlights", {}))
            self.filter_table()
            self._save_universe_cache()
        self._fetch_index_members()             # a market switched off meanwhile

    # ---Table reload ---
    def _reload_table(self):
        """Rebuild the table from self.all_data. Call after anything that
        replaces all_data wholesale (cache load, add, delete, full refresh)
        -- the incremental lightweight-refresh path has its own leaner
        version in _on_universe_lightweight_loaded. Index/yield/commodity
        rows are ordinary rows here (user direction 2026-09-19; the
        docs/ui.md 2.4 Market rail they used to live in is gone). The index
        rows' PER and PBR are summed again from the rows now here (ui.index_valuation)."""
        self._value_indices()
        self._pending_rows.clear()                    # every row is drawn now
        self.table.load_data(self.all_data, self.custom_settings.get("highlights", {}))

    def showEvent(self, event):  # noqa: N802 -- Qt override
        super().showEvent(event)
        if self._pending_rows:
            rows, self._pending_rows = self._pending_rows, set()
            self._show_changed_rows(rows)

    def _show_changed_rows(self, changed_rows: set) -> None:
        """Redraw the rows a tick changed and filter again, keeping the scroll
        position. Not while the window is up with another tab in front: the
        rows wait in _pending_rows for showEvent. A market-hours tick rebuilt
        ~1,200 rows' cells (~0.23 s of the UI thread) for a table nobody was
        looking at (review fable 2026-12-13 ui #4, docs/ui.md 8.160); all_data,
        the Dashboard's index rows and the footer are kept up to date."""
        if not changed_rows:
            return
        if self.window().isVisible() and not self.isVisible():
            self._pending_rows |= changed_rows
            return
        highlights = self.custom_settings.get("highlights", {})
        v_scroll = self.table.verticalScrollBar().value()
        # Incremental update: only the rows whose price/changes actually
        # changed get their cells rebuilt, PER included (the thread recomputes
        # it from the new price, data.cache.refresh_row_per); unchanged rows
        # are not touched at all, unlike a full load_data().
        self.table.update_changed_rows(self.all_data, changed_rows, highlights)
        self.filter_table()
        # Restore scroll position to prevent jumping
        self.table.verticalScrollBar().setValue(v_scroll)

    def delete_stock(self, ticker):
        reply = QMessageBox.question(
            self, _TITLE,
            tr(f"'{ticker}'을(를) 유니버스에서 제거할까요?", f"Remove '{ticker}' from the universe?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        # Use in-memory settings (no extra disk reload needed)
        if ticker not in self.custom_settings.setdefault("deleted", []):
            self.custom_settings["deleted"].append(ticker)
        self.custom_settings["added"] = [
            x for x in self.custom_settings.get("added", []) if x["ticker"] != ticker
        ]
        self.save_custom_settings()

        self.all_data = [x for x in self.all_data if x.get("ticker", "") != ticker]
        self._reload_table()
        self.filter_table()
        self._save_universe_cache()     # the next start's instant table must not bring it back
        self.update_total_status(prefix=tr(f"'{ticker}'을(를) 삭제했습니다.", f"Deleted '{ticker}'."))

    def toggle_stock(self, ticker):
        """Cycles a ticker's highlight state -/On/Tg (docs/ui.md 1.7: shown
        as the fixed-size blank/Port/Target button in the identity cell,
        which cycles on click; the table's context menu does the same)."""
        highlights = self.custom_settings.setdefault("highlights", {})
        current = highlights.get(ticker, "-")

        if current == "-":
            highlights[ticker] = "On"
        elif current == "On":
            highlights[ticker] = "Tg"
        else:
            highlights.pop(ticker, None)
        # A hand-set status is the user's: selling no longer resets it.
        self.custom_settings.get("auto_held", {}).pop(ticker, None)

        self.save_custom_settings()
        self.table.update_row_status(ticker, highlights.get(ticker, "-"))
        self._refilter_by_status()

    def _refilter_by_status(self) -> None:
        """Re-apply the filters after a status change when the status filter
        (보유 / 관심) is on: a row whose status no longer matches goes, one that
        now matches comes (code review 2026-12-09)."""
        if self._status_filter_idx:
            self.filter_table()

    def sync_held_tickers(self, tickers):
        """Mark the open positions of Trading History 보유 ("On") and undo the
        mark once a position is sold (docs/ui.md 8.48). `auto_held` in
        custom_settings.json keeps, per ticker marked here, the status it had
        before ("-" or "Tg"), which comes back after the sell unless the user
        changed the status in between."""
        highlights = self.custom_settings.setdefault("highlights", {})
        auto = self.custom_settings.setdefault("auto_held", {})
        held = set(tickers)
        changed = []
        released = sorted(set(auto) - held)
        for t in sorted(held):
            if highlights.get(t) != "On":
                auto[t] = highlights.get(t, "-")
                highlights[t] = "On"
                changed.append(t)
        for t in released:
            prev = auto.pop(t)
            if highlights.get(t) == "On":
                if prev == "Tg":
                    highlights[t] = "Tg"
                else:
                    highlights.pop(t, None)
                changed.append(t)
        if not changed and not released:
            return
        self.save_custom_settings()
        self.table.update_row_statuses({t: highlights.get(t, "-") for t in changed})
        self._refilter_by_status()

    def _on_add_ticker_clicked(self):
        dlg = AddTickerDialog(self._add_market, self)
        if dlg.exec() != AddTickerDialog.DialogCode.Accepted:
            return
        market, ticker = dlg.values()
        self._add_market = market
        self.add_ticker(market, ticker)

    def add_ticker(self, market: str, ticker: str):
        """Fetch one name typed in the Add Ticker dialog and add it to the table."""
        ticker = ticker.strip().upper()
        if not ticker:
            return

        self.load_custom_settings()

        existing = {d['ticker'] for d in self.all_data}
        if ticker in existing:
            self.status_text_changed.emit(tr(f"'{ticker}'은(는) 이미 표에 있습니다.",
                                             f"'{ticker}' is already in the table."))
            return

        if ticker in self.custom_settings.get("deleted", []):
            self.custom_settings["deleted"].remove(ticker)
            self.save_custom_settings()

        self.add_ticker_btn.setEnabled(False)
        self.status_text_changed.emit(tr(f"{market}에서 '{ticker}' 받는 중...",
                                         f"Fetching '{ticker}' from {market}..."))

        thread = self._track_thread(SingleStockFetchThread(market, ticker), '_single_fetch_thread')
        thread.finished.connect(self.on_single_stock_loaded)
        thread.start()

    def on_single_stock_loaded(self, result, error, ticker=""):
        """SingleStockFetchThread.finished for the Add button."""
        if stale_sender(self, "_single_fetch_thread"):
            return      # a newer Add replaced this lookup; it re-enables the button
        self._handle_single_stock_loaded(result, error, is_startup=False, ticker_hint=ticker)

    def _on_startup_stock_loaded(self, result, error, ticker=""):
        """SingleStockFetchThread.finished for user-added tickers re-fetched after a
        full refresh (on_finished_all); only a definite "not found" removes the
        ticker from settings (_handle_single_stock_loaded)."""
        self._handle_single_stock_loaded(result, error, is_startup=True, ticker_hint=ticker)

    def _handle_single_stock_loaded(self, result, error, is_startup, ticker_hint):
        if not is_startup:
            self.add_ticker_btn.setEnabled(True)
        if error or result is None:
            if not is_startup:
                self.status_text_changed.emit(tr(f"오류: {error}", f"Error: {error}") if error
                                              else tr("종목을 찾지 못했습니다.", "Stock not found."))
            else:
                label = ticker_hint or (result.get('ticker', '') if result else '?')
                logger.warning("[Startup] Added ticker '%s' failed to load: %s", label, error or "No data returned")
                # Only a definite "not found" (no result and no error text) in a
                # refresh that reported no failure drops the ticker; a timeout or
                # any other error keeps it, with its previous row, for the next
                # refresh (code review 2026-12-09: a network error deleted it).
                if error or self._added_refresh_failed:
                    self._keep_previous_row(label)
                    return
                if label:
                    self.load_custom_settings()
                    added_list = self.custom_settings.get("added", [])
                    new_added = [x for x in added_list if x.get("ticker") != label]
                    if len(new_added) != len(added_list):
                        self.custom_settings["added"] = new_added
                        self.save_custom_settings()
                        logger.info("[Startup] Cleaned up invalid ticker '%s' from custom settings", label)
            return

        self.load_custom_settings()
        ticker = result.get('ticker', '')
        if ticker in self.custom_settings.get("deleted", []):
            return
        if any(x.get('ticker') == ticker for x in self.all_data):
            if not is_startup:
                self.status_text_changed.emit(tr(f"'{ticker}'은(는) 이미 표에 있습니다.",
                                                 f"'{ticker}' is already in the table."))
            return

        target_market = result.get('market', '') or self._add_market
        added_list = self.custom_settings.setdefault("added", [])
        if not any(x.get("ticker") == ticker for x in added_list):
            added_list.append({"market": target_market, "ticker": ticker})
            self.save_custom_settings()

        self.all_data.append(result)
        if is_startup:
            self._startup_render_timer.start()   # (re)arms: one render after the last arrival
            return

        self._sort_all_data()
        self._reload_table()
        self.filter_table()  # restore filter state
        self.update_total_status(prefix=tr(f"'{result.get('name', ticker)}' ({ticker})을(를) 추가했습니다.",
                                                   f"Added '{result.get('name', ticker)}' ({ticker})."))
        self._save_universe_cache()

    def _keep_previous_row(self, ticker: str) -> None:
        """Put back the row a user-added ticker had before this refresh
        (`_prev_data`) when its re-fetch failed, so it does not vanish from
        the table until the next refresh brings it."""
        if not ticker or any(x.get("ticker") == ticker for x in self.all_data):
            return
        if ticker in self.custom_settings.get("deleted", []):
            return
        prev = next((x for x in getattr(self, "_prev_data", []) if x.get("ticker") == ticker), None)
        if prev is not None:
            self.all_data.append(prev)
            self._startup_render_timer.start()

    def _render_startup_batch(self):
        self._sort_all_data()
        self._reload_table()
        self.filter_table()
        self._save_universe_cache()

    def _save_universe_cache(self):
        """Persist ``all_data`` so the next start's instant table already holds
        the user-added tickers. on_finished_all() wrote the cache before those
        were re-fetched, so they were missing until the next full refresh
        (review_agy.md 2.4, 2026-09-29)."""
        if not self.all_data:
            # Never overwrite the last good cache with an empty table (a
            # refresh that fetched nothing and had nothing to fall back on).
            return
        try:
            # paths.UNIVERSE_CACHE_FILE is read here, not imported, so tests can point it elsewhere.
            # Compact (indent=None): json's C encoder, ~30 ms for 1,200 rows on
            # the UI thread instead of ~85 ms indented (perf review 2026-12-12).
            atomic_save_json(paths.UNIVERSE_CACHE_FILE, self.all_data, indent=None)
        except Exception as e:  # kept broad: best-effort save; atomic_save_json re-raises whatever failed
            logger.warning("Error caching universe data: %s", e, exc_info=True)

    @staticmethod
    def _sort_key(item):
        return (
            0 if item.get('is_index') else 1,
            item.get('index_order', 99) if item.get('is_index') else _MARKET_ORDER.get(item.get('market', ''), 99),
            -float(item.get('market_cap', 0) or 0),
        )

    def _order_key(self, item):
        entry = self._signal_order.get(item.get('ticker'))
        if entry is not None:
            return (0, entry[0], entry[1])
        return (1,) + self._sort_key(item)

    def _sort_all_data(self):
        """Index rows first (in their fixed order), then each market by
        market cap descending. While a Trend Score run is pinned
        (_signal_order), its Top rows come first in rank order, then
        its Bottom rows, then everything else in that default order; the
        pinned items get a `signal_tag` label the identity cell shows after
        the market, every other item loses it."""
        order = self._signal_order
        for item in self.all_data:
            entry = order.get(item.get('ticker'))
            if entry is None:
                item.pop('signal_tag', None)
                item.pop('signal_tip', None)
            else:
                item['signal_tag'] = entry[2]
                if len(entry) > 3:
                    item['signal_tip'] = entry[3]
        self.all_data.sort(key=self._order_key)

    def filter_table(self, text=None):
        if text is None:
            text = self.search_input.search_text()
        self.table.apply_col_filters(text, status=self._status_filter, market=self.selected_markets(),
                                     ranges=self._ranges)
        self._update_signal_button()

    # ---Filter state and the 전략 신호 panel's range conditions (docs/ui.md 2.6 / 8.9 / 8.95) ---
    def current_view_state(self) -> dict:
        return normalize_view({"market": self.selected_markets(), "status": self._status_filter,
                               "search": self.search_input.text(), "ranges": self._ranges})

    def apply_view_state(self, state: dict):
        """Set every filter control from a view state and re-filter once."""
        state = normalize_view(state)
        # "ALL" (built-in views, clear filters) leaves the markets as they are.
        if state["market"] != "ALL" and set(state["market"]) != self._markets:
            self.set_markets(state["market"], refilter=False)
        self._status_filter_idx = next(
            (i for i, (s, _) in enumerate(self._STATUS_FILTER_STATES) if s == state["status"]), 0)
        self._set_status_filter(self._status_filter_idx)
        self.search_input.blockSignals(True)
        self.search_input.setText(state["search"])
        self.search_input.blockSignals(False)
        self._ranges = state["ranges"]
        self._ranges_off = {k: b for k, b in self._ranges_off.items() if k not in self._ranges}
        self.filter_table()


    # ---Language switch (docs/ui.md 8.20): MainWindow rebuilds every tab in
    # the new language and carries this state over. Plain values only (the
    # ui classes themselves are re-imported).
    def export_state(self) -> dict:
        return {"all_data": list(self.all_data), "view": self.current_view_state(),
                "picks": self._last_picks, "signal_cache": self._signal_cache,
                "pinned": bool(self._signal_order), "signal_variant": self._signal_variant,
                "ranges_off": dict(self._ranges_off), "add_market": self._add_market,
                "refreshing": self._full_running,
                "index_members": (dict(self._index_members), dict(self._index_members_due)),
                # The full refresh's day and retry spacing: without them the new
                # window ran a full refresh on its first tick (code review 2026-12-09).
                "full_ok_day": self._full_ok_day, "full_started_at": self._full_started_at,
                # The user's column sort (code review 2026-12-12 P2): the new
                # table opened in the data order.
                "sort": self.table.sort_state(),
                # Markets still to fetch: a failed toggle fetch, the one the switch
                # stops now (code review 2026-12-12 P2), and one switched on while
                # that fetch ran (`_markets_pending`, review fable 2026-12-13 ui #3).
                "market_retry": sorted(self._market_retry | set(self._running_market_fetch())
                                       | (set(self._missing_markets()) if self._markets_pending else set()))}

    def import_state(self, state: dict) -> None:
        members, due = state.get("index_members") or ({}, {})
        self._index_members, self._index_members_due = dict(members), dict(due)
        self._market_retry = set(state.get("market_retry") or ())
        if state.get("sort"):
            self.table.set_sort_state(*state["sort"])     # load_data re-applies it
        if state.get("all_data"):
            self.all_data = list(state["all_data"])
            self._sort_all_data()            # also drops the old Top/Bottom tags
            self._reload_table()
        self._ranges_off = normalize_view({"ranges": state.get("ranges_off") or {}})["ranges"]
        self.apply_view_state(state["view"])
        if state.get("signal_cache") is not None:
            self._signal_cache = state["signal_cache"]
        self._signal_variant = state.get("signal_variant", self._signal_variant)
        self._add_market = state.get("add_market", self._add_market)
        self._full_ok_day = state.get("full_ok_day", self._full_ok_day)
        self._full_started_at = state.get("full_started_at", self._full_started_at)
        picks = state.get("picks")
        if picks is not None and state.get("pinned"):
            self._on_signals_finished(picks, "")   # re-pin with tags in the new language
        else:
            self._last_picks = picks               # kept for a later re-pin (review_agy L4)
        if self.all_data and not state.get("refreshing"):
            self._refetch_missing_added()           # re-fetches the old window had in flight

    def _update_signal_button(self):
        """전략 신호's text, check state and tooltip (docs/ui.md 8.95): n counts
        what is on -- the pinned strategy (one) and the ticked conditions."""
        pinned = self._signal_variant if self._signal_order else None
        n = len(self._ranges) + (1 if pinned else 0)
        self.signal_btn.setText(tr(f"전략 신호 ({n})", f"Signals ({n})") if n else tr("전략 신호", "Signals"))
        self.signal_btn.setChecked(bool(n))
        lines = []
        if pinned:
            lines.append(tr(f"전략: {pinned} {signal_api.title(pinned)}", f"Strategy: {pinned} {signal_api.title(pinned)}"))
        on, off = describe_ranges(self._ranges), describe_ranges(self._ranges_off)
        if on:
            lines.append(tr(f"조건: {on}", f"Conditions: {on}"))
        if off:
            lines.append(tr(f"꺼짐: {off}", f"Off: {off}"))
        self.signal_btn.setToolTip("\n".join(lines) or tr(
            "전략: 고른 매매전략의 매수 후보와 매도·회피 신호를 최대 10개씩 표 맨 위에 고정합니다 (KOSPI/KOSDAQ, 연구용 신호).\n"
            "조건: 추가한 범위 조건을 체크 박스로 켜고 끕니다 (켠 조건을 모두 만족하는 종목만 표시).",
            "Strategy: pins the picked strategy's buy candidates and sell / avoid signals, up to ten each, "
            "to the top of the table (KOSPI/KOSDAQ; research signals).\n"
            "Conditions: switch the added range conditions on and off (rows meeting every ticked one show)."))

    def _signal_shown_variant(self):
        """The variant the panel's radios show: the pinned or running one, else None."""
        return self._signal_variant if (self._signal_order or self._signal_running) else None

    def _open_signal_panel(self):
        """The 전략 신호 panel (docs/ui.md 8.95): strategies, then the added conditions."""
        self._update_signal_button()           # undo the click's own toggle
        popup = SignalPanel(self._ranges, self._ranges_off, self._signal_counts(),
                            variants=[(vid, f"{vid}  {signal_api.title(vid)}") for vid in signal_api.variants()],
                            current=self._signal_shown_variant(), busy=self._signal_running)
        popup.changed.connect(self._on_ranges_applied)
        popup.add_requested.connect(self._open_signal_conditions)
        popup.strategy_picked.connect(self._on_signal_check)
        popup.move(self.signal_btn.mapToGlobal(self.signal_btn.rect().bottomLeft()))
        popup.show()
        self._signal_popup = popup             # keep a reference while it is open

    def _signal_counts(self) -> dict:
        """field key -> rows that signal alone would show, within the markets that are on."""
        rows = self.table.all_row_values()
        markets = self.selected_markets()
        return {k: count_matches(rows, {"market": markets, "ranges": {k: b}})
                for k, b in {**self._ranges_off, **self._ranges}.items()}

    def _open_signal_conditions(self):
        """"조건 추가": the condition form as a pop-up dialog. New or edited
        signals come back ticked, untouched unticked ones stay unticked, an
        emptied row is removed; the panel reopens to show the check boxes."""
        dlg = SignalConditionsDialog({**self._ranges_off, **self._ranges}, self)
        if not dlg.exec():
            return
        new = normalize_view({"ranges": dlg.conditions()})["ranges"]
        on = {k: b for k, b in new.items() if self._ranges_off.get(k) != b}
        off = {k: b for k, b in new.items() if k not in on}
        self._on_ranges_applied(on, off)
        self._open_signal_panel()

    def _restore_signals(self):
        saved = self.custom_settings.get("signals")
        if isinstance(saved, dict):
            self._ranges = normalize_view({"ranges": saved.get("on") or {}})["ranges"]
            self._ranges_off = {k: b for k, b in normalize_view({"ranges": saved.get("off") or {}})["ranges"].items()
                                if k not in self._ranges}

    def _on_ranges_applied(self, ranges: dict, off: dict | None = None):
        """The 전략 신호 panel's conditions: `ranges` filter (ticked), `off` are kept
        bounds (unticked). Both are saved in custom_settings.json."""
        self._ranges = normalize_view({"ranges": ranges})["ranges"]
        self._ranges_off = {k: b for k, b in normalize_view({"ranges": off or {}})["ranges"].items()
                            if k not in self._ranges}
        self.custom_settings["signals"] = {"on": self._ranges, "off": self._ranges_off}
        self.save_custom_settings()
        self.filter_table()

    # ---Per-stock MA (20 + 60) ---
    def _on_ma_chart_requested(self, ticker: str):
        """StockTable.ma_chart_requested (double-click/Enter/context menu on
        a row) -- replaces the old per-row 📈 button, which carried its own
        name/market/change_mode via the callback closure; those are looked
        up from all_data instead now."""
        item = next((d for d in self.all_data if d.get('ticker') == ticker), None)
        if item is None:
            return
        self._show_stock_ma(ticker, item.get('name', ticker), item.get('market', ''), item.get('change_mode', 'pct'))

    # ---ATR% chart (docs/ui.md 8.177; the toolbar's period, 8.181) ---
    def _on_atr_chart_requested(self, ticker: str):
        """StockTable.atr_chart_requested: the row's ATR% over the last year,
        for the column's period, in a window of its own, one per ticker. The
        window opens at once with a loading line; AtrHistoryThread fills it. An
        open window is brought forward, and asked again when the table's figure
        has moved to another session since it was filled (code review/codex.md
        2026-12-16 #2) or the column's period is not the one it shows (8.181)."""
        from PyQt6 import sip
        from ui.dialogs import AtrChartDialog
        item = next((d for d in self.all_data if d.get('ticker') == ticker), None)
        if item is None:
            return
        period = self.table.atr_period
        table_date = ((item.get('changes') or {}).get(atr_key(period)) or {}).get('date')
        dialogs = self.__dict__.setdefault("_atr_dialogs", {})
        dlg = dialogs.get(ticker)
        if dlg is not None and not sip.isdeleted(dlg):
            if dlg.isMinimized():
                dlg.showNormal()
            dlg.raise_()
            dlg.activateWindow()
            if dlg.period == period and (dlg.loading or (dlg.shown_date is not None and (
                    not table_date or dlg.shown_date == table_date))):
                return              # still loading, or showing the table's session and period
            # Else: another period, a moved table figure, or a failed answer: asked again.
        else:
            dlg = AtrChartDialog(ticker, item.get('name', ticker), parent=self)
            dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dlg.closed.connect(self._on_atr_dialog_closed)
            dialogs[ticker] = dlg
            dlg.show()
        # Each request has its own serial: a window closed while loading and
        # opened again must not take the first request's answer (codex #1).
        self._atr_serial = self.__dict__.get("_atr_serial", 0) + 1
        dlg.show_loading(self._atr_serial, period)
        self.__dict__.setdefault("_atr_table_dates", {})[self._atr_serial] = table_date
        thread = self._track_thread(AtrHistoryThread(ticker, self._atr_serial, period))
        thread.finished.connect(self._on_atr_history_loaded)
        thread.start()

    def _on_atr_history_loaded(self, data, error: str, ticker: str, serial: int):
        from PyQt6 import sip
        table_date = self.__dict__.get("_atr_table_dates", {}).pop(serial, None)
        dlg = self.__dict__.get("_atr_dialogs", {}).get(ticker)
        if dlg is None or sip.isdeleted(dlg) or dlg.serial != serial:
            return              # closed, or waiting for a later request
        dlg.set_data(data, error, us=not is_kr_code(ticker), table_date=table_date)

    def _on_atr_dialog_closed(self, ticker: str, serial: int):
        """AtrChartDialog.closed: drop the entry -- it held the closed window's
        figure and bars (codex #5) -- unless a newer window took the ticker."""
        dialogs = self.__dict__.get("_atr_dialogs", {})
        dlg = dialogs.get(ticker)
        if dlg is not None and dlg.serial == serial:
            del dialogs[ticker]

    def open_ma_chart(self, ticker: str) -> bool:
        """Open a row's MA chart from outside the table (the Dashboard's index
        cells, docs/ui.md 8.119), as a double-click on its row does. False
        when the Universe has no such row yet (before its first load)."""
        if not any(d.get('ticker') == ticker for d in self.all_data):
            return False
        self._on_ma_chart_requested(ticker)
        return True

    def open_held_chart(self, ticker: str, name: str, market: str) -> None:
        """The MA chart of a stock held in Trading History (docs/ui.md 8.138):
        its Universe row's when there is one, else opened from the trade's
        own name and market. A KR code whose market is not a stock market's
        (ETF, blank) is charted as KOSPI, as the Universe lists KR ETFs."""
        if self.open_ma_chart(ticker):
            return
        if is_kr_code(ticker) and market not in ("KOSPI", "KOSDAQ"):
            market = "KOSPI"
        self._show_stock_ma(ticker, name, market)

    def _on_stock_ma_status(self, msg: str):
        self.status_text_changed.emit(msg)

    # ---AI Stock Report (roadmap 2-1, review.md 2-1) ---
    def _on_ai_report_requested(self, ticker: str):
        item = next((d for d in self.all_data if d.get('ticker') == ticker), None)
        if item is None:
            QMessageBox.warning(self, _TITLE, tr(f"AI 종목 리포트: {ticker}의 데이터를 찾지 못했습니다.",
                                                 f"AI Stock Report: no data found for {ticker}."))
            return
        name = item.get('name', ticker)
        self.status_text_changed.emit(tr(f"{name} ({ticker}) AI 리포트 생성 중...",
                                         f"Generating AI report for {name} ({ticker})..."))
        thread = self._track_thread(GeminiStockReportThread(item))
        thread.finished.connect(self._on_stock_report_ready)
        thread.start()

    def _on_stock_report_ready(self, ticker: str, name: str, result_text: str, error: str):
        if error:
            self.status_text_changed.emit(tr(f"{name} ({ticker}) AI 리포트 생성 실패.",
                                             f"AI report failed for {name} ({ticker})."))
            QMessageBox.warning(self, _TITLE, tr(f"AI 종목 리포트 생성 실패:\n{error}", f"AI Stock Report failed:\n{error}"))
            return
        self.status_text_changed.emit(tr(f"{name} ({ticker}) AI 리포트 준비됨.",
                                         f"AI report ready for {name} ({ticker})."))
        show_stock_report_result(self, ticker, name, result_text)

    # ---"전략 신호": a registered strategy's current lists (strategy.signal_api) ---
    SIGNAL_TOP_N = 10

    def _sync_signal_radios(self, vid):
        """Show `vid` (None = "선택 안 함") on the panel's radios, if one was opened."""
        popup = getattr(self, "_signal_popup", None)
        if popup is not None:
            popup.set_strategy(vid, self._signal_running)

    def _set_signal_running(self, running: bool) -> None:
        """A strategy run is computing: the panel's radios are disabled until
        it ends (the conditions stay usable; the button no longer is disabled)."""
        self._signal_running = running
        self._sync_signal_radios(self._signal_shown_variant())

    def _on_signal_check(self, vid):
        """A radio was picked on the panel: run that strategy (replacing a pinned one), or unpin."""
        if vid is None:
            if self._signal_order:
                self._clear_signals()
            self._sync_signal_radios(None)
            return
        if vid == self._signal_variant and self._signal_order:
            self._sync_signal_radios(vid)        # already pinned: ticking it again keeps it
            return
        self._signal_variant = vid
        self._sync_signal_radios(vid)
        if self._signal_order:
            self._signal_order = {}
            self._apply_signal_order()
        self._on_signal_clicked()

    def _signal_context(self):
        """What an MA chart opened from here gets for its "전략 점검": the
        Universe rows, the shared universe runs, the pinned variant (else the
        default), and this tab's thread bookkeeping."""
        from ui.strategy_check_section import SignalContext
        return SignalContext(items=list(self.all_data), cache=self._signal_cache,
                             default_variant=self._signal_variant if self._signal_order else "",
                             track=self._track_thread, generation=self._signal_cache.generation)

    def _signal_items(self, vid: str) -> list:
        """The rows a run of `vid` takes: the markets its strategy applies to
        (strategy.signal_api.markets), no index/yield/commodity rows."""
        return signal_api.universe_rows(self.all_data, vid)

    def _on_signal_clicked(self):
        """Not pinned -> score the KR rows and pin the Top/Bottom lists to the
        top of the table (the button turns checked when the run succeeds);
        pinned -> unpin and restore the default order."""
        if self._signal_order:
            self._clear_signals()
            return
        self._update_signal_button()        # nothing pinned while it computes
        vid = self._signal_variant
        items = self._signal_items(vid)
        if not items:
            self._sync_signal_radios(None)
            ms = "/".join(signal_api.markets(vid))
            self.status_text_changed.emit(tr(f"전략 신호: 계산할 {ms} 종목이 없습니다 -- 유니버스 시세를 받은 뒤 다시 시도하세요",
                                             f"Signals: no {ms} rows to compute -- try again once the universe has loaded"))
            return
        cached = self._signal_cache.get(vid)
        if cached is not None:                  # today's run (here or from an MA chart's "계산")
            self._on_signals_finished(cached, "")
            return
        self._set_signal_running(True)
        self.status_text_changed.emit(tr(f"{vid} 전략 신호 계산 중 ({len(items)}종목)...",
                                         f"Computing {vid} signals ({len(items)} names)..."))
        thread = self._track_thread(SignalPicksThread(items, vid, n_top=self.SIGNAL_TOP_N,
                                                      generation=self._signal_cache.generation),  # `items`' rows
                                    "_signal_thread")
        thread.progress.connect(self._on_signals_progress)
        thread.finished.connect(self._on_signals_finished)
        thread.start()

    def _on_signals_progress(self, text: str):
        self.status_text_changed.emit(tr(f"전략 신호: {text}", f"Signals: {text}"))

    def _on_signals_finished(self, picks, error: str, variant_id: str = "", generation: int | None = None):
        """`picks`: universe_signals.SignalPicks (None on failure). A run whose
        rows were replaced by a refresh since it started is dropped
        (SignalCache.generation; review_codex.md 2026-11-18 #3). `variant_id` and
        `generation` are SignalPicksThread's echo (spec 9-36); a direct call with a
        cached run passes neither."""
        if getattr(self, "_signal_thread", None) is not None and stale_sender(self, "_signal_thread"):
            return      # a run replaced by a newer one (review_agy H6); a refresh is the generation check's
        self._set_signal_running(False)
        if picks is not None and not self._signal_cache.is_current(generation):
            self._update_signal_button()
            self._sync_signal_radios(None)
            self.status_text_changed.emit(tr(
                f"{picks.variant_id} 전략 신호: 계산 중에 유니버스가 새로 고쳐져 결과를 버렸습니다 -- 다시 누르세요",
                f"{picks.variant_id} signals: the universe was refreshed while computing; result dropped -- press again"))
            return
        if picks is None:
            self._update_signal_button()
            self._sync_signal_radios(None)
            if error != CANCELLED_MESSAGE:
                QMessageBox.warning(self, _TITLE, tr(f"전략 신호 계산 실패:\n{error}", f"Signals failed:\n{error}"))
            self.status_text_changed.emit(tr(f"전략 신호: {error}", f"Signals: {error}"))
            return
        vid = picks.variant_id
        words = signal_api.labels(vid)
        # Short tags so the name stays readable ("A0 상위 1", user direction
        # 2026-11-16); the figure the list is ordered by is on the tooltip.
        order = {}
        for i, s in enumerate(picks.top, 1):
            order[s.ticker] = (0, i, f"{vid} {words.top_tag} {i}", s.value_label)
        for i, s in enumerate(picks.bottom, 1):
            order[s.ticker] = (1, i, f"{vid} {words.bottom_tag} {i}", s.value_label)
        self._signal_order = order
        self._last_picks = picks
        if self._signal_cache.get(vid) is not picks:
            self._signal_cache.put(picks)
        self._signal_variant = vid
        self._sync_signal_radios(vid)
        self._update_signal_button()
        self._apply_signal_order()
        self.status_text_changed.emit(self._signal_status(picks))

    @staticmethod
    def _signal_status(picks) -> str:
        """One status line: what the two lists are, how many met the
        condition, and the market regime when the row uses it."""
        vid = picks.variant_id
        words = signal_api.labels(vid)
        top_what, bottom_what = words.top_what, words.bottom_what
        regime = ""
        if picks.uses_regime and picks.regime_on is not None and words.regime_name:
            regime = (tr(f" · {words.regime_name} 켜짐", f" · {words.regime_name} on") if picks.regime_on else
                      tr(f" · {words.regime_name} 꺼짐: 전략상 신규 매수 보류",
                         f" · {words.regime_name} off: no new entries under this strategy"))
        return tr(
            f"{vid} 전략 신호 {picks.as_of:%Y-%m-%d} 기준: {top_what} {len(picks.top)}/{picks.n_top_candidates}, "
            f"{bottom_what} {len(picks.bottom)}/{picks.n_bottom_candidates} 고정 (유니버스 {picks.n_universe}, "
            f"유동성 통과 {picks.n_liquid}){regime}. 연구용 신호이며 매매 권유가 아닙니다.",
            f"{vid} signals as of {picks.as_of:%Y-%m-%d}: {top_what} {len(picks.top)}/{picks.n_top_candidates}, "
            f"{bottom_what} {len(picks.bottom)}/{picks.n_bottom_candidates} pinned (universe {picks.n_universe}, "
            f"liquid {picks.n_liquid}){regime}. Research signals, not advice.")

    def _on_user_sorted(self):
        """A header click re-sorts the whole table, which would scatter the
        pinned rows; treat it as leaving the Trend Score order (button
        unchecked, tags removed) instead of showing a stale pin. The user's
        sort stays (review_agy.md 2.2, 2026-09-29)."""
        if not self._signal_order:
            return
        self._signal_order = {}
        self._update_signal_button()
        selected = self.table.selected_tickers()
        self._sort_all_data()      # strips the signal_tag tags, default data order
        self._reload_table()       # re-applies the user's sort
        self.filter_table()
        self.table.reselect(selected)   # the reload cleared it (fable 2026-12-15 UI 1)
        self._sync_signal_radios(None)
        self.status_text_changed.emit(tr("전략 신호 순서 해제 (열 정렬).", "Signals order cleared (column sort)."))

    def _on_sort_cleared(self):
        """A third header click cleared the column sort (docs/ui.md 8.168).
        Qt leaves the rows in the last sorted order, so redraw the data order:
        indices, then each market by cap (a pinned signal run was already
        dropped by the first click of that cycle, _on_user_sorted)."""
        selected = self.table.selected_tickers()
        self._sort_all_data()
        self._reload_table()
        self.filter_table()
        self.table.reselect(selected)   # the reload cleared it (fable 2026-12-15 UI 1)
        self.table.scrollToTop()
        self.status_text_changed.emit(tr("열 정렬 해제, 기본 순서로 복원.",
                                         "Column sort cleared; default order restored."))

    def _clear_signals(self):
        self._signal_order = {}
        self._sync_signal_radios(None)
        self._update_signal_button()
        self._apply_signal_order()
        self.status_text_changed.emit(tr("전략 신호 순서 해제, 기본 순서로 복원.",
                                         "Signals order cleared; default order restored."))

    def _apply_signal_order(self):
        """Re-sort all_data (pinned rows first, if any), drop the user's
        column sort so the data order is what shows, and rebuild the table."""
        self._sort_all_data()
        self.table.reset_sort()
        self._reload_table()
        self.filter_table()
        self.table.scrollToTop()

    # A full refresh that failed is retried by the 60 s tick at most this often
    # (a source that stays down would otherwise mean a full fetch every minute).
    _FULL_RETRY_S = 600

    def refresh_data(self):
        self._full_running = True
        self._full_started_at = datetime.now()
        # Rows to fall back on for any part the refresh fails to fetch
        # (docs/ui.md 8.8): a failed refresh used to leave those rows out of
        # the table and the cache, or empty both when the network was down.
        self._prev_data = list(self.all_data)
        self._full_failure = None
        self._signal_cache.bump()      # signal runs started on the old rows are stale from here
        # A 60 s tick or a market-toggle fetch still running would write its
        # copy of the old rows over this refresh (review_agy H8); this refresh
        # covers every market switched on, so a pending toggle fetch goes too.
        retire_thread(self, "_lw_fetch_thread")
        retire_thread(self, "_market_fetch_thread")
        self._markets_pending = False
        self._lw_failure = ""
        # all_data keeps the shown rows until on_finished_all replaces them: the
        # table shows them meanwhile, and a double-click, a delete, a sort or a
        # market switched off read them (code review fable 2026-12-08 ui 3).
        self._refresh_markets = set(self._markets)
        self.market_status = {m: tr("대기", "Waiting") for m in ["Indices"] + self.selected_markets()}
        self.update_status_display()

        self._track_thread(AllDataFetchThread(markets=self.selected_markets()), 'fetch_thread')
        self.fetch_thread.market_loaded.connect(self.on_market_loaded)
        self.fetch_thread.market_progress.connect(self.on_market_progress)
        self.fetch_thread.failed.connect(self._on_full_refresh_failed)
        self.fetch_thread.finished_all.connect(self.on_finished_all)
        self.fetch_thread.start()
        self._fetch_index_members()

        self.refresh_started.emit()

    def auto_update_tick(self):
        """Called every 60s by MainWindow's global auto timer (always on, docs/ui.md 8.162).
        A full refresh when there are no rows, the last full refresh failed
        or it ran on an earlier day (the indicators move with the daily bars;
        there is no refresh button since 2026-12-02); else the prices only."""
        if self._full_running:
            return
        market_fetch = getattr(self, "_market_fetch_thread", None)
        if market_fetch is not None and market_fetch.isRunning():
            return          # rows are being added; the tick's copy would drop them

        now = datetime.now()
        retry_due = self._full_started_at is None or (now - self._full_started_at).total_seconds() >= self._FULL_RETRY_S
        if self.all_data and (self._full_ok_day == now.date() or not retry_due):
            # If all_data is already populated, do a lightweight in-place update for Universe
            if getattr(self, '_lw_fetch_thread', None) is not None and self._lw_fetch_thread.isRunning():
                return
            # A switched-on market whose own fetch failed or was cut short (a
            # language switch) had no rows until the next day's full refresh
            # (code review 2026-12-12 P2): fetch it again, _FULL_RETRY_S apart
            # after a failure. The tick's price update waits for it, as above.
            failed_at = self._market_fetch_failed_at
            retry = [m for m in self._missing_markets() if m in self._market_retry]
            if retry and (failed_at is None or (now - failed_at).total_seconds() >= self._FULL_RETRY_S):
                self._market_fetch_failed_at = None
                self._fetch_missing_markets(only=retry)
                return

            self._lw_failure = ""
            self._track_thread(UniverseLightweightFetchThread(self.all_data), '_lw_fetch_thread')
            self._lw_fetch_thread.failed.connect(self._on_universe_lightweight_failed)
            self._lw_fetch_thread.finished_all.connect(self._on_universe_lightweight_loaded)
            self._lw_fetch_thread.status_message.connect(self.progress_message)
            self._lw_fetch_thread.start()
            self._fetch_index_members()

            self.auto_lightweight_tick.emit()
        else:
            self.refresh_data()

    def _on_universe_lightweight_failed(self, reason: str):
        # Arrives before finished_all (same emitting thread, queued in order).
        if stale_sender(self, "_lw_fetch_thread"):
            return
        self._lw_failure = reason

    # The fields a 60 s tick may change on a row (UniverseLightweightFetchThread,
    # data.cache.refresh_row_per); everything else on the row is left alone.
    # "pulse" / "hy_oas" / "yield_curve": the index rows' market pulse the tick attaches
    # (data.market_pulse, docs/ui.md 8.108) -- copied too, or the Dashboard
    # kept the full refresh's figures all day. "as_of": a close-only index's
    # session (VKOSPI, data.market.refresh_close_only_rows, 8.122), "live" whether
    # that figure is KIS's live one rather than a published close (8.141). "quote_day":
    # the day the row's quote traded, so a new session at an unchanged price
    # still gets its change recomputed (threads.universe_threads._new_quote_day).
    # "cap_price": the price the market cap stands at (data.cache.refresh_row_cap);
    # "reversal_day": the settled session the reversal was brought up to (8.129).
    _LW_FIELDS = ("price", "usd_price", "changes", "trailing_per", "forward_per",
                  "trailing_pbr", "forward_pbr", "pulse", "hy_oas", "yield_curve", "as_of", "live", "quote_day",
                  "market_cap", "usd_market_cap", "cap_price", "reversal_day")

    def _on_universe_lightweight_loaded(self, updated_data):
        if stale_sender(self, "_lw_fetch_thread"):
            return      # retired by a full refresh (review_agy H6/H8)
        reason = getattr(self, "_lw_failure", "")
        if reason:
            # Nothing new arrived: keep the table and the last good update
            # time, and say so (header dot turns red; docs/ui.md 8.7).
            self._lw_failure = ""
            self.status_text_changed.emit(tr(f"자동 갱신 실패: {reason}", f"Auto-update failed: {reason}"))
            self.refresh_failed.emit(reason)
            return
        # UniverseLightweightFetchThread preserves all_data's order/length
        # and only reassigns the _LW_FIELDS of tickers whose price moved
        # (item["changes"] to a freshly-fetched dict); an unchanged item keeps
        # the same objects, so the identity check skips most comparisons.
        if [x.get("ticker") for x in updated_data] != [x.get("ticker") for x in self.all_data]:
            # Rows were added or removed while the tick ran (a market switched
            # on/off, a ticker added): its copy is stale, the next tick redoes it.
            return
        changed_rows = {
            i for i, (old_item, new_item) in enumerate(zip(self.all_data, updated_data))
            if any(old_item.get(k) is not new_item.get(k) and old_item.get(k) != new_item.get(k)
                   for k in self._LW_FIELDS)
        }

        # Copy the tick's fields into the rows in place rather than replacing
        # all_data with the thread's copy: anything else changed on a row while
        # the tick ran (signal_tag, also_in, ...) stays (review_agy H8).
        for i in changed_rows:
            row, new = self.all_data[i], updated_data[i]
            for key in self._LW_FIELDS:
                if key in new:
                    row[key] = new[key]
        # The index rows' PER and PBR follow their members' new prices.
        changed_rows.update(self._value_indices())
        self._show_changed_rows(changed_rows)

        self.update_total_status(tr("가격을 자동 갱신했습니다.", "Auto-updated prices."))
        self.update_last_sync_time()

    def on_market_progress(self, market, current, total):
        if stale_sender(self, "fetch_thread", "_market_fetch_thread"):
            return
        self.market_status[market] = tr(f"불러오는 중 ({current}/{total})", f"Loading ({current}/{total})")
        # The same progress is no longer repeated as a short-lived message: both
        # would sit on the one footer row (docs/ui.md 8.47).
        self.update_status_display()

    def update_status_display(self):
        parts = " | ".join(f"{_part_label(m)}: {s}" for m, s in self.market_status.items())
        self.status_text_changed.emit(tr(f"상태: {parts}", f"Status: {parts}"))

    def update_last_sync_time(self):
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.sync_time_changed.emit(tr(f"갱신: {now_str}", f"Updated: {now_str}"))
        # Every full and light update ends here: the Dashboard gets the index
        # rows it accepted (docs/ui.md 8.76).
        self.index_rows_changed.emit(self.index_rows())

    def index_rows(self) -> list[dict]:
        """Copies of the index rows in all_data -- ticker, price, the change
        table and the market pulse / HY OAS (docs/ui.md 8.108; left out until
        2026-12-08, so the Dashboard's breadth and foreign cards stayed "-") --
        for the Dashboard (docs/ui.md 8.76). Matched by ticker there, never by
        row number or display name."""
        return [{"ticker": r.get("ticker"), "price": r.get("price"), "changes": dict(r.get("changes") or {}),
                 "change_mode": r.get("change_mode", "pct"), "currency": r.get("currency", ""),
                 "pulse": dict(r["pulse"]) if r.get("pulse") else None,
                 "hy_oas": dict(r["hy_oas"]) if r.get("hy_oas") else None,
                 # The US Treasury curves on the US 10Y row (docs/ui.md 8.171).
                 "yield_curve": copy.deepcopy(r["yield_curve"]) if r.get("yield_curve") else None,
                 # The KOSPI / KOSDAQ tPBR / fPBR (index_valuation, 8.36) for the
                 # Dashboard's tooltip (docs/ui.md 8.110).
                 "trailing_pbr": r.get("trailing_pbr"), "forward_pbr": r.get("forward_pbr"),
                 "pbr_basis": dict(r["pbr_basis"]) if r.get("pbr_basis") else None,
                 # A close-only index's session (VKOSPI; docs/ui.md 8.122), and whether its
                 # figure is the live one (8.141).
                 "as_of": r.get("as_of"), "live": bool(r.get("live"))}
                for r in self.all_data if r.get("is_index")]

    def update_total_status(self, prefix=None):
        if prefix is None:
            prefix = tr("데이터를 불러왔습니다.", "Data Loaded.")
        market_counts = Counter(item.get("market", "Unknown") for item in self.all_data)
        order = ["Index", *MARKETS]
        summary_parts = [
            f"{_part_label(m)} {market_counts[m]}" for m in order if m in market_counts
        ] + [
            f"{_part_label(m)} {c}" for m, c in sorted(market_counts.items()) if m not in order
        ]
        summary = ", ".join(summary_parts)
        self.status_text_changed.emit(tr(f"{prefix} 전체 {len(self.all_data)}종목 ({summary})",
                                         f"{prefix} Total {len(self.all_data)} stocks ({summary})"))

    def on_market_loaded(self, market, data):
        if stale_sender(self, "fetch_thread"):
            return
        self.market_status[market] = tr(f"완료({len(data)})", f"Done({len(data)})")
        self.update_status_display()

    _PART_MARKET = {"Indices": "Index", **{m: m for m in MARKETS}}

    def _on_full_refresh_failed(self, reason: str, parts: list):
        # Arrives before finished_all (same emitting thread, queued in order).
        if stale_sender(self, "fetch_thread"):
            return
        self._full_failure = (reason, parts)

    def _with_previous_rows(self, all_data: list, parts: list) -> list:
        """all_data plus the previous refresh's rows for the parts that
        failed this time (by market), so a failed market keeps its last
        known rows instead of disappearing."""
        markets = {self._PART_MARKET[p] for p in parts if p in self._PART_MARKET}
        have = {x.get("ticker") for x in all_data}
        kept = [x for x in getattr(self, "_prev_data", [])
                if x.get("market") in markets and x.get("ticker") not in have]
        return all_data + kept

    def _with_previous_indices(self, all_data: list) -> list:
        """all_data plus the previous row of each index this refresh brought no
        row for: one index failing is no failed part, and its row used to go
        missing until the next day's refresh (docs/ui.md 8.136). The 60 s tick
        updates the kept row. An index that never had a row (VKOSPI without a
        KRX key) is not a failure either, so nothing is retried for it."""
        known = {ticker for ticker, _color in INDEX_TICKERS.values()}
        have = {x.get("ticker") for x in all_data}
        kept = [x for x in getattr(self, "_prev_data", [])
                if x.get("is_index") and x.get("ticker") in known and x.get("ticker") not in have]
        if kept:
            logger.warning("Index rows kept from the previous refresh: %s", ", ".join(x["ticker"] for x in kept))
        return all_data + kept

    def _refetch_missing_added(self, added=None, deleted=None) -> None:
        """Fetch each user-added ticker (not deleted) that has no row yet. Also
        run after a language switch (import_state): one that switched while the
        refresh's re-fetches ran left them out of the new window for the day
        (review fable 2026-12-13 ui #3). Idempotent: rows present are skipped."""
        added = self.custom_settings.get("added", []) if added is None else added
        deleted = self._deleted_tickers() if deleted is None else deleted
        existing = {x.get("ticker") for x in self.all_data}
        for item in added:
            if item["ticker"] in existing or item["ticker"] in deleted:
                continue
            thread = self._track_thread(SingleStockFetchThread(item["market"], item["ticker"]))
            thread.finished.connect(self._on_startup_stock_loaded)
            thread.start()

    def on_finished_all(self, all_data):
        if stale_sender(self, "fetch_thread"):
            return      # a refresh replaced by a newer one; that one clears _full_running
        failure = getattr(self, "_full_failure", None)
        self._full_failure = None
        self._added_refresh_failed = bool(failure)
        try:
            self.load_custom_settings()
            deleted = self._deleted_tickers()
            added = self.custom_settings.get("added", [])

            if failure:
                all_data = self._with_previous_rows(all_data, failure[1])
            all_data = self._with_previous_indices(all_data)
            # A market switched off while the refresh ran: its rows go
            # (user-added tickers stay, hidden by the market filter).
            filtered_data = self._rows_for_markets(
                [x for x in all_data if x.get("ticker", "") not in deleted])

            self.all_data = filtered_data
            # New prices: universe runs are recomputed on demand (a pinned run stays as it was shown).
            self._signal_cache.clear(keep=self._last_picks if self._signal_order else None)
            self._sort_all_data()      # keeps a pinned Trend Score run on top
            self._reload_table()
            self.filter_table()
            if failure:
                reason, parts = failure
                shown = ", ".join(_part_label(p) for p in parts)
                self.update_total_status(prefix=tr(f"갱신 실패 ({reason}). {shown}은(는) 이전 행을 유지했습니다.",
                                                   f"Refresh failed ({reason}); kept the previous rows for "
                                                   f"{shown}."))
                self.refresh_failed.emit(tr(f"전체 갱신: {reason}", f"full refresh: {reason}"))
            else:
                self.update_total_status()
                self.update_last_sync_time()
                self._full_ok_day = datetime.now().date()

            # Cache the newly fetched data (the user-added tickers below are
            # appended by _render_startup_batch, which saves again)
            self._save_universe_cache()

            self._refetch_missing_added(added, deleted)

        except Exception as e:  # boundary: Qt slot handling a finished fetch
            logger.error("Data sort/load error in on_finished_all", exc_info=True)
            self.status_text_changed.emit(tr(f"데이터 정렬/불러오기 오류: {e}", f"Data sort/load error: {e}"))
        finally:
            self._full_running = False
            # a market switched on while the refresh ran
            self._fetch_missing_markets(only=self._markets - getattr(self, "_refresh_markets", self._markets))


# Every label this tab's toolbar buttons can show (the shared toolbar width,
# ui.common.toolbar_button_width): market toggles, the status cycle, "전략 신호 (n)".
register_toolbar_labels(
    *(label.replace("&", "&&") for label in MARKETS.values()),
    *(label for _, label in UniverseTab._STATUS_FILTER_STATES),
    tr("종목 추가", "Add Ticker"), tr("전략 신호", "Signals"), tr("전략 신호 (99)", "Signals (99)"),
)
