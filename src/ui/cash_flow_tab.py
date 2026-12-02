"""ui/cash_flow_tab.py — CashFlowTab, the "Cash Flow" tab (docs/ui.md 8.39).

The ledger of money in and out of the securities accounts and the income
they earned (trade_db.cash_flows), with 원금 / 출금 / CMA 투입금 worked out
from it (ui.cash_flow_calc) instead of typed by hand. Built beside Trading
History and Total Assets, which stay as they are until the user approves the
switch (user direction 2026-12-02); the footer compares the ledger's three
figures with the ones Trading History holds.

Rows come from the Kiwoom statement import (tools/import_kiwoom_statements.py),
from 입출금 추가 and from KIS 대조, which reads the stock account's deposit
and the CMA balance and offers a row for any gap the ledger and the trades
do not explain (KIS has no API for an account's transfers).
"""
from __future__ import annotations

import logging

from PyQt6.QtCore import QDate, QSettings, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QHBoxLayout, QHeaderView, QMenu, QMessageBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import trade_db
from i18n import tr
from threads.fetch_threads import KisCashThread
from data_fetcher import is_kr_code
from ui.cash_flow_calc import (
    INCOME_KINDS, KIND_LABELS, KIS_START, SOURCE_LABELS, compare_with_history, expected_dividends, merge_dividends,
    reconcile, replay, rights_dividends, suggest,
)
from ui.colors import LOSS, PROFIT
from ui.common import (
    KpiStrip, TAB_MARGINS, TAB_SPACING, ThreadOwnerMixin, fix_toolbar_widths, install_table_keys,
    make_button, make_footer_label, register_toolbar_labels, setup_table, stale_sender,
)
from ui.dialogs import CashFlowDialog
from ui.table_items import NumericItem

logger = logging.getLogger(__name__)

_TITLE = "Cash Flow"     # message boxes are titled with the tab name (docs/ui.md 8.5)

_LBL_CHECK = tr("KIS 대조", "KIS Check")
_LBL_ADD = tr("입출금 추가", "Add Entry")
register_toolbar_labels(_LBL_CHECK, _LBL_ADD)

COLUMNS = [tr("날짜", "Date"), tr("종류", "Kind"), tr("금액", "Amount"), tr("원금", "Principal"),
           tr("출금 누계", "Withdrawn"), tr("CMA 투입금", "CMA In"), tr("종목", "Stock"),
           tr("메모", "Memo"), tr("출처", "Source")]
# setForeground takes a color, not a hex string.
PROFIT_COLOR, LOSS_COLOR = QColor(PROFIT), QColor(LOSS)

COL_DATE, COL_KIND, COL_AMOUNT, COL_PRINCIPAL, COL_WITHDRAWN, COL_CMA, COL_NAME, COL_MEMO, COL_SOURCE = range(9)


def _history_figures() -> dict:
    """원금 / 출금 / CMA 투입금 as Trading History holds them (its QSettings)."""
    settings = QSettings("PortfolioManagement", "PortfolioManagement")
    out = {}
    for key in ("principal", "withdrawal", "cma_principal"):
        raw = str(settings.value(f"trading_history/{key}", "") or "").replace(",", "").strip()
        try:
            out[key] = float(raw) if raw else 0.0
        except ValueError:
            out[key] = 0.0
    return out


