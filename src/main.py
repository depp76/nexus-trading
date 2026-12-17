import sys
import os
import threading
from datetime import datetime
from dotenv import load_dotenv
import trade_db
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QTabWidget,
    QMessageBox,
)
from PyQt6.QtCore import Qt, QDeadlineTimer, QTimer, QTranslator, QLibraryInfo
from PyQt6.QtGui import QFont, QShortcut, QKeySequence

# The UI language must be set before any ui module is imported: module-level
# label constants are built with i18n.tr() at import time (docs/ui.md 8.20).
# A switch at run time re-imports the ui/threads modules (_reload_ui_modules).
import importlib
import i18n
import qsettings_migration
qsettings_migration.migrate()      # once: the QSettings language / 예수금 into app_settings.json (roadmap 4-1)
i18n.load_language()
from i18n import tr

import paths
from paths import ENV_FILE, APP_LOG_FILE
from ui.common import (
    create_font,
    apply_matplotlib_font,
    FONT_FAMILY_CSS,
    FONT_TITLE,
    FONT_HEADING,
    FONT_BODY,
    cancel_thread,
    retire_when_idle,
    refresh_state,
    ms_to_next_minute,
    fallback_text,
    RefreshFailures,
    ProgressLabel,
    EqualWidthTabBar,
)
from ui.language_switch import LanguageSwitch
from ui.theme import app_qss, app_palette, apply_matplotlib_theme, TEXT_EMPTY
from ui.colors import OK, WARN, DANGER
from ui.dart_sync_thread import DartAutoSync

load_dotenv(ENV_FILE)

import logging
import logging.handlers
logging.getLogger('matplotlib.font_manager').setLevel(logging.ERROR)
logger = logging.getLogger(__name__)  # module-level logger for main.py

# app.log rotation: 5 MB per file, three old files kept (review_agy M1).
_LOG_MAX_BYTES = 5 * 1024 * 1024
_LOG_BACKUPS = 3


def setup_logging(log_file: str = APP_LOG_FILE) -> None:
    """Structured logging for the app, called from the entry point only, so
    importing this module (tests) never opens the real app.log (review_agy M1).

    Root logger at INFO: WARNING+ goes to both app.log and the console, and INFO
    (e.g. _HIST_CACHE hit/miss stats, auto-backup completion) goes to app.log only.
    Leaving the root at DEBUG would make every third-party library's debug records
    get built and then thrown away by the handlers (roadmap 6-1a)."""
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=_LOG_MAX_BYTES, backupCount=_LOG_BACKUPS, encoding="utf-8")
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(logging.WARNING)
    stream_handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=[file_handler, stream_handler], force=True)


