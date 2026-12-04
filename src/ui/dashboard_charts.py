"""The Dashboard's two charts (docs/ui.md 8.76).

`CompositionChart`: the invested money on the last day as a donut -- stocks,
cash and CMA, their total in the middle, each part's amount and share beside
it. A negative balance, all zeros or a value missing show as text instead
(dashboard_calc.composition decides), so no share is ever drawn from
absolute values or from a gap filled with 0.

`PerfChart`: the cumulative TWR since the start against KOSPI over the same
weeks, both in percent on one axis, the KOSPI line broken where a week had no
close.

Each chart redraws only when its own data changed: a market-only update
leaves both alone. Drawing follows the Total Asset chart window
(dialogs/assets_chart.py): FigureCanvasQTAgg and draw_idle().
"""
from __future__ import annotations

import bisect
import datetime as _dt
import math

import matplotlib.dates as mdates
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QVBoxLayout, QWidget

from i18n import tr
from ui.colors import PROFIT, SERIES_PALETTE
from ui.theme import ACCENT, INK_ON_LIGHT, SURFACE, TEXT, TEXT_FAINT, TEXT_MUTED

PART_LABELS = {"stocks": tr("주식", "Stocks"), "cash": tr("예수금", "Cash"), "cma": "CMA"}
PART_COLORS = {"stocks": SERIES_PALETTE[0], "cash": SERIES_PALETTE[1], "cma": SERIES_PALETTE[2]}
_RING = 0.42            # the donut's ring width (of a radius of 1)
_INSIDE_SHARE = 0.08    # a slice this wide or wider carries its label on the ring
_LIMIT = 1.75           # the donut's axes run -_LIMIT..+_LIMIT: room for the outside labels


def short_amount(v: float) -> str:
    """An amount in the donut's labels: 1.00억 from 100 million won, else
    9,393만 in units of 10,000 won, else the won."""
    if abs(v) >= 1e8:
        return tr(f"{v / 1e8:,.2f}억", f"{v / 1e6:,.0f}M")
    if abs(v) >= 1e4:
        return tr(f"{v / 1e4:,.0f}만", f"{v / 1e3:,.0f}K")
    return f"{v:,.0f}"


class _Chart(QWidget):
    def __init__(self, parent=None, height: int = 260):
        super().__init__(parent)
        self.fig = Figure(figsize=(5, 3), constrained_layout=True, facecolor=SURFACE)
        self.canvas = FigureCanvas(self.fig)
        self.canvas.setMinimumHeight(height)
        # At a fractional scale (1.75) the figure is a pixel short of the
        # canvas and its last row and column stayed white: fill the canvas
        # with the card color underneath.
        self.canvas.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.canvas.setStyleSheet(f"background-color:{SURFACE};")
        self._drawn = object()            # what was drawn last; a sentinel never equal to data
        self.draw_count = 0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.canvas)

    def show_data(self, data) -> bool:
        """Draw `data` unless it is what is on the canvas; True when drawn."""
        if data == self._drawn:
            return False
        self._drawn = data
        self.fig.clear()
        self._paint(data)
        self.draw_count += 1
        self.canvas.draw_idle()
        return True

    def _paint(self, data) -> None:
        raise NotImplementedError

    def _message(self, text: str) -> None:
        ax = self.fig.add_subplot()
        ax.set_axis_off()
        ax.text(0.5, 0.5, text, ha="center", va="center", color=TEXT_MUTED, fontsize=10, transform=ax.transAxes)


class CompositionChart(_Chart):
    """`data` is dashboard_calc.composition()'s dict (or None before a result)."""

    def _paint(self, comp) -> None:
        # The donut has a fixed frame of its own (8.79); the messages and the
        # table keep the constrained layout.
        donut = bool(comp) and comp["kind"] == "donut"
        self.fig.set_layout_engine("none" if donut else "constrained")
        if not comp or comp["kind"] == "missing":
            self._message(tr("구성 확인 불가", "Make-up not available") if comp else tr("계산 중...", "Computing..."))
            return
        if comp["kind"] == "zero":
            self._message(tr("운용자산 0원", "Invested money 0 KRW"))
            return
        if comp["kind"] == "table":
            # A negative balance: signed amounts, no shares (docs/ui.md 8.76).
            lines = [f"{PART_LABELS[k]}  {v:+,.0f}" for k, v, _s in comp["parts"]]
            lines.append(tr(f"합계  {comp['total']:,.0f}", f"Total  {comp['total']:,.0f}"))
            ax = self.fig.add_subplot()
            ax.set_axis_off()
            ax.text(0.5, 0.5, "\n".join(lines), ha="center", va="center", color=TEXT, fontsize=10,
                    linespacing=1.8, transform=ax.transAxes)
            return
        # A fixed frame with fixed limits (docs/ui.md 8.79): the automatic
        # layout shrank the ring whenever a thin slice's label went outside it,
        # so an update could change the donut's size.
        ax = self.fig.add_axes((0.0, 0.0, 1.0, 1.0))
        parts = [p for p in comp["parts"] if p[1] > 0]
        wedges, _texts = ax.pie([v for _k, v, _s in parts], colors=[PART_COLORS[k] for k, _v, _s in parts],
                                startangle=90, counterclock=False,
                                wedgeprops={"width": _RING, "edgecolor": SURFACE, "linewidth": 1.5})
        ax.set_xlim(-_LIMIT, _LIMIT)
        ax.set_ylim(-_LIMIT, _LIMIT)
        ax.set_aspect("equal", adjustable="box")
        ax.text(0, 0.08, tr("운용자산", "Invested"), ha="center", va="center", color=TEXT_MUTED, fontsize=8.5)
        ax.text(0, -0.12, f"{comp['total']:,.0f}", ha="center", va="center", color=TEXT, fontsize=10.5)
        # Each part's name, amount and share on the chart (user direction
        # 2026-12-04, docs/ui.md 8.78): on the ring when the slice is wide
        # enough, else just outside it with a short leader line.
        for wedge, (key, value, share) in zip(wedges, parts):
            angle = math.radians((wedge.theta1 + wedge.theta2) / 2)
            cos, sin = math.cos(angle), math.sin(angle)
            text = f"{PART_LABELS[key]}\n{short_amount(value)}\n{share * 100:.0f}%"
            if share >= _INSIDE_SHARE:
                r = 1 - _RING / 2
                ax.text(r * cos, r * sin, text, ha="center", va="center", color=INK_ON_LIGHT, fontsize=8.5,
                        linespacing=1.15)
            else:
                ax.annotate(text, xy=(cos, sin), xytext=(1.32 * cos, 1.32 * sin), ha="left" if cos >= 0 else "right",
                            va="center", color=TEXT, fontsize=8.5, linespacing=1.15,
                            arrowprops={"arrowstyle": "-", "color": TEXT_FAINT, "linewidth": 0.8})


