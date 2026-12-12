"""ui/strategy_widgets.py — the pieces of the Strategy › Trend Following result
screen (docs/ui_redesign_2026-11.md P1, docs/ui.md 8.10), kept out of
ui/trend_following_tab.py so the tab module stays about wiring.

  - target checks: the Sharpe target (set per run in the tab's form, default
    DEFAULT_TARGET_SHARPE) / TARGET_MDD and the badge they give a run
  - drawdown_series: the drawdown curve under the NAV chart
  - SegmentRow: a row of fixed-width toggle buttons, one checked at a time
  - KpiRow: the six KpiCards for the selected run, reflowing to 3x2 when narrow
  - TargetCheckCard: what the app itself can judge about the selected run
  - SharpeBarDelegate: the comparison table's Sharpe bar cell
  - fill_comparison / fill_monthly: the result tables (the trade list is ui.dialogs.strategy_trades)

Pure display: every number comes from a RunSummary the research run already
produced; nothing here recomputes a metric the scorecard reports.
"""
from __future__ import annotations

import math

import numpy as np
from PyQt6.QtCore import Qt, QRect, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QPen
from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QGridLayout, QVBoxLayout, QLabel, QFrame, QButtonGroup, QTableWidget,
    QTableWidgetItem,
)

from strategy.trend_following import VARIANTS
from strategy.trend_following.variant_info import describe_variant
from strategy.trend_following.metrics import monthly_returns, yearly_returns
from ui.colors import OK_TEXT, FAIL_TEXT, fg_for, heatmap_bg
from ui.common import KpiCard, make_badge, make_button, set_badge
from ui.delegates import CellDelegate
from ui.theme import ACCENT, TEXT, TEXT_MUTED, TEXT_EMPTY, LINE_STRONG
from i18n import tr

# ---------------------------------------------------------------------------
# Targets (user's performance bar, Nexus README "H"): Sharpe >= the target
# set in the Strategy form (default 1.0, user direction 2026-11-13; it was a
# fixed 1.5) and a maximum drawdown no deeper than 15% over the whole window.
# ---------------------------------------------------------------------------
DEFAULT_TARGET_SHARPE = 1.0
TARGET_SHARPE_RANGE = (0.1, 3.0)
TARGET_MDD = 0.15
TARGET_SOURCE = tr("사용자 성과 기준 (Nexus README, 기준 H)",
                   "Target from the user's performance bar (Nexus README, criterion H)")

_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter


def _finite(x) -> bool:
    return x is not None and isinstance(x, (int, float)) and math.isfinite(x)


def sharpe_ok(sharpe, target: float = DEFAULT_TARGET_SHARPE) -> bool | None:
    return (sharpe >= target - 1e-12) if _finite(sharpe) else None


def mdd_ok(mdd) -> bool | None:
    # A tiny epsilon so -0.15 reported as -0.15000000000000002 still counts as "within".
    return (abs(mdd) <= TARGET_MDD + 1e-12) if _finite(mdd) else None


def meets_targets(metrics: dict, target_sharpe: float = DEFAULT_TARGET_SHARPE) -> bool | None:
    """Both targets at once (criterion H); None when either value is missing."""
    s, m = sharpe_ok(metrics.get("sharpe"), target_sharpe), mdd_ok(metrics.get("mdd"))
    if s is None or m is None:
        return None
    return s and m


def sharpe_badge(sharpe, target: float = DEFAULT_TARGET_SHARPE) -> tuple[str, str]:
    ok = sharpe_ok(sharpe, target)
    if ok is None:
        return "na", tr("값 없음", "No value")
    return (("ok", tr("✓ 목표 충족", "✓ Target met")) if ok
            else ("fail", tr(f"✕ {fmt_target(target)} 미만", f"✕ Below {fmt_target(target)}")))


def fmt_target(target_sharpe: float) -> str:
    """A Sharpe target as the form shows it (one decimal: 1.0, 1.5)."""
    return f"{target_sharpe:.1f}"


def target_text(target_sharpe: float = DEFAULT_TARGET_SHARPE) -> str:
    """Criterion H in words, for tooltips."""
    return tr(f"Sharpe ≥ {fmt_target(target_sharpe)}, |MDD| ≤ {TARGET_MDD * 100:g}% 동시 충족",
              f"Sharpe ≥ {fmt_target(target_sharpe)} and |MDD| ≤ {TARGET_MDD * 100:g}%")


