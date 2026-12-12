"""ui/dialogs/trade_edit.py — Trade entry/edit dialogs for TradingHistoryTab (buy side, sell side, new trade).

Split out of the former single ui/dialogs.py (2026-09-17)."""
from i18n import tr
import logging
from datetime import datetime

from PyQt6.QtWidgets import (
    QDialog, QFormLayout,
    QLineEdit, QComboBox, QMessageBox,
    QApplication,
)
from PyQt6.QtCore import Qt


logger = logging.getLogger(__name__)

from ui.common import (
    make_button,
    button_row,
    _fmt_num_edit,
    _fmt_num_value,
    _validate_date_str,
    _normalize_date_str,
    _validate_positive_number,
    _mk_field_validator,
)
from threads.universe_threads import TickerValidateThread

# Message boxes carry the owning tab's name (docs/ui.md 8.5).
_TITLE = "Trading History"

# Edit dialogs (docs/ui.md 8.17): 380px wide at least so dates and amounts
# are never clipped, labels right-aligned on one column, fields growing.
_DIALOG_MIN_W = 400

# Field-validator tooltips (red border + this text on bad input).
_MSG_DATE = tr("날짜 형식이 올바르지 않거나 미래 날짜입니다 (YYYY-MM-DD, 오늘까지)",
               "Invalid date format or a future date (YYYY-MM-DD, today at the latest)")
_MSG_POSITIVE = tr("0보다 큰 숫자를 입력하세요", "Enter a number greater than 0")
_MSG_SELL_REQUIRED = tr("매도를 기록하려면 0보다 큰 숫자가 필요합니다", "A number greater than 0 is required to record a sell")
_MSG_SELL_DATE_REQUIRED = tr("매도 값을 입력하면 매도일(YYYY-MM-DD)이 필요합니다",
                             "A sell date (YYYY-MM-DD) is required once a sell value is entered")
_MSG_AMOUNT = tr("비워 두거나 0보다 큰 숫자를 입력하세요", "Leave empty or enter a number greater than 0")


def _validate_optional_amount(text: str) -> bool:
    """An amount field: empty (auto-calculated) or a positive finite number;
    "inf" used to pass and fail only at the DB save (review_agy M12-6)."""
    if not text.replace(",", "").strip():
        return True
    return _validate_positive_number(text)


def _validate_trade_date(text: str) -> bool:
    """A trade's date: YYYY-MM-DD and not after today (a typo such as
    2099-01-01 used to be saved, and a saved trade cannot be changed)."""
    if not _validate_date_str(text):
        return False
    return datetime.strptime(text.strip(), "%Y-%m-%d").date() <= datetime.now().date()


def _to_float(text: str) -> float:
    """A number field's text ("1,234.5", "12%") as a float, 0.0 when it is no number."""
    try:
        return float(text.replace(',', '').replace('%', '').strip())
    except ValueError:
        return 0.0


def _fields_ok(dialog: QDialog, *validators) -> bool:
    """Run every field validator (each one marks its own field) and warn once
    when any failed."""
    results = [validate() for validate in validators]
    if all(results):
        return True
    QMessageBox.warning(dialog, _TITLE, tr("빨간 테두리로 표시된 칸을 확인하세요.",
                                           "Please check the highlighted fields (shown with a red border)."))
    return False


def _install_buy_validators(dialog: QDialog, date_edit: QLineEdit, price_edit: QLineEdit, qty_edit: QLineEdit,
                            amount_edit: QLineEdit) -> None:
    """Real-time validation of the buy fields: red border + tooltip on bad
    input (roadmap 2-5). Stores the validators on the dialog as ``_val_date``,
    ``_val_price``, ``_val_qty`` and ``_val_amount``, and runs them once so
    pre-filled bad data is flagged on open."""
    dialog._val_date = _mk_field_validator(date_edit, _validate_trade_date, _MSG_DATE)
    dialog._val_price = _mk_field_validator(price_edit, _validate_positive_number, _MSG_POSITIVE)
    dialog._val_qty = _mk_field_validator(qty_edit, _validate_positive_number, _MSG_POSITIVE)
    dialog._val_amount = _mk_field_validator(amount_edit, _validate_optional_amount, _MSG_AMOUNT)
    for edit, validate in ((date_edit, dialog._val_date), (price_edit, dialog._val_price),
                           (qty_edit, dialog._val_qty), (amount_edit, dialog._val_amount)):
        edit.textChanged.connect(validate)
        validate()


