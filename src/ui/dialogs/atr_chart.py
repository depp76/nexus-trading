"""ui/dialogs/atr_chart.py -- the ATR% chart window (docs/ui.md 8.177).

Opened by a double-click on a Trading Universe row's ATR% cell: the last
year (ATR_SESSIONS settled sessions) of the figure the cell ranks -- ATR(n) /
close x100, data.indicators.atr_history, n the column's period, 14 or 20
(8.181) -- as a line, with the year's 80 % rank level (the cell turns WARN
there) and the latest value. A marker follows the mouse to the nearest session
and names its date, ATR(n)%, close and ATR(n). Non-modal; the Universe tab
keeps one per ticker.
"""
from __future__ import annotations

import bisect
import datetime as _dt

import matplotlib.dates as mdates
from matplotlib.ticker import FuncFormatter
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QDialog, QVBoxLayout

from data_fetcher import ATR_PERIOD
from i18n import tr
from ui.colors import WARN
from ui.common import button_row, fit_to_screen, make_button
from ui.dashboard_charts import _Chart
from ui.theme import ACCENT, SURFACE, TEXT, TEXT_FAINT, TEXT_MUTED

RANK_WARN = 0.8          # the cell's WARN rank (universe_table._set_atr_cell)


def rank_level(pct: list[float], rank: float = RANK_WARN) -> float | None:
    """The lowest figure of `pct` whose rank -- the count of figures below it
    over n - 1, as atr_percentile counts, compared as the cell compares it --
    is at least `rank`; None when no figure gets there (fewer than two, or the
    top value shared by too many). Taken by value, not by sorted position: with
    ties at the boundary the position's value ranked below the cell's WARN
    (code review/codex.md 2026-12-16 #4)."""
    n = len(pct)
    if n < 2:
        return None
    ordered = sorted(pct)
    below = 0
    for i, v in enumerate(ordered):
        if i and v != ordered[i - 1]:
            below = i
            if below / (n - 1) >= rank:
                return v
    return None


def price_text(value: float, us: bool) -> str:
    """A close or an ATR in the stock's currency: won without decimals, a US
    stock's dollars with two."""
    return f"${value:,.2f}" if us else f"{value:,.0f}"