def mdd_badge(mdd) -> tuple[str, str]:
    ok = mdd_ok(mdd)
    if ok is None:
        return "na", tr("값 없음", "No value")
    pct = f"{TARGET_MDD * 100:g}%"
    return (("ok", tr(f"✓ {pct} 이내", f"✓ Within {pct}")) if ok
            else ("fail", tr(f"✕ {pct} 초과", f"✕ Over {pct}")))


def drawdown_series(nav, base: float = 1.0) -> np.ndarray:
    """``nav / running peak - 1`` (<= 0), the peak starting at `base` like
    metrics.max_drawdown, so the curve's low point is the MDD card's value."""
    nav = np.asarray(nav, dtype=float)
    if len(nav) == 0:
        return nav
    peak = np.maximum.accumulate(np.concatenate([[base], nav]))[1:]
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(peak > 0, nav / peak - 1.0, 0.0)


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------
def fmt_pct(x, digits: int = 1) -> str:
    return f"{x * 100:.{digits}f}%" if _finite(x) else "-"


def fmt_pp(x, digits: int = 1) -> str:
    """A CAGR difference as percentage points, signed."""
    return f"{x * 100:+.{digits}f}%p" if _finite(x) else "-"


def fmt_num(x, digits: int = 2) -> str:
    return f"{x:.{digits}f}" if _finite(x) else "-"


def _hex(x) -> str | None:
    return fg_for(x).name() if _finite(x) else None


def entry_label(run) -> str:
    """Short description of a run for the comparison table: the variant's
    picker title, or the benchmark's label in the UI language (run.label,
    research.BENCHMARK_LABELS, is the English report's; code review
    2026-12-12 P2 -- the Korean table showed it in English)."""
    if run.kind == "strategy" and run.id in VARIANTS:
        return describe_variant(run.id).title
    return run_label(run)


# Korean forms of research.BENCHMARK_LABELS (whose English stays the report's
# text); the English UI shows run.label as before.
_BENCHMARK_LABELS_KO = {
    "BM1": "BM1: KOSPI 200 TR 매수 후 보유",
    "BM2": "BM2: 유니버스 동일 비중",
    "BM3": "BM3: KOSPI 200 ETF, MA200 위에서만 보유",
    "BM4": "BM4: 무위험 수익 (CD 91일)",
}


def run_label(run) -> str:
    """A run's one-line label for tooltips and titles: run.label in English;
    in Korean the variant's picker title or the benchmark's Korean label."""
    if run.kind == "strategy" and run.id in VARIANTS:
        ko = f"{run.id}: {describe_variant(run.id).title}"
    else:
        ko = _BENCHMARK_LABELS_KO.get(run.id, run.label)
    return tr(ko, run.label)