def _form_layout(dialog: QDialog) -> QFormLayout:
    layout = QFormLayout(dialog)
    layout.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    layout.setHorizontalSpacing(10)
    layout.setVerticalSpacing(8)
    return layout


# ---------------------------------------------------------------------------
# TradeEntryDialog — Enter a new trade into TradingHistoryTab
# ---------------------------------------------------------------------------
class TradeEntryDialog(QDialog):
    """Dialog for entering a new trade into TradingHistoryTab."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("거래 추가", "Add New Trade"))
        self.setMinimumWidth(_DIALOG_MIN_W)
        self.result_data = None
        self._validate_thread = None
        self._pending = None  # input snapshot of the in-flight ticker check

        layout = _form_layout(self)

        self.market_combo = QComboBox()
        # One US choice (user decision 2026-11-15): the stored value is "US";
        # trades saved earlier as NASDAQ / NASDAQ 100 / NYSE / AMEX keep their
        # value and are still US everywhere (data.cache.is_us_market).
        for value, label in (("KOSPI", "KOSPI"), ("KOSDAQ", "KOSDAQ"), ("US", tr("미국", "US"))):
            self.market_combo.addItem(label, value)

        self.ticker_edit = QLineEdit()
        self.ticker_edit.setPlaceholderText(tr("종목코드 (예: 005930, QQQM)", "Ticker (e.g. QQQM or 005930)"))

        self.buy_date_edit = QLineEdit(datetime.now().strftime("%Y-%m-%d"))
        self.buy_date_edit.setPlaceholderText("YYYY-MM-DD")
        self.buy_price_edit = QLineEdit()
        self.qty_edit = QLineEdit()
        self.buy_amount_edit = QLineEdit()
        self.buy_amount_edit.setPlaceholderText(tr("비우면 자동 계산", "Auto-calculated if empty"))

        layout.addRow(tr("시장:", "Market:"), self.market_combo)
        layout.addRow(tr("종목코드:", "Ticker:"), self.ticker_edit)
        layout.addRow(tr("매수일:", "Buy Date:"), self.buy_date_edit)
        layout.addRow(tr("매수가:", "Buy Price:"), self.buy_price_edit)
        layout.addRow(tr("매수 수량:", "Buy Quantity:"), self.qty_edit)
        layout.addRow(tr("매수 금액:", "Buy Amount:"), self.buy_amount_edit)

        # ---1,000-separator auto-format ---
        self.buy_price_edit.textEdited.connect(
            lambda t: _fmt_num_edit(self.buy_price_edit, t, decimal=True))
        # decimal=True: a whole-number format turned a typed "1.5" into "15"
        # (US fractional shares; code review 2026-12-12).
        self.qty_edit.textEdited.connect(
            lambda t: _fmt_num_edit(self.qty_edit, t, decimal=True))
        self.buy_amount_edit.textEdited.connect(
            lambda t: _fmt_num_edit(self.buy_amount_edit, t, decimal=True))

        _install_buy_validators(self, self.buy_date_edit, self.buy_price_edit, self.qty_edit,
                                self.buy_amount_edit)

        # 취소 → 저장, right-aligned; no default button (docs/ui.md 8.17).
        self.save_btn = make_button(tr("저장", "Save"), "primary", self.on_save)
        self.cancel_btn = make_button(tr("취소", "Cancel"), on_click=self.reject)
        btn_box = button_row(self.cancel_btn, self.save_btn)

        layout.addRow(btn_box)

    def on_save(self):
        market = self.market_combo.currentData()
        ticker = self.ticker_edit.text().strip().upper()
        if not ticker:
            QMessageBox.warning(self, _TITLE, tr("종목코드를 입력하세요.", "Ticker is required."))
            return

        if not _fields_ok(self, self._val_date, self._val_price, self._val_qty, self._val_amount):
            return

        # Everything the record is built from is frozen here, and the inputs
        # are locked until the reply lands: the reply validates *this* market/
        # ticker, so reading the widgets again in _on_ticker_validated() could
        # pair one stock's company name with another ticker, or save numbers
        # typed after the check (review_codex.md #3).
        b_price = _to_float(self.buy_price_edit.text())
        qty = _to_float(self.qty_edit.text())
        b_amt = _to_float(self.buy_amount_edit.text())
        self._pending = {
            "market": market,
            "ticker": ticker,
            "buy_date": _normalize_date_str(self.buy_date_edit.text()),
            "buy_price": b_price,
            "qty": qty,
            "buy_amount": b_amt if b_amt > 0 else b_price * qty,
        }

        # Ticker validation hits the network (fetch_single_stock -> yahooquery ->
        # Naver fallback chain), so it runs on TickerValidateThread instead of
        # blocking the UI thread here. Buttons stay disabled and closeEvent()
        # ignores close requests until _on_ticker_validated() fires, so the
        # dialog can't be destroyed while the thread still holds a connection to it.
        self._set_inputs_enabled(False)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)

        thread = TickerValidateThread(market, ticker)
        thread.finished.connect(self._on_ticker_validated)
        self._validate_thread = thread
        # The reply is emitted from inside run(): accept() can return exec()
        # and drop this dialog while run() has not returned yet. The owning
        # tab keeps the thread referenced until it has finished and stops it
        # at shutdown (review_agy C2).
        owner = self.parent()
        if owner is not None and hasattr(owner, "_track_thread"):
            owner._track_thread(thread)
        thread.start()

    def _set_inputs_enabled(self, enabled: bool) -> None:
        for w in (self.market_combo, self.ticker_edit, self.buy_date_edit, self.buy_price_edit,
                  self.qty_edit, self.buy_amount_edit, self.save_btn, self.cancel_btn):
            w.setEnabled(enabled)

    def _on_ticker_validated(self, is_valid: bool, company: str, err: str):
        QApplication.restoreOverrideCursor()
        self._set_inputs_enabled(True)
        pending, self._pending = self._pending, None
        if pending is None:
            return

        if not is_valid:
            QMessageBox.warning(
                self, _TITLE,
                tr(f"종목 정보를 찾을 수 없는 종목코드입니다:\n{pending['ticker']}\n\n상세: {err or ''}", f"Ticker is not valid (Could not find stock information):\n{pending['ticker']}\n\nDetails: {err or ''}"),
            )
            return

        if not self._confirm_save(pending, company):
            return          # back to the form, inputs as they were

        self.result_data = {
            **pending,
            "company": company,
            "sell_date": "",
            "sell_price": 0.0,
            "sell_qty": 0.0,
            "sell_amount": 0.0,
        }
        self.accept()

    def _confirm_save(self, pending: dict, company: str) -> bool:
        """The last look before the save: a saved trade can be neither edited
        nor deleted (docs/ui.md 8.54), so the record is shown on one line."""
        name = f"{company} ({pending['ticker']})" if company else pending["ticker"]
        qty, price, amount = (_fmt_num_value(pending[k]) for k in ("qty", "buy_price", "buy_amount"))
        answer = QMessageBox.question(self, _TITLE, tr(
            f"{name} · 수량 {qty} · 단가 {price} · 금액 {amount}\n\n"
            f"매수일 {pending['buy_date']}. 저장한 거래는 수정하거나 삭제할 수 없습니다. 저장할까요?",
            f"{name} · qty {qty} · price {price} · amount {amount}\n\n"
            f"Bought {pending['buy_date']}. A saved trade cannot be edited or deleted. Save it?"))
        return answer == QMessageBox.StandardButton.Yes

    def _validating(self) -> bool:
        return self._pending is not None or (
            self._validate_thread is not None and self._validate_thread.isRunning())

    def closeEvent(self, event):
        """Block window-close (title-bar X, Alt+F4, ...) while a validation
        thread is still running -- see the comment in on_save()."""
        if self._validating():
            event.ignore()
            return
        super().closeEvent(event)

    def reject(self):
        """Esc goes straight to reject(), not closeEvent(): ignored while the
        ticker check runs too, so the dialog is not dropped under a running
        thread and the wait cursor is always restored (review_agy C2)."""
        if self._validating():
            return
        super().reject()