class CashFlowTab(ThreadOwnerMixin, QWidget):
    status_message = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._flows: list[dict] = []
        self._rows: list[dict] = []          # replay rows, newest first (the table's order)
        self._totals: dict = {}
        self._kis_thread = None

        root = QVBoxLayout(self)
        root.setContentsMargins(*TAB_MARGINS)
        root.setSpacing(TAB_SPACING)
        root.addLayout(self._build_toolbar())
        root.addWidget(self._build_kpi_strip())
        root.addWidget(self._build_table(), 1)
        self._footer = make_footer_label()
        root.addWidget(self._footer)
        self.load()

    # ---layout ---
    def _build_toolbar(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch()
        self.check_btn = make_button(_LBL_CHECK, on_click=self.run_kis_check, tooltip=tr(
            "KIS 주식 계좌 예수금과 CMA 잔고를 장부·거래 기록과 맞춰 보고, 차이가 있으면 기록을 제안합니다",
            "Compare the KIS deposit and CMA balance with the ledger and trades; a gap is offered as a new entry"))
        self.add_btn = make_button(_LBL_ADD, "primary", self.add_entry)
        fix_toolbar_widths([self.check_btn, self.add_btn])
        row.addWidget(self.check_btn)
        row.addWidget(self.add_btn)
        return row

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
        self._flows = trade_db.load_cash_flows()
        rows, self._totals = replay(self._flows)
        self._rows = list(reversed(rows))
        self._fill_table()
        self._fill_kpis()
        self._update_footer()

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
                    QTableWidgetItem(row.get("name") or ""),
                    QTableWidgetItem(self._memo(row)),
                    QTableWidgetItem(SOURCE_LABELS.get(row.get("source"), row.get("source") or "")),
                ]
                for c, item in enumerate(cells):
                    table.setItem(r, c, item)
        finally:
            table.setUpdatesEnabled(True)

    @staticmethod
    def _memo(row: dict) -> str:
        memo = row.get("memo") or ""
        if row["kind"] == "deposit" and row.get("redeposit"):
            part = tr(f"재입금 {row['redeposit']:,.0f}", f"re-deposit {row['redeposit']:,.0f}")
            memo = f"{part} · {memo}" if memo else part
        return memo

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

    def _update_footer(self):
        parts = []
        for label, ledger, history in compare_with_history(self._totals, _history_figures()):
            if abs(ledger - history) < 0.5:
                parts.append(f"{label} ✓")
            else:
                parts.append(tr(f"{label} 차이 {ledger - history:+,.0f}", f"{label} differs by {ledger - history:+,.0f}"))
        self._footer.setText(tr(f"Trading History 값과 비교: {' · '.join(parts)}   ·   기록 {len(self._flows)}건",
                                f"Against Trading History: {' · '.join(parts)}   ·   {len(self._flows)} entries"))

    def showEvent(self, event):
        super().showEvent(event)
        self._update_footer()        # Trading History's figures may have changed meanwhile

    # ---editing ---
    def add_entry(self):
        dlg = CashFlowDialog(parent=self)
        if dlg.exec():
            self._save_new([dict(dlg.values(), source="manual")])

    def _save_new(self, rows: list[dict]) -> bool:
        try:
            trade_db.add_cash_flows(rows)
        except ValueError as e:
            QMessageBox.warning(self, _TITLE, str(e))
            return False
        self.load()
        return True

    def _row_at(self, r: int) -> dict | None:
        return self._rows[r] if 0 <= r < len(self._rows) else None

    def _edit_row(self, r: int, _c: int = 0):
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
        self.load()

    def _delete_selected(self):
        rows = sorted({i.row() for i in self._table.selectedIndexes()})
        targets = [self._rows[r] for r in rows if self._row_at(r) is not None]
        if not targets:
            return
        reply = QMessageBox.question(
            self, _TITLE, tr(f"선택한 기록 {len(targets)}건을 삭제할까요?", f"Delete the {len(targets)} selected entries?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        for row in targets:
            trade_db.delete_cash_flow(row["id"])
        self.load()

    def _on_context_menu(self, pos):
        r = self._table.rowAt(pos.y())
        if self._row_at(r) is None:
            return
        menu = QMenu(self)
        menu.addAction(tr("수정", "Edit"), lambda: self._edit_row(r))
        menu.addAction(tr("삭제", "Delete"), self._delete_selected)
        menu.exec(self._table.viewport().mapToGlobal(pos))

    # ---KIS check ---
    def run_kis_check(self):
        self.check_btn.setEnabled(False)
        self.status_message.emit(tr("KIS 예수금·CMA 잔고 조회 중...", "Fetching the KIS deposit and CMA balance..."))
        thread = KisCashThread(self._dividend_tickers(), KIS_START)
        thread.finished.connect(self._on_kis_cash)
        self._track_thread(thread, "_kis_thread")
        thread.start()

    def _on_kis_cash(self, result: dict, error: str):
        if stale_sender(self, "_kis_thread"):
            return
        self.check_btn.setEnabled(True)
        if error:
            self.status_message.emit(tr(f"KIS 조회 실패: {error}", f"KIS fetch failed: {error}"))
            QMessageBox.warning(self, _TITLE, tr(f"KIS 조회에 실패했습니다.\n{error}", f"The KIS fetch failed.\n{error}"))
            return
        trades = trade_db.load_all_trades()
        check = reconcile(self._flows, trades, deposit=result["deposit"], cma=result["cma"])
        self.status_message.emit(self._check_summary(result, check))
        today = QDate.currentDate().toString("yyyy-MM-dd")
        dividends = merge_dividends(
            rights_dividends(result.get("rights") or [], trades, self._flows, start=KIS_START, today=today),
            expected_dividends(result.get("schedule") or {}, trades, self._flows, start=KIS_START, today=today))
        proposals = suggest(check, today, dividends)
        if result.get("dividend_error"):
            self.status_message.emit(tr(f"배당 조회 일부 실패: {result['dividend_error']}",
                                        f"Part of the dividend lookup failed: {result['dividend_error']}"))
        if not proposals:
            QMessageBox.information(self, _TITLE, self._check_summary(result, check) + "\n\n"
                                    + tr("장부와 KIS 잔고가 일치합니다.", "The ledger matches the KIS balances."))
            return
        saved = 0
        for i, row in enumerate(proposals, 1):
            dlg = CashFlowDialog(row, title=tr(f"KIS 대조: 차이 기록 ({i}/{len(proposals)})",
                                               f"KIS check: record the gap ({i}/{len(proposals)})"), parent=self)
            dlg.hint.setText(self._check_summary(result, check))
            if dlg.exec() and self._save_new([dict(dlg.values(), source="kis_check")]):
                saved += 1
        self.status_message.emit(tr(f"KIS 대조: 기록 {saved}건 추가", f"KIS check: {saved} entries added"))

    @staticmethod
    def _dividend_tickers() -> list[str]:
        """KR stocks held at any time since KIS_START: the ones that can have
        paid a dividend into the KIS account."""
        return sorted({t["ticker"] for t in trade_db.load_all_trades()
                       if t.get("ticker") and is_kr_code(t["ticker"])
                       and (not t.get("sell_date") or t["sell_date"] >= KIS_START)})

    @staticmethod
    def _check_summary(result: dict, check: dict) -> str:
        lines = [tr(f"주식 계좌 예수금 {result['deposit']:,.0f} (장부 기준 {check['expected_deposit']:,.0f}, "
                    f"차이 {check['deposit_gap']:+,.0f})",
                    f"Stock deposit {result['deposit']:,.0f} (ledger {check['expected_deposit']:,.0f}, "
                    f"gap {check['deposit_gap']:+,.0f})")]
        if check["cma_gap"] is None:
            lines.append(tr(f"CMA 잔고를 읽지 못했습니다 {result.get('cma_error', '')}",
                            f"CMA balance unreadable {result.get('cma_error', '')}"))
        else:
            lines.append(tr(f"CMA 잔고 {result['cma']:,.0f} (장부 기준 {check['expected_cma']:,.0f}, "
                            f"차이 {check['cma_gap']:+,.0f})",
                            f"CMA {result['cma']:,.0f} (ledger {check['expected_cma']:,.0f}, gap {check['cma_gap']:+,.0f})"))
        return "\n".join(lines)

    # ---language switch (main.switch_language) ---
    def export_state(self) -> dict:
        return {}

    def import_state(self, state: dict) -> None:
        pass