# ---------------------------------------------------------------------------
# Segmented selector
# ---------------------------------------------------------------------------
class SegmentRow(QWidget):
    """Fixed-width toggle buttons (docs/ui.md 8.1 allows a fixed width for a
    segmented row); disabled keys cannot be chosen.

    Single mode: exactly one checked; `selected(key)` fires on a user click and
    on select(). Multi mode (`multi=True`, docs/ui.md 8.14): any number checked;
    a click emits `toggled_key(key, checked)`, and one checked key can be
    marked as the focus (`set_focus`, drawn with a stronger border)."""

    selected = pyqtSignal(str)
    toggled_key = pyqtSignal(str, bool)

    def __init__(self, width: int = 44, parent=None, multi: bool = False):
        super().__init__(parent)
        self._width = width
        self._multi = multi
        self._focus: str | None = None
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(not multi)
        self.buttons: dict[str, object] = {}

    GROUP_GAP = 14      # between groups of keys (docs/ui.md 8.17: 12-16 px between task groups)

    def set_keys(self, keys, labels: dict | None = None, enabled=None, tooltips: dict | None = None,
                 group_starts=()):
        """`group_starts`: keys that open a new group (a GROUP_GAP before them,
        e.g. the first benchmark after the strategies)."""
        for btn in self.buttons.values():
            self._group.removeButton(btn)
            # Out of the layout and hidden now: deleteLater only runs once the
            # event loop gets to it, and two set_keys in a row would show both sets.
            btn.hide()
            btn.deleteLater()
        while self._layout.count():          # the buttons and any group gaps
            self._layout.takeAt(0)
        self.buttons = {}
        for key in keys:
            if self.buttons and key in group_starts:
                self._layout.addSpacing(self.GROUP_GAP)
            btn = make_button((labels or {}).get(key, key), width=self._width, checkable=True,
                              tooltip=(tooltips or {}).get(key, ""))
            btn.setEnabled(enabled is None or key in enabled)
            if self._multi:
                btn.clicked.connect(lambda checked, k=key: self.toggled_key.emit(k, checked))
            else:
                btn.clicked.connect(lambda _checked, k=key: self.selected.emit(k))
            self._group.addButton(btn)
            self._layout.addWidget(btn)
            self.buttons[key] = btn

    def current(self) -> str | None:
        """The checked key (single mode) or the focused one (multi mode)."""
        if self._multi and self._focus in self.buttons and self.buttons[self._focus].isChecked():
            return self._focus
        for key, btn in self.buttons.items():
            if btn.isChecked():
                return key
        return None

    def checked_keys(self) -> list[str]:
        return [k for k, b in self.buttons.items() if b.isChecked()]

    def set_checked(self, keys) -> None:
        """Multi mode: check exactly `keys` (no signal)."""
        keys = set(keys)
        for k, b in self.buttons.items():
            b.setChecked(k in keys)

    def set_focus(self, key: str | None) -> None:
        """Multi mode: mark `key` as the focus (QSS QPushButton[segFocus="true"]; "focus" is QWidget's read-only hasFocus)."""
        self._focus = key
        for k, b in self.buttons.items():
            want = k == key
            if bool(b.property("segFocus")) != want:
                b.setProperty("segFocus", want)
                b.style().unpolish(b)
                b.style().polish(b)

    def select(self, key: str, emit: bool = False) -> bool:
        btn = self.buttons.get(key)
        if btn is None or not btn.isEnabled():
            return False
        btn.setChecked(True)
        if emit:
            self.selected.emit(key)
        return True


# ---------------------------------------------------------------------------
# KPI cards
# ---------------------------------------------------------------------------
def _sharpe_help(target: float) -> str:
    return tr(f"위험 1단위당 초과수익 · 목표 ≥ {fmt_target(target)}",
              f"Excess return per unit of risk · target ≥ {fmt_target(target)}")


KPI_CARDS = [
    ("sharpe", "Sharpe", _sharpe_help(DEFAULT_TARGET_SHARPE)),
    ("mdd", tr("최대 낙폭", "Max drawdown"), tr(f"고점 대비 최대 하락 · 목표 |MDD| ≤ {TARGET_MDD * 100:g}%",
                               f"Deepest fall from a peak · target |MDD| ≤ {TARGET_MDD * 100:g}%")),
    ("cagr", "CAGR", tr("연평균 수익률", "Compound annual return")),
    ("excess", tr("BM1 대비", "vs BM1"), tr("시장(KODEX 200TR) 대비 CAGR 차이", "CAGR minus the market's (KODEX 200TR)")),
    ("vol", tr("변동성", "Volatility"), tr("수익률 출렁임(연환산)", "Return volatility (annualised)")),
    ("trades", tr("매매 수", "Trades"), tr("기간 중 매매 횟수", "Number of trades in the period")),
]


