"""services/highlights.py — the Universe rows' status (Held / Target) and the Universe's
markets (`markets`, the page's toggles), for the web server.

The desktop keeps a ticker's status in custom_settings.json `highlights` ({ticker: "On" |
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
UNIVERSE_MARKETS = ("KOSPI", "KOSDAQ", "NASDAQ 100", "S&P500")     # services.universe.UNIVERSE_MARKET_SIZES' order
DEFAULT_MARKETS = ("KOSPI", "KOSDAQ")
LEGACY_MARKET_KEYS = {"NASDAQ 150": "NASDAQ 100"}                   # ui.universe_views.LEGACY_MARKET_KEYS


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
