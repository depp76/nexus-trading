"""ui/common.py — Shared UI helpers and styling constants.

Contains:
  - Font and styling factories (create_font, the FONT_* scale)
  - Buttons, toolbar widths, table setup, KPI strip / cards and badges
  - Re-exports of the helpers that moved out on 2026-11-30, so callers keep
    importing them from here: ui.field_inputs (number formatting and field
    validators), ui.thread_owner (ThreadOwnerMixin, retire_thread, ...) and
    ui.json_store (atomic_save_json, safe_load_json)
"""

import logging
from typing import Literal
from collections.abc import Callable

from PyQt6.QtCore import QObject, QEvent, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QLineEdit, QPushButton, QTableWidget, QHeaderView, QLabel, QFrame, QHBoxLayout, QVBoxLayout,
    QWidget, QApplication, QGridLayout, QTabBar, QSizePolicy, QWIDGETSIZE_MAX,
)
from PyQt6.QtGui import QFont, QPainter, QColor, QKeySequence

import fonts
from i18n import tr
from ui.theme import TEXT, TEXT_FAINT, TEXT_MUTED
from ui.colors import OK, DANGER
from ui.field_inputs import (  # noqa: F401 - re-exported: these lived here until 2026-11-30
    _FIELD_ERROR_STYLE, _fmt_num_edit, _fmt_num_value, _set_field_error, _validate_date_str, _normalize_date_str,
    _validate_positive_number, _mk_field_validator,
)
from ui.thread_owner import (  # noqa: F401 - re-exported: these lived here until 2026-11-30
    cancel_thread, RETIRE_POLL_MS, _thread_running, retire_when_idle, retire_thread, stale_sender, ThreadOwnerMixin,
    _thread_is_finished,
)
from ui.json_store import (  # noqa: F401 - re-exported: these lived here until 2026-11-30
    atomic_save_json, safe_load_json,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Font creation & typography
# ---------------------------------------------------------------------------
# One family for the whole app -- every widget, numeric table cells included,
# and matplotlib charts (apply_matplotlib_font) (user direction 2026-09-19; the
# docs/ui.md 1.3 "numbers in a monospace face" rule was dropped for this). Which
# family is chosen in src/fonts.py, by operating system (2026-12-17): Malgun Gothic
# Semilight on Windows, Apple SD Gothic Neo on macOS -- change it there, not here.
FONT_FAMILIES = fonts.font_families()
_FONT_WEIGHT, _FONT_STYLE_NAME = fonts.font_style()

# Point-size scale. Anything not on it is a one-off to justify. Soft Slate
# (docs/ui.md 8.16, proposal 2026-11-14): a larger title, a smaller body --
# mockup px x 0.75, rounded (22px title, 16px headings, 18px KPI, 12px body,
# 11px captions).
FONT_TITLE = 17     # the app title in the window header
FONT_KPI = 13       # KPI values
FONT_HEADING = 12   # section headings, dialog titles
FONT_BODY = 9       # default (QApplication font): body, inputs, buttons, table cells, status lines
# (FONT_BODY, also 9pt, was merged into FONT_BODY on 2026-11-15: two names
# for one size only invited them to drift apart by accident.)
FONT_CAPTION = 8    # KPI labels, sub-labels, footnotes


def create_font(
    size: int = FONT_BODY,
    weight: QFont.Weight = QFont.Weight.Normal,
    style_name: str = None,
) -> QFont:
    """The app font at `size` (fonts.py: Malgun Gothic Semilight on Windows, Apple SD
    Gothic Neo on macOS), or its Bold face."""
    font = QFont()
    font.setFamilies(FONT_FAMILIES)
    font.setPointSize(size)
    if weight == QFont.Weight.Bold:
        font.setWeight(QFont.Weight.Bold)
    else:
        font.setWeight(QFont.Weight.Light if _FONT_WEIGHT == "light" else QFont.Weight.Normal)
        # "Semilight" (what the callers ask for) means the body face: Malgun Gothic's own
        # style name on Windows, none on a system whose face has no such style -- Qt would
        # otherwise pass over the family for the missing style.
        name = _FONT_STYLE_NAME if style_name in (None, "Semilight") else style_name
        if name:
            font.setStyleName(name)
    return font


def apply_matplotlib_font() -> None:
    """Point matplotlib at the same family as the Qt widgets. Without this
    every chart (MA dialogs, the Total Assets trend) drew
    in matplotlib's bundled DejaVu Sans, which has no Hangul -- a stock name
    in a chart title rendered as boxes. Called once at startup."""
    from matplotlib import rcParams
    rcParams["font.family"] = FONT_FAMILIES + ["sans-serif"]
    rcParams["axes.unicode_minus"] = False  # U+2212 minus is not in Malgun Gothic / Apple SD Gothic Neo


# ---------------------------------------------------------------------------
# Styling constants
# ---------------------------------------------------------------------------
_MARKET_ORDER = {"KOSPI": 0, "KOSDAQ": 1, "NASDAQ 100": 2, "S&P500": 3}

# Shared font-family declaration for inline stylesheets (roadmap 6-2e); the
# same three-family fallback list create_font() uses. Splice it into a
# stylesheet string: "QLabel { " + FONT_FAMILY_CSS + " font-size: 9pt; }"
FONT_FAMILY_CSS = "font-family: " + ", ".join(f"'{f}'" for f in FONT_FAMILIES) + ";"


# ---------------------------------------------------------------------------
# Buttons (docs/ui.md 1.6 / 8.1)
# ---------------------------------------------------------------------------
# One height for every push button in the app; width follows the text unless
# a caller has a reason to pin it (a toggle whose label changes, a segmented
# row whose buttons must line up). Labels are plain text: no emoji, no
# per-button bold, no per-button color. Color comes only from the objectName
# role ("primary" = the screen's one main action, "danger" = destructive)
# matched by ui/theme.py's QPushButton#primary/#danger rules.
BTN_H = 28


def make_button(text: str, role: str | None = None, on_click: Callable | None = None, *,
                width: int | None = None, tooltip: str = "", checkable: bool = False,
                checked: bool = False) -> QPushButton:
    btn = QPushButton(text)
    btn.setFixedHeight(BTN_H)
    # No implicit default button (docs/ui.md 8.17): in a dialog, Enter in a
    # number or date field must never commit a save or start a run.
    btn.setAutoDefault(False)
    if width:
        btn.setFixedWidth(width)
    if role:
        btn.setObjectName(role)
    if tooltip:
        btn.setToolTip(tooltip)
    if checkable:
        btn.setCheckable(True)
        btn.setChecked(checked)
    if on_click is not None:
        btn.clicked.connect(on_click)
    return btn


# One toolbar button width across the Universe, History, Total Assets and
# Strategy tabs (user direction 2026-11-16; docs/ui.md 8.17): every label any of their
# toolbar buttons can show (cycle labels included) is registered at import by
# its tab module, and the width is the widest of them, never below
# TOOLBAR_MIN_BTN_W. toolbar_button_width() imports those modules first, so
# the result does not depend on which tab is built first.
TOOLBAR_MIN_BTN_W = 80
_TOOLBAR_MODULES = ("ui.universe_tab", "ui.history_tab", "ui.assets_tab", "ui.trend_following_tab")
_TOOLBAR_LABELS: set[str] = set()


def register_toolbar_labels(*labels: str) -> None:
    _TOOLBAR_LABELS.update(labels)


def toolbar_button_width() -> int:
    import importlib
    for name in _TOOLBAR_MODULES:
        importlib.import_module(name)
    probe = make_button("")
    width = TOOLBAR_MIN_BTN_W
    for label in _TOOLBAR_LABELS:
        probe.setText(label)
        width = max(width, probe.sizeHint().width())
    probe.deleteLater()
    return width


def fix_toolbar_widths(buttons) -> int:
    """Give `buttons` the shared toolbar width; returns it."""
    width = toolbar_button_width()
    for b in buttons:
        b.setFixedWidth(width)
    return width


class EqualWidthTabBar(QTabBar):
    """A tab bar whose tabs all take the widest tab's width (the main
    window's Trading Universe ~ Strategy tabs; user direction 2026-11-16,
    docs/ui.md 8.17). Height and styling come from the normal size hint;
    `min_height` raises it for a bar that shares its row with a button
    (Total Assets' sub-tabs and the currency button in their corner, 8.44)."""

    def __init__(self, parent=None, min_height: int = 0):
        super().__init__(parent)
        self._min_height = min_height

    def tabSizeHint(self, index: int):
        size = super().tabSizeHint(index)
        size.setWidth(max(super(EqualWidthTabBar, self).tabSizeHint(i).width() for i in range(self.count())))
        size.setHeight(max(size.height(), self._min_height))
        return size

    def minimumTabSizeHint(self, index: int):
        return self.tabSizeHint(index)


def button_row(*buttons: QPushButton, leading: tuple = ()) -> QHBoxLayout:
    """A dialog's bottom button row (docs/ui.md 8.17): `leading` widgets on
    the left, then a stretch, then `buttons` right-aligned in the order
    given -- 취소 → 저장 for an edit dialog, 취소 → 확인 for a pick dialog,
    내보내기 → 닫기 for a view dialog."""
    row = QHBoxLayout()
    row.setSpacing(8)
    for w in leading:
        row.addWidget(w)
    row.addStretch()
    for b in buttons:
        row.addWidget(b)
    return row


def fit_to_screen(widget: QWidget, width: int, height: int, margin: int = 40) -> None:
    """Resize `widget` to `width` x `height`, capped by its screen's
    available area (task bar excluded) minus `margin`, so a large dialog
    never opens past the screen edge on 1366x768 or at 150% scaling
    (docs/ui.md 8.17). An initial size only -- the dialog stays resizable."""
    screen = widget.screen() or QApplication.primaryScreen()
    if screen is not None:
        avail = screen.availableGeometry()
        width = min(width, max(200, avail.width() - margin))
        height = min(height, max(150, avail.height() - margin))
    widget.resize(width, height)


_SETTINGS_SCOPE = ("PortfolioManagement", "PortfolioManagement")


def remember_splitter(splitter, key: str, default_sizes: list[int]) -> None:
    """Restore `splitter`'s last sizes from QSettings (`ui/splitter/<key>`),
    else `default_sizes`, and save them whenever the user drags the handle
    (docs/ui.md 8.17). A stored value that does not fit (wrong pane count,
    a zero-size pane) is ignored, so a saved ratio can never hide a pane."""
    from PyQt6.QtCore import QSettings
    settings = QSettings(*_SETTINGS_SCOPE)
    name = f"ui/splitter/{key}"
    sizes = default_sizes
    raw = settings.value(name)
    if raw:
        try:
            stored = [int(v) for v in (raw if isinstance(raw, (list, tuple)) else str(raw).split(","))]
            if len(stored) == splitter.count() and all(v > 0 for v in stored):
                sizes = stored
        except (TypeError, ValueError):
            pass
    splitter.setSizes(sizes)
    splitter.splitterMoved.connect(
        lambda *_: settings.setValue(name, ",".join(str(v) for v in splitter.sizes())))


# ---------------------------------------------------------------------------
# Header refresh status (docs/ui.md 1.10 / 8.4 / 8.7)
# ---------------------------------------------------------------------------
# The auto refresh fires this long after the minute turns, so a timer a few
# ms early still lands on xx:00 and not on the minute before (docs/ui.md 8.178).
MINUTE_TICK_SLACK_MS = 20


def ms_to_next_minute(now, min_ms: int = 1000) -> int:
    """Milliseconds from `now` (a datetime) to the next minute's :00 second,
    plus MINUTE_TICK_SLACK_MS (docs/ui.md 8.178). A turn closer than `min_ms`
    is skipped for the one after, so a timer that fired a little early, or a
    start a moment before :00, never runs two ticks back to back."""
    into = now.second * 1000 + now.microsecond // 1000
    wait = 60000 - into + MINUTE_TICK_SLACK_MS
    return wait if wait >= min_ms else wait + 60000


def refresh_state(last_sync, last_failure, now, interval_ms: int, fallback: str = "") -> tuple:
    """State of the header's auto-refresh dot: (kind, tooltip), kind one of
    "waiting", "failed", "late", "fallback", "ok" (no "off" since 8.162: the
    60-second update always runs). `last_failure` is the active
    failure as (datetime, reason) or None -- MainWindow clears each source's
    failure on that source's next success (docs/ui.md 8.8). "late" = no
    update for more than two intervals. `fallback`: a line saying which
    quotes come from a fallback provider (data.quotes, 8.102) -- updates
    arrive, but not from the usual source."""
    if last_failure is not None:
        at, reason = last_failure
        return "failed", tr(f"{at:%H:%M:%S} 갱신 실패: {reason}", f"Update failed at {at:%H:%M:%S}: {reason}")
    if last_sync is None:
        return "waiting", tr("첫 갱신을 기다리는 중", "Waiting for the first update")
    if (now - last_sync).total_seconds() * 1000 > 2 * interval_ms:
        return "late", tr("지연: 두 주기 넘게 갱신 없음", "Late: no update for more than two intervals")
    if fallback:
        return "fallback", fallback
    return "ok", tr("60초마다 갱신 중", "Updating every 60 s")


_QUOTE_FEEDS = {"stock": ("실시간 시세", "Live quotes"), "index": ("지수 시세", "Index quotes")}
_PROVIDERS = {"naver": "Naver", "kis": "KIS"}


def fallback_text(status: list) -> str:
    """The header's line for data.quotes.provider_status() (docs/ui.md 8.102):
    "실시간 시세: Naver 실패 → KIS 사용 중 (14:05부터)", one line a feed; "" when
    every feed is on its usual provider."""
    lines = []
    for feed, first, using, since in status:
        label = tr(*_QUOTE_FEEDS.get(feed, (feed, feed)))
        a, b = _PROVIDERS.get(first, first), _PROVIDERS.get(using, using)
        lines.append(tr(f"{label}: {a} 실패 → {b} 사용 중 ({since:%H:%M}부터)",
                        f"{label}: {a} failed → using {b} (since {since:%H:%M})"))
    return "\n".join(lines)


class RefreshFailures:
    """Active refresh failure per source (docs/ui.md 8.8). A source's
    failure stays until that same source succeeds, so a Trading History
    price failure is not hidden by a Universe success."""

    def __init__(self):
        self._by_source = {}

    def fail(self, source: str, reason: str, at):
        self._by_source[source] = (at, reason)

    def clear(self, source: str):
        self._by_source.pop(source, None)

    def active(self):
        """(latest time, "Source: reason; ...") or None."""
        if not self._by_source:
            return None
        latest = max(t for t, _ in self._by_source.values())
        return latest, "; ".join(f"{s}: {r}" for s, (_, r) in sorted(self._by_source.items()))


# ---------------------------------------------------------------------------
# Tab skeleton (docs/ui.md 8.4)
# ---------------------------------------------------------------------------
# Every top-level tab: [toolbar row] -> [optional KPI strip or chart] ->
# [table] -> [footer line], with these margins and gaps.
TAB_MARGINS = (12, 10, 12, 10)
TAB_SPACING = 8


def make_footer_label(text: str = "") -> QLabel:
    """A tab's lasting status line under its table: small, muted, elided by
    word wrap rather than stretching the window."""
    lbl = QLabel(text)
    lbl.setObjectName("muted")
    lbl.setFont(create_font(FONT_BODY, style_name="Semilight"))
    lbl.setWordWrap(True)
    return lbl


# How long a transient message stays in a footer (was the status bar's 5 s).
FOOTER_MESSAGE_MS = 5000


class FooterBar(QWidget):
    """A tab's one status row under its table (docs/ui.md 8.47): the tab's
    lasting status text on the left, then the short-lived progress / result
    message that used to go to the window's status bar, then any widgets the
    tab adds (Universe: the DART limit line and the heat legend). With
    hide_when_empty the row takes no height while it has nothing to say."""

    def __init__(self, text: str = "", hide_when_empty: bool = False, parent=None):
        super().__init__(parent)
        self._hide_when_empty = hide_when_empty
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        # One line each: a long text is clipped rather than wrapping the row to
        # two lines or widening the window; the tooltip has all of it.
        self.label = make_footer_label(text)
        self.message = make_footer_label()
        for lbl, stretch in ((self.label, 3), (self.message, 2)):
            lbl.setWordWrap(False)
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            row.addWidget(lbl, stretch)
        self.label.setToolTip(text)
        self.message.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._row = row
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.clear_message)
        self._sync_visible()

    def text(self) -> str:
        return self.label.text()

    def setText(self, text: str) -> None:  # noqa: N802 -- QLabel-like, so it can stand in for one
        self.label.setText(text)
        self.label.setToolTip(text)
        self._sync_visible()

    def add_widget(self, widget: QWidget) -> None:
        self._row.addWidget(widget, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def show_message(self, text: str, ms: int = FOOTER_MESSAGE_MS) -> None:
        self.message.setText(text)
        self.message.setToolTip(text)
        self._sync_visible()
        if ms > 0:
            self._timer.start(ms)
        else:
            self._timer.stop()

    def clear_message(self) -> None:
        self._timer.stop()
        self.message.clear()
        self.message.setToolTip("")
        self._sync_visible()

    def _sync_visible(self) -> None:
        if not self._hide_when_empty:
            return
        want = bool(self.label.text() or self.message.text())
        # Showing a widget with no parent yet would open it as a window; the
        # ParentChange event below syncs it again once it is in a layout.
        if want and self.parentWidget() is None:
            return
        self.setVisible(want)

    def event(self, e):
        if e.type() == QEvent.Type.ParentChange:
            self._sync_visible()
        return super().event(e)


# How long a header progress line stays without a newer one.
PROGRESS_MESSAGE_MS = 5000


class ProgressLabel(QLabel):
    """The header's background-fetch progress line beside the refresh time
    (docs/ui.md 8.56): "국내 시세 받는 중...", "Yahoo Finance 응답 기다리는
    중..." from the 60 s refresh. A fixed width with the text elided (all of
    it in the tooltip), so neither the header nor any tab's table moves when a
    line comes and goes -- in a hide-when-empty footer row (History, Total
    Assets) it made the table one row shorter for 5 s every minute."""

    @staticmethod
    def sample() -> str:
        """The text that sets the width: the longest usual line, in the UI
        language (the Korean one alone left the English line elided; code
        review 2026-12-12 P2)."""
        return tr("Yahoo Finance 응답 기다리는 중...", "Waiting for Yahoo Finance response...")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("faint")
        self.setFont(create_font(FONT_BODY, style_name="Semilight"))
        self.setFixedWidth(self.fontMetrics().horizontalAdvance(self.sample()) + 8)
        self._full = ""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.clear_progress)

    def full_text(self) -> str:
        return self._full

    def show_progress(self, text: str, ms: int = PROGRESS_MESSAGE_MS) -> None:
        """Show `text` for `ms` (0: until replaced); an empty text clears."""
        if not text:
            self.clear_progress()
            return
        self._full = text
        self.setText(self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, self.width()))
        self.setToolTip(text)
        if ms > 0:
            self._timer.start(ms)
        else:
            self._timer.stop()

    def clear_progress(self) -> None:
        self._timer.stop()
        self._full = ""
        self.clear()
        self.setToolTip("")