class KpiRow(QWidget):
    """Six KpiCards for the selected run: one row, or 3 x 2 below
    `wrap_width` px."""

    def __init__(self, wrap_width: int = 960, parent=None):
        super().__init__(parent)
        self._wrap_width = wrap_width
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(8)
        self.cards = {key: KpiCard(label, help_text) for key, label, help_text in KPI_CARDS}
        for key in ("sharpe", "mdd"):
            self.cards[key].badge.setToolTip(TARGET_SOURCE)
        self.target_sharpe = DEFAULT_TARGET_SHARPE
        self._cols = 0
        self._reflow(6)

    def set_target_sharpe(self, target: float):
        self.target_sharpe = float(target)
        text = _sharpe_help(self.target_sharpe)
        self.cards["sharpe"].help.setText(text)
        self.cards["sharpe"].setToolTip(text)

    def _reflow(self, cols: int):
        if cols == self._cols:
            return
        self._cols = cols
        for card in self.cards.values():
            self._grid.removeWidget(card)
        for i, card in enumerate(self.cards.values()):
            self._grid.addWidget(card, i // cols, i % cols)
        for c in range(6):
            self._grid.setColumnStretch(c, 1 if c < cols else 0)

    def resizeEvent(self, event):
        self._reflow(6 if event.size().width() >= self._wrap_width else 3)
        super().resizeEvent(event)

    def clear(self):
        for card in self.cards.values():
            card.set("-")

    def show_run(self, run):
        m = run.metrics
        judged = run.kind == "strategy"       # benchmarks are not held to the target (no badge)
        sharpe, mdd = m.get("sharpe"), m.get("mdd")
        self.cards["sharpe"].set(fmt_num(sharpe),
                                 badge=sharpe_badge(sharpe, self.target_sharpe) if judged else None)
        self.cards["mdd"].set(fmt_pct(mdd), _hex(mdd) if _finite(mdd) and mdd < 0 else None,
                              badge=mdd_badge(mdd) if judged else None)
        cagr = m.get("cagr")
        self.cards["cagr"].set(fmt_pct(cagr), _hex(cagr))
        excess = m.get("bm1_excess_cagr")
        self.cards["excess"].set(fmt_pp(excess), _hex(excess))
        self.cards["vol"].set(fmt_pct(m.get("vol")))
        n = m.get("n_trades")
        self.cards["trades"].set(str(n) if n is not None else "-")


# ---------------------------------------------------------------------------
# Target check card
# ---------------------------------------------------------------------------
_BENCHMARK = tr("벤치마크", "Benchmark")
_VALIDATION_TIP = tr("독립 검증은 Validation 리포트(NEX-59 등)에서 확인",
                     "Independent checks are in the Validation reports (NEX-59 etc.)")


class TargetCheckCard(QFrame):
    """The judgements the app can make itself for the selected run: Sharpe,
    MDD, both (criterion H). Robustness (E2) and the look-ahead check (A5)
    are not computed here, so that row always says so instead of quoting a
    fixed verdict from an earlier validation report.

    One summary line (title, subject, a short badge per judgement, a note
    that E2/A5 are not run, a "상세" toggle) over the full rows, which are
    collapsed by default (docs/ui.md 8.16: the KPI badges already carry the
    verdicts, so the card no longer takes a third of the chart's width)."""

    SHORT = {"sharpe": "Sharpe", "mdd": "MDD", "both": "H"}

    ROWS = [
        ("sharpe", f"Sharpe ≥ {fmt_target(DEFAULT_TARGET_SHARPE)}"),
        ("mdd", tr(f"|MDD| ≤ {TARGET_MDD * 100:g}% (전체 구간)", f"|MDD| ≤ {TARGET_MDD * 100:g}% (whole window)")),
        ("both", tr("두 목표 동시 충족 (H)", "Both targets (H)")),
        ("robust", tr("강건성 (E2) · 미래정보 (A5)", "Robustness (E2) · Look-ahead (A5)")),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("DashboardCard")
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 6, 12, 6)
        box.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel(tr("목표 점검", "Target check"))
        title.setObjectName("kpiLabel")
        head.addWidget(title)
        self.subject = QLabel("-")
        self.subject.setObjectName("muted")
        head.addWidget(self.subject)
        head.addSpacing(6)
        self.summary: dict[str, QLabel] = {}
        for key in ("sharpe", "mdd", "both"):
            badge = make_badge("na", f"{self.SHORT[key]} -")
            badge.setToolTip(TARGET_SOURCE)
            head.addWidget(badge)
            self.summary[key] = badge
        self.robust_note = QLabel(tr("E2·A5 앱에서 미실행", "E2·A5 not run here"))
        self.robust_note.setObjectName("faint")
        self.robust_note.setToolTip(_VALIDATION_TIP)
        head.addSpacing(6)
        head.addWidget(self.robust_note)
        head.addStretch()
        self.detail_btn = make_button(tr("상세", "Details"),
                                      tooltip=tr("판정 기준과 미실행 검증 안내를 펼칩니다",
                                                 "Show the criteria and the checks not run here"),
                                      checkable=True)
        self.detail_btn.toggled.connect(self.set_expanded)
        head.addWidget(self.detail_btn)
        box.addLayout(head)

        self.detail = QWidget()
        detail = QVBoxLayout(self.detail)
        detail.setContentsMargins(0, 0, 0, 0)
        detail.setSpacing(4)
        self.badges: dict[str, QLabel] = {}
        self.labels: dict[str, QLabel] = {}
        for key, text in self.ROWS:
            row = QHBoxLayout()
            lbl = QLabel(text)
            lbl.setWordWrap(True)
            badge = make_badge("na", "-")
            row.addWidget(lbl, 1)
            row.addWidget(badge, 0, Qt.AlignmentFlag.AlignRight)
            detail.addLayout(row)
            self.badges[key] = badge
            self.labels[key] = lbl
        set_badge(self.badges["robust"], "na", tr("앱에서 미실행", "Not run here"))
        self.badges["robust"].setToolTip(_VALIDATION_TIP)
        self.badges["sharpe"].setToolTip(TARGET_SOURCE)
        self.badges["mdd"].setToolTip(TARGET_SOURCE)
        box.addWidget(self.detail)
        self.detail.setVisible(False)
        self.target_sharpe = DEFAULT_TARGET_SHARPE

    def set_expanded(self, on: bool):
        """Show or hide the full judgement rows under the summary line."""
        self.detail.setVisible(on)
        self.detail_btn.setText(tr("접기", "Hide") if on else tr("상세", "Details"))
        if self.detail_btn.isChecked() != on:
            self.detail_btn.setChecked(on)

    def _set(self, key: str, kind, text: str):
        """One judgement: the detail row's badge and its summary badge."""
        set_badge(self.badges[key], kind, text)
        mark = {"ok": "✓", "fail": "✕"}.get(kind, text if text in ("-", _BENCHMARK) else "-")
        set_badge(self.summary[key], kind, f"{self.SHORT[key]} {mark}")

    def set_target_sharpe(self, target: float):
        self.target_sharpe = float(target)
        self.labels["sharpe"].setText(f"Sharpe ≥ {fmt_target(self.target_sharpe)}")

    def clear(self):
        self.subject.setText("-")
        for key in ("sharpe", "mdd", "both"):
            self._set(key, "na", "-")

    def show_run(self, run):
        self.subject.setText(tr(f"{run.id} · 비용 {run.cost_mult:g}x", f"{run.id} · {run.cost_mult:g}x costs"))
        if run.kind != "strategy":
            for key in ("sharpe", "mdd", "both"):
                self._set(key, "na", _BENCHMARK)
            return
        m = run.metrics
        self._set("sharpe", *sharpe_badge(m.get("sharpe"), self.target_sharpe))
        self._set("mdd", *mdd_badge(m.get("mdd")))
        both = meets_targets(m, self.target_sharpe)
        if both is None:
            self._set("both", "na", tr("값 없음", "No value"))
        else:
            self._set("both", *(("ok", tr("✓ 충족", "✓ Met")) if both else ("fail", tr("✕ 미충족", "✕ Not met"))))


# ---------------------------------------------------------------------------
# Sharpe bar cell
# ---------------------------------------------------------------------------
SHARPE_ROLE = Qt.ItemDataRole.UserRole       # {"value": float | None, "bench": bool}


class SharpeBarDelegate(CellDelegate):
    """The number on the left, then a bar over 0..`MAX` (ACCENT, benchmarks
    TEXT_EMPTY) with a tick at the target. Negative values draw no bar."""

    NUM_W = 40

    def __init__(self, parent=None, target: float = DEFAULT_TARGET_SHARPE):
        super().__init__(parent)
        self.target = float(target)

    @property
    def MAX(self) -> float:
        """The bar's full scale: 1.6, or a bit beyond a higher target."""
        return max(1.6, self.target * 1.25)

    def paint(self, painter, option, index):
        data = index.data(SHARPE_ROLE) or {}
        value, bench = data.get("value"), data.get("bench", False)
        painter.save()
        self.paint_background(painter, option, index)
        r = option.rect.adjusted(4, 0, -6, 0)
        painter.setFont(option.font)
        painter.setPen(QColor(TEXT_MUTED if bench else TEXT))
        painter.drawText(QRect(r.x(), r.y(), self.NUM_W, r.height()), _RIGHT, fmt_num(value))
        bar = QRect(r.x() + self.NUM_W + 6, r.center().y() - 4, max(r.width() - self.NUM_W - 6, 10), 8)
        if _finite(value) and value > 0:
            w = int(bar.width() * min(value, self.MAX) / self.MAX)
            painter.fillRect(QRect(bar.x(), bar.y(), w, bar.height()), QColor(TEXT_EMPTY if bench else ACCENT))
        tx = bar.x() + int(bar.width() * self.target / self.MAX)
        painter.setPen(QPen(QColor(LINE_STRONG), 1))
        painter.drawLine(tx, bar.y() - 3, tx, bar.bottom() + 3)
        painter.restore()


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------
def comparison_headers(target_sharpe: float = DEFAULT_TARGET_SHARPE) -> list[str]:
    return ["ID", tr("진입 규칙", "Entry"), "CAGR", "Vol", f"Sharpe (| = {fmt_target(target_sharpe)})", "MDD",
            tr("매매 수", "Trades"), tr("BM1 대비 (%p)", "vs BM1 (%p)"), tr("목표 (H)", "Target (H)")]


COMPARISON_HEADERS = comparison_headers()
SHARPE_COL = 4


def _item(text: str, align=_RIGHT, color: str | None = None, tooltip: str = "") -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setTextAlignment(align)
    if color:
        item.setForeground(QBrush(QColor(color)))
    if tooltip:
        item.setToolTip(tooltip)
    return item


def comparison_rows(result, mult: float) -> list:
    """Strategies in VARIANTS order, then benchmarks by id, at one cost multiplier."""
    order = {vid: i for i, vid in enumerate(VARIANTS)}
    runs = result.runs_at(mult)
    return sorted(runs, key=lambda r: (r.kind != "strategy", order.get(r.id, 99), r.id))


def fill_comparison(table: QTableWidget, runs: list, target_sharpe: float = DEFAULT_TARGET_SHARPE) -> None:
    table.setUpdatesEnabled(False)
    try:
        table.setRowCount(len(runs))
        for i, r in enumerate(runs):
            m = r.metrics
            bench = r.kind != "strategy"
            muted = TEXT_MUTED if bench else None
            mdd = m.get("mdd")
            excess = m.get("bm1_excess_cagr")
            h = None if bench else meets_targets(m, target_sharpe)
            sharpe = _item(fmt_num(m.get("sharpe")))
            sharpe.setData(SHARPE_ROLE, {"value": m.get("sharpe"), "bench": bench})
            ok_mdd = mdd_ok(mdd)
            cells = [
                _item(r.id, _LEFT, muted, run_label(r)),
                _item(entry_label(r), _LEFT, muted),
                _item(fmt_pct(m.get("cagr")), color=_hex(m.get("cagr"))),
                _item(fmt_pct(m.get("vol")), color=muted),
                sharpe,
                _item(fmt_pct(mdd), color=None if ok_mdd is None else (OK_TEXT if ok_mdd else FAIL_TEXT)),
                _item(str(m.get("n_trades", "-")), color=muted),
                (_item("-", color=TEXT_MUTED) if r.id == "BM1"
                 else _item(fmt_pp(excess).removesuffix("%p"), color=_hex(excess))),
                _item("-" if h is None else ("✓" if h else "✕"), Qt.AlignmentFlag.AlignCenter,
                      TEXT_MUTED if h is None else (OK_TEXT if h else FAIL_TEXT),
                      "" if bench else target_text(target_sharpe)),
            ]
            for c, item in enumerate(cells):
                item.setData(Qt.ItemDataRole.UserRole + 1, r.id)
                table.setItem(i, c, item)
    finally:
        table.setUpdatesEnabled(True)


_MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MONTH_HEADERS = [tr("연도", "Year")] + [tr(f"{i}월", m) for i, m in enumerate(_MONTHS_EN, 1)] \
    + [tr("연간", "Year total")]


def _heat_item(v) -> QTableWidgetItem:
    if not _finite(v):
        return _item("", color=TEXT_EMPTY)
    item = _item(f"{v * 100:.1f}", color=fg_for(v).name())
    bg = heatmap_bg(v * 100, scale=10)
    if bg is not None:
        item.setBackground(bg)
    return item


def fill_monthly(table: QTableWidget, run) -> None:
    """Year x month returns (%) of one run, the last column the calendar year."""
    table.setUpdatesEnabled(False)
    try:
        if run is None or len(run.nav) == 0:
            table.setRowCount(0)
            return
        monthly = monthly_returns(run.nav, run.dates)
        yearly = yearly_returns(run.nav, run.dates)
        years = sorted(yearly)
        table.setRowCount(len(years))
        for i, y in enumerate(years):
            table.setItem(i, 0, _item(str(y), _LEFT))
            for mth in range(1, 13):
                table.setItem(i, mth, _heat_item(monthly.get((y, mth))))
            table.setItem(i, 13, _heat_item(yearly.get(y)))
    finally:
        table.setUpdatesEnabled(True)


# Exit reasons the engine and the policies record (backtest.py, scoring_policy.py,
# benchmarks.py) -> the label the trade lists show; the code stays on the tooltip.
EXIT_REASONS = {
    "channel": tr("채널 이탈", "Channel exit"),
    "stop": tr("손절", "Stop loss"),
    "flow": tr("수급 이탈", "Flow exit"),
    "rank_out": tr("순위 탈락", "Ranked out"),
    "weight_trim": tr("비중 축소", "Weight trim"),
    "year_end_trim": tr("연말 정산", "Year-end trim"),
    "ma50_exit": tr("추세선 이탈", "Below trend line"),     # key kept from v06; the line is score_ma_long (60)
    "score_rank_out": tr("점수 순위 탈락", "Score ranked out"),
    "delisted": tr("시세 없음(상장폐지)", "No price (delisted)"),
    "below_ma": tr("MA 이탈", "Below MA"),
    "ineligible": tr("편입 제외", "Ineligible"),
    "equal_weight": tr("동일 비중 조정", "Equal-weight rebalance"),
}


def reason_label(reason: str) -> str:
    return EXIT_REASONS.get(reason, reason)


def fmt_price(x) -> str:
    """A fill price in KRW (US names already converted, spec 9-25)."""
    return f"{x:,.0f}" if _finite(x) else "-"


def sorted_trades(run) -> list:
    """The closed trades of a strategy run, newest exit first; [] for a benchmark or None."""
    trades = list(getattr(run, "trades", None) or []) if run is not None and run.kind == "strategy" else []
    trades.sort(key=lambda t: (t.exit_date, t.entry_date), reverse=True)
    return trades


def trade_summary(trades) -> str:
    """One line: count, win rate, mean return, mean holding days, net P&L (KRW)."""
    real = [t for t in trades if t.reason not in ("year_end_trim", "weight_trim")]
    if not trades:
        return tr("매매 없음", "No trades")
    wins = sum(1 for t in real if t.pnl > 0)
    win = f"{wins / len(real):.0%}" if real else "-"
    mean_ret = sum(t.ret_pct for t in real) / len(real) if real else float("nan")
    mean_days = sum(t.holding_days for t in real) / len(real) if real else float("nan")
    pnl = sum(t.pnl for t in trades)
    if real:
        return tr(f"{len(trades)}건 (청산 {len(real)}건) · 승률 {win} · 평균 수익률 "
                  f"{mean_ret:+.1f}% · 평균 보유 {mean_days:.0f}일 · 손익 합계 {pnl:+,.0f}원",
                  f"{len(trades)} trades ({len(real)} exits) · win rate {win} · mean return "
                  f"{mean_ret:+.1f}% · mean holding {mean_days:.0f} days · net P&L {pnl:+,.0f} KRW")
    return tr(f"{len(trades)}건 (비중 축소·연말 정산만) · 손익 합계 {pnl:+,.0f}원",
              f"{len(trades)} trades (weight trims and year-end trims only) · net P&L {pnl:+,.0f} KRW")

