"""Puts src/ on sys.path once for every test module, so tests can import the
application packages (data, services, server, ...) regardless of the
directory pytest is launched from or how deep the test file is nested, and
isolates every test from the machine's runtime files, keys and network.
(The desktop app and its tests/desktop/ folder were removed on 2026-12-18,
desktop removal stage B; nothing here needs PyQt6 any more.)"""
import os
import sys

# paths.py does not open the machine's .env in a test run (TESTING.md 4; code review/codex.md
# 2026-12-17 P0 3): it would parse the whole file, keys included, to pick the NEXUS_*_DIR
# lines. Before the first app import below; child processes inherit it. With the file unread
# the runtime folders are the repo root's (or the process environment's NEXUS_*_DIR), which
# _isolated_runtime_files moves to the test's temporary folder as before.
os.environ["NEXUS_SKIP_ENV_FILE"] = "1"

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)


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


def _unpin_new_modules(before: set, runtime: str) -> None:
    """Point the path copies of the app modules first imported during a test back to the real
    place. They copied `paths` while it was redirected, monkeypatch does not know them, and
    the next tests' sweep looks for the real roots: every later test would share this test's
    folder (code review/gemini.md 2026-12-22 IMP-13)."""
    new = set(sys.modules) - before
    if new:
        for mod, name, value in _module_runtime_paths([runtime], str(RUNTIME_ROOTS[0])):
            if mod.__name__ in new:
                setattr(mod, name, value)


