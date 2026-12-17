"""ui/assets_tab.py — TradingRecordTab, the "Total Asset" tab (named "Total Assets" until 2026-12-04) (docs/ui.md 8.44).

Total assets rebuilt from the records instead of typed in week by week (the
Asset Trend tab merged into this one on 2026-12-02, user decision): the
securities accounts -- cash from the cash-flow ledger and the trades, the
stocks at each day's close, the CMA -- plus the withdrawals that became
other assets. Maths in the Qt-free portfolio.assets_calc; inputs from
AssetTrendThread.

No KPI strip since 2026-12-04 (docs/ui.md 8.77): the figures it showed (the
one total, each account, the TWR / MWR / KOSPI rates) are the Dashboard's,
filled by ui.asset_kpis from the result this tab sends (result_ready). The
cash-flow ledger opens from the 입출금 장부 button in the corner here, and
from the Dashboard's 원금 / 출금 cells.

The cash check after a KIS 조회 (8.43) is run here since 2026-12-04 (8.66):
Trading History fetches the balances and sends them (run_cash_check); the
rows it leaves for the user wait on the 입출금 button in the corner. Below, three sub-tabs of one width:
주간 (the weekly table) | 손익 분해 (one row per month from
assets_calc.PL_MONTH_START, a row for what came before it, and the total) |
종목별.

Layout of 2026-12-02 (user direction): there is no toolbar row. The currency
button and the 매매기준율 label sit in the sub-tab row's right corner, and
the button changes only the weekly table's 구성 group -- header 구성(KRW) /
구성(USD), its five columns in won or in dollars at the row's 매매기준율
(the principal as principal_usd: each deposit at its own day's rate). Every
other column is always won (and so are the Dashboard's KPIs and charts); the table's USD group of the same morning was removed (the numbers no
longer fitted).

No refresh button (user direction 2026-12-02): the first show computes, then
MainWindow's 60-second auto-update tick (auto_update_tick) recomputes with
today's live prices; an unchanged result repaints nothing and a changed one
keeps the table's scroll position. The 구성 button went the same day (the
parts are always shown).

No chart (docs/ui.md 8.88, 2026-12-06): the accounts' stacked areas and the
cumulative returns are the Dashboard's charts. The 그래프 button and its
window (8.53, 2026-12-03 to 2026-12-06) were removed; the chart was drawn in
the tab above the table before that.

The weekly records typed before the merge stay in portfolio.db
(asset_records) but are no longer shown (user decision 2026-12-02).

Closed weeks (docs/ui.md 8.59, 2026-12-04): a week's row is saved in
weekly_snapshots once the week has ended; a later run whose total or
principal differs marks the row and shows the 마감 갱신 button, which
replaces the saved values after a confirmation.
"""
from __future__ import annotations

import datetime as _dt
import logging
import sqlite3

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QHeaderView, QLabel, QMenu, QMessageBox, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

import trade_db
from i18n import tr
from threads.account_threads import AssetTrendThread, KisCashThread
from portfolio.cash_flow_calc import (
    KIS_START, PROPOSED_KEY, check_proposals, check_summary, kis_check_key, kis_check_keys, split_auto, still_proposed,
)
from ui.dialogs.cash_check import CashCheckDialog
from ui.dialogs.cash_ledger import CashLedgerDialog
from portfolio.assets_calc import (
    PL_BEFORE, PL_MONTH_START, PL_PARTS, TABLE_BASE, build, snapshot_of, week_closed, week_key,
)
from ui.colors import LOSS, PROFIT, WARN
from ui.asset_kpis import fmt_amount as _fmt, fmt_pct as _pct
from ui.common import (
    desktop_read_only, lock_if_read_only,
    BTN_H, EqualWidthTabBar, TAB_MARGINS, TAB_SPACING, ThreadOwnerMixin, fix_toolbar_widths, install_table_keys,
    FooterBar, make_button, register_toolbar_labels, setup_table, stale_sender,
)
from ui.table_headers import GroupedHeaderView
from ui.table_items import NumericItem
from ui.theme import TEXT_SUB

logger = logging.getLogger(__name__)

_TITLE = "Total Asset"      # message boxes are titled with the tab name (docs/ui.md 8.5)

# Cycle buttons (value, label); the first is the default and shows unchecked.
# "구성 통화" (was "통화" until 2026-12-03, docs/ui.md 8.51): it converts only the
# weekly table's 구성 columns; the button and the rate show on 주간 only.
# The 마감 갱신 button (docs/ui.md 8.59): shown while closed weeks differ from their snapshots.
_RESNAP_LABEL = tr("마감 갱신", "Re-close")
# Rows a KIS cash check found and nobody recorded yet (docs/ui.md 8.43, 8.66).
_CASH_PENDING_LABEL = tr("입출금", "Cash")
_LEDGER_LABEL = tr("입출금 장부", "Cash Ledger")
_CURRENCY_STATES = (("KRW", tr("구성 통화(KRW)", "Parts (KRW)")), ("USD", tr("구성 통화(USD)", "Parts (USD)")))
_GROUP_GAP = 12
# Starting column widths of the 손익 분해 / 종목별 tables (px): month or code,
# stock name, amount.
_LABEL_COL_W = 100
_NAME_COL_W = 180
_AMOUNT_COL_W = 130

# The weekly table: (key, label). 날짜 · 총자산 are one header cell over
# both rows; the rest sit under a group. KOSPI 대비 (cumulative TWR - KOSPI's
# cumulative %) is the 누적 group's third column, next to the TWR it comes
# from (user direction 2026-12-13, docs/ui.md 8.155; beside 총자산 before). No week column (user
# direction 2026-12-02): the date says which week it is. No USD group either
# (same day): the 구성 group alone follows the currency button.
COLUMNS = [
    ("date", tr("날짜", "Date")),
    ("kospi", tr("종가", "Close")), ("kospi_week", tr("주간 %", "Weekly %")), ("kospi_cum", tr("누적 %", "Cum. %")),
    ("total", tr("총자산", "Total Assets")),
    ("week_flow", tr("입출금", "Flows")), ("week_pl", tr("손익", "P/L")), ("week_twr", "%"),
    ("cum_pl", tr("손익", "P/L")), ("twr", "TWR"), ("excess", tr("KOSPI 대비", "vs KOSPI")),
    ("stocks", tr("주식", "Stocks")), ("cash", tr("예수금", "Cash")), ("cma", "CMA"),
    ("withdrawal", tr("출금", "Withdrawn")), ("principal", tr("원금", "Principal")),
]
COL = {key: i for i, (key, _label) in enumerate(COLUMNS)}
PART_KEYS = ("stocks", "cash", "cma", "withdrawal", "principal")     # the 구성 group, in column order


