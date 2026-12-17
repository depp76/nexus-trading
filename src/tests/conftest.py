"""Puts src/ on sys.path once for every test module, so tests can import the
application packages (data, ui, threads, ...) regardless of the
directory pytest is launched from or how deep the test file is nested."""
import os
import sys
import tempfile

# Qt draws nowhere: without this a local run (or the pre-commit hook) opens real
# windows on the desktop and the layout tests depend on the display. Before any
# PyQt import; an explicit QT_QPA_PLATFORM in the environment still wins.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# paths.py does not open the machine's .env in a test run (TESTING.md 4; code review/codex.md
# 2026-12-17 P0 3): it would parse the whole file, keys included, to pick the NEXUS_*_DIR
# lines. Before the first app import below; child processes inherit it. With the file unread
# the runtime folders are the repo root's (or the process environment's NEXUS_*_DIR), which
# _isolated_runtime_files moves to the test's temporary folder as before.
os.environ["NEXUS_SKIP_ENV_FILE"] = "1"

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

# No test reads or writes the machine's QSettings (the Windows registry: the user's
# principal / deposit / withdrawal, UI language, splitter sizes). QSettings(org, app)
# always goes to the registry whatever QSettings.setDefaultFormat says, so the class
# itself is replaced before any app module imports it: QSettings(org, app) becomes
# an INI file -- a fresh one per test (_isolated_runtime_files) -- while a test's own
# QSettings(path, IniFormat) is left alone.
import PyQt6.QtCore as _QtCore  # noqa: E402

_RealQSettings = _QtCore.QSettings
_settings_ini = os.path.join(tempfile.mkdtemp(prefix="nexus_test_settings_"), "session.ini")


class _IsolatedQSettings(_RealQSettings):
    def __init__(self, *args, **kwargs):
        if len(args) >= 2 and isinstance(args[1], _RealQSettings.Format):
            super().__init__(*args, **kwargs)                # an explicit file and format
        else:
            super().__init__(_settings_ini, _RealQSettings.Format.IniFormat)


_QtCore.QSettings = _IsolatedQSettings

# Charts get the app's font family like main.py does at startup, so the Korean
# empty-state text does not warn about glyphs missing from matplotlib's DejaVu.
from ui.common import apply_matplotlib_font  # noqa: E402

apply_matplotlib_font()


def pytest_configure(config):
    # `ui`: the test builds Qt widgets (tabs, dialogs, tables, Qt chart canvases) on the
    # offscreen platform. `pytest -m "not ui"` runs the rest -- the server's deployment
    # check (TESTING.md 1); the full suite, ui tests included, stays the verification standard.
    config.addinivalue_line("markers", "ui: builds Qt widgets (deselect with -m \"not ui\"; TESTING.md 1)")


# No test may write the real hold-out ledger (paths.HOLDOUT_LEDGER_FILE, trend_following.md
# 10-7): a test that runs TrendFollowingResearchThread with an end date past DEV_END would
# record a false "hold-out opened" line. Every test gets its own temporary file.
import pytest  # noqa: E402

# The app modules that keep a runtime path of their own, imported here so the sweep in
# _isolated_runtime_files sees them even before a test imports them.
import data.collectors.kis  # noqa: E402,F401
import data.collectors.krx  # noqa: E402,F401
import data.flows  # noqa: E402,F401
import data.krx_calendar  # noqa: E402,F401
import data.rates  # noqa: E402,F401
import strategy.trend_following.snapshot  # noqa: E402,F401
import ui.trend_following_tab  # noqa: E402,F401


# The runtime folders before any test moves them: the repo root, plus NEXUS_DATA_DIR /
# NEXUS_CACHE_DIR / NEXUS_LOG_DIR / NEXUS_HOLDOUT_DIR when the machine's environment puts
# them elsewhere (2026-12-17; the .env's are not read in a test run, see NEXUS_SKIP_ENV_FILE
# above, so the server's ~/nexus/data is never even named). Everything under them is redirected.
import paths as _paths  # noqa: E402
from tests.subprocess_isolation import original_roots as _original_roots, relocate as _relocate  # noqa: E402