# ---------------------------------------------------------------------------
# Live search box (docs/ui.md 8.26)
# ---------------------------------------------------------------------------
class SearchLineEdit(QLineEdit):
    """A QLineEdit for live filtering that also counts the IME syllable still
    being composed.

    QLineEdit keeps an input method's pre-edit text out of text() and emits no
    textChanged while it changes. A Korean IME holds the last syllable in
    pre-edit until the next key, so typing "삼성전기" filtered on "삼성전" (and
    listed 삼성전자 too) until Enter or a click committed "기" (2026-11-18).
    `searchTextChanged(str)` fires on every committed or pre-edit change with
    `search_text()`: the committed text with the pre-edit spliced in at the
    cursor. text() / setText() keep their usual meaning (what gets saved)."""

    searchTextChanged = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._preedit = ""
        self._emitted = False
        self.textChanged.connect(self._on_text_changed)

    def search_text(self) -> str:
        text = self.text()
        if not self._preedit:
            return text
        pos = self.cursorPosition()
        return text[:pos] + self._preedit + text[pos:]

    def inputMethodEvent(self, event):
        # Record the pre-edit first: a commit inside super() emits textChanged,
        # and search_text() must already see the new pre-edit then. A pre-edit
        # change alone emits no textChanged, so it is signalled here.
        before = self.search_text()
        self._preedit = event.preeditString()
        self._emitted = False
        super().inputMethodEvent(event)
        if not self._emitted and self.search_text() != before:
            self.searchTextChanged.emit(self.search_text())

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if self._preedit and not self.hasFocus():
            self._preedit = ""          # the IME commits (or drops) it on focus loss
            self.searchTextChanged.emit(self.search_text())

    def _on_text_changed(self, _text):
        self._emitted = True
        self.searchTextChanged.emit(self.search_text())


