"""The Dashboard's charts (docs/ui.md 8.76; the yield curve since 8.171).

`CompositionChart`: the invested money on the last day as a donut -- stocks,
cash and CMA, their total in the middle, each part's amount and share beside
it. A negative balance, all zeros or a value missing show as text instead
(dashboard_calc.composition decides), so no share is ever drawn from
absolute values or from a gap filled with 0.

`PerfChart`: the cumulative TWR (and MWR) since the start against KOSPI over
the same weeks, all in percent on one axis, the KOSPI line broken where a week
had no close.

`AssetChart` (8.88): the securities accounts and the withdrawn money as
stacked areas in 100M won -- the upper panel of the Total Asset chart window,
which was removed on 2026-12-06 with its 그래프 button.

`YieldCurveChart` (8.171): the US Treasury par yields by maturity, the latest
curve against a month and a year before, from the Universe's US 10Y row.

Each chart redraws only when its own data changed: a market-only update
leaves them alone. Drawing: FigureCanvasQTAgg and draw_idle().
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
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QScrollBar, QVBoxLayout, QWidget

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
# The weekly charts show this many months; a longer span scrolls (user
# direction 2026-12-06, docs/ui.md 8.89).
VIEW_MONTHS = 24


def _add_months(d: _dt.date, n: int) -> _dt.date:
    """The first of the month `n` months after `d`'s month."""
    m = d.year * 12 + d.month - 1 + n
    return _dt.date(m // 12, m % 12 + 1, 1)


def _months_between(a: _dt.date, b: _dt.date) -> int:
    return (b.year - a.year) * 12 + b.month - a.month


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


class _WeeklyChart(_Chart):
    """A weekly line chart on the Dashboard's month axis: one tick a month
    from AXIS_START (or the first week, if earlier) to the month after the
    last. A marker follows the mouse (8.78): a line at the nearest week, a
    dot on each series there and that week's values in a box. A subclass
    draws its series in _plot(ax, x) and returns the (key, dot) pairs, and
    words the box in hover_text().

    At most VIEW_MONTHS months are in view (8.89): over a longer span a
    horizontal scroll bar under the chart moves the window a month a step,
    opening on the newest months. A new result keeps the window where the
    user left it, or on the newest months if it was there. `view_changed`
    carries the window's first month so the Dashboard keeps both weekly
    charts on the same months."""

    view_changed = pyqtSignal(object)

    def __init__(self, parent=None, height: int = 260):
        super().__init__(parent, height)
        self.scroll = QScrollBar(Qt.Orientation.Horizontal)
        self.scroll.setSingleStep(1)
        self.scroll.setPageStep(VIEW_MONTHS)
        # Hidden it keeps its height, so the chart does not jump when it appears (8.79).
        policy = self.scroll.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.scroll.setSizePolicy(policy)
        self.scroll.hide()
        self.scroll.valueChanged.connect(self._on_scroll)
        self.layout().addWidget(self.scroll)
        self._axis_first = None           # the first month of the whole axis
        self._view_start = None           # the window's first month; None: the newest months
        self._series = None
        self._ax = None
        self._x = []
        self._hover = None
        self.hovered = None
        self.canvas.mpl_connect("motion_notify_event", self._on_motion)
        self.canvas.mpl_connect("axes_leave_event", self._on_leave)

    def _plot(self, ax, x) -> list:
        raise NotImplementedError

    def hover_text(self, i: int) -> str:
        raise NotImplementedError

    def _paint(self, series) -> None:
        self._series, self._ax, self._x, self._hover, self.hovered = series, None, [], None, None
        if not series or not series["dates"]:
            self.scroll.hide()
            self._axis_first = None
            self._message(tr("주간 기록 없음", "No weekly rows yet") if series else tr("계산 중...", "Computing..."))
            return
        ax = self.fig.add_subplot()
        self._ax = ax
        x = [_dt.date.fromisoformat(d) for d in series["dates"]]
        self._x = [mdates.date2num(d) for d in x]
        dots = self._plot(ax, x)
        # Every month (user direction 2026-12-04, 8.80), the year on January.
        first = min(AXIS_START, x[0].replace(day=1))
        last = x[-1]
        end = _dt.date(last.year + (last.month == 12), last.month % 12 + 1, 1)
        self._axis_first = first
        months = _months_between(first, end)
        if months > VIEW_MONTHS:
            last_start = months - VIEW_MONTHS
            at = last_start if self._view_start is None else min(max(_months_between(first, self._view_start), 0),
                                                                     last_start)
            self.scroll.blockSignals(True)
            self.scroll.setRange(0, last_start)
            self.scroll.setValue(at)
            self.scroll.blockSignals(False)
            self.scroll.show()
            start = _add_months(first, at)
            ax.set_xlim(start, _add_months(start, VIEW_MONTHS))
        else:
            self.scroll.hide()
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

    def _on_scroll(self, value: int) -> None:
        if self._ax is None or self._axis_first is None:
            return
        start = _add_months(self._axis_first, value)
        self._view_start = None if value == self.scroll.maximum() else start
        self._ax.set_xlim(start, _add_months(start, VIEW_MONTHS))
        if self.hovered is not None:
            self.show_hover(None)             # the marked week may be out of view
        else:
            self.canvas.draw_idle()
        self.view_changed.emit(start)

    def scroll_to(self, start) -> None:
        """Put the window's first month on `start` (the other weekly chart's)."""
        if self._axis_first is not None and not self.scroll.isHidden():
            self.scroll.setValue(_months_between(self._axis_first, start))

    def view_range(self) -> tuple:
        """The dates in view, for tests."""
        return tuple(mdates.num2date(v).date() for v in self._ax.get_xlim())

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
                dot.set_data([x], [self._scale(v)] if v is not None else [math.nan])
            box.set_text(self.hover_text(i))
            for artist in artists:
                artist.set_visible(True)
        self.canvas.draw_idle()

    @staticmethod
    def _scale(v):
        """A series value in the axis' unit."""
        return v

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


def _gaps(values, scale=1.0):
    """None -> NaN: matplotlib breaks the line (or the area) there."""
    return [math.nan if v is None else v * scale for v in values]


class PerfChart(_WeeklyChart):
    """`data` is dashboard_calc.perf_series()'s dict (or None before a result).
    Cumulative TWR, cumulative MWR and KOSPI (8.80), in percent on one axis."""

    def _plot(self, ax, x) -> list:
        series = self._series
        dots = []
        for key, label, color, width, size in _PERF_LINES:
            if key not in series:
                continue
            ax.plot(x, _gaps(series[key]), color=color, linewidth=width, label=label)
            dot, = ax.plot([], [], "o", color=color, markersize=size, visible=False)
            dots.append((key, dot))
        ax.axhline(0, color=TEXT_FAINT, linewidth=0.8)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"{v:+.0f}%"))
        return dots

    def hover_text(self, i: int) -> str:
        s = self._series

        def pct(v):
            return "-" if v is None else f"{v:+.1f}%"
        lines = [s["dates"][i]]
        lines += [f"{label}  {pct(s[key][i])}" for key, label, _c, _w, _m in _PERF_LINES if key in s]
        return "\n".join(lines)


