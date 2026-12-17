"""i18n.py — UI language (Korean / English) for visible labels (docs/ui.md 8.20).

Every visible string that has a Korean form is written as `tr("한국어", "English")`
next to where it is used, so the two stay side by side and tests that assert the
Korean literal keep working under the default language.

The language is fixed for the life of the process: `main.py` calls
`load_language()` before it imports any `ui` module, so module-level constants
built with `tr()` (column lists, help texts) come out in the chosen language.
Switching languages at run time saves the choice, re-imports the ui/threads
modules and rebuilds the main window in place (`main.switch_language`, no
restart; docs/ui.md 8.20).

No Qt here (since 2026-12-17 the saved language is read from app_settings.json,
not QSettings: roadmap 4-1) and no imports from `ui`/`data`/`strategy`, so any layer
(including `strategy.trend_following.variant_info` and the web server) may use `tr()`.
"""
from __future__ import annotations

import logging

import app_settings

LANGUAGES = ("ko", "en")
DEFAULT_LANGUAGE = "ko"
LANGUAGE_NAMES = {"ko": "한국어", "en": "English"}

# In app_settings.json (QSettings until 2026-12-17, the same key; main.py's
# qsettings_migration.migrate() copies the old value in once). Not in
# custom_settings.json, which UniverseTab rewrites whole.
_SETTINGS_KEY = app_settings.KEY_LANGUAGE

_language = DEFAULT_LANGUAGE


def language() -> str:
    return _language


def set_language(lang: str) -> None:
    """Set the in-process language (unknown values fall back to the default)."""
    global _language
    _language = lang if lang in LANGUAGES else DEFAULT_LANGUAGE


def tr(ko: str, en: str) -> str:
    """The Korean or English form of one visible string."""
    return en if _language == "en" else ko


def _settings():
    """The settings store (app_settings: `get(key, default)` / `set_value(key, value)`)."""
    return app_settings


def saved_language() -> str:
    try:
        value = _settings().get(_SETTINGS_KEY, DEFAULT_LANGUAGE)
    except Exception:  # kept broad: any settings-backend failure means the default language
        logging.getLogger(__name__).debug("saved UI language unreadable, using the default", exc_info=True)
        return DEFAULT_LANGUAGE
    return value if value in LANGUAGES else DEFAULT_LANGUAGE


def load_language() -> str:
    """Apply the saved language to this process; returns it."""
    set_language(saved_language())
    return _language


def save_language(lang: str) -> None:
    if lang not in LANGUAGES:
        raise ValueError(f"unknown language: {lang!r}")
    _settings().set_value(_SETTINGS_KEY, lang)
