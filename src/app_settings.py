"""app_settings.py — the app's small settings, in a JSON file in the data folder
(`paths.APP_SETTINGS_FILE`, app_settings.json; roadmap 4-1 step 1, 2026-12-17).

The UI language (`ui/language`) and Trading History's 예수금 (`trading_history/deposit`),
which the desktop kept in QSettings (the Windows registry) until 2026-12-17; the keys are
the QSettings keys, unchanged. The desktop's `qsettings_migration` copied the old values
in once (KEY_MIGRATED records it) and went with the desktop on 2026-12-18.

Standard library and `paths` only -- no Qt, no `ui`, no `data` -- so `i18n` can read
the language without loading the data layer. That is also why it does not go through
`data.cache.save_json_cache`; the write is the same: a temporary file, then os.replace.

Not custom_settings.json: that file holds the Universe's own settings.
"""
import datetime as _dt
import json
import logging
import os
import threading

import paths

logger = logging.getLogger(__name__)

KEY_LANGUAGE = "ui/language"
KEY_DEPOSIT = "trading_history/deposit"
KEY_NEWS_COLLECT = "news/collect"       # the nightly news-title collection, true / false (server/news_state.py)
# Set once the desktop's QSettings values were copied in (qsettings_migration, gone): its time.
KEY_MIGRATED = "_migrated/qsettings"

_lock = threading.RLock()      # read-modify-write within the process


class _Unreadable(Exception):
    """The file exists and is not a JSON object (its content is corrupt)."""


class _Unavailable(Exception):
    """The file could not be opened or read just now (a permission error, a lock):
    nothing is known about its content, so it is neither put aside nor written over
    (code review/gemini.md 2026-12-19)."""


def _read() -> dict:
    """The file's values; {} without the file. Raises _Unreadable for one that is there
    and cannot be read as a JSON object, _Unavailable when it cannot be read at all."""
    try:
        with open(paths.APP_SETTINGS_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    except ValueError as e:              # JSONDecodeError and UnicodeDecodeError
        raise _Unreadable(str(e)) from e
    except OSError as e:
        raise _Unavailable(str(e)) from e
    if not isinstance(raw, dict):
        raise _Unreadable(f"not a JSON object: {type(raw).__name__}")
    return raw


def load() -> dict:
    """Every stored value ({} without the file, or when it is unreadable: logged)."""
    with _lock:
        try:
            return _read()
        except (_Unreadable, _Unavailable):
            logger.warning("app_settings.json unreadable, using defaults", exc_info=True)
            return {}


def get(key: str, default=None):
    return load().get(key, default)


def _write(values: dict) -> bool:
    path = paths.APP_SETTINGS_FILE
    tmp = path + ".tmp"
    try:
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(values, f, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(tmp, path)
        return True
    except OSError:
        logger.warning("app_settings.json could not be saved", exc_info=True)
        return False


def _read_for_update() -> dict | None:
    """The values to change, or None when nothing may be written now. A corrupt file is
    put aside as app_settings.json.corrupt-<time> first -- never written over -- and {}
    is returned; a file that cannot be read just now (OSError), or a corrupt one that
    could not be put aside, gives None, so its other keys are not lost."""
    try:
        return _read()
    except _Unavailable:
        logger.warning("app_settings.json could not be read: not saved", exc_info=True)
        return None
    except _Unreadable:
        aside = f"{paths.APP_SETTINGS_FILE}.corrupt-{_dt.datetime.now():%Y%m%d_%H%M%S}"
        logger.warning("app_settings.json unreadable: kept as %s", os.path.basename(aside), exc_info=True)
        try:
            os.replace(paths.APP_SETTINGS_FILE, aside)
        except OSError:
            logger.warning("app_settings.json could not be put aside: not saved", exc_info=True)
            return None
        return {}


def set_value(key: str, value) -> bool:
    """Store one value (JSON-serialisable); True when written. A value that is already
    the stored one writes nothing."""
    return update({key: value})


def update(values: dict, only_missing: bool = False) -> bool:
    """Store several values in one write; with `only_missing` a key the file already
    has keeps its value (the migration: a newer file value is never overwritten).
    True when the file holds them afterwards."""
    with _lock:
        current = _read_for_update()
        if current is None:
            return False
        merged = dict(current)
        for key, value in values.items():
            if only_missing and key in current:
                continue
            merged[key] = value
        if merged == current and os.path.isfile(paths.APP_SETTINGS_FILE):
            return True
        return _write(merged)