def parts_group_label(currency: str) -> str:
    """The 구성 group's header: it names the currency its columns are in."""
    return tr(f"구성({currency})", f"Parts ({currency})")


_GROUPS = [("KOSPI", COL["kospi"], 3, TEXT_SUB), (tr("주간", "Weekly"), COL["week_flow"], 3, TEXT_SUB),
           (tr("누적", "Cumulative"), COL["cum_pl"], 3, TEXT_SUB),
           (parts_group_label("KRW"), COL["stocks"], len(PART_KEYS), TEXT_SUB)]
_MERGED = (COL["date"], COL["total"])

_PART_LABELS = {"realized": tr("실현 손익", "Realized"), "unrealized": tr("평가 손익", "Unrealized"),
                "dividend": tr("배당", "Dividends"), "interest": tr("예탁금 이자", "Deposit Interest"),
                "cma_interest": tr("CMA 이자", "CMA Interest"), "other": tr("기타", "Other")}
# The month table's unrealized is the month's change (a sale's gain moves to
# realized), so it is named so there (user direction 2026-12-13, docs/ui.md 8.156).
_MONTH_LABELS = {**_PART_LABELS, "unrealized": tr("평가 손익 증감", "Unrealized Change")}
PL_COLUMNS = [tr("월", "Month"), *(_MONTH_LABELS[k] for k in PL_PARTS), tr("합계", "Total")]
STOCK_COLUMNS = [tr("종목", "Stock"), tr("코드", "Code"), _PART_LABELS["realized"], _PART_LABELS["unrealized"],
                 _PART_LABELS["dividend"], tr("합계", "Total")]


def _color(v):
    return (PROFIT if v > 0 else LOSS) if v else None


def _month_label(month: str) -> str:
    """A breakdown row's label: the month, or what came before the first one."""
    if month == PL_BEFORE:
        year = PL_MONTH_START[:4]
        return tr(f"{year}년 이전", f"Before {year}")
    return month