class AtrChart(_Chart):
    """`data` is atr_history's dict plus "us" (bool), or None while waiting,
    or a str to show as the message. `period` names the ATR in the waiting
    line; a filled chart takes its data's own "period"."""

    def __init__(self, parent=None, height: int = 420):
        super().__init__(parent, height)
        self._data = None
        self._ax = None
        self._x = []                    # the sessions as matplotlib date numbers
        self._hover = None
        self.hovered = None
        self.period = ATR_PERIOD
        self.canvas.mpl_connect("motion_notify_event", self._on_motion)
        self.canvas.mpl_connect("axes_leave_event", self._on_leave)

    def _paint(self, data) -> None:
        self._ax, self._hover, self.hovered, self._x = None, None, None, []
        if not isinstance(data, dict):
            self._data = None
            p = self.period
            self._message(data or tr(f"ATR%({p}) 불러오는 중", f"Loading ATR%({p})"))
            return
        self._data = data
        p = self.period = data.get("period", ATR_PERIOD)
        ax = self.fig.add_subplot()
        self._ax = ax
        self._x = [mdates.date2num(d) for d in data["dates"]]
        pct = data["pct"]
        ax.plot(self._x, pct, color=ACCENT, linewidth=1.4, zorder=3)
        level = rank_level(pct)
        if level is not None:
            ax.axhline(level, color=WARN, linewidth=0.9, linestyle="--", alpha=0.8, zorder=2)
            ax.annotate(tr(f"80% 분위 {level:.2f}%", f"80% rank {level:.2f}%"), xy=(0, level),
                        xycoords=("axes fraction", "data"), xytext=(4, 3), textcoords="offset points",
                        fontsize=8, color=WARN, va="bottom")
        ax.plot([self._x[-1]], [pct[-1]], "o", color=ACCENT, markersize=4.5, zorder=4)
        ax.annotate(f"{pct[-1]:.2f}%", xy=(self._x[-1], pct[-1]), xytext=(5, 0), textcoords="offset points",
                    fontsize=8.5, color=TEXT, va="center", annotation_clip=False)
        ax.xaxis.set_major_locator(mdates.MonthLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%y.%m"))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"{v:.1f}%"))
        ax.tick_params(labelsize=7.5)
        ax.grid(alpha=0.2)
        ax.set_xlim(self._x[0], self._x[-1] + (self._x[-1] - self._x[0]) * 0.04)
        rank = data.get("rank") or {}
        if rank:
            title = tr(f"ATR({p}) / 종가 · {rank['date']} 기준 최근 {rank['n']}거래일 중 {rank['rank'] * 100:.0f}% 위치",
                       f"ATR({p}) / close · {rank['rank'] * 100:.0f}% rank in the last {rank['n']} sessions "
                       f"as of {rank['date']}")
            table_day = data.get("table_date")
            if table_day and table_day != rank["date"]:
                # The table's figure is from another session (its next refresh catches up).
                title += tr(f" · 표는 {table_day} 기준", f" · the table is as of {table_day}")
            ax.set_title(title, fontsize=9, color=TEXT_MUTED, loc="left")
        vline = ax.axvline(self._x[0], color=TEXT_FAINT, linewidth=0.8, alpha=0.8, visible=False)
        dot, = ax.plot([], [], "o", color=ACCENT, markersize=6, markeredgecolor=TEXT, visible=False, zorder=5)
        box = ax.text(0.01, 0.97, "", transform=ax.transAxes, ha="left", va="top", fontsize=8.5, color=TEXT,
                      bbox={"boxstyle": "round,pad=0.4", "facecolor": SURFACE, "edgecolor": TEXT_FAINT, "alpha": 0.95},
                      visible=False, zorder=6)
        self._hover = (vline, dot, box)

    def hover_text(self, i: int) -> str:
        d = self._data
        day = d["dates"][i]
        when = day.isoformat() if isinstance(day, _dt.date) else str(day)
        us = bool(d.get("us"))
        p = d.get("period", ATR_PERIOD)
        return "\n".join((
            when,
            f"ATR({p})%  {d['pct'][i]:.2f}%",
            tr(f"주가  {price_text(d['close'][i], us)}", f"Close  {price_text(d['close'][i], us)}"),
            f"ATR({p})  {price_text(d['atr'][i], us)}",
        ))

    def show_hover(self, i: int | None) -> None:
        """Put the marker on session `i` (None hides it). The box takes the
        upper corner away from the marker."""
        if self._hover is None:
            return
        vline, dot, box = self._hover
        self.hovered = i
        if i is None:
            for artist in (vline, dot, box):
                artist.set_visible(False)
        else:
            x, y = self._x[i], self._data["pct"][i]
            vline.set_xdata([x, x])
            dot.set_data([x], [y])
            left = i > len(self._x) / 2
            box.set_position((0.01, 0.97) if left else (0.99, 0.97))
            box.set_horizontalalignment("left" if left else "right")
            box.set_text(self.hover_text(i))
            for artist in (vline, dot, box):
                artist.set_visible(True)
        self.canvas.draw_idle()

    def nearest(self, xdata: float) -> int:
        """The index of the session nearest to the date number `xdata`."""
        j = bisect.bisect_left(self._x, xdata)
        if j <= 0:
            return 0
        if j >= len(self._x):
            return len(self._x) - 1
        return j if self._x[j] - xdata < xdata - self._x[j - 1] else j - 1

    def _on_motion(self, event):
        if self._ax is None or event.inaxes is not self._ax or event.xdata is None:
            return
        i = self.nearest(event.xdata)
        if i != self.hovered:
            self.show_hover(i)

    def _on_leave(self, _event):
        if self.hovered is not None:
            self.show_hover(None)


class AtrChartDialog(QDialog):
    """`serial` is the request the window waits for or shows (the Universe
    tab's counter): an answer to another request is not this window's.
    `closed(ticker, serial)` lets the tab drop its entry (codex 2026-12-16 #1, #5).
    `period` is the ATR period the window was last asked for (8.181);
    `loading` is True from show_loading until set_data -- an answer, data or
    error, ends it, so a failed request can be asked again (codex 2026-12-16 #4
    of 8.181)."""
    closed = pyqtSignal(str, int)

    def __init__(self, ticker: str, name: str, parent=None):
        super().__init__(parent)
        self.ticker = ticker
        self.serial = 0
        self.shown_date = None          # the session the chart ends on, once filled
        self.name = name
        self.period = ATR_PERIOD
        self.loading = False
        self._set_title()
        root = QVBoxLayout(self)
        self.chart = AtrChart()
        self.chart.show_data(None)
        root.addWidget(self.chart, 1)
        root.addLayout(button_row(make_button(tr("닫기", "Close"), on_click=self.close)))
        fit_to_screen(self, 960, 560)

    def _set_title(self) -> None:
        self.setWindowTitle(f"{self.name} ({self.ticker}) · ATR%({self.period})")

    def show_loading(self, serial: int, period: int = ATR_PERIOD) -> None:
        """The waiting line names `period`: given as the message text, so a
        window built with the default's line still redraws it (show_data skips
        what is already drawn; codex 2026-12-16 #5 of 8.181)."""
        self.serial, self.shown_date, self.period, self.loading = serial, None, period, True
        self._set_title()
        self.chart.period = period
        self.chart.show_data(tr(f"ATR%({period}) 불러오는 중", f"Loading ATR%({period})"))

    def set_data(self, data: dict | None, error: str = "", us: bool = False, table_date: str | None = None) -> None:
        """AtrHistoryThread's answer: atr_history's dict, or the error shown.
        `table_date` is the session of the table's figure when it was asked
        for; another session is named in the title (codex 2026-12-16 #2)."""
        self.loading = False
        self.shown_date = (data.get("rank") or {}).get("date") if data else None
        self.chart.show_data({**data, "us": us, "table_date": table_date} if data
                             else (error or tr("자료 없음", "No data")))

    def closeEvent(self, event):
        self.closed.emit(self.ticker, self.serial)
        super().closeEvent(event)
