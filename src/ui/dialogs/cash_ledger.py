"""ui/dialogs/cash_ledger.py — the 입출금 장부 window (docs/ui.md 8.39, 8.43).

The ledger of money in and out of the securities accounts and the income
they earned (trade_db.cash_flows), with 원금 / 출금 / CMA 투입금 worked out
from it (portfolio.cash_flow_calc). It was the "Cash Flow" tab until 2026-12-02;
since then Trading History's 원금 · 출금 · CMA 투입금 cells show the ledger's
figures and open this window on a click, and its KIS 조회 does the check
that offers new rows (ui/dialogs/cash_check.py).

Rows come from the Kiwoom statement import (tools/import_kiwoom_statements.py),
from 입출금 추가 here and from the KIS check. `changed` is emitted after
every saved edit so Trading History re-reads the figures.
"""
from __future__ import annotations

import logging
import sqlite3

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QDialog, QHeaderView, QMenu, QMessageBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

import trade_db
from i18n import tr
from threads.account_threads import DividendScheduleThread
from portfolio.cash_flow_calc import INCOME_KINDS, dividend_detail, ledger_memo, name_tickers, replay
from ui.colors import LOSS, PROFIT
from ui.common import (
    desktop_read_only, lock_if_read_only,
    KpiStrip, TAB_SPACING, button_row, fit_to_screen, install_table_keys, make_button, make_footer_label,
    setup_table,
)
from ui.dialogs.cash_flow import KIND_LABELS, CashFlowDialog
from ui.table_items import NumericItem

logger = logging.getLogger(__name__)

# Message boxes are titled with the tab name (docs/ui.md 8.5): the ledger is
# Total Asset's window since 2026-12-04 (docs/ui.md 8.66).
_TITLE = "Total Asset"

COLUMNS = [tr("날짜", "Date"), tr("종류", "Kind"), tr("금액", "Amount"), tr("원금", "Principal"),
           tr("출금 누계", "Withdrawn"), tr("CMA 투입금", "CMA In"), tr("메모", "Memo")]
# setForeground takes a color, not a hex string.
PROFIT_COLOR, LOSS_COLOR = QColor(PROFIT), QColor(LOSS)

COL_DATE, COL_KIND, COL_AMOUNT, COL_PRINCIPAL, COL_WITHDRAWN, COL_CMA, COL_MEMO = range(7)
# 날짜 ~ CMA 투입금 get this much room beyond their contents (user direction 2026-12-03; the
# 출처 column was dropped the same day, and 종목 went into the memo, docs/ui.md 8.50).
_WIDE_COL_PAD = 28


