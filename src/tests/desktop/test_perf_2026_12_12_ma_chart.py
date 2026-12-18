"""tests/test_perf_2026_12_12_ma_chart.py -- the MA chart dialog's speed fixes
from the 2026-12-12 performance reviews (codex P1, gemini P0/P1/P2): what a
hover move, pan frame or resize used to work out again is kept per chart, and
every result equals the one the old path gives. Synthetic data only."""
import pytest
import itertools
import unittest
from datetime import date, timedelta
from unittest import mock

import numpy as np
import polars as pl
from matplotlib.colors import to_hex
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

import ui.dialogs.stock_ma as ma_mod  # noqa: E402
from data.indicators import _compute_indicators, add_chart_mas  # noqa: E402
from portfolio.chart_buys import ChartBuy  # noqa: E402
from ui.colors import PROFIT, LOSS  # noqa: E402
from ui.dialogs.stock_ma import StockMaDialog  # noqa: E402
from ui.dialogs.stock_ma_consts import _SERIES, _TICK_PT  # noqa: E402
from ui.dialogs.stock_ma_helpers import volume_up  # noqa: E402
from ui.dialogs.stock_ma_view import _MIN_VIEW_BARS  # noqa: E402

# Every test here builds Qt widgets (TESTING.md 1: `-m "not ui"` leaves them out).
pytestmark = pytest.mark.ui


def _df(n=2600, seed=3, open_col=True, null_opens=True, ew=True, index=True):
    rng = np.random.default_rng(seed)
    close = 50000 * np.cumprod(1 + rng.normal(0.0003, 0.02, n))
    dates = [date(2016, 1, 4) + timedelta(days=i) for i in range(n)]
    cols = {"Date": dates, "High": close * 1.01, "Low": close * 0.99, "Close": close,
            "Volume": rng.random(n) * 5e6}
    if open_col:
        opens = close * (1 + rng.normal(0, 0.006, n))
        if null_opens:
            opens[rng.random(n) < 0.05] = np.nan
            opens[0] = np.nan                      # the first bar has no previous close either
        cols["Open"] = opens
    df = pl.DataFrame(cols).with_columns(pl.col("Date").cast(pl.Datetime))
    if open_col:
        df = df.with_columns(pl.col("Open").fill_nan(None))
    df = add_chart_mas(_compute_indicators(df, windows=(20,)))
    if ew:
        df = df.with_columns((pl.col("Close") * 0.5 + 1000).alias("EqualWeight"))
    if index:
        df = df.with_columns(pl.Series(np.linspace(2000.0, 3000.0, n) + rng.normal(0, 30, n)).alias("MarketIndex"))
    return df


class _Ev:
    def __init__(self, ax, xdata, x=0, button=None, step=0):
        self.inaxes, self.xdata, self.x, self.button, self.step = ax, xdata, x, button, step


def _dialog(df, size=(1300, 800), buys=None):
    d = StockMaDialog("005930", "Samsung", "KOSPI", df, buys=buys)
    d.showNormal()
    d.resize(*size)
    d.show()
    QApplication.processEvents()
    return d


def _old_volume_up(d):
    """What the hover badge computed on every move before the fix."""
    df = d._df
    return volume_up(df.get_column("Close").to_numpy(),
                     df.get_column("Open").to_numpy() if "Open" in df.columns else None)


def _bar_colors(d):
    """x -> facecolor of the volume panel's drawn bars."""
    out = {}
    for coll in d._panel_axes["vol"].collections:
        color = to_hex(coll.get_facecolor()[0], keep_alpha=False)
        for path in coll.get_paths():
            xs = path.vertices[:, 0]
            out[round(float((xs.min() + xs.max()) / 2), 6)] = color
    return out


