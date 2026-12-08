"""ui/dialogs/stock_ma_axis.py — the MA chart's date axis (docs/ui.md 8.120).

Every month gets a tick: the first trading month of the view and every
January read "yy.mm" (26.01), the other months "mm" (02, 03, ...). Each
month is labelled while the labels fit the axis; when they do not (a five-
or ten-year view), every 2nd, 3rd, 6th or 12th month is labelled and the
months between keep a tick mark without a label (minor ticks). A view
shorter than two and a half months has too few month starts to read a
date from, so it shows days ("mm.dd") as before.

matplotlib only, no Qt: `install_month_axis(ax, font_pt)` puts the pair of
locators and the formatter on an axis; the locators read the axis' width in
pixels at each draw, so a zoom, a pan or a resize picks the step again.
"""
from __future__ import annotations

import datetime as _dt
from functools import lru_cache

import matplotlib.dates as mdates
import matplotlib.ticker as mticker
from matplotlib.font_manager import FontProperties
from matplotlib.textpath import TextPath

MONTH_STEPS = (1, 2, 3, 6, 12)
SHORT_VIEW_DAYS = 75          # below this the axis shows days, not months
_GAP_EM = 1.0                 # the room kept between two labels, in em


@lru_cache(maxsize=8)
def _text_pt(text: str, font_pt: float) -> float:
    """The width of `text` in points, in the charts' font (rcParams, set by
    apply_matplotlib_font)."""
    return TextPath((0, 0), text, size=font_pt, prop=FontProperties()).get_extents().width


def _month_starts(vmin: float, vmax: float) -> list[_dt.date]:
    """The first day of every month inside [vmin, vmax] (matplotlib date numbers)."""
    lo, hi = mdates.num2date(vmin).date(), mdates.num2date(vmax).date()
    y, m = lo.year, lo.month
    if lo.day != 1:
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    out = []
    while (y, m) <= (hi.year, hi.month):
        out.append(_dt.date(y, m, 1))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def labels_px(months: list[_dt.date], font_pt: float, dpi: float) -> float:
    """The room the labels of `months` take (MonthFormatter's texts, a gap
    after each), in pixels."""
    long_pt, short_pt = _text_pt("00.00", font_pt), _text_pt("00", font_pt)
    pt = sum((long_pt if i == 0 or d.month == 1 else short_pt) + _GAP_EM * font_pt for i, d in enumerate(months))
    return pt * dpi / 72.0


def month_step(months: list[_dt.date], axis_px: float, font_pt: float, dpi: float) -> int:
    """The smallest of MONTH_STEPS whose labels fit `axis_px`: every month when they do."""
    for step in MONTH_STEPS:
        if labels_px(_labelled(months, step), font_pt, dpi) <= axis_px:
            return step
    return MONTH_STEPS[-1]


def _labelled(months: list[_dt.date], step: int) -> list[_dt.date]:
    """Every `step`-th month, counted from January so the labelled months
    stay the same while the view pans (Jan, Apr, Jul, Oct for 3)."""
    return [d for d in months if (d.month - 1) % step == 0]


class _MonthAxisState:
    """What the major and minor locators share for one axis: the font they
    size labels with, and the last step (read by the minor locator)."""

    def __init__(self, font_pt: float):
        self.font_pt = font_pt
        self.step = 1
        self.short = False


class MonthMajorLocator(mticker.Locator):
    """The labelled months (or the days of a short view)."""

    def __init__(self, state: _MonthAxisState):
        self._state = state
        self._days = mdates.AutoDateLocator(minticks=4, maxticks=9)

    def set_axis(self, axis):
        super().set_axis(axis)
        self._days.set_axis(axis)

    def __call__(self):
        vmin, vmax = sorted(self.axis.get_view_interval())
        return self.tick_values(vmin, vmax)

    def tick_values(self, vmin, vmax):
        state = self._state
        state.short = vmax - vmin < SHORT_VIEW_DAYS
        if state.short:
            return self._days.tick_values(mdates.num2date(vmin), mdates.num2date(vmax))   # takes datetimes
        months = _month_starts(vmin, vmax)
        ax = self.axis.axes if self.axis is not None else None
        width = ax.bbox.width if ax is not None else 800.0
        dpi = ax.figure.dpi if ax is not None else 100.0
        state.step = month_step(months, width, state.font_pt, dpi)
        return mdates.date2num(_labelled(months, state.step))


class MonthMinorLocator(mticker.Locator):
    """A tick mark on each month the major locator left unlabelled."""

    def __init__(self, state: _MonthAxisState):
        self._state = state

    def __call__(self):
        vmin, vmax = sorted(self.axis.get_view_interval())
        return self.tick_values(vmin, vmax)

    def tick_values(self, vmin, vmax):
        if self._state.short or self._state.step == 1:
            return []
        return mdates.date2num([d for d in _month_starts(vmin, vmax) if (d.month - 1) % self._state.step])


class MonthFormatter(mticker.Formatter):
    """"yy.mm" on January and the first label, "mm" on the others; "mm.dd"
    in a short view."""

    def __init__(self, state: _MonthAxisState):
        self._state = state

    def __call__(self, x, pos=None):
        return self.format_ticks([x])[0]

    def format_ticks(self, values):
        days = [mdates.num2date(v).date() for v in values]
        if self._state.short:
            return [d.strftime("%m.%d") for d in days]
        return [d.strftime("%y.%m") if i == 0 or d.month == 1 else d.strftime("%m")
                for i, d in enumerate(days)]


def install_month_axis(ax, font_pt: float) -> None:
    """Monthly ticks and labels on `ax`'s date axis (docs/ui.md 8.120)."""
    state = _MonthAxisState(font_pt)
    ax.xaxis.set_major_locator(MonthMajorLocator(state))
    ax.xaxis.set_minor_locator(MonthMinorLocator(state))
    ax.xaxis.set_major_formatter(MonthFormatter(state))
    ax.xaxis.set_minor_formatter(mticker.NullFormatter())
