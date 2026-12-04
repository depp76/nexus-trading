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
from matplotlib.font_manager import FontProperties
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
_LABEL_PT = 8.5         # the slice labels' size
_LIMIT = 1.75           # the donut's axes run -_LIMIT..+_LIMIT: room for the outside labels


def short_amount(v: float) -> str:
    """An amount in the donut's labels: 1.00억 from 100 million won, else
    9,393만 in units of 10,000 won, else the won."""
    if abs(v) >= 1e8:
        return tr(f"{v / 1e8:,.2f}억", f"{v / 1e6:,.0f}M")
    if abs(v) >= 1e4:
        return tr(f"{v / 1e4:,.0f}만", f"{v / 1e3:,.0f}K")
    return f"{v:,.0f}"


# The return chart's lines (8.80): key in perf_series, label, colour, width, dot size.
_PERF_LINES = (
    ("twr", tr("누적 TWR", "Cumulative TWR"), PROFIT, 1.6, 5),
    ("mwr", tr("누적 MWR", "Cumulative MWR"), SERIES_PALETTE[3], 1.4, 4.5),
    ("kospi", "KOSPI", TEXT_FAINT, 1.2, 4.5),
)
# The x axis starts here at the latest (user direction 2026-12-04, 8.80).
AXIS_START = _dt.date(2025, 1, 1)


def _month_label(value, _pos=None) -> str:
    """A month tick: "25.01" on January (the year shows once a year), else "02"."""
    d = mdates.num2date(value)
    return f"{d.year % 100:02d}.{d.month:02d}" if d.month == 1 else f"{d.month:02d}"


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
    """`data` is dashboard_calc.composition()'s dict (or None before a result).

    A slice's label sits on the ring when the slice is wide enough and the
    label fits the ring's thickness at the chart's current size; otherwise it
    goes outside with a leader line (8.78, 8.81). A resize that changes that
    choice redraws the chart."""

    def __init__(self, parent=None, height: int = 260):
        super().__init__(parent, height)
        self.inside = ()                  # per drawn slice: label on the ring?

    @staticmethod
    def label(key, value, share) -> str:
        return f"{PART_LABELS[key]}\n{short_amount(value)}\n{share * 100:.0f}%"

    def placement(self, parts) -> tuple:
        """For each slice, whether its label goes on the ring: the slice is
        at least _INSIDE_SHARE wide and the label's extent across the ring at
        its angle (width x |cos| + height x |sin|) is within the ring's
        thickness in pixels. The donut fills a square of the figure's shorter
        side over 2 x _LIMIT data units."""
        side = min(self.fig.bbox.width, self.fig.bbox.height)
        ring_px = _RING * side / (2 * _LIMIT)
        renderer = self.canvas.get_renderer()
        prop = FontProperties(size=_LABEL_PT)
        total = sum(v for _k, v, _s in parts) or 1.0
        out, angle = [], 90.0
        for key, value, share in parts:
            sweep = 360.0 * value / total
            mid = math.radians(angle - sweep / 2)          # clockwise from the top
            angle -= sweep
            sizes = [renderer.get_text_width_height_descent(line, prop, ismath=False)
                     for line in self.label(key, value, share).split("\n")]
            w = max(sz[0] for sz in sizes)
            h = sum(sz[1] + sz[2] for sz in sizes) * 1.15
            across = w * abs(math.cos(mid)) + h * abs(math.sin(mid))
            out.append(bool(share >= _INSIDE_SHARE and across <= ring_px * 0.92))
        return tuple(out)

    def resizeEvent(self, event):  # noqa: N802 -- Qt override
        super().resizeEvent(event)
        comp = self._drawn
        if isinstance(comp, dict) and comp.get("kind") == "donut":
            if self.placement([p for p in comp["parts"] if p[1] > 0]) != self.inside:
                self.fig.clear()
                self._paint(comp)
                self.canvas.draw_idle()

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
        self.inside = self.placement(parts)
        wedges, _texts = ax.pie([v for _k, v, _s in parts], colors=[PART_COLORS[k] for k, _v, _s in parts],
                                startangle=90, counterclock=False,
                                wedgeprops={"width": _RING, "edgecolor": SURFACE, "linewidth": 1.5})
        ax.set_xlim(-_LIMIT, _LIMIT)
        ax.set_ylim(-_LIMIT, _LIMIT)
        ax.set_aspect("equal", adjustable="box")
        ax.text(0, 0.08, tr("운용자산", "Invested"), ha="center", va="center", color=TEXT_MUTED, fontsize=8.5)
        ax.text(0, -0.12, f"{comp['total']:,.0f}", ha="center", va="center", color=TEXT, fontsize=10.5)
        # Each part's name, amount and share on the chart (user direction
        # 2026-12-04, docs/ui.md 8.78, 8.81): on the ring when it fits there,
        # else just outside it with a short leader line.
        for wedge, (key, value, share), inside in zip(wedges, parts, self.inside):
            angle = math.radians((wedge.theta1 + wedge.theta2) / 2)
            cos, sin = math.cos(angle), math.sin(angle)
            text = self.label(key, value, share)
            if inside:
                r = 1 - _RING / 2
                ax.text(r * cos, r * sin, text, ha="center", va="center", color=INK_ON_LIGHT, fontsize=_LABEL_PT,
                        linespacing=1.15)
            else:
                # Beside the ring the label is anchored by its near side, above
                # or below it by its near edge, so the leader line ends at the
                # text instead of running through it.
                if abs(sin) > abs(cos):
                    ha, va = "center", ("bottom" if sin > 0 else "top")
                else:
                    ha, va = ("left" if cos >= 0 else "right"), "center"
                ax.annotate(text, xy=(cos, sin), xytext=(1.2 * cos, 1.2 * sin), ha=ha, va=va,
                            color=TEXT, fontsize=_LABEL_PT, linespacing=1.15,
                            arrowprops={"arrowstyle": "-", "color": TEXT_FAINT, "linewidth": 0.8})


