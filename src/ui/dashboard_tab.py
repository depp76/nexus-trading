"""ui/dashboard_tab.py — the Dashboard tab (docs/ui.md 8.76).

The first tab: the markets' last move, the whole wealth in won and this
year's performance against KOSPI on one read-only screen, with three charts --
the invested money's make-up, the wealth's weekly amounts (securities and
withdrawn, Total Asset's chart window until 2026-12-06, docs/ui.md 8.88) and
the cumulative TWR against KOSPI. Every value
comes from what another tab already computed (MainWindow wires the signals;
tabs never reference each other):

- the market cards from Trading Universe's index rows (index_rows_changed /
  refresh_failed), matched by ticker in dashboard_calc.MARKET_INDICES;
- the rest from Total Asset's result (result_ready / result_failed). Shown
  first, the Dashboard asks for that result (assets_needed ->
  TradingRecordTab.ensure_loaded), so its figures do not wait for a visit to
  Total Asset, and the one running computation serves both screens.

No fetch, no timer, no DB read of its own. A failed source marks only its own
area, keeping the last good values with the time they arrived; an empty
ledger clears the asset figures ("-"), a real 0 shows as 0.
"""
from __future__ import annotations

import datetime as _dt

from PyQt6.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from i18n import tr
from ui.colors import LOSS, PROFIT
from ui.common import (
    FONT_HEADING, KpiStrip, TAB_MARGINS, TAB_SPACING,
    FOOTER_MESSAGE_MS, ThreadOwnerMixin, create_font,
)
from ui.asset_kpis import LEDGER_KEYS, LEDGER_TIP, PERF_GROUPS, WEALTH_GROUPS, fill_asset_kpis
from portfolio.dashboard_calc import (
    asset_series, change_digits, composition, format_change, format_price, market_cards, mwr_series, perf_series,
)
from ui.dashboard_charts import AssetChart, CompositionChart, PerfChart

# The eight market cards in one row from this width, else two rows of four (8.78).
MARKET_FOLD_WIDTH = 1500
_KPI_PRICE = "00,000.00"


def _color(v):
    return (PROFIT if v > 0 else LOSS) if v else None


def _now() -> str:
    return _dt.datetime.now().strftime("%H:%M:%S")


def _section(title: str) -> QLabel:
    lbl = QLabel(title)
    lbl.setFont(create_font(FONT_HEADING))
    return lbl


def _status_label(align=Qt.AlignmentFlag.AlignRight) -> QLabel:
    """A status line in a section's title row (docs/ui.md 8.79): its text,
    however long, takes the room the row has and never widens the tab --
    a long one is cut, the tooltip has all of it."""
    lbl = _muted()
    lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    lbl.setAlignment(align | Qt.AlignmentFlag.AlignVCenter)
    return lbl


def _muted(text: str = "") -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("muted")
    return lbl