class CashLedgerDialog(QDialog):
    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("입출금 장부", "Cash Flow Ledger"))
        self._flows: list[dict] = []
        self._rows: list[dict] = []          # replay rows, newest first (the table's order)
        self._totals: dict = {}
        self._trades: list[dict] = []
        self._tickers: dict[str, str] = {}   # company name -> ticker, from the trades
        self._schedule: dict[str, list] = {}  # ticker -> KIS dividend schedule rows (8.50)
        self._schedule_tried: set[str] = set()
        self._div_thread = None

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(TAB_SPACING)
        root.addWidget(self._build_kpi_strip())
        root.addWidget(self._build_table(), 1)
        self._footer = make_footer_label()
        self.add_btn = make_button(tr("입출금 추가", "Add Entry"), "primary", self.add_entry)
        close_btn = make_button(tr("닫기", "Close"), on_click=self.accept)
        root.addLayout(button_row(close_btn, self.add_btn, leading=(self._footer,)))
        lock_if_read_only(self.add_btn)        # read here, written on the Mac mini's web app (roadmap 4-1)
        fit_to_screen(self, 1200, 760)
        self.load()

    # ---layout ---
    def _build_kpi_strip(self) -> KpiStrip:
        strip = KpiStrip()
        self._kpi = strip
        strip.add("principal", tr("원금", "Principal"))
        strip.add("withdrawal", tr("출금", "Withdrawal"))
        strip.add("cma_principal", tr("CMA 투입금", "CMA In"))
        strip.add_divider()
        strip.add("deposits", tr("입금 합계", "Total In"))
        strip.add("withdrawals", tr("출금 합계", "Total Out"))
        strip.add_divider()
        strip.add("dividend", tr("배당", "Dividends"))
        strip.add("interest", tr("예탁금 이자", "Deposit Interest"))
        strip.add("cma_interest", tr("CMA 이자", "CMA Interest"))
        for _val, sub in strip.cells.values():
            sub.hide()
        return strip

    def _build_table(self) -> QTableWidget:
        table = QTableWidget(0, len(COLUMNS))
        setup_table(table, empty_text=tr("기록이 없습니다. 입출금 추가나 키움 명세서 가져오기로 채웁니다.",
                                         "No entries yet. Add one, or import the Kiwoom statements."))
        table.setHorizontalHeaderLabels(COLUMNS)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        for c in range(COL_CMA + 1):
            header.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(COL_MEMO, QHeaderView.ResizeMode.Stretch)
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(self._on_context_menu)
        table.cellDoubleClicked.connect(self._edit_row)
        install_table_keys(table, on_activate=self._edit_row)
        QShortcut(QKeySequence(QKeySequence.StandardKey.Delete), table, activated=self._delete_selected)
        self._table = table
        return table

    # ---data ---
    def load(self):
        """Re-read the ledger and redraw everything."""
        try:
            self._flows = trade_db.load_cash_flows()
        except sqlite3.Error as e:
            self._db_failed(tr("장부를 읽지 못했습니다", "Could not read the ledger"), e)
            return
        try:
            self._trades = trade_db.load_all_trades()
        except sqlite3.Error:
            logger.warning("Cash ledger: trades unreadable, dividend details skipped", exc_info=True)
            self._trades = []
        self._tickers = name_tickers(self._trades)
        rows, self._totals = replay(self._flows)
        self._rows = list(reversed(rows))
        self._fill_table()
        self._start_dividend_details()
        self._fill_kpis()
        self._footer.setText(tr(f"기록 {len(self._flows)}건 · 더블클릭·Enter 수정, Delete 삭제",
                                f"{len(self._flows)} entries · double-click/Enter to edit, Delete to remove"))

    def _fill_table(self):
        table = self._table
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(len(self._rows))
            for r, row in enumerate(self._rows):
                kind = row["kind"]
                cells = [
                    QTableWidgetItem(row["date"]),
                    QTableWidgetItem(KIND_LABELS.get(kind, kind)),
                    self._money(row["amount"], signed=kind in INCOME_KINDS),
                    self._money(row["principal"]),
                    self._money(row["withdrawal_total"]),
                    self._money(row["cma_principal"]),
                    QTableWidgetItem(self._memo(row)),
                ]
                for c in (COL_DATE, COL_KIND):
                    cells[c].setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                for c, item in enumerate(cells):
                    table.setItem(r, c, item)
            for c in range(COL_CMA + 1):
                table.resizeColumnToContents(c)
                table.setColumnWidth(c, table.columnWidth(c) + _WIDE_COL_PAD)
        finally:
            table.setUpdatesEnabled(True)

    def _memo(self, row: dict) -> str:
        detail = None
        if row["kind"] == "dividend":
            ticker = self._tickers.get((row.get("name") or "").strip())
            if ticker and ticker in self._schedule:
                detail = dividend_detail(row, self._schedule[ticker], self._trades, ticker)
        return ledger_memo(row, detail)

    # ---dividend details (docs/ui.md 8.50) ---
    def _start_dividend_details(self):
        """Fetch (or read from cache) the dividend schedule of the stocks the
        ledger's dividends name, once per stock while the window is open; the
        memo cells are redrawn when it comes back."""
        pay_dates: dict[str, list[str]] = {}
        for row in self._rows:
            ticker = self._tickers.get((row.get("name") or "").strip()) if row["kind"] == "dividend" else None
            if ticker and ticker not in self._schedule_tried:
                pay_dates.setdefault(ticker, []).append(row["date"])
        if not pay_dates or (self._div_thread is not None and self._div_thread.isRunning()):
            return
        self._schedule_tried |= set(pay_dates)
        thread = DividendScheduleThread(pay_dates)
        thread.finished.connect(self._on_dividend_schedule)
        self._div_thread = thread
        owner = self.parent()
        if hasattr(owner, "_track_thread"):
            owner._track_thread(thread)      # stopped with the app (MainWindow.closeEvent)
        thread.start()

    def _on_dividend_schedule(self, schedule: dict, error: str):
        self._schedule.update(schedule)
        if error:
            logger.info("Cash ledger: some dividend schedules unavailable: %s", error)
        if schedule:
            self._fill_table()
        self._start_dividend_details()        # dividends added while it ran

    def done(self, result: int) -> None:
        thread = self._div_thread
        if thread is not None and thread.isRunning():
            thread.blockSignals(True)          # no late redraw of a closed window
            thread.requestInterruption()
        super().done(result)

    @staticmethod
    def _money(value: float, signed: bool = False) -> NumericItem:
        item = NumericItem(f"{value:+,.0f}" if signed else f"{value:,.0f}", value)
        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if signed and value:
            item.setForeground(PROFIT_COLOR if value > 0 else LOSS_COLOR)
        return item

    def _fill_kpis(self):
        t = self._totals
        for key in ("principal", "withdrawal", "cma_principal", "deposits", "withdrawals"):
            self._kpi.set_value(key, f"{t[key]:,.0f}")
        for key in ("dividend", "interest", "cma_interest"):
            v = t[key]
            self._kpi.set_value(key, f"{v:+,.0f}", (PROFIT if v > 0 else LOSS) if v else None)
        self._kpi.set_value("principal", f"{t['principal']:,.0f}", tooltip=tr(
            "입금 − 그중 출금을 되돌려 넣은 몫 (재입금은 출금에서 뺌)",
            "Deposits − the part that paid back withdrawals (a re-deposit lowers the withdrawal)"))
        self._kpi.set_value("withdrawal", f"{t['withdrawal']:,.0f}", tooltip=tr(
            "출금 합계 − 재입금. 다른 자산이 된 돈으로 총자산에 들어갑니다",
            "Withdrawals − re-deposits: money that became other assets, part of total assets"))

    # ---editing ---
    def add_entry(self):
        if desktop_read_only():
            return
        dlg = CashFlowDialog(parent=self)
        if dlg.exec():
            self._save_new([dict(dlg.values(), source="manual")])

    def _save_new(self, rows: list[dict]) -> bool:
        try:
            trade_db.add_cash_flows(rows)
        except ValueError as e:
            QMessageBox.warning(self, _TITLE, str(e))
            return False
        except sqlite3.Error as e:
            self._db_failed(tr("기록을 저장하지 못했습니다", "Could not save the entry"), e)
            return False
        self._reload()
        return True

    def _db_failed(self, what: str, e: Exception) -> None:
        """A locked or failing portfolio.db: log it and tell the user; the
        window keeps what it shows (same handling as Trading History's
        _save_cash_rows)."""
        logger.error("Cash ledger: %s", what, exc_info=True)
        QMessageBox.warning(self, _TITLE, f"{what}:\n{e}")

    def _reload(self):
        self.load()
        self.changed.emit()

    def _row_at(self, r: int) -> dict | None:
        return self._rows[r] if 0 <= r < len(self._rows) else None

    def _edit_row(self, r: int, _c: int = 0):
        if desktop_read_only():
            return
        row = self._row_at(r)
        if row is None:
            return
        dlg = CashFlowDialog(row, title=tr("입출금 수정", "Edit Cash Flow"), parent=self)
        if not dlg.exec():
            return
        try:
            trade_db.update_cash_flow(row["id"], dlg.values())
        except ValueError as e:
            QMessageBox.warning(self, _TITLE, str(e))
            return
        except sqlite3.Error as e:
            self._db_failed(tr("기록을 고치지 못했습니다", "Could not update the entry"), e)
            return
        self._reload()

    def _delete_selected(self):
        if desktop_read_only():
            return
        rows = sorted({i.row() for i in self._table.selectedIndexes()})
        targets = [self._rows[r] for r in rows if self._row_at(r) is not None]
        if not targets:
            return
        reply = QMessageBox.question(
            self, _TITLE, tr(f"선택한 기록 {len(targets)}건을 삭제할까요?", f"Delete the {len(targets)} selected entries?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            trade_db.delete_cash_flows([row["id"] for row in targets])     # one transaction: all or none
        except sqlite3.Error as e:
            self._db_failed(tr("기록을 삭제하지 못했습니다", "Could not delete the entry"), e)
            return
        self._reload()

    def _on_context_menu(self, pos):
        if desktop_read_only():
            return
        r = self._table.rowAt(pos.y())
        if self._row_at(r) is None:
            return
        menu = QMenu(self)
        menu.addAction(tr("수정", "Edit"), lambda: self._edit_row(r))
        menu.addAction(tr("삭제", "Delete"), self._delete_selected)
        menu.exec(self._table.viewport().mapToGlobal(pos))
