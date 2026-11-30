"""ui/field_inputs.py — QLineEdit number formatting and field validators (red border + tooltip
on bad input) for the entry dialogs. Re-exported by ui.common, where they used to live."""
import math
import datetime as _dt
from collections.abc import Callable

from PyQt6.QtWidgets import (
    QLineEdit,
)

from ui.colors import DANGER, DANGER_BG


_FIELD_ERROR_STYLE = f"border: 1px solid {DANGER}; background-color: {DANGER_BG};"


def _fmt_num_edit(edit: QLineEdit, text: str, decimal: bool = False) -> None:
    """Re-format text with thousands commas and update QLineEdit in-place.
    Preserves cursor position. Supports optional decimal part.
    """
    raw = text.replace(',', '').strip()
    if not raw:
        return
    try:
        if decimal and '.' in raw:
            int_part, dec_part = raw.split('.', 1)
            int_part = int_part or '0'
            formatted = f"{int(int_part):,}.{dec_part}"
        else:
            formatted = f"{int(float(raw)):,}"
        if formatted != text:
            pos = edit.cursorPosition()
            delta = len(formatted) - len(text)
            edit.blockSignals(True)
            edit.setText(formatted)
            edit.setCursorPosition(max(0, pos + delta))
            edit.blockSignals(False)
    except (ValueError, OverflowError):
        pass


def _fmt_num_value(value) -> str:
    """Pre-fill text for an edit field: thousands commas, every stored decimal
    kept and trailing zeros dropped (123.45 -> "123.45", 700000.0 -> "700,000"),
    so opening an edit dialog and saving unchanged round-trips the value.
    Empty for 0/None, which the dialogs treat as "not entered"."""
    if not value:
        return ""
    return f"{float(value):,.10f}".rstrip("0").rstrip(".")


def _set_field_error(edit: QLineEdit, message: str = "") -> None:
    """Apply red-border error styling and tooltip on QLineEdit when message is truthy,
    or clear error styling when message is empty.
    """
    if message:
        edit.setStyleSheet(_FIELD_ERROR_STYLE)
        edit.setToolTip(message)
    else:
        edit.setStyleSheet("")
        edit.setToolTip("")


def _validate_date_str(text: str) -> bool:
    """True if text is a valid YYYY-MM-DD date.

    strptime's %Y-%m-%d accepts non-zero-padded month/day too (e.g. "2026-7-8"),
    so this validates parseability only -- callers that persist the value must
    run it through _normalize_date_str() first to get a consistent
    zero-padded form (portfolio.db's sell_date/buy_date columns previously
    ended up with a mix of both, which pandas parses fine but other tools may not).
    """
    text = text.strip()
    if not text:
        return False
    try:
        _dt.datetime.strptime(text, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _normalize_date_str(text: str) -> str:
    """Reformats an already-valid YYYY-MM-DD date string to zero-padded form
    (e.g. "2026-7-8" -> "2026-07-08"). Returns the input stripped and
    unchanged if it doesn't parse -- callers should validate with
    _validate_date_str() first."""
    text = text.strip()
    try:
        return _dt.datetime.strptime(text, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        return text


def _validate_positive_number(text: str) -> bool:
    """True if text parses (after stripping ',' and '%') to a strictly positive,
    finite float -- float() accepts "inf"/"1e309"/"nan" (review_codex.md #6)."""
    text = text.replace(",", "").replace("%", "").strip()
    if not text:
        return False
    try:
        v = float(text)
    except ValueError:
        return False
    return math.isfinite(v) and v > 0


def _mk_field_validator(edit: QLineEdit, check_fn: Callable[[str], bool], error_msg: str) -> Callable[[], bool]:
    """Build a no-argument validator closure connected to QLineEdit.textChanged for live feedback."""
    def _run(_ignored=None) -> bool:
        ok = check_fn(edit.text())
        _set_field_error(edit, "" if ok else error_msg)
        return ok
    return _run
