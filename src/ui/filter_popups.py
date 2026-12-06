"""ui/filter_popups.py — SignalPanel, the Trading Universe's 전략 신호 panel
(docs/ui.md 8.95): one pop-up with two parts,

  * 전략 -- the registered strategy variants as radio buttons, "선택 안 함"
    first; picking one pins its Top / Bottom lists (strategy.signal_api), and
  * 조건 -- the added signals (range conditions, docs/ui.md 8.9) as check
    boxes; the ticked ones filter the table (AND).

Until 2026-12-06 these were two toolbar buttons: 신호 포착 (this panel's
조건 part, then SignalScanPopup) and 전략 신호 (a QMenu of check boxes). The
two engines stay apart -- the panel only shows the tab's state and reports
what was picked; the conditions are added in ui/dialogs/signal_conditions.py.
The Excel-style column-filter popup (FilterPopup) that lived here was removed
on 2026-12-03 (code review gemini.md #11).
"""
from PyQt6.QtWidgets import (
    QButtonGroup, QFrame, QVBoxLayout, QHBoxLayout, QCheckBox, QRadioButton, QWidget, QLabel, QToolButton,
)
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont

from i18n import tr
from ui.common import create_font, BTN_H, FONT_BODY, FONT_CAPTION, FONT_FAMILY_CSS, make_button
from ui.theme import LINE
from ui.universe_views import RANGE_FIELDS, describe_ranges


# The 조건 part's "추가" button: 80% of a normal button's text and height.
ADD_BTN_SCALE = 0.8


def _section_head(title: str, caption: str) -> tuple[QHBoxLayout, QLabel]:
    """A part's head row (bold title, then room for a button) and its caption."""
    head = QHBoxLayout()
    head.setSpacing(8)
    label = QLabel(title)
    label.setFont(create_font(FONT_BODY, QFont.Weight.Bold))
    head.addWidget(label)
    head.addStretch()
    cap = QLabel(caption)
    cap.setObjectName("faint")
    cap.setFont(create_font(FONT_CAPTION, style_name="Semilight"))
    return head, cap