def _eok_label(value, _pos=None) -> str:
    """An amount tick in 100M won: "3억" (Korean) or "300M" (English)."""
    eok = f"{value:,.2f}".rstrip("0").rstrip(".")
    return tr(f"{eok}억", f"{value * 100:,.0f}M")


class AssetChart(_WeeklyChart):
    """`data` is dashboard_calc.asset_series()'s dict (or None before a result).
    The securities accounts and the withdrawn money as stacked areas, in 100M
    won (docs/ui.md 8.88; the Total Asset chart window's upper panel until
    2026-12-06). Always in won."""

    @staticmethod
    def _scale(v):
        return v / 1e8

    def _plot(self, ax, x) -> list:
        s = self._series
        sec = _gaps(s["securities"], 1e-8)
        tot = _gaps(s["total"], 1e-8)
        ax.fill_between(x, 0, sec, color=ACCENT, alpha=0.55, linewidth=0, label=tr("증권 계좌", "Securities"))
        ax.fill_between(x, sec, tot, color=TEXT_FAINT, alpha=0.35, linewidth=0,
                        label=tr("출금 (다른 자산)", "Withdrawn (other assets)"))
        ax.set_ylim(bottom=0)
        ax.yaxis.set_major_formatter(FuncFormatter(_eok_label))
        dots = []
        for key, color in (("securities", ACCENT), ("total", TEXT_MUTED)):
            dot, = ax.plot([], [], "o", color=color, markersize=4.5, visible=False)
            dots.append((key, dot))
        return dots

    def hover_text(self, i: int) -> str:
        s = self._series

        def won(v, signed=False):
            return "-" if v is None else (f"{v:+,.0f}" if signed else f"{v:,.0f}")
        tot, sec = s["total"][i], s["securities"][i]
        out = None if tot is None or sec is None else tot - sec
        return "\n".join([
            s["dates"][i],
            tr("총자산", "Total") + "  " + won(tot),
            tr("증권 계좌", "Securities") + "  " + won(sec),
            tr("출금", "Withdrawn") + "  " + won(out),
            tr("주간 손익", "Week P/L") + "  " + won(s["week_pl"][i], signed=True),
        ])


