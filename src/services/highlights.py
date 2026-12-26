"""services/highlights.py — the Universe rows' status (Held / Target) and the Universe's
markets (`markets`, the page's toggles), for the web server.

The desktop kept a ticker's status in custom_settings.json `highlights` ({ticker: "On" |
"Tg"}, docs/ui.md 1.7; "-" / absent = none) and cycles it from the identity cell's
button: - -> On (보유) -> Tg (관심) -> -. The web server reads and writes the same key of
the same file (its own copy, in the Mac mini's data folder), so the two keep one format.
Every other key of the file (added / deleted tickers, signals, the ATR period ...) is
kept as it is: the file is read again before each change and written whole through a
temporary file and os.replace.

Standard library and `paths` only (no Qt, no `ui`); one lock per process.
"""
import json
import logging
import os
import tempfile
import threading

import paths

logger = logging.getLogger(__name__)

STATES = ("-", "On", "Tg")          # the cycle, as UniverseTab.toggle_highlight
_lock = threading.Lock()


def _read() -> dict:
    """The whole file; {} without it. An unreadable file raises ValueError, so a change
    never overwrites what it could not read."""
    try:
        with open(paths.CUSTOM_SETTINGS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"custom_settings.json is not a JSON object: {type(data).__name__}")
    return data


def _clean(raw) -> dict:
    """{ticker: "On" | "Tg"} only."""
    if not isinstance(raw, dict):
        return {}
    return {str(t): s for t, s in raw.items() if s in ("On", "Tg")}


def load_highlights() -> dict:
    """{ticker: "On" | "Tg"}; {} without the file or when it cannot be read (logged)."""
    with _lock:
        try:
            return _clean(_read().get("highlights"))
        except (OSError, ValueError):
            logger.warning("custom_settings.json unreadable: no Universe status shown", exc_info=True)
            return {}


def _write(data: dict) -> None:
    path = os.path.abspath(paths.CUSTOM_SETTINGS_FILE)
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def next_state(current: str) -> str:
    """The button's next state: - -> On -> Tg -> -."""
    i = STATES.index(current) if current in STATES else 0
    return STATES[(i + 1) % len(STATES)]


def cycle_highlight(ticker: str) -> str:
    """Move `ticker` to its next state, save, and return the new state ("-" for none).
    Raises OSError / ValueError when the file cannot be read or written (nothing changed)."""
    with _lock:
        data = _read()
        highlights = data.get("highlights")
        highlights = dict(highlights) if isinstance(highlights, dict) else {}
        new = next_state(highlights.get(ticker, "-"))
        if new == "-":
            highlights.pop(ticker, None)
        else:
            highlights[ticker] = new
        data["highlights"] = highlights
        _write(data)
        logger.info("Universe status of %s -> %s", ticker, new)
        return new


# --- The Trading Universe's markets (custom_settings.json `markets`) ---------------
# The same key the desktop's market toggles save (UniverseTab.set_markets, docs/ui.md
# 2.1): a list of market keys in display order; absent or "ALL" means the default.
UNIVERSE_MARKETS = ("KOSPI", "KOSDAQ", "US")     # services.universe.UNIVERSE_MARKET_SIZES' order
DEFAULT_MARKETS = ("KOSPI", "KOSDAQ", "US")     # services.universe.DEFAULT_UNIVERSE_MARKETS; the US since 2026-12-26
# The two US markets became one on 2026-12-26 (docs/ui.md 8.242); a saved list is read as the new one.
LEGACY_MARKET_KEYS = {"NASDAQ 150": "US", "NASDAQ 100": "US", "S&P500": "US"}
US_INDICES = ("S&P500", "NASDAQ 100")     # what `us_index` may show of the US market; "" is all of it


def clean_markets(raw) -> list:
    """The known markets of `raw` in display order (legacy keys renamed); [] when none."""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    given = {LEGACY_MARKET_KEYS.get(m, m) for m in raw if isinstance(m, str)}
    return [m for m in UNIVERSE_MARKETS if m in given]


def load_markets() -> tuple:
    """The markets switched on; the default without the file, without the key or when
    the file cannot be read (logged)."""
    with _lock:
        try:
            picked = clean_markets(_read().get("markets"))
        except (OSError, ValueError):
            logger.warning("custom_settings.json unreadable: the default Universe markets", exc_info=True)
            picked = []
    return tuple(picked) or DEFAULT_MARKETS


def save_markets(markets) -> tuple:
    """Save the markets switched on (at least one known market, else ValueError) and
    return them in display order. Raises OSError / ValueError when the file cannot be
    read or written (nothing changed)."""
    picked = clean_markets(markets)
    if not picked:
        raise ValueError("no known market")
    with _lock:
        data = _read()
        data["markets"] = picked
        _write(data)
    logger.info("Universe markets -> %s", ", ".join(picked))
    return tuple(picked)