class PerfChart(_Chart):
    """`data` is dashboard_calc.perf_series()'s dict (or None before a result).
    Cumulative TWR, cumulative MWR and KOSPI (8.80), one tick a month from
    AXIS_START (or the first week, if earlier) to the month after the last.
    A marker follows the mouse (8.78): a line at the nearest week, a dot on
    each series there and that week's values in a box."""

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
        dots = []
        for key, label, color, width, size in _PERF_LINES:
            if key not in series:
                continue
            ax.plot(x, gaps(series[key]), color=color, linewidth=width, label=label)
            dot, = ax.plot([], [], "o", color=color, markersize=size, visible=False)
            dots.append((key, dot))
        ax.axhline(0, color=TEXT_FAINT, linewidth=0.8)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"{v:+.0f}%"))
        # Every month (user direction 2026-12-04, 8.80), the year on January.
        first = min(AXIS_START, x[0].replace(day=1))
        last = x[-1]
        end = _dt.date(last.year + (last.month == 12), last.month % 12 + 1, 1)
        ax.set_xlim(first, end)
        ax.xaxis.set_major_locator(mdates.MonthLocator())
        ax.xaxis.set_major_formatter(FuncFormatter(_month_label))
        ax.tick_params(labelsize=7.5)
        ax.grid(alpha=0.2)
        ax.legend(loc="upper left", fontsize=8.5, frameon=False)
        vline = ax.axvline(x[0], color=ACCENT, linewidth=0.8, alpha=0.8, visible=False)
        box = ax.text(0.99, 0.03, "", transform=ax.transAxes, ha="right", va="bottom", fontsize=8.5, color=TEXT,
                      multialignment="left",
                      bbox={"boxstyle": "round,pad=0.4", "facecolor": SURFACE, "edgecolor": TEXT_FAINT, "alpha": 0.95},
                      visible=False)
        self._hover = (vline, dots, box)

    def hover_text(self, i: int) -> str:
        s = self._series

        def pct(v):
            return "-" if v is None else f"{v:+.1f}%"
        lines = [s["dates"][i]]
        lines += [f"{label}  {pct(s[key][i])}" for key, label, _c, _w, _m in _PERF_LINES if key in s]
        return "\n".join(lines)

    def show_hover(self, i: int | None) -> None:
        """Put the marker on week `i` (None hides it)."""
        if self._hover is None:
            return
        vline, dots, box = self._hover
        artists = [vline, box] + [dot for _k, dot in dots]
        self.hovered = i
        if i is None:
            for artist in artists:
                artist.set_visible(False)
        else:
            x = self._x[i]
            vline.set_xdata([x, x])
            for key, dot in dots:
                v = self._series[key][i]
                dot.set_data([x], [v] if v is not None else [math.nan])
            box.set_text(self.hover_text(i))
            for artist in artists:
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