# ---------------------------------------------------------------------------
# SignalPanel  — the Trading Universe's 전략 신호 panel (docs/ui.md 8.95)
# ---------------------------------------------------------------------------
class SignalPanel(QFrame):
    """The 전략 신호 panel.

    전략: `variants` [(vid, label)] as radio buttons after "선택 안 함";
    `current` is the pinned (or running) variant, None for none. Clicking one
    closes the panel and emits `strategy_picked(vid | None)`. While a run is
    going (`busy`) the radios are disabled; the conditions stay usable.

    조건: the added signals in RANGE_FIELDS order, each with the rows it alone
    would show (`counts`) and a remove button (user direction 2026-11-19).
    Ticking, unticking or removing applies at once and the panel stays open;
    only ticked signals filter (AND), an unticked one keeps its bounds.
    "추가" closes the panel and emits `add_requested`.

    `changed` carries (ticked, unticked), both {field_key: [lo, hi]}."""
    changed = pyqtSignal(dict, dict)
    add_requested = pyqtSignal()
    strategy_picked = pyqtSignal(object)

    def __init__(self, on: dict, off: dict | None = None, counts: dict | None = None,
                 variants=(), current: str | None = None, busy: bool = False, parent=None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("DashboardCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._on, self._off = dict(on), dict(off or {})
        counts = counts or {}
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(6)

        # 전략: one at a time, its lists pinned to the top of the table.
        head, cap = _section_head(tr("전략", "Strategy"),
                                  tr("하나만 선택 · 매수 후보와 매도·회피 신호를 최대 10개씩 표 맨 위에 고정 (KOSPI/KOSDAQ)",
                                     "One at a time · pins up to ten buy candidates and sell / avoid signals "
                                     "to the top of the table (KOSPI/KOSDAQ)"))
        v.addLayout(head)
        v.addWidget(cap)
        self._strategy_group = QButtonGroup(self)
        self._strategy_group.setExclusive(True)
        self.none_radio = QRadioButton(tr("선택 안 함", "None"))
        self.strategy_radios = {}
        for vid, radio in [(None, self.none_radio),
                           *((vid, QRadioButton(label)) for vid, label in variants)]:
            self._strategy_group.addButton(radio)
            radio.clicked.connect(lambda _c=False, k=vid: self._on_strategy(k))
            v.addWidget(radio)
            if vid is not None:
                self.strategy_radios[vid] = radio
        self.set_strategy(current, busy)

        rule = QFrame()
        rule.setFrameShape(QFrame.Shape.HLine)
        rule.setStyleSheet(f"color: {LINE}; background: {LINE}; max-height: 1px; border: none;")
        v.addSpacing(2)
        v.addWidget(rule)
        v.addSpacing(2)

        # 조건: "추가" at the head's right edge, 80% of a normal button's text
        # and size (user direction 2026-11-19).
        head, cap = _section_head(tr("조건", "Conditions"),
                                  tr("켠 조건을 모두 만족하는 종목만 표시 (괄호: 그 조건 하나만 켰을 때)",
                                     "Shows the rows that meet every ticked condition (in brackets: that one alone)"))
        self.add_btn = make_button(tr("추가", "Add"), "primary", self._on_add,
                                   tooltip=tr("조건 추가: 범위 조건 입력 창을 엽니다",
                                              "Add a condition: opens the range-condition form"))
        self.add_btn.setFixedHeight(round(BTN_H * ADD_BTN_SCALE))
        self.add_btn.setStyleSheet(f"{FONT_FAMILY_CSS} font-size: {FONT_BODY * ADD_BTN_SCALE:g}pt; "
                                   "padding: 4px 9px; min-height: 12px;")
        head.addWidget(self.add_btn)
        v.addLayout(head)
        v.addWidget(cap)

        self._checks = {}
        self._rows = {}
        for f in RANGE_FIELDS:
            bounds = self._on.get(f.key) or self._off.get(f.key)
            if not bounds:
                continue
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(6)
            text = describe_ranges({f.key: bounds})
            if f.key in counts:
                text += f"  ({counts[f.key]})"
            cb = QCheckBox(text)
            cb.setChecked(f.key in self._on)
            cb.clicked.connect(lambda checked, k=f.key: self._on_toggled(k, checked))
            rm = QToolButton()
            rm.setText("×")
            rm.setAutoRaise(True)
            rm.setToolTip(tr("이 조건 지우기", "Remove this condition"))
            rm.clicked.connect(lambda _c=False, k=f.key: self._on_removed(k))
            h.addWidget(cb)
            h.addStretch()
            h.addWidget(rm)
            v.addWidget(row)
            self._checks[f.key] = cb
            self._rows[f.key] = row

        self._empty = QLabel(tr("추가한 조건이 없습니다. '추가'로 조건을 넣으세요.",
                                "No conditions yet. Use 'Add' to add one."))
        self._empty.setObjectName("muted")
        self._empty.setFont(create_font(FONT_CAPTION, style_name="Semilight"))
        # Only ever *hide* it here: an explicit show on a child before the
        # Qt.Popup itself is shown makes Windows close the popup right after
        # it opens (found 2026-11-19: the panel never appeared with no signals).
        if self._checks:
            self._empty.hide()
        v.addWidget(self._empty)

    # --- 전략 ---
    def set_strategy(self, vid: str | None, busy: bool = False) -> None:
        """Check `vid`'s radio (None: "선택 안 함"); `busy` disables them all
        while a run is computing."""
        radio = self.strategy_radios.get(vid, self.none_radio)
        radio.setChecked(True)
        for r in (self.none_radio, *self.strategy_radios.values()):
            r.setEnabled(not busy)

    def checked_strategy(self) -> str | None:
        return next((vid for vid, r in self.strategy_radios.items() if r.isChecked()), None)

    def _on_strategy(self, vid):
        self.close()
        self.strategy_picked.emit(vid)

    # --- 조건 ---
    def _emit(self):
        self.changed.emit(dict(self._on), dict(self._off))

    def _on_toggled(self, key: str, checked: bool):
        bounds = self._on.pop(key, None) or self._off.pop(key)
        (self._on if checked else self._off)[key] = bounds
        self._emit()

    def _on_removed(self, key: str):
        self._on.pop(key, None)
        self._off.pop(key, None)
        self._checks.pop(key)
        self._rows.pop(key).hide()
        self._empty.setVisible(not self._checks)
        self.adjustSize()
        self._emit()

    def _on_add(self):
        self.close()
        self.add_requested.emit()
