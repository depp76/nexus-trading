"""ui/dialogs/cash_check.py — CashCheckDialog: the rows a KIS check offers
for the cash-flow ledger, in one window (docs/ui.md 8.43).

Each row has a check box (all ticked to begin with) and opens CashFlowDialog
on a double-click or Enter to change its date, kind, amount, stock or memo.
기록 saves the ticked rows (the caller does it, from `chosen()`);
나중에 saves nothing and leaves them pending on Trading History's toolbar.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QHeaderView, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout

from i18n import tr
from portfolio.cash_flow_calc import INCOME_KINDS, edited_proposal
from ui.common import button_row, fit_to_screen, install_table_keys, make_button, setup_table
from ui.dialogs.cash_flow import KIND_LABELS, CashFlowDialog
from ui.table_items import NumericItem

COLUMNS = ["", tr("날짜", "Date"), tr("종류", "Kind"), tr("금액", "Amount"), tr("종목", "Stock"), tr("메모", "Memo")]


class CashCheckDialog(QDialog):

    def __init__(self, proposals: list[dict], summary: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("입출금 확인", "Confirm Cash Flows"))
        self._rows = [dict(p) for p in proposals]
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        self.summary = QLabel(summary)
        self.summary.setObjectName("muted")
        self.summary.setWordWrap(True)
        root.addWidget(self.summary)
        table = QTableWidget(0, len(COLUMNS))
        setup_table(table)
        table.setHorizontalHeaderLabels(COLUMNS)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(len(COLUMNS) - 1, QHeaderView.ResizeMode.Stretch)
        table.cellDoubleClicked.connect(self._edit_row)
        install_table_keys(table, on_activate=self._edit_row)
        self.table = table
        root.addWidget(table, 1)
        hint = QLabel(tr("체크한 줄만 기록합니다. 더블클릭하면 고칠 수 있습니다. "
                         "입출금은 KIS에 내역 API가 없어 조회한 날짜로 제안됩니다.",
                         "Only ticked rows are recorded; double-click a row to change it. "
                         "KIS has no transfer history, so transfers are dated the day of the check."))
        hint.setObjectName("faint")
        hint.setWordWrap(True)
        root.addWidget(hint)
        later = make_button(tr("나중에", "Later"), on_click=self.reject)
        self.save_btn = make_button(tr("기록", "Record"), "primary", self.accept)
        root.addLayout(button_row(later, self.save_btn))
        fit_to_screen(self, 860, 420)
        self._fill()

    def _fill(self):
        self.table.setRowCount(len(self._rows))
        for r, row in enumerate(self._rows):
            box = self.table.item(r, 0)
            checked = box.checkState() if box is not None else Qt.CheckState.Checked
            box = QTableWidgetItem()
            box.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            box.setCheckState(checked)
            amount = float(row["amount"])
            money = NumericItem(f"{amount:+,.0f}" if row["kind"] in INCOME_KINDS else f"{amount:,.0f}", amount)
            money.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            cells = [box, QTableWidgetItem(row["date"]), QTableWidgetItem(KIND_LABELS.get(row["kind"], row["kind"])),
                     money, QTableWidgetItem(row.get("name") or ""), QTableWidgetItem(row.get("memo") or "")]
            for c, item in enumerate(cells):
                self.table.setItem(r, c, item)

    def _edit_row(self, r: int, _c: int = 0):
        if not 0 <= r < len(self._rows):
            return
        dlg = CashFlowDialog(self._rows[r], title=tr("입출금 확인: 수정", "Confirm: edit"), parent=self)
        if dlg.exec():
            self._rows[r] = edited_proposal(self._rows[r], dlg.values())
            self._fill()

    def chosen(self) -> list[dict]:
        """The ticked rows, as edited (an edited row names the proposal it
        was under portfolio.cash_flow_calc.PROPOSED_KEY)."""
        return [row for r, row in enumerate(self._rows)
                if self.table.item(r, 0).checkState() == Qt.CheckState.Checked]

    def left(self) -> list[dict]:
        """The rows not ticked."""
        return [row for r, row in enumerate(self._rows)
                if self.table.item(r, 0).checkState() != Qt.CheckState.Checked]
