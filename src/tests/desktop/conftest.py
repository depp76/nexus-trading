"""The desktop app's test set-up (PyQt6 windows, QSettings, the tabs' worker threads).

Its tests live in this folder (desktop removal stage A, 2026-12-18); tests/conftest.py
leaves the folder out on a machine without PyQt6 and keeps the isolation every test
needs (runtime files, keys, network). Stage B deletes the folder with the desktop app."""
import os
import tempfile

import pytest

# No test reads or writes the machine's QSettings (the Windows registry: the user's
# principal / deposit / withdrawal, UI language, splitter sizes). QSettings(org, app)
# always goes to the registry whatever QSettings.setDefaultFormat says, so the class
# itself is replaced before any app module imports it: QSettings(org, app) becomes
# an INI file -- a fresh one per test (_desktop_isolation) -- while a test's own
# QSettings(path, IniFormat) is left alone.
# The INI path is the installed class's `ini` (set per test by _desktop_isolation), and the class
# is installed once even if this file runs twice (tests/conftest.py imports it, pytest loads it).
import PyQt6.QtCore as _QtCore  # noqa: E402

if not getattr(_QtCore.QSettings, "_nexus_isolated", False):
    _RealQSettings = _QtCore.QSettings

    class _IsolatedQSettings(_RealQSettings):
        _nexus_isolated = True
        ini = os.path.join(tempfile.mkdtemp(prefix="nexus_test_settings_"), "session.ini")

        def __init__(self, *args, **kwargs):
            if len(args) >= 2 and isinstance(args[1], _RealQSettings.Format):
                super().__init__(*args, **kwargs)                # an explicit file and format
            else:
                super().__init__(type(self).ini, _RealQSettings.Format.IniFormat)

    _QtCore.QSettings = _IsolatedQSettings

# Charts get the app's font family like main.py does at startup, so the Korean
# empty-state text does not warn about glyphs missing from matplotlib's DejaVu.
from ui.common import apply_matplotlib_font  # noqa: E402

apply_matplotlib_font()

# A desktop module that keeps a runtime path of its own (the Strategy tab's reports folder),
# imported here so tests/conftest.py's sweep of the loaded modules redirects it.
import ui.trend_following_tab  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _desktop_isolation(tmp_path, monkeypatch):
    """The desktop's share of tests/conftest.py _isolated_runtime_files (which runs too)."""
    monkeypatch.setattr(_QtCore.QSettings, "ini", str(tmp_path / "qsettings.ini"))
    import ui.universe_tab as universe_tab
    monkeypatch.setattr(universe_tab, "CUSTOM_SETTINGS_FILE", str(tmp_path / "custom_settings.json"))
    # The cash check after a KIS 조회 (docs/ui.md 8.43; Total Asset's since 8.66) runs a
    # KisCashThread; a test never starts it (it would outlive the tab). The
    # flow is tested by calling _on_cash_checked with a made-up result.
    import ui.assets_tab as assets_tab
    monkeypatch.setattr(assets_tab.KisCashThread, "start", lambda self: None)
    # A Universe refresh or market toggle also fetches the switched-off index
    # markets' members (docs/ui.md 8.131); tests feed _on_index_members instead.
    monkeypatch.setattr(universe_tab.IndexMembersThread, "start", lambda self: None)
    # Total Assets loads its inputs (every traded ticker's closes) on the first
    # show; tests feed show_result instead (docs/ui.md 8.44).
    monkeypatch.setattr(assets_tab.AssetTrendThread, "start", lambda self: None)


# Close and delete the top-level widgets a test module leaves open (2026-11-20). Many UI tests
# show() a table or dialog and never close it; ~280 windows had piled up by the end of the
# suite, and the offscreen platform then crashed (access violation in QPainter.drawText while
# painting one of them during a later test's processEvents). Module scope keeps widgets a
# module shares between its tests alive until that module is done.
@pytest.fixture(autouse=True, scope="module")
def _close_leftover_windows():
    yield
    from PyQt6.QtCore import QCoreApplication, QEvent
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        return
    for w in QApplication.topLevelWidgets():
        try:
            w.close()
            w.deleteLater()
        except RuntimeError:        # already deleted on the C++ side
            pass
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