def _log_unhandled_exception(exc_type, exc_value, exc_tb) -> None:
    """sys.excepthook: under PyQt6 an exception that escapes a slot reaches
    this hook and, with the default hook, aborts the whole app. Log it with its
    traceback to app.log and keep running. Ctrl+C (KeyboardInterrupt) still
    goes to the default hook so the console behaves as usual."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        return
    logger.critical("Unhandled exception (the app keeps running)",
                    exc_info=(exc_type, exc_value, exc_tb))


def _log_thread_exception(args) -> None:
    """threading.excepthook: an exception that escapes a Python worker thread
    (ThreadPoolExecutor workers excluded -- they keep theirs in the future)."""
    if args.exc_type is SystemExit:
        return
    name = getattr(args.thread, "name", "?")
    logger.critical("Unhandled exception in thread %s", name,
                    exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def install_exception_hooks() -> None:
    """Called at start-up, before the event loop (QApplication.exec)."""
    sys.excepthook = _log_unhandled_exception
    threading.excepthook = _log_thread_exception


# --- Phase 3-1: split out to the threads/ package ---
from threads.fetch_threads import AutoBackupThread

# --- Phase 4: split out to ui/history_tab.py, ui/assets_tab.py ---
from ui.history_tab import TradingHistoryTab
from ui.assets_tab import TradingRecordTab
from ui.dashboard_tab import DashboardTab

# --- Phase 5: split out to ui/universe_tab.py ---
from ui.universe_tab import UniverseTab

# Strategy research tab (re-introduced 2026-09-28 with strategy.trend_following v03)
from ui.strategy_tab import StrategyTab

# Every name main.py takes from the ui/threads packages. A language switch
# drops those packages from sys.modules, imports them again (their module-level
# tr() constants come out in the new language) and rebinds these names, so the
# MainWindow built next uses the fresh modules (docs/ui.md 8.20).
_UI_NAMES = {
    "ui.common": ("create_font", "apply_matplotlib_font", "FONT_FAMILY_CSS", "FONT_TITLE", "FONT_HEADING",
                  "FONT_BODY", "cancel_thread", "retire_when_idle", "refresh_state", "ms_to_next_minute", "fallback_text", "RefreshFailures",
                  "ProgressLabel", "EqualWidthTabBar"),
    "ui.language_switch": ("LanguageSwitch",),
    "ui.theme": ("app_qss", "app_palette", "apply_matplotlib_theme", "TEXT_EMPTY"),
    "ui.colors": ("OK", "WARN", "DANGER"),
    "ui.dart_sync_thread": ("DartAutoSync",),
    "threads.fetch_threads": ("AutoBackupThread",),
    "ui.history_tab": ("TradingHistoryTab",),
    "ui.assets_tab": ("TradingRecordTab",),
    "ui.dashboard_tab": ("DashboardTab",),
    "ui.universe_tab": ("UniverseTab",),
    "ui.strategy_tab": ("StrategyTab",),
}
_RELOAD_PACKAGES = ("ui", "threads")


def _reload_ui_modules() -> None:
    for name in list(sys.modules):
        if any(name == pkg or name.startswith(pkg + ".") for pkg in _RELOAD_PACKAGES):
            del sys.modules[name]
    importlib.invalidate_caches()
    g = globals()
    for mod_name, names in _UI_NAMES.items():
        mod = importlib.import_module(mod_name)
        for n in names:
            g[n] = getattr(mod, n)


def _install_qt_translator(app) -> None:
    """Qt's own buttons and dialogs (message-box Yes/No, input and file
    dialogs) in Korean, like the app's labels (docs/ui.md 8.11); English needs
    no translator. Called at start and on every language switch."""
    old = getattr(app, "_nexus_qt_translator", None)
    if old is not None:
        app.removeTranslator(old)
        app._nexus_qt_translator = None
    if i18n.language() == "ko":
        t = QTranslator(app)
        if t.load("qtbase_ko", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
            app.installTranslator(t)
            app._nexus_qt_translator = t


def switch_language(old: "MainWindow", lang: str) -> "MainWindow":
    """Rebuild the main window in `lang` without restarting the app
    (docs/ui.md 8.20): save the language, carry each tab's state over, ask the
    old window's work to stop, re-import the ui modules, build a new window and
    retire the old one once its workers have finished. Nothing waits on the UI
    thread and no worker is killed: the old window is hidden at once and
    destroyed after its last worker ends (review_codex.md 2026-11-18 #2; it
    used to wait up to 2 s per thread here and then terminate() it). Data
    caches (data.*) and the database are untouched.

    A second call for a window already replaced (two flag clicks queued
    before the first switch ran) does nothing and returns that window
    (review_agy H16)."""
    if old._retired or old._replaced:
        return old
    old._replaced = True
    app = QApplication.instance()
    state = old.export_state()
    # The old tab's MA charts go first, so their workers are cancelled and
    # counted among the old window's pending threads (review_agy H9).
    old.universe_tab.close_chart_dialogs()
    # The yield-curve window too: a child window outlives its hidden parent and
    # would stay in the old language, fed by nothing (fable 2026-12-15 dashboard 2);
    # the new Dashboard reopens it (export_state's "curve_open").
    old.dashboard_tab.close_curve_dialog()
    pending = old.request_stop_background_work()
    i18n.save_language(lang)
    i18n.set_language(lang)
    if trade_db.read_only_reason():
        make_desktop_read_only()       # the hint in the new language
    _install_qt_translator(app)
    _reload_ui_modules()
    new = MainWindow(initial_refresh=False, run_backup=False)
    new.import_state(state)
    if state["maximized"]:
        new.showMaximized()
    else:
        new.show()
    app._nexus_main_window = new      # the only strong reference to the live window
    retire_when_idle(app, old, pending)
    return new


class MainWindow(QMainWindow):
    def __init__(self, initial_refresh: bool = True, run_backup: bool = True):
        """`initial_refresh` / `run_backup` are False when a language switch
        rebuilds the window: the old window's data is carried over instead."""
        super().__init__()
        self._retired = False
        self._replaced = False          # set by switch_language once a new window is built for it
        self._switch_queued = False     # a language switch is queued (_on_language_requested)
        self.setWindowTitle("Nexus Trading")
        self.resize(1100, 850)

        central_widget = QWidget()
        # A click on the header or any empty background takes focus, so a
        # table's selection that clears on focus-out (Trading History,
        # ui.common.clear_selection_on_outside_click) also clears there,
        # not only inside its own tab (review 2026-11-15 #11).
        central_widget.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)

        main_layout.addLayout(self._build_header())
        self._build_tabs(main_layout)
        self._wire_tabs()

        if initial_refresh:
            self.universe_tab.refresh_data()
            # KIS 조회 once at start (user direction 2026-12-02, docs/ui.md 8.28),
            # after the event loop is up so a preview opens over the shown window.
            QTimer.singleShot(0, self.trading_history_tab.run_startup_kis_sync)

        self._install_tab_shortcuts()
        self._start_auto_backup(run_backup)
        self._arm_dart_sync(wait_for_universe=initial_refresh)

    def _build_header(self) -> QHBoxLayout:
        """App title; also builds the refresh status and language flags
        (`self._status_corner`, placed on the tab row by _build_tabs: user
        direction 2026-11-16, level with the Trading Universe tab) and creates
        the auto-refresh and indicator timers and turns auto-refresh on."""
        header_layout = QHBoxLayout()
        # App title + subtitle (docs/ui.md 8.16): the largest text on screen.
        title_label = QLabel("Nexus Trading")
        title_label.setObjectName("appTitle")
        title_label.setFont(create_font(FONT_TITLE, QFont.Weight.Bold))
        header_layout.addWidget(title_label)
        subtitle_label = QLabel("Portfolio Management")
        subtitle_label.setObjectName("appSubtitle")
        subtitle_label.setFont(create_font(FONT_HEADING, style_name="Semilight"))
        header_layout.addSpacing(8)
        header_layout.addWidget(subtitle_label, 0, Qt.AlignmentFlag.AlignBottom)

        header_layout.addStretch()

        # Global Auto Timer: always on (docs/ui.md 8.162; the "자동 갱신" check box
        # that could stop it was removed). It ticks on the minute, at xx:00
        # (8.178): single-shot, re-armed at each tick for the next minute's
        # turn, so the ticks do not drift with the time the tick itself takes.
        # The first tick is the first turn at least a second after the start,
        # which runs its own full refresh.
        self.global_auto_timer = QTimer(self)
        self.global_auto_timer.setSingleShot(True)
        self.global_auto_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.global_auto_timer.timeout.connect(self._on_auto_timer_fired)

        # Refresh status + language flags: one widget, the tab bar's
        # top-right corner (same height as the Trading Universe tab).
        self._status_corner = QWidget()
        status_layout = QHBoxLayout(self._status_corner)
        status_layout.setContentsMargins(0, 0, 4, 2)
        self._build_refresh_status(status_layout)
        status_layout.addSpacing(14)
        # UI language flags (docs/ui.md 8.20).
        self.language_switch = LanguageSwitch()
        self.language_switch.language_requested.connect(self._on_language_requested)
        status_layout.addWidget(self.language_switch)
        # Re-evaluates "late" between updates.
        self._indicator_timer = QTimer(self)
        self._indicator_timer.setInterval(15000)
        self._indicator_timer.timeout.connect(self._update_refresh_indicator)
        self._indicator_timer.start()

        self._arm_auto_timer()
        self._update_refresh_indicator()
        return header_layout

    def _build_refresh_status(self, header_layout: QHBoxLayout) -> None:
        # Refresh status, all in one place on the header (docs/ui.md 1.10 /
        # 8.4): state dot . last update time. The dot is OK while updates
        # arrive, WARN once the last one is older than two intervals. The
        # on/off check box between them was removed in 8.162: updates always run.
        self._last_sync_at = None
        # Active failure per source, cleared by that source's next success.
        self._failures = RefreshFailures()
        self._refresh_dot = QLabel("●")
        self._refresh_dot.setFont(create_font(FONT_BODY))
        header_layout.addWidget(self._refresh_dot)
        self.update_time_label = QLabel(tr("최근 갱신 -", "last -"))
        self.update_time_label.setObjectName("faint")
        self.update_time_label.setFont(create_font(FONT_BODY, style_name="Semilight"))
        header_layout.addSpacing(6)
        header_layout.addWidget(self.update_time_label)
        # Background-fetch progress, fixed width so nothing moves (docs/ui.md 8.56).
        self.progress_label = ProgressLabel()
        header_layout.addSpacing(10)
        header_layout.addWidget(self.progress_label)
        # DART auto collection state, right of the refresh time (docs/ui.md 8.33).
        self.dart_sync = DartAutoSync()
        header_layout.addSpacing(10)
        header_layout.addWidget(self.dart_sync.label)

    def _build_tabs(self, main_layout: QVBoxLayout) -> None:
        # Tab System
        self.tabs = QTabWidget()
        self.tabs.setObjectName("MainTabs")
        # Trading Universe ~ Strategy all one width (user direction 2026-11-16).
        self.tabs.setTabBar(EqualWidthTabBar())
        # Refresh status and language flags on the tab row, right end.
        self.tabs.setCornerWidget(self._status_corner, Qt.Corner.TopRightCorner)
        main_layout.addWidget(self.tabs)

        # Schema + one-time JSON migrations before any tab reads the DB.
        trade_db.init_db()

        # 0. Dashboard, the first tab and the one the app opens on (user
        # direction 2026-12-04, docs/ui.md 8.76): read-only, fed by the
        # Universe's index rows and Total Asset's result (wired below).
        self.dashboard_tab = DashboardTab()
        self.tabs.addTab(self.dashboard_tab, "Dashboard")

        # 1. Trading Universe Tab
        self.universe_tab = UniverseTab()
        self.tabs.addTab(self.universe_tab, "Trading Universe")

        # 2. Trading History Tab
        self.trading_history_tab = TradingHistoryTab()
        self.tabs.addTab(self.trading_history_tab, "Trading History")

        # 3. Total Assets Tab: rebuilt from the cash-flow ledger, the trades and
        # daily closes (docs/ui.md 8.44; the "Asset Trend" tab merged into it
        # on 2026-12-02).
        self.trading_record_tab = TradingRecordTab()
        self.tabs.addTab(self.trading_record_tab, "Total Asset")

        # The cash-flow ledger (docs/ui.md 8.39) was a "Cash Flow" tab until
        # 2026-12-02; it is Trading History's 입출금 장부 window now (8.43).

        # 4. Strategy Tab (research backtests; strategy.trend_following, spec v03).
        # Rebuilt from scratch on 2026-09-28 after the old strategy layer was reset.
        self.strategy_tab = StrategyTab()
        self.tabs.addTab(self.strategy_tab, "Strategy")

    def _wire_tabs(self) -> None:
        """Cross-tab and tab -> window signals, with the history load
        between them (original order)."""
        # The cash check after a KIS 조회 runs on Total Asset, which owns the ledger (docs/ui.md 8.66).
        self.trading_history_tab.cash_check_requested.connect(self.trading_record_tab.run_cash_check)
        self.trading_history_tab.trades_changed.connect(self.trading_record_tab.on_trades_changed)
        self.trading_history_tab.status_message.connect(self._on_thread_status_message)
        self.trading_record_tab.status_message.connect(self._on_thread_status_message)
        # Fetch progress goes to the header, not the footer row (docs/ui.md 8.56).
        for tab in (self.universe_tab, self.trading_history_tab, self.trading_record_tab):
            tab.progress_message.connect(self.progress_label.show_progress)

        # No window status bar since 2026-12-03 (docs/ui.md 8.47): short-lived
        # progress and result text goes to the shown tab's footer row, beside
        # that tab's lasting status line, so the tables get the bar's height.

        # Load Trading History from the database (primary source).
        self.trading_history_tab.load_from_db()

        # Wire Trading Universe tab -> header refresh status / footer messages /
        # cross-tab triggers (its status_text_changed goes to its own footer).
        self.universe_tab.sync_time_changed.connect(self._on_sync_time)
        self.universe_tab.refresh_failed.connect(self._on_universe_failed)
        self.trading_history_tab.price_refresh_failed.connect(self._on_history_failed)
        self.trading_history_tab.price_refresh_ok.connect(self._on_history_ok)
        self.universe_tab.status_message.connect(self._on_thread_status_message)
        self.universe_tab.refresh_started.connect(self.trading_history_tab._reload_current)
        self.universe_tab.auto_lightweight_tick.connect(self.trading_history_tab._start_realtime_price_update)
        # Total Assets' 종목별 row -> that stock's trades in Trading History (docs/ui.md 8.52).
        self.trading_record_tab.show_trades_requested.connect(self._show_stock_trades)
        # Open positions are 보유 in Trading Universe (docs/ui.md 8.48): the
        # load above ran before this connection, so sync once by hand.
        self.trading_history_tab.held_tickers_changed.connect(self.universe_tab.sync_held_tickers)
        self.universe_tab.sync_held_tickers(self.trading_history_tab.held_tickers())
        # A held stock's row in Trading History opens its MA chart (docs/ui.md 8.138).
        self.trading_history_tab.ma_chart_requested.connect(self.universe_tab.open_held_chart)
        self._wire_dashboard()

    def _wire_dashboard(self) -> None:
        """The Dashboard reads what the Universe and Total Asset computed
        (docs/ui.md 8.76): no fetch or timer of its own."""
        dash = self.dashboard_tab
        self.universe_tab.index_rows_changed.connect(dash.set_index_rows)
        self.universe_tab.refresh_failed.connect(dash.set_market_failed)
        self.trading_record_tab.result_ready.connect(dash.set_asset_result)
        self.trading_record_tab.result_failed.connect(dash.set_asset_failed)
        dash.assets_needed.connect(self.trading_record_tab.ensure_loaded)
        dash.open_tab_requested.connect(self._open_tab)
        # 원금 / 출금 on the Dashboard open Total Asset's ledger window (docs/ui.md 8.77).
        dash.ledger_requested.connect(self.trading_record_tab.open_cash_ledger)
        # An index cell opens that index's MA chart, as its Universe row does (docs/ui.md 8.119).
        dash.ma_chart_requested.connect(self._open_index_chart)
        dash.status_message.connect(self._on_thread_status_message)
        # The Universe loaded its cache before this connection: hand those rows over once.
        if self.universe_tab.index_rows():
            dash.set_index_rows(self.universe_tab.index_rows())

    def _open_index_chart(self, ticker: str) -> None:
        if not self.universe_tab.open_ma_chart(ticker):
            self.dashboard_tab.show_status_message(tr("시세를 아직 받지 못해 차트를 열 수 없습니다",
                                                      "No quotes yet: the chart cannot open"))

    def _open_tab(self, name: str) -> None:
        tab = {"universe": self.universe_tab, "assets": self.trading_record_tab}.get(name)
        if tab is not None:
            self.tabs.setCurrentWidget(tab)

    def _show_stock_trades(self, ticker: str) -> None:
        self.tabs.setCurrentWidget(self.trading_history_tab)
        self.trading_history_tab.show_stock_trades(ticker)

    def _install_tab_shortcuts(self) -> None:
        # ---Tab movement shortcuts (Ctrl+Tab / Ctrl+Shift+Tab) ---
        # QShortcut(WindowShortcut) works across the entire window regardless of focus position
        sc_next = QShortcut(QKeySequence("Ctrl+Tab"), self)
        sc_next.setContext(Qt.ShortcutContext.WindowShortcut)
        sc_next.activated.connect(self._tab_next)

        sc_prev = QShortcut(QKeySequence("Ctrl+Shift+Tab"), self)
        sc_prev.setContext(Qt.ShortcutContext.WindowShortcut)
        sc_prev.activated.connect(self._tab_prev)

    def _arm_dart_sync(self, wait_for_universe: bool) -> None:
        """DART collection in the background (docs/dart_db_plan_2026-11-26.md 11,
        docs/ui.md 8.33): first run once the Universe's first refresh has ended
        and 10 s have passed; off with custom_settings.json dart_auto_sync."""
        self.dart_sync.enabled = bool(self.universe_tab.custom_settings.get("dart_auto_sync", True))
        self.dart_sync.label.setVisible(self.dart_sync.enabled)
        self.universe_tab.sync_time_changed.connect(self.dart_sync.on_universe_refreshed)
        self.universe_tab.refresh_failed.connect(self.dart_sync.on_universe_refreshed)
        self.dart_sync.status_message.connect(self._on_thread_status_message)
        # The API-limit line sits in the Universe footer row (docs/ui.md 8.47):
        # the collection goes through the Universe stocks.
        self.universe_tab.add_footer_widget(self.dart_sync.limit_label)
        self.dart_sync.arm(universe_ready=not wait_for_universe)

    def _start_auto_backup(self, run_backup: bool) -> None:
        # Automatic backup of portfolio.db (trades + asset snapshots) + custom_settings.json (roadmap 2-4).
        # Runs in the background so it never blocks startup.
        self._auto_backup_thread = None
        if run_backup:
            self._auto_backup_thread = AutoBackupThread()
            self._auto_backup_thread.backup_done.connect(self._on_thread_status_message)
            self._auto_backup_thread.start()

    # ---Language switch without a restart (docs/ui.md 8.20) ---
    def _on_language_requested(self, lang: str) -> None:
        """Switch at once; only a running backtest asks first, since it is
        stopped (its last finished result is carried over and redrawn)."""
        if self.strategy_tab.is_running():
            answer = QMessageBox.question(
                self, "Nexus Trading",
                tr("진행 중인 백테스트를 멈추고 언어를 바꿀까요?",
                   "Stop the running backtest and switch the language?"))
            if answer != QMessageBox.StandardButton.Yes:
                self.language_switch.reset()
                return
        if self._replaced or self._switch_queued:
            return      # a switch is already on its way (review_agy H16)
        self._switch_queued = True
        # Leave this click handler before the window that owns it is replaced.
        QTimer.singleShot(0, lambda: switch_language(self, lang))

    def export_state(self) -> dict:
        return {
            "geometry": self.saveGeometry(), "maximized": self.isMaximized(),
            "tab": self.tabs.currentIndex(),
            "last_sync_at": self._last_sync_at,
            "failures": dict(self._failures._by_source),
            "dart": self.dart_sync.export_state(),
            "universe": self.universe_tab.export_state(),
            "history": self.trading_history_tab.export_state(),
            "assets": self.trading_record_tab.export_state(),
            "dashboard": self.dashboard_tab.export_state(),
            "strategy": self.strategy_tab.export_state(),
        }

    def import_state(self, state: dict) -> None:
        self.restoreGeometry(state["geometry"])
        self.tabs.setCurrentIndex(state["tab"])
        if state["last_sync_at"] is not None:
            self._last_sync_at = state["last_sync_at"]
            self._show_last_sync()
        for source, (at, reason) in (state.get("failures") or {}).items():
            self._failures.fail(source, reason, at)      # the header dot stays red (review_agy L4)
        self._update_refresh_indicator()
        self.dart_sync.import_state(state.get("dart"))
        self.trading_history_tab.import_state(state["history"])
        self.trading_record_tab.import_state(state["assets"])
        self.dashboard_tab.import_state(state.get("dashboard"))
        self.strategy_tab.import_state(state["strategy"])
        self.universe_tab.import_state(state["universe"])
        if state["universe"].get("refreshing"):
            self.universe_tab.refresh_data()     # the old window's refresh was stopped midway

    def _threads_to_stop(self) -> list:
        threads = []
        if self._auto_backup_thread is not None:
            threads.append(self._auto_backup_thread)
        if hasattr(self, "dart_sync"):
            threads.extend(self.dart_sync.threads())
        for tab in ("dashboard_tab", "universe_tab", "trading_history_tab", "trading_record_tab", "strategy_tab"):
            if hasattr(self, tab):
                threads.extend(getattr(self, tab).collect_threads_to_stop())
        return threads + list(getattr(self, "_pending_threads", []))

    def request_stop_background_work(self) -> list:
        """Stop the timers and ask every running worker to stop, without
        waiting: cancellable workers exit at their next check, the rest (the
        backup, a data fetch) run to the end. Their signals are blocked so a
        late result never reaches this window. Returns the running threads."""
        self.global_auto_timer.stop()
        self._indicator_timer.stop()
        self.dart_sync.stop()
        running = []
        for t in self._threads_to_stop():
            try:
                if t.isRunning():
                    t.blockSignals(True)
                    cancel_thread(t)
                    t.quit()
                    running.append(t)
            except RuntimeError:       # the C++ object is gone
                continue
        return running

    # How long shutdown waits for the auto-backup (an SQLite online backup and
    # the pruning of old backup folders) and for any other worker.
    _BACKUP_STOP_WAIT_MS = 30000
    _THREAD_STOP_WAIT_MS = 2000

    def stop_background_work(self) -> None:
        """App shutdown: ask every worker to stop and wait a little for each.
        Nothing is terminate()d (review_agy M8): killing a thread mid-backup
        could leave a half-written backup, and killing one that holds the GIL
        or a lock can hang the process. The backup gets a long wait; a fetch
        still running after its wait ends with the process (main's os._exit
        right after the event loop returns).

        Every worker is asked first and they stop side by side, so each wait
        runs to a deadline counted from the request (one QDeadlineTimer per
        budget): shutdown takes the longest budget at most, not the sum of
        one budget per thread (code review 2026-12-12 P2, user decision)."""
        threads = self.request_stop_background_work()
        backup_deadline = QDeadlineTimer(self._BACKUP_STOP_WAIT_MS)
        thread_deadline = QDeadlineTimer(self._THREAD_STOP_WAIT_MS)
        for t in threads:
            try:
                is_backup = t is self._auto_backup_thread
                if not t.wait(backup_deadline if is_backup else thread_deadline):
                    logger.warning("Background thread %s still running at shutdown", type(t).__name__)
            except Exception:  # boundary: shutdown must go on whatever one thread does
                logger.warning("Failed to cleanly stop background thread", exc_info=True)

    def retire(self) -> None:
        """Close a window a language switch replaced, without quitting the app."""
        self._retired = True
        self.close()
        self.deleteLater()

    def _tab_next(self):
        """Ctrl+Tab: Move to the Next Tab (Circular)."""
        count = self.tabs.count()
        if count > 1:
            self.tabs.setCurrentIndex((self.tabs.currentIndex() + 1) % count)

    def _tab_prev(self):
        """Ctrl+Shift+Tab: Move to the Previous Tab (Circular)."""
        count = self.tabs.count()
        if count > 1:
            self.tabs.setCurrentIndex((self.tabs.currentIndex() - 1) % count)

    AUTO_REFRESH_MS = 60000

    def _on_sync_time(self, _text: str):
        self._last_sync_at = datetime.now()
        self._failures.clear("Trading Universe")
        self._show_last_sync()
        self._update_refresh_indicator()

    def _show_last_sync(self):
        """The header's last-update time to the minute (docs/ui.md 8.179): the
        updates run on the minute (8.178), so the seconds told nothing."""
        self.update_time_label.setText(tr(f"최근 갱신 {self._last_sync_at:%H:%M}",
                                          f"last {self._last_sync_at:%H:%M}"))

    def _set_failure(self, source: str, reason: str | None):
        if reason is None:
            self._failures.clear(source)
        else:
            self._failures.fail(source, reason, datetime.now())
        self._update_refresh_indicator()

    def _on_universe_failed(self, reason: str):
        self._set_failure("Trading Universe", reason)

    def _on_history_failed(self, reason: str):
        self._set_failure("Trading History", tr(f"가격: {reason}", f"prices: {reason}"))

    def _on_history_ok(self):
        self._set_failure("Trading History", None)


    _REFRESH_DOT_COLOR = {"waiting": TEXT_EMPTY, "failed": DANGER, "late": WARN,
                          "fallback": WARN, "ok": OK}

    def _update_refresh_indicator(self):
        # A quote feed on its fallback provider (Naver failed, KIS answers; docs/ui.md 8.102).
        from data_fetcher import provider_status
        kind, tip = refresh_state(self._last_sync_at, self._failures.active(),
                                  datetime.now(), self.AUTO_REFRESH_MS, fallback_text(provider_status()))
        self._refresh_dot.setStyleSheet(f"color: {self._REFRESH_DOT_COLOR[kind]};")
        self._refresh_dot.setToolTip(tip)

    def _arm_auto_timer(self):
        """Start the auto timer for the next minute's xx:00 (docs/ui.md 8.178)."""
        self.global_auto_timer.start(ms_to_next_minute(datetime.now()))

    def _on_auto_timer_fired(self):
        # Re-armed first: a tick that raises must not stop the updates.
        self._arm_auto_timer()
        self._on_global_auto_timer()

    def _on_global_auto_timer(self):
        self.universe_tab.auto_update_tick()
        # Total Assets recomputes with today's live prices (no refresh button; docs/ui.md 8.44).
        self.trading_record_tab.auto_update_tick()
        # Unattended KIS execution import (rate-limited inside; docs/ui.md 8.28).
        self.trading_history_tab.auto_kis_sync_tick()
        self._update_refresh_indicator()          # a quote provider may have switched (8.102)

    def _on_thread_status_message(self, msg: str):
        """Show a short-lived result message in the shown tab's footer row
        for 5 s (docs/ui.md 8.47; was the native status bar, roadmap 2-3).
        Fetch progress goes to the header's progress_label instead (8.56)."""
        tab = self.tabs.currentWidget()
        if hasattr(tab, "show_status_message"):
            tab.show_status_message(msg)

    # ---Clean shutdown ---
    def closeEvent(self, event):
        """Stop all background QThread workers so the process exits cleanly.

        Without this, ThreadPoolExecutors inside QThread.run() keep non-daemon
        Python threads alive after the Qt event loop ends, which blocks the
        terminal from returning to the shell prompt. A window retired by a
        language switch has stopped its work already and must not quit the app.
        """
        if self._retired:
            event.accept()
            return
        # A principal/deposit/withdrawal edit still in its 400 ms debounce
        # (the process ends with os._exit; review_agy H17).
        self.trading_history_tab.flush_pending_settings()
        self.stop_background_work()
        # Windows a language switch replaced that still wait for a worker.
        for w in list(getattr(QApplication.instance(), "_nexus_retiring", [])):
            w.stop_background_work()
        QApplication.instance().quit()
        event.accept()