# ---------------------------------------------------------------------------
# Tables (docs/ui.md 8.2)
# ---------------------------------------------------------------------------
# One row height, one font size and one selection model for every data table;
# the frame/grid/header lines come from ui/theme.py's table rules. Sorting is
# left to the caller (header-click sort where the rows are plain records).
TABLE_ROW_H = 24


class _EmptyHint(QObject):
    """Paints a one-line hint in the middle of a table's viewport while the
    table has no rows, so an empty table says why it is empty instead of
    showing a blank grid."""

    def __init__(self, table: QTableWidget, text: str):
        super().__init__(table)
        self._table = table
        self.text = text
        table.viewport().installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Paint and self._table.rowCount() == 0 and self.text:
            self._table.viewportEvent(event)   # the view paints its (empty) grid/background first
            painter = QPainter(obj)
            painter.setPen(QColor(TEXT_FAINT))
            painter.drawText(obj.rect(), Qt.AlignmentFlag.AlignCenter, self.text)
            painter.end()
            return True
        return False


def setup_table(table: QTableWidget, *, zebra: bool = True, empty_text: str = "",
                row_height: int = TABLE_ROW_H) -> QTableWidget:
    """Apply the app-wide table defaults: hidden row numbers, fixed row
    height, whole-row selection, zebra rows (off for a table that paints its
    own stripes), the table font and an optional empty-state hint."""
    table.setFont(create_font(FONT_BODY, style_name="Semilight"))
    vh = table.verticalHeader()
    vh.setVisible(False)
    vh.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
    vh.setDefaultSectionSize(row_height)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setAlternatingRowColors(zebra)
    if empty_text:
        table._empty_hint = _EmptyHint(table, empty_text)
    return table


