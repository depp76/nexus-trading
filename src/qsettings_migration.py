"""qsettings_migration.py — the one-time copy of the desktop's QSettings values into
app_settings.json (roadmap 4-1 step 1, 2026-12-17).

Desktop only: `main.py` calls `migrate()` before `i18n.load_language()`, and
`TradingHistoryTab` calls it before it reads 예수금 (a tab built without main.py, as in
the tests). The web server never calls it -- it has no QSettings to read -- and this is
the only module outside `ui/` that imports Qt for settings; PyQt6 is imported inside
the function, so importing the module loads no Qt.

Copied: `ui/language` and `trading_history/deposit` -- everything still read from
QSettings but the splitter sizes, which stay there (app_settings.py). 예수금 is looked
for in the scope the app shipped with before roadmap 6-2f ("MyCompany" /
"PortfolioManager") when the current scope has none, as TradingHistoryTab used to.
The other money keys (principal, withdrawal, cma, cma_principal) have not been read
since 2026-12-04 (docs/ui.md 8.66) and are not copied.

QSettings is left as it is, never written or cleared. The copy is recorded in the file
(`app_settings.KEY_MIGRATED`), so it runs once: later the file is the only store, and a
value changed there is never replaced by the old QSettings one. A key the file already
has is kept even on that one run.
"""
import datetime as _dt
import logging

import app_settings

logger = logging.getLogger(__name__)

SCOPE = ("PortfolioManagement", "PortfolioManagement")
LEGACY_SCOPE = ("MyCompany", "PortfolioManager")
_LANGUAGES = ("ko", "en")       # i18n.LANGUAGES; not imported, i18n calls nothing here


def _collect(settings, legacy) -> dict:
    """The values to copy, from QSettings-like objects (`value(key, default)`)."""
    out = {}
    lang = settings.value(app_settings.KEY_LANGUAGE, "")
    if lang in _LANGUAGES:
        out[app_settings.KEY_LANGUAGE] = lang
    deposit = settings.value(app_settings.KEY_DEPOSIT, "") or legacy.value(app_settings.KEY_DEPOSIT, "")
    if deposit and str(deposit) != "-":
        out[app_settings.KEY_DEPOSIT] = str(deposit)
    return out


def migrate(settings=None, legacy=None) -> bool:
    """Copy the QSettings values into app_settings.json unless that was done before.
    True when this call did it. Never raises: a failure is logged and the next start
    tries again (nothing is recorded)."""
    try:
        if app_settings.get(app_settings.KEY_MIGRATED):
            return False
        if settings is None or legacy is None:
            from PyQt6.QtCore import QSettings
            settings = settings if settings is not None else QSettings(*SCOPE)
            legacy = legacy if legacy is not None else QSettings(*LEGACY_SCOPE)
        values = _collect(settings, legacy)
        values[app_settings.KEY_MIGRATED] = _dt.datetime.now().isoformat(timespec="seconds")
        if not app_settings.update(values, only_missing=True):
            return False
        logger.info("Copied the QSettings values into app_settings.json: %s",
                    ", ".join(sorted(k for k in values if k != app_settings.KEY_MIGRATED)) or "none stored")
        return True
    except Exception:
        # boundary: start-up must go on with the defaults whatever the settings backend does.
        logger.warning("The QSettings values could not be copied into app_settings.json", exc_info=True)
        return False