class PerfChart(_Chart):
    """`data` is dashboard_calc.perf_series()'s dict (or None before a result).
    A marker follows the mouse (docs/ui.md 8.78): a line at the nearest week,
    a dot on each series there and that week's values in a box."""

    def __init__(self, parent=None, height: int = 260):
        super().__init__(parent, height)
        self._series = None
        self._ax = None
        self._x = []
        self._hover = None
        self.hovered = None
        self.canvas.mpl_connect("motion_notify_event", self._on_motion)
        self.canvas.mpl_connect("axes_leave_event", self._on_leave)

    def _paint(self, series) -> None:
        self._series, self._ax, self._x, self._hover, self.hovered = series, None, [], None, None
        if not series or not series["dates"]:
            self._message(tr("주간 기록 없음", "No weekly rows yet") if series else tr("계산 중...", "Computing..."))
            return
        ax = self.fig.add_subplot()
        self._ax = ax
        x = [_dt.date.fromisoformat(d) for d in series["dates"]]
        self._x = [mdates.date2num(d) for d in x]

        def gaps(values):                 # None -> NaN: matplotlib breaks the line there
            return [math.nan if v is None else v for v in values]
        ax.plot(x, gaps(series["twr"]), color=PROFIT, linewidth=1.6, label=tr("누적 TWR", "Cumulative TWR"))
        ax.plot(x, gaps(series["kospi"]), color=TEXT_FAINT, linewidth=1.2, label="KOSPI")
        ax.axhline(0, color=TEXT_FAINT, linewidth=0.8)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"{v:+.0f}%"))
        ax.xaxis.set_major_locator(mdates.AutoDateLocator(maxticks=8))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%y-%m"))
        ax.tick_params(labelsize=8)
        ax.grid(alpha=0.2)
        ax.legend(loc="upper left", fontsize=8.5, frameon=False)
        vline = ax.axvline(x[0], color=ACCENT, linewidth=0.8, alpha=0.8, visible=False)
        dot_twr, = ax.plot([], [], "o", color=PROFIT, markersize=5, visible=False)
        dot_kospi, = ax.plot([], [], "o", color=TEXT_FAINT, markersize=4.5, visible=False)
        box = ax.text(0.99, 0.03, "", transform=ax.transAxes, ha="right", va="bottom", fontsize=8.5, color=TEXT,
                      multialignment="left",
                      bbox={"boxstyle": "round,pad=0.4", "facecolor": SURFACE, "edgecolor": TEXT_FAINT, "alpha": 0.95},
                      visible=False)
        self._hover = (vline, dot_twr, dot_kospi, box)

    def hover_text(self, i: int) -> str:
        s = self._series

        def pct(v):
            return "-" if v is None else f"{v:+.1f}%"
        return (f"{s['dates'][i]}\n" + tr("누적 TWR", "Cumulative TWR") + f"  {pct(s['twr'][i])}\n"
                + f"KOSPI  {pct(s['kospi'][i])}")

    def show_hover(self, i: int | None) -> None:
        """Put the marker on week `i` (None hides it)."""
        if self._hover is None:
            return
        vline, dot_twr, dot_kospi, box = self._hover
        self.hovered = i
        if i is None:
            for artist in self._hover:
                artist.set_visible(False)
        else:
            x = self._x[i]
            vline.set_xdata([x, x])
            for dot, key in ((dot_twr, "twr"), (dot_kospi, "kospi")):
                v = self._series[key][i]
                dot.set_data([x], [v] if v is not None else [math.nan])
            box.set_text(self.hover_text(i))
            for artist in self._hover:
                artist.set_visible(True)
        self.canvas.draw_idle()

    def _on_motion(self, event):
        if self._ax is None or event.inaxes is not self._ax or event.xdata is None or not self._x:
            return
        j = bisect.bisect_left(self._x, event.xdata)
        near = [k for k in (j - 1, j) if 0 <= k < len(self._x)]
        i = min(near, key=lambda k: abs(self._x[k] - event.xdata))
        if i != self.hovered:
            self.show_hover(i)

    def _on_leave(self, _event):
        if self.hovered is not None:
            self.show_hover(None)