# The yield-curve chart's lines (8.171; 3 and 6 months since 8.173): key in
# dashboard_calc.yield_curve, label, colour, style, width. The latest solid in the
# accent colour, the past ones dashed in series colours, a year ago dotted and faint.
_CURVE_LINES = (
    ("now", tr("현재", "Now"), ACCENT, "-", 2.0),
    ("m1", tr("1개월 전", "1 month ago"), SERIES_PALETTE[1], "--", 1.3),
    ("m3", tr("3개월 전", "3 months ago"), SERIES_PALETTE[2], "--", 1.3),
    ("m6", tr("6개월 전", "6 months ago"), SERIES_PALETTE[4], "--", 1.3),
    ("y1", tr("1년 전", "1 year ago"), TEXT_FAINT, ":", 1.5),
)


def _short_day(day) -> str:
    """"2026-12-14" -> "26.12.14" for the legend; "" without a date."""
    return f"{day[2:4]}.{day[5:7]}.{day[8:10]}" if isinstance(day, str) and len(day) >= 10 else ""


def _signed_bp(bp: float) -> str:
    """A spread in whole bp with its sign, "0" for less than half a bp (never "-0")."""
    r = round(bp)
    return f"{r:+d}" if r else "0"


class YieldCurveChart(_Chart):
    """`data` is dashboard_calc.yield_curve()'s dict (or None before one came).
    The US Treasury par yields by maturity (docs/ui.md 8.171): the latest
    curve, and 1, 3, 6 and 12 months before it (8.173), each named above its
    30Y point (8.174), the maturities evenly spaced
    (1M .. 30Y), the 10Y-2Y and 10Y-3M spreads in the corner. A marker follows
    the mouse to the nearest maturity: each curve's yield there and the
    latest's change against it in bp."""

    def __init__(self, parent=None, height: int = 260):
        super().__init__(parent, height)
        self._data = None
        self._ax = None
        self._hover = None
        self._spreads = None
        self.end_labels = {}             # key -> the curve's name above its 30Y point (8.174)
        self._ends = []                  # (key, maturity index, yield) of each named point
        self._base_ylim = None           # the autoscaled y limits of the curves drawn
        self._settles = 0                # _on_draw's redraws since the last paint / resize
        self.canvas.mpl_connect("resize_event", self._on_resize)
        self.hovered = None
        self.canvas.mpl_connect("draw_event", self._on_draw)
        self.canvas.mpl_connect("motion_notify_event", self._on_motion)
        self.canvas.mpl_connect("axes_leave_event", self._on_leave)

    def _paint(self, data) -> None:
        self._data, self._ax, self._hover, self.hovered = data, None, None, None
        if not data:
            self._message(tr("금리 곡선 대기 중", "Waiting for the yield curve"))
            return
        ax = self.fig.add_subplot()
        self._ax = ax
        x = list(range(len(data["tenors"])))
        style = {key: (label, color, ls, width) for key, label, color, ls, width in _CURVE_LINES}
        dots = []
        for key, _day, values in reversed(data["lines"]):          # the latest drawn last, on top
            _label, color, ls, width = style[key]
            ax.plot(x, _gaps(values), color=color, linestyle=ls, linewidth=width,
                    marker="o" if key == "now" else None, markersize=3.5, zorder=3 if key == "now" else 2)
            dot, = ax.plot([], [], "o", color=color, markersize=5, visible=False, zorder=4)
            dots.append((key, dot))
        ax.set_xticks(x, data["tenors"])
        ax.set_xlim(-0.4, len(x) - 0.6)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"{v:.2f}%"))
        ax.tick_params(labelsize=7.5)
        ax.grid(alpha=0.2)
        self._end_labels(ax, data["lines"], style)
        # The autoscaled limits: _on_draw grows the top from these at every
        # draw, so a window made small once does not keep a stretched axis
        # (fable 2026-12-15 dashboard 4).
        ax.autoscale_view()
        self._base_ylim = ax.get_ylim()
        self._settles = 0
        spreads = data["spreads"]
        parts = [f"{name.replace('-', '−')} {_signed_bp(bp)}bp" for name, bp in spreads.items() if bp is not None]
        # The hover box takes this corner, so the spreads step aside while it shows.
        self._spreads = ax.text(0.99, 0.03, "  ·  ".join(parts), transform=ax.transAxes, ha="right",
                                va="bottom", fontsize=8.5, color=TEXT_MUTED)
        vline = ax.axvline(0, color=ACCENT, linewidth=0.8, alpha=0.8, visible=False)
        # Low on the right, over the spreads line: the long end of a normal curve is high there.
        box = ax.text(0.99, 0.03, "", transform=ax.transAxes, ha="right", va="bottom", fontsize=8.5, color=TEXT,
                      multialignment="left",
                      bbox={"boxstyle": "round,pad=0.4", "facecolor": SURFACE, "edgecolor": TEXT_FAINT, "alpha": 0.95},
                      visible=False, zorder=5)
        self._hover = (vline, dots, box)

    # The end labels' smallest vertical gap and their lift above the point, in points.
    _LABEL_GAP_PT = 12.0
    _LABEL_LIFT_PT = 4.0

    def _end_labels(self, ax, lines, style) -> None:
        """Each curve's name (현재, 1개월 전 ...) above its last point -- the 30Y,
        or the longest maturity it has -- in its colour, centred on that
        point (user direction 2026-12-15, docs/ui.md 8.174; a legend with the
        dates until then, the dates are in the hover box now). How far each
        is lifted so close curves' names do not overlap is worked out on the
        canvas in pixels, at each draw (_on_draw): the figure's size is not
        known here."""
        self.end_labels, self._ends = {}, []
        for key, _day, values in lines:
            last = next((i for i in range(len(values) - 1, -1, -1) if values[i] is not None), None)
            if last is None:
                continue
            label, color, _ls, _w = style[key]
            self.end_labels[key] = ax.annotate(
                label, xy=(last, values[last]), xytext=(0, self._LABEL_LIFT_PT), textcoords="offset points",
                ha="center", va="bottom", fontsize=8.5, color=color,
                fontweight="bold" if key == "now" else "normal", zorder=4, annotation_clip=False)
            prev = values[last - 1] if last > 0 else None
            self._ends.append((key, last, values[last], prev))

    def _on_resize(self, _event) -> None:
        self._settles = 0

    def _on_draw(self, event) -> None:
        """Lift the end labels apart (_LABEL_GAP_PT at least, lowest curve
        first) and grow the y axis so the top one stays inside; redraws once
        when anything moved, which the next draw finds settled. A label is
        centred on its point, so it clears its own line where the line runs
        under its left half (a curve falling from 20Y to 30Y)."""
        ax = self._ax
        if ax is None or not self._ends:
            return
        px_per_pt = self.fig.dpi / 72
        gap, lift = self._LABEL_GAP_PT * px_per_pt, self._LABEL_LIFT_PT * px_per_pt
        renderer = getattr(event, "renderer", None)
        points = []
        for key, last, value, prev in self._ends:
            px, y = ax.transData.transform((last, value))
            line_top = y
            if prev is not None and renderer is not None:
                half = self.end_labels[key].get_window_extent(renderer).width / 2
                ppx, py = ax.transData.transform((last - 1, prev))
                t = min(half / max(px - ppx, 1e-9), 1.0)
                line_top = max(y, y + (py - y) * t)          # the line at the label's left edge
            points.append((line_top, y, key))
        points.sort()
        moved, floor = False, -math.inf
        for line_top, y, key in points:
            base = max(line_top + lift, floor)
            floor = base + gap
            offset = (base - y) / px_per_pt
            ann = self.end_labels[key]
            if abs(ann.xyann[1] - offset) > 0.5:
                ann.xyann = (0, offset)
                moved = True
        # The top the labels need, from the autoscaled limits (_base_ylim): it
        # shrinks back too when the window grows again.
        lo, hi = ax.get_ylim()
        base_lo, base_hi = self._base_ylim or (lo, hi)
        box = ax.get_window_extent()
        per_px = (hi - lo) / max(box.height, 1)
        # At most the curves' own span again on top: in a window too small for
        # the names stacked, growing the axis only pushed them up with it.
        need = min(max(base_hi, hi + (floor - box.y1) * per_px), base_hi + (base_hi - base_lo))
        if abs(need - hi) > per_px:
            ax.set_ylim(base_lo, need)
            moved = True
        # A bounded number of settling redraws per paint or resize: a pair of
        # limits the labels keep trading would otherwise redraw for ever.
        if moved and self._settles < 8:
            self._settles += 1
            self.canvas.draw_idle()

    def hover_text(self, i: int) -> str:
        d = self._data
        labels = {key: label for key, label, *_rest in _CURVE_LINES}
        now = d["lines"][0][2][i]
        lines = [d["tenors"][i]]
        for key, day, values in d["lines"]:
            v = values[i]
            text = "-" if v is None else f"{v:.2f}%"
            if key != "now" and v is not None and now is not None:
                text += f"  ({_signed_bp((now - v) * 100)}bp)"
            when = _short_day(day)
            lines.append(f"{labels[key]}{f' ({when})' if when else ''}  {text}")
        return "\n".join(lines)

    def show_hover(self, i: int | None) -> None:
        """Put the marker on maturity `i` (None hides it)."""
        if self._hover is None:
            return
        vline, dots, box = self._hover
        artists = [vline, box] + [dot for _k, dot in dots]
        self.hovered = i
        self._spreads.set_visible(i is None)
        if i is None:
            for artist in artists:
                artist.set_visible(False)
        else:
            vline.set_xdata([i, i])
            values = {key: v for key, _day, v in self._data["lines"]}
            for key, dot in dots:
                v = values[key][i]
                dot.set_data([i], [v if v is not None else math.nan])
            box.set_text(self.hover_text(i))
            for artist in artists:
                artist.set_visible(True)
        self.canvas.draw_idle()

    def _on_motion(self, event):
        if self._ax is None or event.inaxes is not self._ax or event.xdata is None:
            return
        i = min(max(round(event.xdata), 0), len(self._data["tenors"]) - 1)
        if i != self.hovered:
            self.show_hover(i)

    def _on_leave(self, _event):
        if self.hovered is not None:
            self.show_hover(None)