class _TableKeys(QObject):
    """Ctrl+C / Enter for a data table (docs/ui.md 1.8 / 8.6)."""

    def __init__(self, table: QTableWidget, on_activate, skip_row):
        super().__init__(table)
        self._table = table
        self._on_activate = on_activate
        self._skip_row = skip_row
        table.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() != QEvent.Type.KeyPress:
            return False
        if event.matches(QKeySequence.StandardKey.Copy):
            copy_rows_tsv(self._table, self._skip_row)
            return True
        if self._on_activate is not None and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            row, col = self._table.currentRow(), self._table.currentColumn()
            if row >= 0 and not (self._skip_row and self._skip_row(row)):
                self._on_activate(row, max(col, 0))
                return True
        return False


def copy_rows_tsv(table: QTableWidget, skip_row=None) -> str:
    """Copy the selected rows to the clipboard as tab-separated text, one line
    per row, visible columns in on-screen order; returns the text."""
    rows = sorted({idx.row() for idx in table.selectedIndexes()})
    header = table.horizontalHeader()
    cols = [header.logicalIndex(v) for v in range(header.count())]
    cols = [c for c in cols if not table.isColumnHidden(c)]
    lines = []
    for row in rows:
        if skip_row and skip_row(row):
            continue
        cells = []
        for col in cols:
            item = table.item(row, col)
            cells.append(item.text() if item else "")
        lines.append("\t".join(cells))
    text = "\n".join(lines)
    if text:
        QApplication.clipboard().setText(text)
    return text