class TradingRecordTab(ThreadOwnerMixin, QWidget):
    status_message = pyqtSignal(str)       # result text for the shown tab's footer row (8.47)
    progress_message = pyqtSignal(str)     # computation progress for the header line (8.56)
    # A 종목별 row asked for its trades (docs/ui.md 8.52): MainWindow shows them in Trading History.
    show_trades_requested = pyqtSignal(str)
    # The Dashboard (docs/ui.md 8.76): every computed result (an unchanged auto
    # update included, so its "as of" moves on) and every failure.
    result_ready = pyqtSignal(dict)
    result_failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread = None
        self._rerun_pending = False       # a refresh asked for while one ran (code review fable 2026-12-08)
        self._stock_sorted = False        # the 종목별 table's default sort applied once
        self._result: dict = {}
        self._loaded_once = False
        self._currency = "KRW"
        self._cash_thread = None          # the cash check after a KIS 조회 (8.43, 8.66)
        self._cash_pending: list = []     # rows a check offered and the user left for later
        self._cash_summary = ""
        self._cash_result: dict | None = None   # the KisCashThread result the pending rows came from
        self._cash_rerun: tuple | None = None   # a check asked for while one ran: (balances, tickers, unattended)
        self._auto = False            # the running computation is a 60 s tick

        root = QVBoxLayout(self)
        root.setContentsMargins(*TAB_MARGINS)
        root.setSpacing(TAB_SPACING)
        # No KPI strip since 2026-12-04 (user decision, docs/ui.md 8.77): the
        # figures are on the Dashboard, which gets every result (result_ready);
        # this tab keeps the tables and the ledger.
        self._tabs = QTabWidget()
        self._tabs.setObjectName("SubTabs")       # the gap under the tab row (theme.py, 8.111)
        # 주간 | 손익 분해 | 종목별 at one width; the row is tall enough for the corner's button.
        self._tabs.setTabBar(EqualWidthTabBar(min_height=BTN_H + 2))
        self._tabs.setCornerWidget(self._build_corner(), Qt.Corner.TopRightCorner)
        self._tabs.addTab(self._build_table(), tr("주간", "Weekly"))
        self._pl_table = self._make_table(PL_COLUMNS, tr("탭을 열면 총 손익을 나눠 보여 줍니다.",
                                                         "The total P/L is split when the tab opens."),
                                          [_LABEL_COL_W] + [_AMOUNT_COL_W] * (len(PL_COLUMNS) - 1))
        before = _month_label(PL_BEFORE)
        self._pl_table.setToolTip(tr(
            "총 손익(총자산 − 원금) = 실현 손익 + 평가 손익 + 배당 + 이자 + 기타. "
            f"{PL_MONTH_START}부터 한 달에 한 행: 실현 손익은 매도한 달, 배당·이자는 장부 날짜의 달, "
            "평가 손익은 그달 동안의 증감(이번 달은 오늘까지). "
            f"그 전의 기록이 있으면 '{before}' 한 행. 원화 기준.",
            "Total P/L (total − principal) = realized + unrealized + dividends + interest + other. "
            f"One row per month from {PL_MONTH_START}: realized P/L in the month of the sale, income in the month "
            "of its ledger date, unrealized P/L as its change over the month (this month: up to today). "
            f"Earlier records, if any, are one '{before}' row. In KRW."))
        self._tabs.addTab(self._pl_table, tr("손익 분해", "P/L Breakdown"))
        self._stock_table = self._make_table(STOCK_COLUMNS, tr("탭을 열면 종목별 손익이 계산됩니다.",
                                                               "P/L by stock is computed when the tab opens."),
                                             [_NAME_COL_W, _LABEL_COL_W] + [_AMOUNT_COL_W] * (len(STOCK_COLUMNS) - 2))
        self._stock_table.setSortingEnabled(True)
        # Double-click / Enter / context menu: that stock's trades in Trading History (8.52).
        self._stock_table.cellDoubleClicked.connect(self._on_stock_activated)
        install_table_keys(self._stock_table, on_activate=self._on_stock_activated)
        self._stock_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._stock_table.customContextMenuRequested.connect(self._on_stock_menu)
        self._stock_table.setToolTip(tr("더블클릭 · Enter: Trading History에서 이 종목의 거래 보기",
                                        "Double-click / Enter: this stock's trades in Trading History"))
        self._tabs.addTab(self._stock_table, tr("종목별", "By Stock"))
        self._pl_scroll_pending = False     # the breakdown still has to scroll to its newest month
        self._tabs.currentChanged.connect(self._on_sub_tab_changed)
        root.addWidget(self._tabs, 1)
        # No lasting footer line (8.44 ⑦); this row shows only the short-lived
        # messages and takes no height otherwise (docs/ui.md 8.47).
        self._footer = FooterBar(hide_when_empty=True)
        root.addWidget(self._footer)

    def show_status_message(self, text: str) -> None:
        self._footer.show_message(text)

    # ---layout ---
    def _build_corner(self) -> QWidget:
        """The sub-tab row's right corner: the day's rate, 마감 갱신
        and the currency button act on the weekly table and show on 주간 only
        (8.51); the ledger and the pending cash rows stay on every sub-tab
        (8.77: with the KPI strip gone, 입출금 장부 is the ledger's way in)."""
        corner = QWidget()
        self._corner = corner
        outer = QHBoxLayout(corner)
        outer.setContentsMargins(0, 1, 0, 0)
        outer.setSpacing(_GROUP_GAP)
        self._weekly_box = QWidget()
        row = QHBoxLayout(self._weekly_box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(_GROUP_GAP)
        outer.addWidget(self._weekly_box)
        self._rate_lbl = QLabel(tr("매매기준율: -", "USD/KRW base rate: -"))
        self._rate_lbl.setObjectName("muted")
        row.addWidget(self._rate_lbl)
        # The ledger's way in, the 원금 / 출금 cells until 8.77 (they are on the
        # Dashboard now, and open the same window from there).
        self._ledger_btn = make_button(_LEDGER_LABEL, on_click=self.open_cash_ledger, tooltip=tr(
            "입금 · 출금 · CMA 이체 · 배당 · 이자 기록 (원금과 출금은 이 장부에서 계산)",
            "Deposits, withdrawals, CMA moves, dividends and interest (the principal and the withdrawals come from it)"))
        self._cash_pending_btn = make_button(_CASH_PENDING_LABEL, on_click=self.review_cash_pending, tooltip=tr(
            "KIS 대조에서 찾은 입출금·배당 중 아직 기록하지 않은 것", "Cash flows and dividends the KIS check found, not recorded yet"))
        self._cash_pending_btn.hide()
        self._resnap_btn = make_button(_RESNAP_LABEL, on_click=self.accept_snapshot_diffs)
        self._resnap_btn.hide()
        row.addWidget(self._resnap_btn)
        self._currency_btn = make_button(_CURRENCY_STATES[0][1], checkable=True, on_click=self._on_currency_clicked,
                                         tooltip=tr("주간 표의 구성 칸(주식 · 예수금 · CMA · 출금 · 원금)을 원화 ↔ 달러로 전환. "
                                                    "달러는 그 행 날짜의 매매기준율, 원금은 입금한 날의 환율. "
                                                    "나머지 칸과 Dashboard는 늘 원화.",
                                                    "Switch the weekly table's parts columns (stocks, cash, CMA, "
                                                    "withdrawn, principal) between KRW and USD. Dollars at the row's "
                                                    "base rate, the principal at each deposit's rate. The other "
                                                    "columns and the Dashboard stay in KRW."))
        row.addWidget(self._currency_btn)
        outer.addWidget(self._cash_pending_btn)
        outer.addWidget(self._ledger_btn)
        fix_toolbar_widths([self._ledger_btn, self._cash_pending_btn, self._resnap_btn,
                            self._currency_btn])
        return corner

    def _build_table(self) -> QTableWidget:
        table = QTableWidget(0, len(COLUMNS))
        setup_table(table, empty_text=tr("탭을 열면 주간 자산이 계산됩니다.", "The weekly assets are computed when the tab opens."))
        self._grouped_hdr = GroupedHeaderView(_GROUPS, self._sub_labels(), table, group_h=22, sub_h=18,
                                              sortable=True, merged=_MERGED)
        table.setHorizontalHeader(self._grouped_hdr)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._grouped_hdr.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._grouped_hdr.setSortIndicator(COL["date"], Qt.SortOrder.DescendingOrder)
        install_table_keys(table)
        self._table = table
        return table

    @staticmethod
    def _make_table(columns: list[str], empty_text: str, widths: list[int]) -> QTableWidget:
        """A breakdown table with fixed starting column widths (user direction
        2026-12-02: stretched to the window they were far too wide); the
        columns stay resizable and the space right of the last one is left empty."""
        table = QTableWidget(0, len(columns))
        setup_table(table, empty_text=empty_text)
        table.setHorizontalHeaderLabels(columns)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        header = table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for c, w in enumerate(widths):
            table.setColumnWidth(c, w)
        install_table_keys(table)
        return table

    @staticmethod
    def _centered(text: str) -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        return item

    @staticmethod
    def _sub_labels() -> list[str]:
        labels = [label for _key, label in COLUMNS]
        labels[COL["total"]] = tr("총자산(KRW)", "Total Assets (KRW)")
        return labels

    # ---loading ---
    def showEvent(self, event):
        super().showEvent(event)
        self.ensure_loaded()

    def ensure_loaded(self) -> None:
        """Compute once if nothing has yet (this tab or the Dashboard shown
        first, docs/ui.md 8.76); from then on the 60 s tick keeps it fresh. A
        computation already running is not started twice (refresh)."""
        if not self._loaded_once:
            self._loaded_once = True
            self.refresh()

    def refresh(self, auto: bool = False, _rerun: bool = False):
        """Recompute from the ledger, the trades, the closes and today's live
        prices. `auto` (the 60 s tick) reports no progress and no result in
        the footer row. Asked for while a computation runs, it runs once more
        after that one: the running one may have read the ledger or the trades
        before the change that asked (code review fable 2026-12-08)."""
        if not _rerun and self._thread is not None and self._thread.isRunning():
            self._rerun_pending = True
            return
        self._rerun_pending = False
        self._auto = auto
        thread = AssetTrendThread()
        if not auto:
            thread.progress.connect(self.progress_message)
        thread.finished.connect(self._on_inputs)
        self._track_thread(thread, "_thread")
        thread.start()

    def auto_update_tick(self):
        """MainWindow's 60-second auto-update tick: recompute once the tab has
        loaded (a tab never opened is left alone)."""
        if self._loaded_once:
            self.refresh(auto=True)

    def _on_inputs(self, inputs: dict, error: str):
        if stale_sender(self, "_thread"):
            return
        try:
            self._show_inputs(inputs, error)
        finally:
            if self._rerun_pending:
                self.refresh(auto=True, _rerun=True)

    def _show_inputs(self, inputs: dict, error: str):
        if error:
            self.result_failed.emit(error)
            if not self._auto:
                self.status_message.emit(tr(f"총자산 계산 실패: {error}", f"Total assets failed: {error}"))
            return
        today = _dt.date.today().isoformat()
        built, built_for = inputs.get("built") or (None, None)
        # AssetTrendThread builds the result off the UI thread; a result for
        # another day (a run across midnight) or inputs without one are built here.
        self.show_result(built if built is not None and built_for == today else build(inputs, today),
                         auto=self._auto)

    def show_result(self, result: dict, auto: bool = False):
        """Show a computed result. An auto update that changed nothing
        repaints nothing; one that did keeps the table where it was. No
        footer line under the tables (user direction 2026-12-02): a manual
        run reports in the footer row (8.47), with the tickers valued at cost."""
        closed_now = self._save_new_snapshots(result)
        self._fill_snapshot_accrued(result)
        gap_note = self._calendar_gap_note(result)
        gap_is_new = bool(gap_note) and gap_note != self._calendar_gap_note(self._result)
        self.result_ready.emit(result)
        if auto and not closed_now and self._result and _same_result(result, self._result):
            return
        self._result = result
        self._render(keep_view=auto)
        if not auto:
            missing = result.get("missing") or []
            self.status_message.emit(tr("총자산 계산 완료", "Total assets ready") + (tr(
                f" · 시세 · 환율 없는 보유 종목 {len(missing)}개는 매입가로 평가 ({', '.join(missing)})",
                f" · {len(missing)} held tickers without a price or FX rate valued at cost ({', '.join(missing)})") if missing else "")
                + (" · " + gap_note if gap_note else ""))
        elif gap_is_new:
            # The 60 s tick says nothing in the footer row, except when it just
            # stopped freezing weeks (code review 2026-12-12).
            self.status_message.emit(gap_note)

    @staticmethod
    def _calendar_gap_note(result: dict) -> str:
        """The footer text for a result whose trading calendar is missing or
        short (assets_calc.calendar_gaps); "" when it is whole."""
        if result.get("kospi_missing"):
            return tr("KOSPI 일봉을 읽지 못함: 평가일이 기록이 있는 날뿐이라 마감 저장 · 비교를 건너뜀",
                      "KOSPI daily history is missing: only days with a record are valued, "
                      "closed weeks are neither saved nor compared")
        n = len(result.get("calendar_gaps") or [])
        if not n:
            return ""
        return tr(f"KOSPI 거래일이 빠진 마감 주 {n}개는 저장 · 비교를 건너뜀",
                  f"{n} closed week(s) without their KOSPI sessions are neither saved nor compared")

    # ---closed weeks (docs/ui.md 8.59) ---
    def _save_new_snapshots(self, result: dict) -> bool:
        """Save the snapshots of weeks that closed since the last run (any
        run, the 60 s tick included: the first one on Monday closes last
        week); True when one was saved. A week this tab saved already (the
        thread read the table before that save) keeps its saved snapshot. A
        failed write is logged; the next run tries again."""
        new = result.get("snapshot_new") or []
        if not new or desktop_read_only():     # the Mac mini's server closes the weeks (roadmap 4-1)
            return False
        known = self._result.get("snapshots") or {}
        snapshots = result.setdefault("snapshots", {})
        snapshots.update({k: v for k, v in known.items() if k not in snapshots})
        news = [snap for snap in new if snap["week"] not in known]
        result["snapshot_new"] = []
        if not news:
            return False
        try:
            saved_at = trade_db.save_weekly_snapshots(news)
        except sqlite3.Error:
            logger.error("weekly snapshots could not be saved", exc_info=True)
            return False
        for snap in news:
            snapshots[snap["week"]] = dict(snap, saved_at=saved_at)
        logger.info("closed %d week(s): %s", len(news), ", ".join(s["week"] for s in news))
        return True

    def _fill_snapshot_accrued(self, result: dict) -> None:
        """Give the snapshots saved before the `accrued` column the accrued
        deposit interest of their row (assets_calc.snapshot_accrued: only
        those that agree with it), so a later interest payment is not a
        difference. A failed write is logged; the next run tries again."""
        accrued = result.get("snapshot_accrued") or {}
        if not accrued or desktop_read_only():
            return
        try:
            trade_db.fill_snapshot_accrued(accrued)
        except sqlite3.Error:
            logger.error("weekly snapshots' accrued interest could not be saved", exc_info=True)
            return
        snapshots = result.get("snapshots") or {}
        for week, value in accrued.items():
            if week in snapshots and snapshots[week].get("accrued") is None:
                snapshots[week] = dict(snapshots[week], accrued=value)
        result["snapshot_accrued"] = {}

    def _sync_resnap_button(self) -> None:
        n = len(self._result.get("snapshot_diffs") or {})
        self._resnap_btn.setVisible(bool(n))
        self._resnap_btn.setText(f"{_RESNAP_LABEL} ({n})" if n else _RESNAP_LABEL)
        self._resnap_btn.setToolTip(tr(
            f"마감한 주 {n}개의 지금 계산이 저장된 마감 값과 다릅니다 (지난 날짜의 기록이 바뀜). 눌러서 확인하고 갱신",
            f"{n} closed week(s) now compute differently from their saved values (a past record changed). "
            "Click to review and update"))
        lock_if_read_only(self._resnap_btn)

    def accept_snapshot_diffs(self, _checked: bool = False) -> bool:
        """Show the closed weeks whose values changed and, when confirmed,
        save the current values as their snapshots. True when saved."""
        if desktop_read_only():
            return False
        diffs = self._result.get("snapshot_diffs") or {}
        rows = {week_key(w["date"]): w for w in self._result.get("weekly") or []}
        changed = [(k, diffs[k], rows[k]) for k in sorted(diffs) if k in rows]
        if not changed:
            return False
        lines = [f"{now['date']}: {snap['total']:,.0f} → {now['total']:,.0f} ({now['total'] - snap['total']:+,.0f})"
                 for _k, snap, now in changed]
        shown = "\n".join(lines[:15]) + (tr(f"\n… 외 {len(lines) - 15}주", f"\n… and {len(lines) - 15} more")
                                          if len(lines) > 15 else "")
        answer = QMessageBox.question(self, _TITLE, tr(
            f"마감한 주 {len(changed)}개의 총자산이 저장된 값과 다릅니다 (마감 값 → 지금 계산):\n\n{shown}\n\n"
            "지난 날짜의 기록(체결 · 입출금 · 분할 보정)이 바뀐 결과입니다. 지금 계산으로 마감 값을 바꿀까요?",
            f"The total of {len(changed)} closed week(s) differs from the saved value (saved → now):\n\n{shown}\n\n"
            "A past record (a fill, a cash flow, a split) changed. Replace the saved values with the current ones?"))
        if answer != QMessageBox.StandardButton.Yes:
            return False
        try:
            saved_at = trade_db.save_weekly_snapshots([snapshot_of(now) for _k, _s, now in changed])
        except sqlite3.Error as e:
            logger.error("weekly snapshots could not be updated", exc_info=True)
            QMessageBox.critical(self, _TITLE, tr(f"마감 값을 저장하지 못했습니다:\n{e}", f"Could not save:\n{e}"))
            return False
        snapshots = self._result.setdefault("snapshots", {})
        for k, _snap, now in changed:
            snapshots[k] = dict(snapshot_of(now), saved_at=saved_at)
            diffs.pop(k, None)
        self._render(keep_view=True)
        self.status_message.emit(tr(f"마감 값 {len(changed)}주 갱신", f"{len(changed)} closed week(s) updated"))
        return True

    def _table_rows(self) -> list[dict]:
        """The weekly rows after the lead weeks from 2025-W01 (docs/ui.md 8.112),
        their cumulative figures from 2025-W01 (`table_rows`, 8.117)."""
        rows = self._result.get("table")
        if rows is None:
            rows = [*(self._result.get("lead_weeks") or []), *(self._result.get("weekly") or [])]
        return rows

    def _week_note(self, w: dict) -> tuple[str, dict | None]:
        """(tooltip of the row's date, the snapshot it differs from or None)."""
        if w.get("lead"):
            return tr("장부 첫 기록 전의 주: 자산 0, TWR 0% (누적은 2025년 1주차 기준)",
                      "A week before the ledger's first entry: no assets, TWR 0% (cumulative from 2025-W01)"), None
        today = self._result.get("today") or _dt.date.today().isoformat()
        if not week_closed(w["date"], today):
            return tr("진행 중인 주: 실시간 값 (토 ~ 금, 금요일 다음 월요일에 마감)",
                      "Open week: live values (Sat to Fri, closed the Monday after its Friday)"), None
        key = week_key(w["date"])
        snap = (self._result.get("snapshots") or {}).get(key)
        if w.get("calendar_gap"):
            return tr("마감한 주, KOSPI 거래일을 읽지 못해 이 행은 주의 마지막 거래일이 아닐 수 있음: 저장 · 비교하지 않음",
                      "Closed week, but its KOSPI sessions are missing, so this row may not be the week's "
                      "last session: neither saved nor compared"), None
        if snap is None:
            return tr("마감한 주, 아직 저장 전 (시세 없는 종목 또는 환율 대체가 풀리면 저장)",
                      "Closed week, not saved yet (saved once every price and the base rate are in)"), None
        when = str(snap.get("saved_at", ""))[:10]
        diff = (self._result.get("snapshot_diffs") or {}).get(key)
        if diff is None:
            return tr(f"마감 값 ({when} 저장)과 같음", f"Same as the closed value (saved {when})"), None
        return tr(f"마감 값 ({when} 저장)과 다름", f"Differs from the closed value (saved {when})"), diff

    def _render(self, keep_view: bool = False):
        result = self._result
        s = result.get("summary") or {}
        fx = s.get("fx")
        name = "USD/KRW (Yahoo): " if result.get("fx_source") == "yahoo" else tr("매매기준율: ", "USD/KRW base rate: ")
        self._rate_lbl.setText(name + (f"{fx:,.1f}" if fx else "-"))
        self._sync_resnap_button()
        tables = (self._table, self._pl_table, self._stock_table)
        scroll = [(t.verticalScrollBar().value(), t.horizontalScrollBar().value()) for t in tables]
        self._fill_table(self._table_rows(), scroll_to_latest=not keep_view)
        self._fill_breakdown(result.get("breakdown") or {}, scroll_to_latest=not keep_view)
        if keep_view:
            for t, (v, h) in zip(tables, scroll):
                t.verticalScrollBar().setValue(v)
                t.horizontalScrollBar().setValue(h)

    # ---currency (the weekly table's 구성 group only) ---
    @property
    def _usd(self) -> bool:
        return self._currency == "USD"

    def _on_currency_clicked(self, _checked: bool = False):
        self._set_currency("USD" if self._currency == "KRW" else "KRW")

    def _set_currency(self, value: str):
        """Refill the weekly table where it stands; the Dashboard and the
        chart are in won whatever the button says."""
        self._currency = value
        self._currency_btn.setText(dict(_CURRENCY_STATES)[value])
        self._currency_btn.setChecked(value != _CURRENCY_STATES[0][0])
        self._grouped_hdr.set_group_label(COL["stocks"], parts_group_label(value))
        if self._result:
            bars = (self._table.verticalScrollBar(), self._table.horizontalScrollBar())
            scroll = [bar.value() for bar in bars]
            self._fill_table(self._table_rows(), scroll_to_latest=False)
            for bar, v in zip(bars, scroll):
                bar.setValue(v)

    # ---weekly table ---
    def _fill_table(self, weekly: list[dict], scroll_to_latest: bool = True):
        """Every column in won except the 구성 group, which follows the
        currency button: in USD each amount over the row's rate, the
        principal as principal_usd, `-` on a day without a rate."""
        table = self._table
        gap_weeks = set(self._result.get("calendar_gaps") or [])
        table.setSortingEnabled(False)
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(len(weekly))
            for r, w in enumerate(weekly):
                rate = w.get("fx")
                order = _dt.date.fromisoformat(w["date"]).toordinal()
                cells = {
                    "date": self._center(w["date"], order),
                    "kospi": self._num(f"{w['kospi']:,.0f}" if w.get("kospi") else "-", w.get("kospi") or 0.0),
                    "kospi_week": self._pct_item(w.get("kospi_week")),
                    "kospi_cum": self._pct_item(w.get("kospi_cum")),
                    "total": self._amount(w["total"]),
                    "excess": self._pct_item(w.get("excess")),
                    "week_flow": self._amount(w["week_flow"], signed=True, plain=True),
                    "week_pl": self._amount(w["week_pl"], signed=True),
                    "week_twr": self._pct_item(w.get("week_twr")),
                    "cum_pl": self._amount(w["cum_pl"], signed=True),
                    "twr": self._pct_item(w.get("twr")),
                }
                for key in PART_KEYS:
                    if not self._usd:
                        cells[key] = self._amount(w[key])
                    elif not rate:
                        cells[key] = self._amount(None)
                    else:
                        cells[key] = self._amount(w["principal_usd"] if key == "principal" else w[key] / rate,
                                                  usd=True)
                # 8.117: KOSPI's cumulative change and the gap to it from 2025-W01.
                base_tip = tr(f"2025년 1주차 기준 ({TABLE_BASE} 종가 대비)", f"From 2025-W01 (against the {TABLE_BASE} close)")
                for key in ("kospi_cum", "excess"):
                    cells[key].setToolTip(base_tip)
                note, snap = self._week_note(w)
                cells["date"].setToolTip(note)
                if week_key(w["date"]) in gap_weeks and not w.get("lead"):
                    cells["date"].setForeground(QColor(WARN))
                if snap is not None:
                    tip = tr(f"마감 값 {snap['total']:,.0f} · 지금 계산 {w['total']:,.0f} · 차이 {w['total'] - snap['total']:+,.0f}\n"
                             f"원금: 마감 {snap['principal']:,.0f} · 지금 {w['principal']:,.0f}",
                             f"Closed {snap['total']:,.0f} · now {w['total']:,.0f} · diff {w['total'] - snap['total']:+,.0f}\n"
                             f"Principal: closed {snap['principal']:,.0f} · now {w['principal']:,.0f}")
                    for key in ("date", "total"):
                        cells[key].setForeground(QColor(WARN))
                        cells[key].setToolTip(tip)
                for key, item in cells.items():
                    table.setItem(r, COL[key], item)
        finally:
            table.setUpdatesEnabled(True)
            table.setSortingEnabled(True)
        if scroll_to_latest:
            self._scroll_to_latest()

    def _scroll_to_latest(self):
        """Bring the newest week into view whatever the sort order (user
        direction 2026-12-02): the top row when sorted newest first."""
        table = self._table
        rows = [(table.item(r, COL["date"]).text(), r) for r in range(table.rowCount())
                if table.item(r, COL["date"]) is not None]
        if not rows:
            return
        table.scrollToItem(table.item(max(rows)[1], COL["date"]), QTableWidget.ScrollHint.PositionAtCenter)
        if max(rows)[1] == 0:
            table.scrollToTop()

    @staticmethod
    def _center(text: str, order: int) -> NumericItem:
        item = NumericItem(text, order)
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        return item

    @staticmethod
    def _num(text: str, key: float, color=None) -> NumericItem:
        item = NumericItem(text, key)
        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if color:
            item.setForeground(QColor(color))
        return item

    def _amount(self, v: float | None, signed: bool = False, plain: bool = False, usd: bool = False) -> NumericItem:
        """A table amount: won unless `usd` (the 구성 group in USD)."""
        if v is None:
            return self._num("-", float("-inf"))
        if signed and not round(v):
            return self._num("" if plain else "0", 0.0)
        return self._num(_fmt(v, signed, usd), v, None if plain else (_color(round(v)) if signed else None))

    def _pct_item(self, v: float | None) -> NumericItem:
        return self._num(_pct(v), v if v is not None else float("-inf"), _color(v))

    # ---P/L breakdown (KRW) ---
    def _fill_breakdown(self, b: dict, scroll_to_latest: bool = True):
        if not b:
            return
        table = self._pl_table
        table.setUpdatesEnabled(False)
        try:
            # 전체 first, then the newest month down to the oldest (user direction 2026-12-02).
            rows = [(tr("전체", "All"), b["total"])] + [(_month_label(r["month"]), r) for r in reversed(b["months"])]
            table.setRowCount(len(rows))
            for r, (label, row) in enumerate(rows):
                table.setItem(r, 0, self._centered(label))
                for c, key in enumerate((*PL_PARTS, "sum"), 1):
                    table.setItem(r, c, self._krw(row[key]))
            bold = table.item(0, 0).font()
            bold.setBold(True)
            for c in range(table.columnCount()):
                table.item(0, c).setFont(bold)
        finally:
            table.setUpdatesEnabled(True)
        if scroll_to_latest:
            self._pl_scroll_pending = True
            self._scroll_breakdown()
        table = self._stock_table
        table.setSortingEnabled(False)
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(len(b["stocks"]))
            for r, row in enumerate(b["stocks"]):
                table.setItem(r, 0, self._centered(row["name"]))
                table.setItem(r, 1, self._centered(row["ticker"]))
                for c, key in enumerate(("realized", "unrealized", "dividend", "sum"), 2):
                    table.setItem(r, c, self._krw(row[key]))
        finally:
            table.setUpdatesEnabled(True)
            table.setSortingEnabled(True)       # re-sorts by the header's current column and order
            if not self._stock_sorted:
                # Largest total first the first time only: later fills keep the
                # user's sort (code review fable 2026-12-08 ui 5).
                table.sortItems(len(STOCK_COLUMNS) - 1, Qt.SortOrder.DescendingOrder)
                self._stock_sorted = True

    def _scroll_breakdown(self):
        """Show the total row and the current month, at the top since the
        months run newest first. A hidden table has no scroll range yet, so
        the scroll waits for its sub-tab to open."""
        if self._pl_scroll_pending and self._tabs.currentWidget() is self._pl_table:
            self._pl_scroll_pending = False
            self._pl_table.scrollToTop()

    def _on_sub_tab_changed(self, index: int):
        # The rate, 마감 갱신 and 구성 통화 act on the weekly table alone (8.51);
        # 입출금 장부 stays (8.77).
        self._weekly_box.setVisible(index == 0)
        self._scroll_breakdown()

    # ---종목별 -> Trading History (8.52) ---
    def _stock_ticker_at(self, row: int) -> str:
        item = self._stock_table.item(row, 1) if row >= 0 else None
        return item.text().strip() if item is not None else ""

    def _on_stock_activated(self, row: int, _col: int = 0):
        ticker = self._stock_ticker_at(row)
        if ticker:
            self.show_trades_requested.emit(ticker)

    def _on_stock_menu(self, pos):
        row = self._stock_table.rowAt(pos.y())
        if not self._stock_ticker_at(row):
            return
        menu = QMenu(self)
        menu.addAction(tr("거래 내역 보기 (Trading History)", "Show trades (Trading History)"),
                       lambda: self._on_stock_activated(row))
        menu.exec(self._stock_table.viewport().mapToGlobal(pos))

    @classmethod
    def _krw(cls, v: float) -> NumericItem:
        return cls._num(f"{v:+,.0f}" if round(v) else "0", v, _color(round(v)))

    # ---language switch (main.switch_language) ---
    def export_state(self) -> dict:
        # The rows a cash check left for the user are plain dicts; without this
        # they would be gone until the next check.
        state = {"currency": self._currency, "cash_pending": [dict(r) for r in self._cash_pending],
                 "cash_summary": self._cash_summary, "loaded": self._loaded_once,
                 # The open sub-tab and the tables' sorts (code review 2026-12-12 P2):
                 # the new window opened on 주간 with the default sorts.
                 "sub_tab": self._tabs.currentIndex(),
                 "weekly_sort": self._sort_of(self._table),
                 "stock_sort": self._sort_of(self._stock_table) if self._stock_sorted else None}
        if self._cash_pending and self._cash_result is not None:
            state["cash_result"] = self._cash_result     # what the pending rows are re-checked with
        return state

    @staticmethod
    def _sort_of(table) -> tuple[int, int]:
        hdr = table.horizontalHeader()
        return hdr.sortIndicatorSection(), hdr.sortIndicatorOrder().value

    def import_state(self, state: dict) -> None:
        self._set_currency(state.get("currency", "KRW"))
        if state.get("weekly_sort"):
            col, order = state["weekly_sort"]
            self._table.horizontalHeader().setSortIndicator(col, Qt.SortOrder(order))
        if state.get("stock_sort"):
            # Kept as the user left it: the first fill does not apply the default.
            col, order = state["stock_sort"]
            self._stock_table.horizontalHeader().setSortIndicator(col, Qt.SortOrder(order))
            self._stock_sorted = True
        if state.get("sub_tab") is not None:
            self._tabs.setCurrentIndex(state["sub_tab"])
        if state.get("cash_pending"):
            self._cash_summary = state.get("cash_summary", "")
            self._cash_result = state.get("cash_result")
            self._set_cash_pending(state["cash_pending"])
        if state.get("loaded") and not self._loaded_once:
            # The old window had computed: keep the 60 s tick and the ledger
            # refresh going, or the Dashboard's figures stood still after a
            # language switch until this tab was opened (code review fable
            # 2026-12-08 ui 1).
            self._loaded_once = True
            self.refresh(auto=True)

    # ---the cash-flow ledger and the cash check (docs/ui.md 8.43; here since 8.66) ---
    def open_cash_ledger(self) -> None:
        dlg = CashLedgerDialog(self)
        dlg.changed.connect(self._on_ledger_changed)
        dlg.exec()

    def on_trades_changed(self) -> None:
        """Trading History saved trades (its KIS import): recompute as for a
        ledger change (MainWindow wires it; code review fable 2026-12-08)."""
        self._on_ledger_changed()

    def _on_ledger_changed(self) -> None:
        """The ledger changed: recompute (quietly once the tab has loaded)."""
        if self._loaded_once:
            self.refresh(auto=True)

    def run_cash_check(self, balances, tickers: list, unattended: bool, _rerun: bool = False) -> None:
        """Trading History's KIS 조회 finished (its cash_check_requested):
        compare the KIS balances with the ledger and the trades, and look for
        dividends of `tickers`. `balances` is the KisAccountThread result when
        it read both accounts; None lets the thread read them. Unattended (the
        auto sync, the start-up sync): interest is recorded straight away, the
        rest waits on the 입출금 button; otherwise one window. Asked for while
        a check runs, it runs once that one has ended (with the latest
        balances; interactive when either request was -- code review
        2026-12-09: it was dropped)."""
        if desktop_read_only():
            return
        if not _rerun and self._cash_thread is not None and self._cash_thread.isRunning():
            if self._cash_rerun is not None:
                unattended = unattended and self._cash_rerun[2]
            self._cash_rerun = (balances, list(tickers), unattended)
            return
        if balances is not None and (balances.get("cma_error") or "cma" not in balances):
            balances = None
        thread = KisCashThread(list(tickers), KIS_START, balances=balances, auto=unattended)
        thread.finished.connect(self._on_cash_checked)
        self._track_thread(thread, "_cash_thread")
        thread.start()

    def _on_cash_checked(self, result: dict, err: str):
        if stale_sender(self, "_cash_thread"):
            return
        try:
            self._show_cash_check(result, err)
        finally:
            if self._cash_rerun is not None:
                balances, tickers, unattended = self._cash_rerun
                self._cash_rerun = None
                self.run_cash_check(balances, tickers, unattended, _rerun=True)

    def _show_cash_check(self, result: dict, err: str):
        if err:
            logger.warning("Cash check failed: %s", err)
            self.status_message.emit(tr(f"입출금 대조 실패: {err}", f"Cash check failed: {err}"))
            return
        try:
            flows, trades = trade_db.load_cash_flows(), trade_db.load_all_trades()
        except sqlite3.Error:
            logger.error("Cash check: DB read failed", exc_info=True)
            return
        check, proposals = check_proposals(result, flows, trades, _dt.date.today().isoformat())
        self._cash_summary = check_summary(result, check)
        self._cash_result = result
        if result.get("dividend_error"):
            logger.warning("Cash check: dividend lookup failed: %s", result["dividend_error"])
        if result.get("auto"):
            auto, rest = split_auto(proposals, dividends_known=not result.get("dividend_error"))
            saved = self._save_cash_rows(auto, checked=True)     # proposed by the ledger just read
            self._set_cash_pending(rest)
            if saved:
                self.status_message.emit(tr(f"입출금: 이자 {saved}건 자동 기록", f"Cash: {saved} interest entr(y/ies) recorded"))
            if rest:
                self.status_message.emit(tr(f"입출금: 확인할 기록 {len(rest)}건 (Total Asset의 입출금 버튼)",
                                            f"Cash: {len(rest)} entr(y/ies) to confirm (the Cash button on Total Asset)"))
            return
        self._set_cash_pending(proposals)
        if not proposals:
            self.status_message.emit(tr("입출금: 장부와 KIS 잔고가 일치합니다", "Cash: the ledger matches the KIS balances"))
            return
        self.review_cash_pending()

    def review_cash_pending(self, _checked: bool = False) -> None:
        """The window with the rows waiting (CashCheckDialog): 기록 saves the
        ticked ones; what is left stays pending."""
        if desktop_read_only():
            return
        if not self._cash_pending:
            return
        dlg = CashCheckDialog(self._cash_pending, self._cash_summary, self)
        self._cash_dialog = dlg            # tests drive it
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        chosen = dlg.chosen()
        keep = self._still_proposed(chosen)
        if keep is None:
            return
        saved = self._save_cash_rows(keep, checked=self._cash_result is not None)
        if saved is not None:
            # Rows the ledger explains by now are gone from the list too.
            left = self._still_proposed(dlg.left())
            self._set_cash_pending(dlg.left() if left is None else left)
        if saved:
            self.status_message.emit(tr(f"입출금: {saved}건 기록", f"Cash: {saved} entr(y/ies) recorded"))
        if len(keep) < len(chosen):
            n = len(chosen) - len(keep)
            self.status_message.emit(tr(f"입출금: {n}건은 장부에 이미 반영되어 기록하지 않았습니다",
                                        f"Cash: {n} entr(y/ies) already in the ledger, not recorded"))

    def _still_proposed(self, rows: list[dict]) -> list[dict] | None:
        """The rows a check on the current ledger still proposes, with the
        balances of the check that offered them (code review 2026-12-09: the
        ledger may have changed while they waited). Rows of a check whose
        balances are not known are kept; None when the DB cannot be read."""
        if not rows or self._cash_result is None:
            return list(rows)
        try:
            flows, trades = trade_db.load_cash_flows(), trade_db.load_all_trades()
        except sqlite3.Error:
            logger.error("Cash check: DB read failed", exc_info=True)
            return None
        _check, fresh = check_proposals(self._cash_result, flows, trades, _dt.date.today().isoformat())
        return still_proposed(rows, fresh)

    def _save_cash_rows(self, rows: list[dict], checked: bool = False) -> int | None:
        """Add rows to the ledger and recompute; returns how many were added,
        None when the save failed.

        `checked`: a check on the current ledger still proposes every row (the
        unattended rows, the confirm window's rows after `still_proposed`), so
        each is money the ledger does not explain yet -- a KIS-check row whose
        key is in the ledger already gets the next ":2", ":3" key and is added
        (cash_flow_calc.kis_check_keys; user decision 2026-12-12). Unchecked,
        a KIS-check row's key is what it is, and one already in the ledger is
        not added again (trade_db.add_cash_flows skips a known key)."""
        if not rows:
            return 0
        try:
            rows = [dict({k: v for k, v in r.items() if k != PROPOSED_KEY},
                         source=r.get("source") or "kis_check") for r in rows]
            kis = [r for r in rows if r["source"] == "kis_check" and not r.get("ext_key")]
            if checked and kis:
                taken = {f.get("ext_key") for f in trade_db.load_cash_flows() if f.get("ext_key")}
                keys = kis_check_keys(kis, taken)
            else:
                keys = [kis_check_key(r) for r in kis]
            for r, key in zip(kis, keys):
                r["ext_key"] = key
            n = trade_db.add_cash_flows([dict(r, ext_key=r.get("ext_key") or None) for r in rows])
        except (sqlite3.Error, ValueError) as e:
            logger.error("Cash flow save failed", exc_info=True)
            self.status_message.emit(tr(f"입출금 저장 실패: {e}", f"Cash flow save failed: {e}"))
            return None
        self._on_ledger_changed()
        return n

    def _set_cash_pending(self, rows: list[dict]) -> None:
        self._cash_pending = list(rows)
        n = len(self._cash_pending)
        self._cash_pending_btn.setText(f"{_CASH_PENDING_LABEL} ({n})" if n else _CASH_PENDING_LABEL)
        self._cash_pending_btn.setVisible(bool(n))


def _same_result(a: dict, b: dict) -> bool:
    """True when two results show the same numbers (an auto update that
    found nothing new)."""
    keys = ("weekly", "summary", "breakdown", "missing", "fx_source", "snapshot_diffs")
    return all(a.get(k) == b.get(k) for k in keys)


# Every label the currency button can show (it keeps the shared toolbar width).
register_toolbar_labels(*(label for _, label in _CURRENCY_STATES), f"{_RESNAP_LABEL} (99)",
                        f"{_CASH_PENDING_LABEL} (99)", _LEDGER_LABEL)
