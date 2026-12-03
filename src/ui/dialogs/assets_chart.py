"""ui/dialogs/assets_chart.py — the Total Assets chart window (docs/ui.md 8.53).

Opened by the 그래프 button of Total Assets' 주간 sub-tab: the chart alone in
a window of its own, like the MA chart a Trading Universe row opens. It was
drawn inside the tab above the weekly table until 2026-12-03 (user decision:
the account tabs show their tables, charts open on demand). The window is
modeless and there is one of it; the tab redraws it with every new result
(the 60-second auto update included) and keeps the week under the mouse.

`AssetsChart` is the drawing itself -- the accounts as stacked areas and the
cumulative TWR against KOSPI, with a marker on every line at the week under
the mouse and that week's values in a box -- always in won.
"""
from __future__ import annotations

import bisect
import datetime as _dt

import matplotlib.dates as mdates
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter
from PyQt6.QtWidgets import QDialog, QVBoxLayout, QWidget

from i18n import tr
from ui.colors import PROFIT
from ui.common import fit_to_screen
from ui.theme import ACCENT, HDR_BG, SURFACE, TEXT, TEXT_FAINT, TEXT_MUTED


def fmt_pct(v) -> str:
    return "-" if v is None else f"{v * 100:+.1f}%"


def fmt_amount(v: float | None, signed: bool = False, usd: bool = False) -> str:
    """An amount in won or, when `usd`, in dollars ($12,345)."""
    if v is None:
        return "-"
    if usd:
        whole = round(v)                       # a few hundred won short is $0, not -$0
        sign = ("+" if whole > 0 else "-" if whole < 0 else "") if signed else ("-" if whole < 0 else "")
        return f"{sign}${abs(whole):,.0f}"
    return f"{v:+,.0f}" if signed else f"{v:,.0f}"