class _ClearSelectionOutside(QObject):
    """Drops a table's row selection once keyboard focus leaves it for another
    widget of the same window. Labels and empty background never take focus,
    so `focus_root` (the tab around the table) gets Qt.ClickFocus: a click on
    them then focuses the root (Qt gives click focus to the nearest parent
    that accepts it) and the table loses focus. Popups and dialogs are other
    windows (the right-click menu, the edit and delete-confirm boxes), and
    focus leaving the app is no widget at all, so the selection those act on
    survives them. Only the QApplication.focusChanged signal is used: an
    app-wide Python event filter crashed while widgets were being destroyed."""

    def __init__(self, table: QTableWidget, focus_root: QWidget | None):
        super().__init__(table)
        self._table = table
        if focus_root is not None and focus_root.focusPolicy() == Qt.FocusPolicy.NoFocus:
            focus_root.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        QApplication.instance().focusChanged.connect(self._on_focus_changed)

    def _on_focus_changed(self, old, new) -> None:
        t = self._table
        try:
            if old is None or new is None or not (old is t or t.isAncestorOf(old)):
                return
            if new is t or t.isAncestorOf(new) or new.window() is not t.window():
                return
            if t.selectionModel() is not None and t.selectionModel().hasSelection():
                t.clearSelection()
        except RuntimeError:        # the table's C++ object is already gone
            return