class TestHoverUsesTheChartsArrays(unittest.TestCase):
    """codex P1 / gemini P0: the volume badge's up/down and the columns are
    worked out once per chart, not on every hover move."""

    def _check(self, df):
        d = _dialog(df)
        try:
            vol_ax = d._panel_axes["vol"]
            bars = _bar_colors(d)
            expected_up = _old_volume_up(d)
            n = len(d._x)
            idxs = [0, 1, 2, n // 3, n // 2, n - 2, n - 1]
            idxs += [i for i in range(n) if "Open" in df.columns and df["Open"][i] is None][:5]
            with mock.patch.object(ma_mod, "volume_up", side_effect=AssertionError("recomputed on hover")), \
                    mock.patch.object(pl.DataFrame, "get_column",
                                      side_effect=AssertionError("column converted on hover")):
                for i in idxs:
                    d._on_motion(_Ev(vol_ax, float(d._x[i]) + 0.1))
                    self.assertEqual(d._cursor_idx, i)
                    _marker, ann = d._hover["Vol"]
                    self.assertTrue(ann.get_visible())
                    color = PROFIT if expected_up[i] else LOSS
                    self.assertEqual(to_hex(ann.get_bbox_patch().get_facecolor(), keep_alpha=False),
                                     to_hex(color))
                    # the badge and the bar under the cursor agree
                    self.assertEqual(bars[round(float(d._x[i]), 6)], to_hex(color))
        finally:
            d.close()

    def test_with_null_opens_and_the_first_bar(self):
        self._check(_df(open_col=True, null_opens=True))

    def test_without_an_open_column(self):
        self._check(_df(n=400, open_col=False))

    def test_columns_are_shared_and_read_only(self):
        d = _dialog(_df(n=300))
        try:
            close = d._col("Close")
            self.assertIs(d._col("Close"), close)
            self.assertFalse(close.flags.writeable)
            np.testing.assert_array_equal(close, d._df.get_column("Close").to_numpy())
            self.assertIsNone(d._col("NoSuchColumn"))
            np.testing.assert_array_equal(d._volume_up(), _old_volume_up(d))
            # a new frame is a new cache
            d._df = d._df.with_columns((pl.col("Close") * 2).alias("Close"))
            np.testing.assert_array_equal(d._col("Close"), close * 2)
        finally:
            d.close()


class _OldMeasuring(StockMaDialog):
    """The pre-fix measurements: every call lays the labels out again."""

    def _y_labels_px(self, renderer, ax):
        bb = ax.yaxis.get_tightbbox(renderer)
        return None if bb is None else ax.bbox.x0 - bb.x0

    def _end_label_px(self, renderer, text, label=None):
        price = self._panel_axes["price"]
        if label is not None:
            return label.get_window_extent(renderer).x1 - price.bbox.x1
        ann = price.annotate(text, xy=(price.get_xlim()[1], 0), xycoords=("data", "axes fraction"),
                             xytext=(5, 0), textcoords="offset points", fontsize=_TICK_PT, ha="left",
                             va="center", annotation_clip=False,
                             bbox=dict(boxstyle="round,pad=0.25", edgecolor="none"))
        out = ann.get_window_extent(renderer).x1 - price.bbox.x1
        ann.remove()
        return out

    def _median_bar_gap(self):
        x = np.asarray(self._x, dtype=float)
        gaps = np.diff(x)
        gaps = gaps[np.isfinite(gaps) & (gaps > 0)]
        return float(np.median(gaps)) if len(gaps) else None

    def _rescale_price_lines(self, mask):
        self._applied_scale = {}          # every line's Y set again, as before
        super()._rescale_price_lines(mask)


def _state(d):
    return {"margins": d._margins,
            "xlim": d._panel_axes["price"].get_xlim(),
            "ylim": {k: ax.get_ylim() for k, ax in d._panel_axes.items()},
            "pos": {k: tuple(ax.get_position().bounds) for k, ax in d._panel_axes.items()},
            "end": {k: (a.get_text(), tuple(a.xy), tuple(a.xyann)) for k, a in d._end_labels.items()},
            "rebase": dict(d._rebase),
            "ydata": {k: np.asarray(ln.get_ydata(), dtype=float).tobytes() for k, ln in d._lines.items()},
            "scroll": (d.scrollbar.value(), d.scrollbar.isEnabled())}


def _script(cls, df):
    """Pan, wheel zoom, scrollbar, periods, resizes and toggles; the state
    after each step."""
    buys = [ChartBuy(str(df["Date"][i].date()), float(df["Close"][i]), 2) for i in (len(df) - 3, len(df) - 300)]
    d = cls("005930", "Samsung", "KOSPI", df, buys=buys)
    d.showNormal()
    d.resize(1300, 800)
    d.show()
    QApplication.processEvents()
    log = []
    try:
        for k in ("MA20", "MA60", "MA200", "EW", "IDX"):
            d._set_series(k, True)
        ax = d._panel_axes["price"]
        for p in ("1M", "All", "1Y"):
            d._apply_period(p)
            log.append(_state(d))
        cx = ax.get_window_extent().x0 + 300
        d._on_press(_Ev(ax, float(d._x[-10]), x=cx, button=1))
        for j in range(40):
            d._on_motion(_Ev(ax, None, x=cx + j * 11 - (300 if j > 20 else 0)))
            log.append(_state(d))
        d._on_release(None)
        rng = np.random.default_rng(4)
        for _ in range(30):
            d._on_scroll(_Ev(ax, float(d._x[int(rng.integers(0, len(d._x)))]), step=float(rng.choice([1, -1, 2]))))
            log.append(_state(d))
        for v in (0, 400, 1000, 7):
            d._on_scrollbar_change(v)
            log.append(_state(d))
        for w, h in ((800, 700), (1500, 700), (1500, 500), (650, 560)):
            d.resize(w, h)
            QApplication.processEvents()
            log.append(_state(d))
        d._panel_buttons["vol"].click()
        d._set_series("IDX", False)
        log.append(_state(d))
    finally:
        d.close()
    return log


class TestPanZoomResizeEqualTheOldPath(unittest.TestCase):
    """gemini P0 (pan/zoom/scrollbar) and P1 (resize): the kept measurements,
    the kept median bar gap and the skipped set_ydata give the same margins,
    axes limits, end labels and lines as measuring everything every time."""

    def test_same_state_as_the_old_path(self):
        df = _df(n=2600)
        new, old = _script(StockMaDialog, df), _script(_OldMeasuring, df)
        self.assertEqual(len(new), len(old))
        for i, (a, b) in enumerate(zip(new, old)):
            self.assertEqual(a, b, f"step {i}")

    def test_pan_frames_reuse_the_measurements(self):
        d = _dialog(_df(n=2600))
        try:
            for k in ("MA20", "MA60", "IDX"):
                d._set_series(k, True)
            d._apply_period("1Y")
            ax = d._panel_axes["price"]
            cx = ax.get_window_extent().x0 + 300
            d._on_press(_Ev(ax, float(d._x[-10]), x=cx, button=1))
            d._on_motion(_Ev(ax, None, x=cx + 30))
            d._on_motion(_Ev(ax, None, x=cx))           # back to the first frame's view
            from matplotlib.axis import Axis
            close, idx = d._lines["Close"], d._lines["IDX"]
            with mock.patch.object(Axis, "get_tightbbox", side_effect=AssertionError("measured again")), \
                    mock.patch.object(np, "median", side_effect=AssertionError("median again")), \
                    mock.patch.object(pl.DataFrame, "get_column", side_effect=AssertionError("converted again")), \
                    mock.patch.object(type(close), "set_ydata", autospec=True,
                                      side_effect=type(close).set_ydata) as set_y:
                d._on_motion(_Ev(ax, None, x=cx + 30))   # a view measured already
                d._on_motion(_Ev(ax, None, x=cx))
            # only the index line, whose rebase follows the view, got new Y values
            self.assertNotIn(close, [c.args[0] for c in set_y.call_args_list])
            self.assertTrue(all(c.args[0] is idx for c in set_y.call_args_list))
            d._on_release(None)
            # each line's Y is its source times the multiplier the labels use
            for key, raw in d._price_raw.items():
                if key in d._rebase:
                    np.testing.assert_array_equal(d._lines[key].get_ydata(), raw * d._rebase[key])
        finally:
            d.close()

    def test_min_view_width_is_the_old_formula(self):
        d = _dialog(_df(n=500))
        try:
            gaps = np.diff(np.asarray(d._x, dtype=float))
            gaps = gaps[np.isfinite(gaps) & (gaps > 0)]
            self.assertEqual(d._min_view_width(),
                             min(d._x_hi - d._x_lo, float(np.median(gaps)) * _MIN_VIEW_BARS))
            d._x = d._x[:1]                             # a new _x is measured anew
            self.assertEqual(d._min_view_width(), d._x_hi - d._x_lo)
        finally:
            d.close()


class TestMaDropdownWidth(unittest.TestCase):
    """gemini P2: the O(K^2) list of summaries is the 2^K one."""

    def test_summaries_cover_every_subset(self):
        keys = [k for k in _SERIES if k not in ("Close", "Div")]
        for k in range(len(keys) + 1):
            sub = keys[:k]
            every = {StockMaDialog._ma_summary(c) for n in range(k + 1) for c in itertools.combinations(sub, n)}
            self.assertEqual(set(StockMaDialog._ma_summaries(sub)), every, sub)

    def test_button_width_is_the_widest_summary(self):
        d = _dialog(_df(n=300))
        try:
            keys = list(d._ma_menu_keys)
            btn = d._ma_btn
            widest = 0
            for n in range(len(keys) + 1):
                for c in itertools.combinations(keys, n):
                    btn.setText(StockMaDialog._ma_summary(c))
                    widest = max(widest, btn.sizeHint().width())
            d._sync_ma_button()
            self.assertEqual(btn.width(), widest)
        finally:
            d.close()


if __name__ == "__main__":
    unittest.main()
