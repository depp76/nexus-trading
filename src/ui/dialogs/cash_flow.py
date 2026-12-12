"""ui/dialogs/cash_flow.py — CashFlowDialog: add or edit one row of the Cash
Flow tab's ledger (docs/ui.md 8.39). The dialog only collects the input; the
tab saves it. A money movement (입금, 출금, CMA 이동) takes a positive
amount, its kind being the direction; income may be negative (a tax
withheld)."""
from __future__ import annotations

import math
import re

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import QComboBox, QDateEdit, QDialog, QFormLayout, QLabel, QLineEdit, QVBoxLayout

import trade_db
from i18n import tr
from ui.common import _fmt_num_value, button_row, make_button

# The ledger kinds' labels: tr() constants, so they live with the screens the
# language switch rebuilds, not in portfolio.cash_flow_calc (2026-12-04).
KIND_LABELS = {
    "deposit": tr("입금", "Deposit"),
    "withdrawal": tr("출금", "Withdrawal"),
    "to_cma": tr("주식→CMA", "Stock→CMA"),
    "from_cma": tr("CMA→주식", "CMA→Stock"),
    "dividend": tr("배당", "Dividend"),
    "interest": tr("예탁금 이자", "Deposit Interest"),
    "cma_interest": tr("CMA 이자", "CMA Interest"),
    "other": tr("기타", "Other"),
}



# A typed amount: digits with an optional sign and decimal part. float() alone
# also takes "1e9", "inf" and "nan" (review_codex.md #6; code review
# 2026-12-12 P2: exponent notation turned a typo into a huge amount).
_AMOUNT_RE = re.compile(r"-?\d+(\.\d+)?")


def parse_amount(text: str) -> float | None:
    """The typed total ("1,234,567", "-12.5") as a finite float, else None."""
    raw = text.replace(",", "").strip()
    if not _AMOUNT_RE.fullmatch(raw):
        return None
    value = float(raw)
    return value if math.isfinite(value) else None


class CashFlowDialog(QDialog):
    """`row` pre-fills the form (an edit, or a KIS 대조 suggestion);
    after `exec()` is accepted, `values()` is the row to save."""

    def __init__(self, row: dict | None = None, title: str | None = None, parent=None):
        super().__init__(parent)
        row = row or {}
        self.setWindowTitle(title or tr("입출금 추가", "Add Cash Flow"))
        self.setMinimumWidth(400)
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("yyyy-MM-dd")
        date = QDate.fromString(row.get("date", ""), "yyyy-MM-dd")
        self.date_edit.setDate(date if date.isValid() else QDate.currentDate())
        form.addRow(tr("날짜", "Date"), self.date_edit)

        self.kind_combo = QComboBox()
        for kind in trade_db.CASH_FLOW_KINDS:
            self.kind_combo.addItem(KIND_LABELS[kind], kind)
        idx = self.kind_combo.findData(row.get("kind", "deposit"))
        self.kind_combo.setCurrentIndex(max(idx, 0))
        form.addRow(tr("종류", "Kind"), self.kind_combo)

        self.amount_edit = QLineEdit()
        self.amount_edit.setPlaceholderText(tr("금액 (원)", "Amount (KRW)"))
        self.amount_edit.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        # Every stored decimal kept, so an unchanged edit saves the same amount
        # (code review 2026-12-12 P2: ",.0f" rounded it to a whole number).
        self.amount_edit.setText(_fmt_num_value(row.get("amount")))
        self.amount_edit.textEdited.connect(self._on_typed)
        form.addRow(tr("금액", "Amount"), self.amount_edit)

        self.name_edit = QLineEdit(row.get("name", ""))
        self.name_edit.setPlaceholderText(tr("배당이면 종목명", "Stock name for a dividend"))
        form.addRow(tr("종목", "Stock"), self.name_edit)

        self.memo_edit = QLineEdit(row.get("memo", ""))
        form.addRow(tr("메모", "Memo"), self.memo_edit)
        root.addLayout(form)

        self.hint = QLabel()
        self.hint.setObjectName("muted")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)

        self.save_btn = make_button(tr("저장", "Save"), "primary", self.accept)
        root.addLayout(button_row(make_button(tr("취소", "Cancel"), on_click=self.reject), self.save_btn))

        self.amount_edit.textChanged.connect(self._sync)
        self.kind_combo.currentIndexChanged.connect(self._sync)
        self.date_edit.dateChanged.connect(self._sync)
        self._sync()
        self.amount_edit.setFocus()

    def _on_typed(self, text: str):
        raw = text.replace(",", "").strip()
        sign = "-" if raw.startswith("-") else ""
        digits = raw.lstrip("-")
        if digits.isdigit():
            formatted = f"{sign}{int(digits):,}"
            if formatted != text:
                pos = self.amount_edit.cursorPosition()
                self.amount_edit.setText(formatted)
                self.amount_edit.setCursorPosition(max(0, pos + len(formatted) - len(text)))

    def _error(self) -> str:
        # A ledger row records money that moved: never after today, as in the
        # trade entry dialog (code review 2026-12-12 P2: any future date was saved).
        if self.date_edit.date() > QDate.currentDate():
            return tr("날짜는 오늘까지만 입력할 수 있습니다.", "The date cannot be after today.")
        amount = parse_amount(self.amount_edit.text())
        if amount is None or amount == 0:
            return tr("금액을 입력하세요.", "Enter an amount.")
        if self.kind_combo.currentData() in trade_db.CASH_FLOW_MOVES and amount < 0:
            return tr("입금·출금·CMA 이동은 양수로 입력합니다 (종류가 방향입니다).",
                      "A deposit, withdrawal or CMA move is positive (the kind is the direction).")
        return ""

    def _sync(self, *_):
        error = self._error()
        self.save_btn.setEnabled(not error)
        self.hint.setText(error or tr("수익(배당·이자·기타)은 세금처럼 빠진 돈이면 음수로 입력합니다.",
                                      "Income (dividend, interest, other) is negative for money taken, like a tax."))

    def accept(self):
        if not self._error():
            super().accept()

    def values(self) -> dict:
        return {"date": self.date_edit.date().toString("yyyy-MM-dd"), "kind": self.kind_combo.currentData(),
                "amount": parse_amount(self.amount_edit.text()), "name": self.name_edit.text().strip(),
                "memo": self.memo_edit.text().strip()}