@pytest.fixture(autouse=True)
def _isolated_runtime_files(tmp_path, monkeypatch):
    """Every test gets its own copies of the runtime files a test could write.

    Most modules copy a path at import (`from paths import DB_FILE`), so setting
    `paths.X` later does not reach them: the names below are the copies the code
    actually reads. A test that needs a prepared DB still sets its own
    (TempDBMixin); this is the net under a test that forgot to."""
    modules_before = set(sys.modules)
    import paths
    import trade_db
    import services.backup as backup_service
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
    # The local LLM's settings (llm/client.py): a shell that sets them (the Mac mini) must not change a test.
    for key in ("NEXUS_LLM_URL", "NEXUS_LLM_MODEL", "NEXUS_LLM_CTX", "NEXUS_LLM_TIMEOUT_S", "NEXUS_LLM_THINK"):
        monkeypatch.delenv(key, raising=False)
    # The server's DART collection is off in a test unless the test turns it on: on by default
    # since 2026-12-18 (server/dart_state.py), so the test sets it off explicitly.
    monkeypatch.setenv("NEXUS_DART_SYNC", "0")
    # The same for the nightly news titles (server/news_state.py): the suite may run at 01:00-06:00.
    import server.news_state
    monkeypatch.setattr(server.news_state, "DEFAULT_ON", False)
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
    monkeypatch.setattr(history, "_ADJUSTED_FALLBACK", set())  # docs/ui.md 8.201
    from data import market as data_market
    monkeypatch.setattr(data_market, "_VKOSPI_FINAL", {})     # the day's final VKOSPI (fable 2026-12-13)
    monkeypatch.setattr(flows, "_SESSION_MEMO", {})
    monkeypatch.setattr(flows, "_RECENT_CHECKED", {})
    # ... and the Naver daily-bar feed is in use.
    from data.collectors import naver as naver_collector
    naver_collector._DAILY_BREAKER.reset()
    # ... and so are Yahoo's v7 quotes, with no failed crumb remembered (code review 2026-12-18).
    from data.collectors import yahoo as yahoo_collector
    yahoo_collector._QUOTE_BREAKER.reset()
    import data.cache as data_cache
    monkeypatch.setattr(data_cache, "_YF_CRUMB_FAILED_AT", None)
    monkeypatch.setitem(data_cache._KR3Y_CACHE, "failed_at", None)
    monkeypatch.setitem(data_cache._USD_KRW_CACHE, "source", None)   # a fetched rate (data.fx)
    # ... and no PER / EPS reply is kept from another test (docs/ui.md 8.149).
    monkeypatch.setattr(naver_collector, "_PER_CACHE", {})
    monkeypatch.setattr(trade_db, "_DB_FILE", str(tmp_path / "portfolio.db"))
    # The automatic backup (services.backup since 2026-12-17; threads.fetch_threads before).
    monkeypatch.setattr(backup_service, "DB_FILE", str(tmp_path / "portfolio.db"))
    monkeypatch.setattr(backup_service, "CUSTOM_SETTINGS_FILE", str(tmp_path / "custom_settings.json"))
    monkeypatch.setattr(backup_service, "ARCHIVE_DIR", str(tmp_path / "archive"))
    monkeypatch.setattr(backup_service, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(paths, "HOLDOUT_LEDGER_FILE", str(tmp_path / "holdout_ledger.jsonl"))
    # Same for the Universe cache (2026-11-18: a Universe test's table render saved its one
    # fixture row over the real universe_cache.json).
    monkeypatch.setattr(paths, "UNIVERSE_CACHE_FILE", str(tmp_path / "universe_cache.json"))
    monkeypatch.setattr(paths, "US_INDEX_VALUATION_FILE", str(tmp_path / "us_index_valuation.json"))
    # DART (2026-11-26): no test reaches the real dart.db or OpenDART. No key -> run_sync
    # records "no_key" in the temporary DB and calls nothing.
    import data.dart.sync as dart_sync
    monkeypatch.setattr(paths, "DART_DB_FILE", str(tmp_path / "dart.db"))
    monkeypatch.setattr(paths, "DART_CACHE_DIR", str(tmp_path / "dart_cache"))
    monkeypatch.setattr(paths, "LLM_DB_FILE", str(tmp_path / "llm.db"))
    monkeypatch.setattr(paths, "NEWS_DB_FILE", str(tmp_path / "news.db"))
    monkeypatch.setattr(dart_sync, "api_key_from_env", lambda: None)
    import data.dart.client as dart_client
    monkeypatch.setattr(dart_client, "api_key_from_env", lambda: None)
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
    yield
    _unpin_new_modules(modules_before, str(tmp_path / "runtime"))


# ---- no network (TESTING.md 4) ------------------------------------------------------------
# Every host name lookup outside the machine fails the test (code review/codex.md 2026-12-18 P0:
# eighteen tests reached Naver, Yahoo and GitHub and still passed when the lookup was refused, so
# nothing noticed). The lookup raises, as an offline machine's would, and the test fails at its
# teardown naming the hosts, whatever the code under test did with the error.
import socket as _socket  # noqa: E402

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LOCAL_HOSTS = {None, "", "localhost", "127.0.0.1", "::1", "0.0.0.0", "testserver", "test"}
_real_getaddrinfo = _socket.getaddrinfo


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    asked: list[str] = []

    def refuse(host, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        if name in _LOCAL_HOSTS:
            return _real_getaddrinfo(host, *args, **kwargs)
        import traceback
        here = [f for f in traceback.extract_stack()[:-1] if "site-packages" not in f.filename
                and os.sep + "tests" + os.sep not in f.filename]
        where = " <- ".join(f"{os.path.relpath(f.filename, _SRC_DIR)}:{f.lineno}" for f in reversed(here[-3:]))
        asked.append(f"{name} from {where or '?'}")
        raise _socket.gaierror(_socket.EAI_NONAME, f"network blocked in tests: {name}")
    monkeypatch.setattr(_socket, "getaddrinfo", refuse)
    # yfinance sends through curl_cffi, which looks the name up in C, past the socket module.
    try:
        from curl_cffi.requests import Session as _CurlSession
        from curl_cffi.requests.exceptions import ConnectionError as _CurlConnectionError
    except ImportError:
        _CurlSession = None
    if _CurlSession is not None:
        def curl_refuse(self, method, url, *args, **kwargs):
            from urllib.parse import urlsplit
            try:
                refuse(urlsplit(str(url)).hostname)
            except _socket.gaierror as e:
                raise _CurlConnectionError(str(e)) from e
            return _real_curl_request(self, method, url, *args, **kwargs)
        _real_curl_request = _CurlSession.request
        monkeypatch.setattr(_CurlSession, "request", curl_refuse)
    yield asked
    if asked:
        pytest.fail(f"the test tried the network: {sorted(set(asked))} (TESTING.md 4: patch the source)",
                    pytrace=False)