class DashboardTab(ThreadOwnerMixin, QWidget):
    open_tab_requested = pyqtSignal(str)   # "universe" | "assets": a card was clicked
    assets_needed = pyqtSignal()           # shown before any asset result: compute it
    ledger_requested = pyqtSignal()        # 원금 / 출금 clicked: Total Asset opens the ledger (8.77)
    status_message = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[dict] | None = None      # the last index rows accepted
        self._rows_at = ""                        # when they arrived
        self._market_error = ""
        self._result: dict | None = None          # the last Total Asset result
        self._result_at = ""
        self._asset_error = ""
        self._build_ui()
        self._render_market()
        self._render_assets()

    # ---layout ---
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*TAB_MARGINS)
        root.setSpacing(TAB_SPACING)

        head = QHBoxLayout()
        head.addWidget(_section(tr("시장", "Markets")))
        # The short-lived messages sit in this title row (8.79): a footer row
        # that appeared with them took its height from the charts.
        self._message = _status_label(Qt.AlignmentFlag.AlignLeft)
        self._message.setObjectName("faint")
        self._message_timer = QTimer(self)
        self._message_timer.setSingleShot(True)
        self._message_timer.timeout.connect(self._clear_message)
        head.addSpacing(16)
        head.addWidget(self._message, 1)
        self._market_status = _status_label()
        head.addWidget(self._market_status, 1)
        root.addLayout(head)
        self._market_grid = QGridLayout()
        self._market_grid.setSpacing(TAB_SPACING)
        self._market_cards: list[KpiStrip] = []
        for card in market_cards([]):
            strip = KpiStrip()
            strip.add("price", card["label"], sample=_KPI_PRICE)
            strip.setCursor(Qt.CursorShape.PointingHandCursor)
            strip.setToolTip(tr("Trading Universe에서 보기", "Open in Trading Universe"))
            strip.installEventFilter(self)
            self._market_cards.append(strip)
        self._folded = None
        self._place_market_cards(folded=False)
        root.addLayout(self._market_grid)

        # The asset KPIs, Total Asset's strip until 8.77: the wealth and each
        # account, then the rates -- two strips at their own width.
        head = QHBoxLayout()
        head.addWidget(_section(tr("내 자산", "My Assets")))
        self._asset_status = _status_label()
        head.addWidget(self._asset_status, 1)
        root.addLayout(head)
        self._kpi = self._asset_strip(WEALTH_GROUPS)
        self._perf = self._asset_strip(PERF_GROUPS)
        self.kpi_cells = {**self._kpi.cells, **self._perf.cells}
        # The whole 원금 / 출금 cell opens the ledger, its caption too (code
        # review/gemini.md 2026-12-05 P1): the click lands on whichever label
        # is under the mouse, so every widget of the cell is watched.
        self._ledger_widgets = set()
        for key in LEDGER_KEYS:
            cell = self._kpi.cell_widgets[key]
            cell.setToolTip(LEDGER_TIP)
            for w in (cell, *cell.findChildren(QLabel)):
                w.installEventFilter(self)
                self._ledger_widgets.add(w)
        for strip in (self._kpi, self._perf):
            root.addWidget(strip, 0, Qt.AlignmentFlag.AlignLeft)

        charts = QHBoxLayout()
        charts.setSpacing(TAB_SPACING)
        self._comp_chart = CompositionChart()
        self._mwr_cache = None            # (daily rows, weekly dates, mwr_series) of the last result
        self._perf_chart = PerfChart()
        self._asset_chart = AssetChart()          # Total Asset's 그래프 window until 8.88
        # Both weekly charts show the same months while scrolling (8.89).
        self._asset_chart.view_changed.connect(self._perf_chart.scroll_to)
        self._perf_chart.view_changed.connect(self._asset_chart.scroll_to)
        for title, chart, stretch in ((tr("운용자산 구성", "Invested Money"), self._comp_chart, 2),
                                      (tr("자산 추이", "Wealth"), self._asset_chart, 3),
                                      (tr("누적 수익률", "Cumulative return"),
                                       self._perf_chart, 3)):
            box = QFrame()
            box.setObjectName("DashboardCard")
            lay = QVBoxLayout(box)
            lay.setContentsMargins(12, 8, 12, 8)
            lay.addWidget(_muted(title))
            lay.addWidget(chart, 1)
            charts.addWidget(box, stretch)
        root.addLayout(charts, 1)


    def _asset_strip(self, groups) -> KpiStrip:
        strip = KpiStrip()
        for i, group in enumerate(groups):
            if i:
                strip.add_divider()
            for key, label, sample in group:
                strip.add(key, label, sample=sample)
        for _v, sub in strip.cells.values():
            sub.hide()
        strip.setCursor(Qt.CursorShape.PointingHandCursor)
        strip.installEventFilter(self)
        return strip

    def _set_kpi(self, key: str, text: str, color: str | None = None, tooltip: str | None = None) -> None:
        strip = self._kpi if key in self._kpi.cells else self._perf
        strip.set_value(key, text, color, tooltip)

    def _place_market_cards(self, folded: bool) -> None:
        """One row of eight, or two rows of four under MARKET_FOLD_WIDTH."""
        if folded == self._folded:
            return
        self._folded = folded
        for card in self._market_cards:
            self._market_grid.removeWidget(card)
        for i, card in enumerate(self._market_cards):
            row, col = divmod(i, 4) if folded else (0, i)
            self._market_grid.addWidget(card, row, col)

    def resizeEvent(self, event):  # noqa: N802 -- Qt override
        super().resizeEvent(event)
        self._place_market_cards(self.width() < MARKET_FOLD_WIDTH)

    def showEvent(self, event):  # noqa: N802 -- Qt override
        super().showEvent(event)
        if self._result is None:
            self.assets_needed.emit()

    def eventFilter(self, obj, event):  # noqa: N802 -- Qt override
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            if obj in self._ledger_widgets:
                self.ledger_requested.emit()
                return True
            if obj is self._kpi or obj is self._perf:
                self.open_tab_requested.emit("assets")
                return True
            if obj in self._market_cards:
                self.open_tab_requested.emit("universe")
                return True
        return super().eventFilter(obj, event)

    def show_status_message(self, text: str) -> None:
        """A result message from MainWindow, in the market title row for
        FOOTER_MESSAGE_MS like the other tabs' footer messages (8.47, 8.79)."""
        self._message.setText(text)
        self._message.setToolTip(text)
        self._message_timer.start(FOOTER_MESSAGE_MS)

    def _clear_message(self) -> None:
        self._message.clear()
        self._message.setToolTip("")

    # ---inputs (MainWindow wires them) ---
    def set_index_rows(self, rows: list) -> None:
        """Trading Universe accepted a full or light update (or loaded its cache)."""
        self._rows = [dict(r) for r in rows or []]
        self._rows_at = _now()
        self._market_error = ""
        self._render_market()

    def set_market_failed(self, reason: str) -> None:
        self._market_error = reason or tr("갱신 실패", "update failed")
        self._render_market()

    def set_asset_result(self, result: dict) -> None:
        """Total Asset computed a result (an unchanged auto update too: the
        time it arrived still moves on)."""
        self._result = result
        self._result_at = _now()
        self._asset_error = ""
        self._render_assets()

    def set_asset_failed(self, error: str) -> None:
        self._asset_error = error or tr("계산 실패", "failed")
        self._render_assets()

    # ---rendering ---
    def _render_market(self) -> None:
        for strip, card in zip(self._market_cards, market_cards(self._rows or [])):
            _value, sub = strip.cells["price"]
            change = card["change"]
            strip.set_value("price", format_price(card))
            sub.setText(format_change(card))
            color = _color(round(change, change_digits(card))) if change is not None else None
            sub.setStyleSheet(f"color:{color};" if color else "")
            sub.setToolTip({"bp": tr("1거래일 변화 (bp)", "One-session change (bp)"),
                            "abs": tr("1거래일 변화 (포인트 · 달러)", "One-session change (points / dollars)")}.get(
                card["mode"], tr("1거래일 등락률", "One-session change")))
        if self._rows is None:
            text = tr("시세 대기 중", "Waiting for quotes")
        else:
            text = tr(f"수신 {self._rows_at}", f"Received {self._rows_at}")
            if self._market_error:
                text = tr(f"갱신 실패 · 이전 값 ({text})", f"Update failed · last values ({text})")
        self._market_status.setText(text)
        self._market_status.setToolTip(text + "\n" + (self._market_error or tr(
            "Trading Universe가 마지막으로 받은 지수 시세. 한국과 미국은 거래일이 다를 수 있습니다",
            "The index quotes Trading Universe last received; Korea and the US can trade on different days")))

    def _perf_series(self) -> dict:
        """perf_series for the current result. The weekly MWR is an XIRR per
        week (about 0.1 s for two years); a week whose daily rows are as last
        time keeps its value, so the 60-second refresh, which during the
        session moves only today's row, solves only the last week."""
        daily = self._result.get("daily") or []
        dates = [w["date"] for w in self._result.get("weekly") or []]
        cache = self._mwr_cache
        if cache is None or cache[0] != daily or cache[1] != dates:
            self._mwr_cache = (daily, dates, mwr_series(daily, dates, prev=cache))
        return perf_series(self._result, self._mwr_cache[2])

    def _render_assets(self) -> None:
        fill_asset_kpis(self._set_kpi, self._result, _dt.date.today().isoformat())
        valued = ((self._result or {}).get("summary") or {}).get("date")
        if self._result is None:
            text = tr("계산 대기 중", "Waiting for Total Asset")
        elif not valued:
            text = tr(f"장부 비어 있음 · 수신 {self._result_at}", f"Empty ledger · received {self._result_at}")
        else:
            text = tr(f"평가 기준일 {valued} · 수신 {self._result_at}",
                      f"Valued {valued} · received {self._result_at}")
        if self._asset_error and self._result is not None:
            text = tr(f"계산 실패 · 이전 값 ({text})", f"Failed · last values ({text})")
        elif self._asset_error:
            text = tr("계산 실패", "Failed")
        self._asset_status.setText(text)
        self._asset_status.setToolTip("\n".join(t for t in (text, self._asset_error) if t))
        # Charts redraw only when their own data changed (a market update never reaches here).
        self._comp_chart.show_data(composition(self._result) if self._result is not None else None)
        self._asset_chart.show_data(asset_series(self._result) if self._result is not None else None)
        self._perf_chart.show_data(self._perf_series() if self._result is not None else None)

    # ---language switch (main.switch_language) ---
    def export_state(self) -> dict:
        # The failures too (code review/gemini.md 2026-12-05 P1): a language
        # switch must not hide that the last update failed.
        return {"rows": self._rows, "rows_at": self._rows_at, "result": self._result,
                "result_at": self._result_at, "market_error": self._market_error,
                "asset_error": self._asset_error}

    def import_state(self, state: dict) -> None:
        state = state or {}
        if state.get("rows") is not None:
            self._rows, self._rows_at = state["rows"], state.get("rows_at", "")
        self._market_error = state.get("market_error", "")
        if state.get("rows") is not None or self._market_error:
            self._render_market()
        if state.get("result") is not None:
            self._result, self._result_at = state["result"], state.get("result_at", "")
        self._asset_error = state.get("asset_error", "")
        if state.get("result") is not None or self._asset_error:
            self._render_assets()