class AssetsChart(QWidget):
    """The weekly chart: securities and withdrawn as stacked areas (100M KRW),
    cumulative TWR and KOSPI (%), with the hover markers and value box."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.fig = Figure(figsize=(9, 5), constrained_layout=True)
        self.canvas = FigureCanvas(self.fig)
        self.canvas.setMinimumHeight(240)
        self._weekly: list[dict] = []
        self._hover = None            # the hover artists, rebuilt with every draw
        self.hovered = None           # index of the week under the mouse, or None
        self.canvas.mpl_connect("motion_notify_event", self._on_motion)
        self.canvas.mpl_connect("axes_leave_event", self._on_leave)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.canvas)

    def draw(self, weekly: list[dict], keep_hover: bool = False):
        """Draw `weekly`; `keep_hover` puts the marker back on the same week
        (an auto update must not make it jump away)."""
        hovered = self.hovered if keep_hover else None
        self._weekly = weekly
        self.fig.clear()
        self._hover = None
        self.hovered = None
        if not weekly:
            self.canvas.draw_idle()
            return
        ax1, ax2 = self.fig.subplots(2, 1, sharex=True, gridspec_kw={"height_ratios": [3, 2]})
        x = [_dt.date.fromisoformat(w["date"]) for w in weekly]
        sec = [w["securities"] / 1e8 for w in weekly]
        tot = [w["total"] / 1e8 for w in weekly]
        ax1.fill_between(x, 0, sec, color=ACCENT, alpha=0.55, label=tr("증권 계좌 자산", "Securities"), linewidth=0)
        ax1.fill_between(x, sec, tot, color=TEXT_FAINT, alpha=0.35, label=tr("출금 (다른 자산)", "Withdrawn (other assets)"),
                         linewidth=0)
        ax1.set_ylabel(tr("억 원", "100M KRW"))
        ax1.legend(loc="upper left", fontsize=8, frameon=False)
        ax1.grid(alpha=0.2)
        ax2.plot(x, [w["twr"] * 100 for w in weekly], color=PROFIT, linewidth=1.6,
                 label=tr("누적 TWR", "Cumulative TWR"))
        kx = [(xi, w["kospi_cum"] * 100) for xi, w in zip(x, weekly) if w.get("kospi_cum") is not None]
        if kx:
            ax2.plot([k[0] for k in kx], [k[1] for k in kx], color=TEXT_MUTED, linewidth=1.2, label="KOSPI")
        ax2.axhline(0, color=TEXT_FAINT, linewidth=0.8)
        ax2.yaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"{v:+.0f}%"))
        ax2.legend(loc="upper left", fontsize=8, frameon=False)
        ax2.grid(alpha=0.2)
        # Every month on the x axis (user direction 2026-12-03), small enough to fit side by side.
        ax2.xaxis.set_major_locator(mdates.MonthLocator())
        ax2.xaxis.set_major_formatter(mdates.DateFormatter("%y-%m"))
        ax2.tick_params(axis="x", labelsize=7.5)
        self._add_hover(ax1, ax2, x, sec, tot, weekly)
        self.canvas.draw_idle()
        if hovered is not None and hovered < len(weekly):
            self.show_hover(hovered)

    # ---hover: a marker on every line at the week under the mouse ---
    def _add_hover(self, ax1, ax2, x, sec, tot, weekly):
        nan = float("nan")
        series = [(ax1, sec, ACCENT), (ax1, tot, TEXT_FAINT),
                  (ax2, [w["twr"] * 100 for w in weekly], PROFIT),
                  (ax2, [w["kospi_cum"] * 100 if w.get("kospi_cum") is not None else nan for w in weekly],
                   TEXT_MUTED)]
        markers = []
        for ax, values, color in series:
            (m,) = ax.plot([x[-1]], [values[-1]], "o", markersize=7, color=color, markerfacecolor=SURFACE,
                           markeredgewidth=2, zorder=8, visible=False)
            markers.append((m, values))
        lines = [ax.axvline(x[-1], color=TEXT_FAINT, linewidth=0.8, linestyle=":", zorder=7, visible=False)
                 for ax in (ax1, ax2)]
        box = ax1.annotate("", xy=(0, 1), xycoords="axes fraction", xytext=(8, -8), textcoords="offset points",
                           ha="left", va="top", fontsize=8.5, color=TEXT, zorder=9, visible=False, linespacing=1.6,
                           bbox={"boxstyle": "round,pad=0.5", "fc": HDR_BG, "ec": TEXT_FAINT, "alpha": 0.95})
        self._hover = {"x": x, "num": mdates.date2num(x), "markers": markers, "lines": lines,
                       "box": box, "axes": (ax1, ax2)}

    def hover_text(self, i: int) -> str:
        """The value box of week i: date, total, securities, P/L of the week,
        TWR and KOSPI, in won."""
        w = self._weekly[i]
        return "\n".join([
            w["date"],
            tr("총자산", "Total") + "  " + fmt_amount(w["total"]),
            tr("증권 계좌", "Securities") + "  " + fmt_amount(w["securities"]),
            tr("주간 손익", "Week P/L") + "  " + fmt_amount(w["week_pl"], signed=True),
            f"TWR  {fmt_pct(w.get('twr'))}   KOSPI  {fmt_pct(w.get('kospi_cum'))}",
        ])

    def show_hover(self, i: int | None):
        h = self._hover
        if h is None or i == self.hovered:
            return
        self.hovered = i
        visible = i is not None
        for m, values in h["markers"]:
            if visible:
                m.set_data([h["x"][i]], [values[i]])
            m.set_visible(visible and values[i] == values[i])        # NaN (no KOSPI) shows no marker
        for line in h["lines"]:
            if visible:
                line.set_xdata([h["x"][i], h["x"][i]])
            line.set_visible(visible)
        if visible:
            # The box sits in the corner away from the mouse.
            right = i > len(h["x"]) / 2
            h["box"].set_text(self.hover_text(i))
            h["box"].xy = (0, 1) if right else (1, 1)
            h["box"].set_position((8, -46) if right else (-8, -8))     # left: below the legend
            h["box"].set_ha("left" if right else "right")
        h["box"].set_visible(visible)
        self.canvas.draw_idle()

    def _on_motion(self, event):
        h = self._hover
        if h is None or event.inaxes not in h["axes"] or event.xdata is None:
            self.show_hover(None)
            return
        num = h["num"]
        j = bisect.bisect_left(num, event.xdata)
        if j >= len(num):
            j = len(num) - 1
        elif j > 0 and event.xdata - num[j - 1] < num[j] - event.xdata:
            j -= 1
        self.show_hover(j)

    def _on_leave(self, _event):
        self.show_hover(None)


class AssetsChartDialog(QDialog):
    """The modeless window around AssetsChart; the tab keeps one and redraws it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("총자산 그래프", "Total Assets Chart"))
        self.setModal(False)
        self.chart = AssetsChart(self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.addWidget(self.chart)
        fit_to_screen(self, 1100, 680)
