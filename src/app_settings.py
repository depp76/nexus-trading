"""app_settings.py — the app's small settings, in a JSON file in the data folder
(`paths.APP_SETTINGS_FILE`, app_settings.json; roadmap 4-1 step 1, 2026-12-17).

What the desktop kept in QSettings (the Windows registry) and the web server will need
too: the UI language (`ui/language`) and Trading History's 예수금
(`trading_history/deposit`). The keys are the QSettings keys, unchanged. The server
cannot read another machine's registry and the desktop app is to be removed, so the
file is the one store since 2026-12-17; `qsettings_migration.migrate()` copies the old
values in once, on the desktop. The splitter sizes (`ui/splitter/*`) stay in QSettings:
window layout of one machine's desktop app, of no use to a browser.

Standard library and `paths` only -- no Qt, no `ui`, no `data` -- so `i18n` can read
the language before any `ui` import and the server can import it. That is also why it
does not go through `data.cache.save_json_cache` (i18n imports nothing from `data`) or
`ui.json_store` (a `ui` module, re-imported by the language switch); the write is the
same: a temporary file, then os.replace.

Not custom_settings.json: UniverseTab rewrites that file whole from its own copy.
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
# Set once the QSettings values have been copied in (qsettings_migration): its time.
KEY_MIGRATED = "_migrated/qsettings"

_lock = threading.RLock()      # read-modify-write within the process


class _Unreadable(Exception):
    """The file exists and is not a JSON object."""


def _read() -> dict:
    """The file's values; {} without the file. Raises _Unreadable for one that is there
    and cannot be read as a JSON object."""
    try:
        with open(paths.APP_SETTINGS_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise _Unreadable(str(e)) from e
    if not isinstance(raw, dict):
        raise _Unreadable(f"not a JSON object: {type(raw).__name__}")
    return raw


def load() -> dict:
    """Every stored value ({} without the file, or when it is unreadable: logged)."""
    with _lock:
        try:
            return _read()
        except _Unreadable:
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


def _read_for_update() -> dict:
    """The values to change. An unreadable file is put aside as
    app_settings.json.corrupt-<time> first -- never written over -- and {} is returned."""
    try:
        return _read()
    except _Unreadable:
        aside = f"{paths.APP_SETTINGS_FILE}.corrupt-{_dt.datetime.now():%Y%m%d_%H%M%S}"
        logger.warning("app_settings.json unreadable: kept as %s", os.path.basename(aside), exc_info=True)
        try:
            os.replace(paths.APP_SETTINGS_FILE, aside)
        except OSError:
            logger.warning("app_settings.json could not be put aside", exc_info=True)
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
        merged = dict(current)
        for key, value in values.items():
            if only_missing and key in current:
                continue
            merged[key] = value
        if merged == current and os.path.isfile(paths.APP_SETTINGS_FILE):
            return True
        return _write(merged)