RUNTIME_ROOTS = _original_roots(_paths)


def _module_runtime_paths(roots, root: str):
    """(module, name, path under `root`) for every upper-case str / Path constant of a
    loaded app module (under src/, tests excepted) that points into one of `roots`
    (a folder or a list of them: the repo root and the NEXUS_*_DIR folders) outside
    src/ -- a runtime file or folder."""
    from pathlib import PurePath
    roots = [roots] if isinstance(roots, (str, PurePath)) else list(roots)
    src_l = os.path.normcase(_SRC_DIR)
    out = []
    for mod_name, mod in list(sys.modules.items()):
        f = os.path.normcase(os.path.abspath(getattr(mod, "__file__", None) or ""))
        if not f.startswith(src_l + os.sep) or mod_name == "tests" or mod_name.startswith(("tests.", "conftest")):
            continue
        for name, value in list(vars(mod).items()):
            if not name.lstrip("_").isupper() or not isinstance(value, (str, PurePath)):
                continue
            text = str(value)
            if "\n" in text or not os.path.isabs(text):     # URLs and relative names are no runtime paths
                continue
            low = os.path.normcase(os.path.abspath(text))
            if low == src_l or low.startswith(src_l + os.sep) or low == os.path.normcase(str(roots[0])):
                continue                                       # source files, and the repo root itself
            new = _relocate(text, [str(r) for r in roots], root)
            if new is not None and os.path.normcase(new) != low:
                out.append((mod, name, type(value)(new) if isinstance(value, PurePath) else new))
    return out