def clear_selection_on_outside_click(table: QTableWidget, focus_root: QWidget | None = None) -> None:
    """Make `table`'s selection go away once the user clicks or tabs elsewhere
    in `focus_root` / the same window (Trading History, 2026-11-15). A click on
    an empty part of the table itself already clears it (Qt)."""
    table._clear_outside = _ClearSelectionOutside(table, focus_root)


def install_table_keys(table: QTableWidget, on_activate=None, skip_row=None) -> None:
    """Give a table the app-wide keyboard behaviour: Ctrl+C copies the
    selected rows as TSV; Enter does what a double-click on the current cell
    does (`on_activate(row, col)`). `skip_row(row)` excludes rows that are
    not records (History's month summary rows)."""
    table._table_keys = _TableKeys(table, on_activate, skip_row)


# ---------------------------------------------------------------------------
# KPI strip (docs/ui.md 3.6 / 8.6)
# ---------------------------------------------------------------------------
# Width samples of a loaded KPI value (docs/ui.md 8.75): up to 999,999,999 won
# and a three-digit percentage; a longer value still widens its cell.
KPI_AMOUNT = "000,000,000"
KPI_SIGNED = "+000,000,000"
KPI_SIGNED_SMALL = "+00,000,000"   # a week's P/L, interest, the held lots' P/L
KPI_PCT = "+000.0%"


class _KpiValue(QLabel):
    """A KPI figure at least as wide as its `sample` (docs/ui.md 8.75) and
    never narrower than its own text: a value longer than the sample widens
    the cell instead of being clipped."""

    def __init__(self, sample: str = ""):
        super().__init__("-")
        self._sample = sample

    def _floor(self, hint: QSize) -> QSize:
        if self._sample:
            hint.setWidth(max(hint.width(), self.fontMetrics().horizontalAdvance(self._sample)))
        return hint

    def sizeHint(self) -> QSize:
        return self._floor(super().sizeHint())

    def minimumSizeHint(self) -> QSize:
        return self._floor(super().minimumSizeHint())


