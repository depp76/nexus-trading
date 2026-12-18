"""i18n.py — UI language (Korean / English) for visible labels (docs/ui.md 8.20).

Every visible string that has a Korean form is written as `tr("한국어", "English")`
next to where it is used, so the two stay side by side and tests that assert the
Korean literal keep working under the default language.

The language is the process's: Korean unless something calls `set_language`. The
web server runs in Korean for now (English is to come); the desktop app that saved
the choice and switched it at run time was deleted on 2026-12-18, and with it the
saved-language functions (`load_language`, `save_language`). The stored key
`app_settings.KEY_LANGUAGE` is still in app_settings.json files written before.

Persisted values are never translated (user decision 2026-12-18: "저장은 한 언어
또는 코드값으로, 번역은 표시할 때만"): code that stores a text stores one fixed form
and translates it with `tr()` where it is shown (e.g. `portfolio.cash_flow_calc.memo_display`).

No Qt here and no imports from `ui`/`data`/`strategy`, so any layer (including
`strategy.trend_following.variant_info` and the web server) may use `tr()`.
"""
from __future__ import annotations

LANGUAGES = ("ko", "en")
DEFAULT_LANGUAGE = "ko"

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