@pytest.fixture(autouse=True)
def _isolated_runtime_files(tmp_path, monkeypatch):
    """Every test gets its own copies of the runtime files a test could write.

    Most modules copy a path at import (`from paths import DB_FILE`), so setting
    `paths.X` later does not reach them: the names below are the copies the code
    actually reads. A test that needs a prepared DB still sets its own
    (TempDBMixin); this is the net under a test that forgot to."""
    import paths
    import trade_db
    import services.backup as backup_service
    import ui.universe_tab as universe_tab
    from tests.subprocess_isolation import SECRET_ENV, redirected_paths
    # Every paths.* runtime path, for the code that reads it at call time -- .env included,
    # so data.dart.client.api_key_from_env cannot load the real keys into os.environ
    # (reviews/gemini.md 2026-12-01 P0) -- and no secret variable, the KIS key folder empty.
    for name, value in redirected_paths(paths, str(tmp_path / "runtime")).items():
        monkeypatch.setattr(paths, name, value)
    # ... and the module copies of them (`from paths import X`, or a path built from one at
    # import, str or Path): KIS token, VKOSPI / JP10Y / CD91 / KRX calendar caches, flows,
    # snapshots, reports (PR #106 review). Every loaded app module is swept, not a fixed list.
    for mod, name, value in _module_runtime_paths(RUNTIME_ROOTS, str(tmp_path / "runtime")):
        monkeypatch.setattr(mod, name, value)
    for key in SECRET_ENV:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("KIS_KEY_PATH", str(tmp_path / "kis_keys"))
    import data.collectors.kis as kis
    monkeypatch.setattr(kis, "_KIS_KEYS_CACHE", {})
    # No KIS pacing in tests (docs/ui.md 8.101); test_kis_rate turns it on.
    monkeypatch.setattr(kis, "_KIS_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(kis, "_KIS_RATE_RETRY_WAITS", (0.0, 0.0))
    # Every test starts with the quote providers in use (docs/ui.md 8.102).
    from data import quotes
    quotes.reset()
    # Process-wide memos of the data layer start empty (code review 2026-12-12 P2):
    # the history negative cache and the investor-flow session / recent-check memos.
    import data.history as history
    import data.flows as flows
    monkeypatch.setattr(history, "_EMPTY_AT", {})
    monkeypatch.setattr(history, "_KRX_FALLBACK", set())      # docs/ui.md 8.156
    from data import market as data_market
    monkeypatch.setattr(data_market, "_VKOSPI_FINAL", {})     # the day's final VKOSPI (fable 2026-12-13)
    monkeypatch.setattr(flows, "_SESSION_MEMO", {})
    monkeypatch.setattr(flows, "_RECENT_CHECKED", {})
    # ... and the Naver daily-bar feed is in use.
    from data.collectors import naver as naver_collector
    naver_collector._DAILY_BREAKER.reset()
    # ... and no PER / EPS reply is kept from another test (docs/ui.md 8.149).
    monkeypatch.setattr(naver_collector, "_PER_CACHE", {})
    monkeypatch.setitem(globals(), "_settings_ini", str(tmp_path / "qsettings.ini"))
    monkeypatch.setattr(trade_db, "_DB_FILE", str(tmp_path / "portfolio.db"))
    monkeypatch.setattr(trade_db, "_ASSET_JSON", str(tmp_path / "trading_record.json"))
    monkeypatch.setattr(universe_tab, "CUSTOM_SETTINGS_FILE", str(tmp_path / "custom_settings.json"))
    # The automatic backup (services.backup since 2026-12-17; threads.fetch_threads before).
    monkeypatch.setattr(backup_service, "DB_FILE", str(tmp_path / "portfolio.db"))
    monkeypatch.setattr(backup_service, "CUSTOM_SETTINGS_FILE", str(tmp_path / "custom_settings.json"))
    monkeypatch.setattr(backup_service, "ARCHIVE_DIR", str(tmp_path / "archive"))
    monkeypatch.setattr(backup_service, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(paths, "HOLDOUT_LEDGER_FILE", str(tmp_path / "holdout_ledger.jsonl"))
    # Same for the Universe cache (2026-11-18: a Universe test's table render saved its one
    # fixture row over the real universe_cache.json).
    monkeypatch.setattr(paths, "UNIVERSE_CACHE_FILE", str(tmp_path / "universe_cache.json"))
    # DART (2026-11-26): a MainWindow left running in a test arms the app's DART auto
    # collection; it must never reach the real dart.db or OpenDART. No key -> run_sync
    # records "no_key" in the temporary DB and calls nothing.
    import data.dart.sync as dart_sync
    monkeypatch.setattr(paths, "DART_DB_FILE", str(tmp_path / "dart.db"))
    monkeypatch.setattr(paths, "DART_CACHE_DIR", str(tmp_path / "dart_cache"))
    monkeypatch.setattr(dart_sync, "api_key_from_env", lambda: None)
    import data.dart.client as dart_client
    monkeypatch.setattr(dart_client, "api_key_from_env", lambda: None)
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
    import ui.assets_tab as assets_tab
    monkeypatch.setattr(assets_tab.AssetTrendThread, "start", lambda self: None)
    # The market strip's breadth / flows / HY OAS (docs/ui.md 8.108) never reach
    # Naver or FRED from a test; tests of market_pulse patch _get / the session.
    from data import market_pulse
    monkeypatch.setattr(market_pulse, "fetch_market_pulse", lambda market, today=None: None)
    monkeypatch.setattr(market_pulse, "fetch_futures_flows", lambda today=None: None)
    monkeypatch.setattr(market_pulse, "get_hy_oas", lambda today=None, now=None: None)
    # Nor the US Treasury (docs/ui.md 8.171); tests of data.yield_curve patch its _ask.
    monkeypatch.setattr(market_pulse, "get_yield_curve", lambda today=None, now=None: None)
    market_pulse.reset()
    from data import yield_curve
    yield_curve.reset()
    # No DNS lookup from a test: the web server's network check (services.network) sees a
    # network that is there; tests of it pass their own resolver.
    from services import network
    monkeypatch.setattr(network, "_resolve", lambda host, port: [("fake",)])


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