class KpiStrip(QFrame):
    """The row of KPI cells under a tab's toolbar: a small caps label, a
    large value and a faint sub-label per cell, equal stretch per cell.
    Shared by Trading History and Total Assets so both look the same.
    `cells[key]` is `(value QLabel | None, sub QLabel)`; a cell built with an
    input widget has no value label. `cell_widgets[key]` is the whole cell
    (caption, value and sub-label), for a click or tooltip on all of it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("DashboardCard")
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(16, 8, 16, 8)
        self._layout.setSpacing(0)
        self.cells: dict = {}
        self.cell_widgets: dict[str, QWidget] = {}
        self.captions: dict[str, QLabel] = {}
        self.blanks: list[QWidget] = []          # add_blank's empty cells

    def add(self, key: str, label: str, sub: str = "", widget: QWidget | None = None,
            primary: bool = True, sample: str = "", inline_sub: str = ""):
        """One cell. `primary=False` is a supporting figure (docs/ui.md 8.16):
        same cell, a body-size value instead of the KPI size, so the
        headline numbers lead and the rest stay one glance away. `sample`
        (KPI_AMOUNT, KPI_SIGNED, KPI_PCT) reserves the width of a loaded
        value, so the cells do not move when "-" turns into figures
        (docs/ui.md 8.75). `inline_sub`, a sample of the sub-label, puts the
        sub-label right after the value instead of under it, so the cell is
        as tall as one whose sub-label is hidden (the Dashboard's market
        cells, 8.100); the pair reserves the width of both samples."""
        box = QVBoxLayout()
        box.setSpacing(2)
        lbl = QLabel(label.upper())
        lbl.setFont(create_font(FONT_CAPTION, style_name="Semilight"))
        lbl.setStyleSheet(f"color:{TEXT_MUTED}; letter-spacing:.05em;")
        box.addWidget(lbl)
        value_lbl = None
        value_font = create_font(FONT_KPI if primary else FONT_BODY, style_name="Semilight")
        if widget is not None:
            widget.setFont(value_font)
            widget.setStyleSheet("border:none; padding:0px; background:transparent;")
            box.addWidget(widget)
        else:
            value_lbl = _KpiValue("" if inline_sub else sample)
            value_lbl.setFont(value_font)
        sub_lbl = QLabel(sub)
        sub_lbl.setFont(create_font(FONT_CAPTION, style_name="Semilight"))
        sub_lbl.setStyleSheet(f"color:{TEXT_FAINT};")
        if value_lbl is not None and inline_sub:
            pair = QWidget()
            row = QHBoxLayout(pair)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            row.addWidget(value_lbl)
            row.addWidget(sub_lbl, 0, Qt.AlignmentFlag.AlignBottom)
            row.addStretch(1)
            pair.setMinimumWidth(value_lbl.fontMetrics().horizontalAdvance(sample) + row.spacing()
                                 + sub_lbl.fontMetrics().horizontalAdvance(inline_sub))
            box.addWidget(pair)
        else:
            if value_lbl is not None:
                box.addWidget(value_lbl)
            box.addWidget(sub_lbl)
        self.cells[key] = (value_lbl, sub_lbl)
        self.captions[key] = lbl
        cell_widget = QWidget()
        cell_widget.setLayout(box)
        self.cell_widgets[key] = cell_widget
        self._layout.addWidget(cell_widget, 1)

    def add_blank(self) -> None:
        """An empty cell: holds a column another strip fills (docs/ui.md 8.140)."""
        blank = QWidget()
        self.blanks.append(blank)
        self._layout.addWidget(blank, 1)

    def add_divider(self):
        """A thin vertical line between the headline cells and the rest."""
        line = QFrame()
        line.setFrameShape(QFrame.Shape.VLine)
        line.setObjectName("kpiDivider")
        self._layout.addSpacing(8)
        self._layout.addWidget(line)
        self._layout.addSpacing(16)

    def set_value(self, key: str, text: str, color: str | None = None, tooltip: str | None = None):
        value_lbl, _ = self.cells[key]
        if value_lbl is None:
            return
        value_lbl.setText(text)
        value_lbl.setStyleSheet(f"color:{color or TEXT};")
        if tooltip is not None:
            value_lbl.setToolTip(tooltip)


# ---------------------------------------------------------------------------
# Status badges and KPI cards (docs/ui.md 8.3 / 8.10; ui_redesign_2026-11 P0-3)
# ---------------------------------------------------------------------------
BadgeKind = Literal["ok", "warn", "fail", "na"]
_BADGE_NAMES = {"ok": "badgeOk", "warn": "badgeWarn", "fail": "badgeFail", "na": "badgeNa"}


def set_badge(label: QLabel, kind: BadgeKind, text: str) -> QLabel:
    """Turn `label` into a status badge of `kind`: only the objectName
    changes, the look comes from ui/theme.py's QLabel#badge* rules. The
    style is re-polished so a label that switches kind repaints."""
    if kind not in _BADGE_NAMES:
        raise ValueError(f"unknown badge kind: {kind!r}")
    label.setObjectName(_BADGE_NAMES[kind])
    label.setText(text)
    style = label.style()
    if style is not None:
        style.unpolish(label)
        style.polish(label)
    return label


def make_badge(kind: BadgeKind, text: str) -> QLabel:
    """A small pill label for a judgement (OK / WARN / FAIL / not available)."""
    lbl = QLabel()
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return set_badge(lbl, kind, text)


# A KpiCard badge's height is measured on this text: both judgement marks, Hangul,
# Latin and digits -- every kind of glyph a badge shows, so no badge text is taller.
BADGE_RULER = "✓✕ 가Ag 0%"


class KpiCard(QFrame):
    """One boxed KPI: a small caps label (top left), a badge slot (top
    right), a large value and a one-line explanation under it. The card
    counterpart of KpiStrip's cells, for screens that show a few headline
    numbers with a judgement each (Strategy results, docs/ui.md 8.10)."""

    def __init__(self, label: str, help_text: str = "", parent=None, value_pt: int = None):
        super().__init__(parent)
        self.setObjectName("KpiCard")
        # The value's point size lives in its inline sheet next to the color:
        # the global QFrame#KpiCard QLabel#kpiValue rule would override a
        # setFont, and set() rewrites the sheet (it used to drop anything but
        # the color, review 2026-11-15 #8).
        self._value_pt = value_pt or FONT_KPI
        grid = QGridLayout(self)
        grid.setContentsMargins(12, 6, 12, 6)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(1)
        self.label = QLabel(label.upper())
        self.label.setObjectName("kpiLabel")
        self.badge = make_badge("na", "")
        # The badge's place stays when it is hidden, so a card is as tall
        # before a result as with one (user direction 2026-11-16: nothing
        # under the Strategy cards moves after a run).
        pol = self.badge.sizePolicy()
        pol.setRetainSizeWhenHidden(True)
        self.badge.setSizePolicy(pol)
        # ... and that place has one height whatever the badge says: the height
        # of BADGE_RULER (_reserve_badge_height). An empty label and a written one
        # measure differently, and a glyph the face lacks (✓ / ✕ in Apple SD Gothic
        # Neo) sets the line in a taller fallback face: on macOS the cards grew
        # 3 px when the badges came (2026-12-17). Only the height: the width stays
        # the text's, so a card without a badge is no wider.
        self.badge.hide()
        self.value = QLabel("-")
        self.value.setObjectName("kpiValue")
        self.value.setFont(create_font(self._value_pt, style_name="Semilight"))
        self._value_color = TEXT
        self._apply_value_style()
        self.help = QLabel(help_text)
        self.help.setObjectName("kpiHelp")
        self.help.setWordWrap(True)
        self.setToolTip(help_text)   # the long explanation also on hover (8.16)
        grid.addWidget(self.label, 0, 0)
        grid.addWidget(self.badge, 0, 1, Qt.AlignmentFlag.AlignRight)
        grid.addWidget(self.value, 1, 0, 1, 2)
        grid.addWidget(self.help, 2, 0, 1, 2)
        grid.setColumnStretch(0, 1)
        self._reserve_badge_height()

    def _reserve_badge_height(self) -> None:
        """Fix the badge's height at BADGE_RULER's in its current font and
        style, whatever it shows; again whenever the style or font changes."""
        badge = self.badge
        text = badge.text()
        badge.setMinimumHeight(0)
        badge.setMaximumHeight(QWIDGETSIZE_MAX)
        badge.ensurePolished()
        badge.setText(BADGE_RULER)
        height = badge.sizeHint().height()
        badge.setText(text)
        badge.setFixedHeight(height)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange):
            self._reserve_badge_height()

    def set_value_size(self, pt: int) -> None:
        """Point size of the value line (FONT_KPI unless the card asks for
        another step, e.g. Trend Score's percentile cards)."""
        self._value_pt = pt
        self._apply_value_style()

    def _apply_value_style(self) -> None:
        self.value.setStyleSheet(f"color:{self._value_color}; font-size:{self._value_pt}pt;")

    def set(self, value: str, color: str | None = None,
            badge: tuple[BadgeKind, str] | None = None, help: str | None = None) -> None:
        """Show `value` (in `color`, default text color), an optional
        `(kind, text)` badge (None hides it) and, when given, a new
        explanation line."""
        self.value.setText(value)
        self._value_color = color or TEXT
        self._apply_value_style()
        if badge is None:
            self.badge.hide()
        else:
            set_badge(self.badge, *badge)
            self.badge.show()
        if help is not None:
            self.help.setText(help)
            self.setToolTip(help)

# Status text colors (roadmap 7-2c) — e.g. a risk-gate PASS/FAIL cell. Reserved
# for status display only (roadmap 7-4d): an action button must not reuse these,
# even one whose action happens to succeed/fail, so status color always means
# "this is a status", never "this is a runnable action that turned out fine".
# (Button chrome itself comes from ui/theme.py's QPushButton rules and the
# #primary/#danger objectName roles; the per-role solid-fill helpers that used
# to live here -- action_button_style(), _ACTION_*_COLOR, _SECONDARY_BUTTON_STYLE
# -- are gone with docs/ui.md 1.6.)
_STATUS_SUCCESS_COLOR = OK
_STATUS_FAIL_COLOR = DANGER


def lock_if_read_only(*buttons) -> bool:
    """The desktop is read-only since 2026-12-17 (main.make_desktop_read_only, roadmap 4-1):
    disable `buttons` (those that write the records or call KIS) with the reason as their
    tooltip. True when locked; nothing changes when writes are allowed (the tests)."""
    import trade_db
    reason = trade_db.read_only_reason()
    if not reason:
        return False
    for btn in buttons:
        btn.setEnabled(False)
        btn.setToolTip(reason)
    return True


def desktop_read_only() -> bool:
    """True when this process refuses writes to the records (trade_db.set_read_only)."""
    import trade_db
    return bool(trade_db.read_only_reason())
