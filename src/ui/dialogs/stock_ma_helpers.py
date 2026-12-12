"""ui/dialogs/stock_ma_helpers.py — pure helpers for the MA chart dialog
(ui/dialogs/stock_ma.py): vectorised volume-bar polygons and the compact
number format of the end labels and axis ticks.

Moved out of ui/dialogs/stock_ma.py (2026-11-15, code review #5).
"""
import numpy as np


def _make_bars(x, y_bottom, y_top, w):
    """Vectorised (N, 4, 2) rectangle polygons for volume bars; NaN rows dropped."""
    x = np.asarray(x, dtype=float)
    y_bottom = np.asarray(y_bottom, dtype=float)
    y_top = np.asarray(y_top, dtype=float)
    valid = ~(np.isnan(y_bottom) | np.isnan(y_top))
    x, y_bottom, y_top = x[valid], y_bottom[valid], y_top[valid]
    if len(x) == 0:
        return []
    w2 = w / 2
    polys = np.empty((len(x), 4, 2))
    polys[:, 0] = np.stack([x - w2, y_bottom], axis=1)
    polys[:, 1] = np.stack([x - w2, y_top], axis=1)
    polys[:, 2] = np.stack([x + w2, y_top], axis=1)
    polys[:, 3] = np.stack([x + w2, y_bottom], axis=1)
    return polys


def volume_up(close, open_=None) -> np.ndarray:
    """Per bar, True when its volume bar is an up (PROFIT) one: the close at
    or above the open; where the open is missing (no Open column, or a null
    open) the previous close stands in, and a bar with nothing to compare is
    up. One rule for the volume panel and its hover badge (code review
    2026-12-12 P2: the panel required an Open column and dropped bars with a
    null open)."""
    close = np.asarray(close, dtype=float).ravel()
    ref = np.full(close.shape, np.nan) if open_ is None else np.asarray(open_, dtype=float).ravel()
    prev = np.concatenate(([np.nan], close[:-1])) if len(close) else close
    ref = np.where(np.isfinite(ref), ref, prev)
    comparable = np.isfinite(close) & np.isfinite(ref)
    return ~comparable | (close >= ref)


def _compact(v: float) -> str:
    """1,849,000 -> '1.85M', 71,200 -> '71.2k' -- for the narrow end labels."""
    a = abs(v)
    if a >= 1e6:
        return f"{v / 1e6:.2f}M"
    if a >= 1e3:
        return f"{v / 1e3:.1f}k"
    return f"{v:,.2f}" if a < 100 else f"{v:,.0f}"