# --- The Universe's own tickers and preferences (custom_settings.json) --------------
# `added` [{market, ticker}] and `deleted` [ticker] as the desktop's 종목 추가 / 유니버스에서
# 제거 keep them (UniverseTab.add_ticker / delete_stock); `atr_period` (14 | 20, docs/ui.md
# 8.181) and `signals` {"on": ranges, "off": ranges} (the 전략 신호 panel's conditions,
# docs/ui.md 8.95) as UniverseTab saves them.
ATR_PERIODS = (14, 20)              # data.indicators.ATR_PERIODS
DEFAULT_ATR_PERIOD = 20
# ui.universe_views.RANGE_FIELDS' keys (services import nothing from ui) and its legacy renames.
RANGE_KEYS = ("cap", "tper", "fper", "tpbr", "fpbr", "beta", "atr", "range52w", "chg", "ma20div", "ma60div",
              "w1", "w2", "m1", "m3", "m6", "reversal")
LEGACY_RANGE_KEYS = {"ma50div": "ma60div", "d3": "w1", "d10": "w2", "d20": "m1", "d60": "m3", "d120": "m6"}


def _bound(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def clean_ranges(raw) -> dict:
    """{key: [lo | None, hi | None]} of the known keys with at least one bound
    (ui.universe_views.normalize's ranges)."""
    out = {}
    if not isinstance(raw, dict):
        return out
    for key, bounds in raw.items():
        new = LEGACY_RANGE_KEYS.get(key)
        if new is not None:
            if new in raw:
                continue
            key = new
        if key not in RANGE_KEYS or not isinstance(bounds, (list, tuple)):
            continue
        lo, hi = [_bound(b) for b in (list(bounds) + [None, None])[:2]]
        if lo is not None or hi is not None:
            out[key] = [lo, hi]
    return out


def _clean_signals(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    on = clean_ranges(raw.get("on"))
    off = {k: b for k, b in clean_ranges(raw.get("off")).items() if k not in on}
    return {"on": on, "off": off}


def _clean_period(raw) -> int:
    return next((p for p in ATR_PERIODS if not isinstance(raw, bool) and p == raw), DEFAULT_ATR_PERIOD)


def _clean_us_index(raw) -> str:
    return raw if isinstance(raw, str) and raw in US_INDICES else ""


def _prefs(data: dict) -> dict:
    return {"atr_period": _clean_period(data.get("atr_period", DEFAULT_ATR_PERIOD)),
            "signals": _clean_signals(data.get("signals")), "us_index": _clean_us_index(data.get("us_index"))}


def load_prefs() -> dict:
    """{"atr_period", "signals": {"on", "off"}, "us_index"}: the defaults when the file cannot be read (logged)."""
    with _lock:
        try:
            data = _read()
        except (OSError, ValueError):
            logger.warning("custom_settings.json unreadable: the default Universe preferences", exc_info=True)
            data = {}
    return _prefs(data)


def save_prefs(atr_period=None, signals=None, us_index=None) -> dict:
    """Save what is given (None leaves a key as it is) and return load_prefs()'s dict.
    ValueError for an unknown period or US index; OSError / ValueError when the file cannot be read
    or written (nothing changed)."""
    if atr_period is not None and atr_period not in ATR_PERIODS:
        raise ValueError(f"ATR period must be one of {ATR_PERIODS}")
    if us_index and us_index not in US_INDICES:
        raise ValueError(f"US index must be one of {US_INDICES} or empty")
    with _lock:
        data = _read()
        if atr_period is not None:
            data["atr_period"] = int(atr_period)
        if signals is not None:
            data["signals"] = _clean_signals(signals)
        if us_index is not None:
            data["us_index"] = us_index
        _write(data)
        return _prefs(data)


def load_added_deleted() -> tuple[list, set]:
    """([{market, ticker}] added, {ticker} deleted); empty when the file cannot be read (logged)."""
    with _lock:
        try:
            data = _read()
        except (OSError, ValueError):
            logger.warning("custom_settings.json unreadable: no added / deleted tickers", exc_info=True)
            return [], set()
    added = [{"market": LEGACY_MARKET_KEYS.get(str(x.get("market", "")), str(x.get("market", ""))), "ticker": str(x["ticker"])}
             for x in data.get("added") or [] if isinstance(x, dict) and x.get("ticker")]
    deleted = {str(t) for t in data.get("deleted") or [] if isinstance(t, str)}
    return added, deleted


def save_added(market: str, ticker: str) -> None:
    """종목 추가: `ticker` leaves `deleted` and joins `added` (UniverseTab._handle_single_stock_loaded)."""
    with _lock:
        data = _read()
        deleted = [t for t in data.get("deleted") or [] if t != ticker]
        added = [x for x in data.get("added") or [] if isinstance(x, dict)]
        if not any(x.get("ticker") == ticker for x in added):
            added.append({"market": market, "ticker": ticker})
        data["deleted"], data["added"] = deleted, added
        _write(data)
    logger.info("Universe: added %s (%s)", ticker, market)


def save_deleted(ticker: str) -> None:
    """유니버스에서 제거: `ticker` joins `deleted` and leaves `added` (UniverseTab.delete_stock)."""
    with _lock:
        data = _read()
        deleted = list(data.get("deleted") or [])
        if ticker not in deleted:
            deleted.append(ticker)
        data["deleted"] = deleted
        data["added"] = [x for x in data.get("added") or [] if isinstance(x, dict) and x.get("ticker") != ticker]
        _write(data)
    logger.info("Universe: removed %s", ticker)