def desktop_read_only_text() -> str:
    return tr("데스크톱은 읽기 전용입니다: 기록과 KIS 조회는 맥미니 웹 앱에서 하세요",
              "The desktop is read-only: records and KIS queries are on the Mac mini web app")


def make_desktop_read_only() -> None:
    """User decision 2026-12-17 (roadmap 4-1): records are written to the Mac mini's
    portfolio.db only, and only the Mac mini server uses the KIS token. The desktop
    therefore refuses every write to the records (trade_db.set_read_only) and every
    KIS call (data.collectors.kis.disable_kis); its tabs disable the buttons that would
    do either and skip their automatic writes. Called by the desktop's start only:
    the web server and the tests never call it."""
    from data_fetcher import disable_kis
    text = desktop_read_only_text()
    trade_db.set_read_only(text)
    disable_kis(text)


if __name__ == "__main__":
    # The data / cache / log / hold-out folders (NEXUS_*_DIR, paths.py) may be new on a server.
    paths.ensure_runtime_dirs()
    setup_logging()
    install_exception_hooks()
    make_desktop_read_only()
    print("Starting Nexus Trading...")
    app = QApplication(sys.argv)
    # Windows' native style silently ignores parts of the stylesheet below
    # (notably QTabBar and QHeaderView theming); Fusion renders every rule
    # (docs/ui.md 6.4).
    app.setStyle("Fusion")
    _install_qt_translator(app)
    app_font = create_font(style_name="Semilight")
    app.setFont(app_font)
    apply_matplotlib_font()
    apply_matplotlib_theme()
    # Soft Slate (docs/ui.md 8.16): the palette covers what the QSS does not
    # reach (menus, combo lists, check boxes, scroll bars, tooltips).
    app.setPalette(app_palette())
    app.setStyleSheet(app_qss(FONT_FAMILY_CSS))

    app._nexus_main_window = MainWindow()      # replaced by switch_language()
    app._nexus_main_window.showMaximized()
    ret = app.exec()
    # Ensure all remaining non-daemon threads (ThreadPoolExecutor workers
    # started by data_fetcher) don't block process exit.
    os._exit(ret if ret else 0)

