"""paths.py — Single source of truth for runtime file locations.

Every state/cache/log file the app reads or writes is resolved here from this
module's own location rather than the current working directory, so the app
behaves identically no matter which folder it is launched from (roadmap 6-1d).

By default they all live at the repository root (one level above src/), as
they always have. Since 2026-12-17 (server migration prep) four environment
variables can move them out of the checkout, e.g. on the Mac mini server:

    NEXUS_DATA_DIR     the databases, settings / state JSON files, archive/,
                       reports/ and cd91.csv            (default: the repo root)
    NEXUS_CACHE_DIR    the rebuildable caches            (default: <data>/cache)
    NEXUS_LOG_DIR      app.log and its rotations         (default: <data>)
    NEXUS_HOLDOUT_DIR  holdout_ledger.jsonl              (default: <data>)

Each is read from the process environment first, then from the repo's `.env`
(only these four names are taken from the file here; main.py loads the rest).
`~` and environment variables are expanded; a relative value is taken from the
repo root. One of the four may name another (`${NEXUS_DATA_DIR}/ledger`): the
reference is the value in effect, the environment's before the file's. A
reference to a variable that is not set stops the start-up (`ValueError`) rather
than create a folder called `${NAME}`. `.env` itself always stays at the repo
root; `NEXUS_SKIP_ENV_FILE=1` (the tests set it) leaves the file unread here.
The folders are not created on import: `ensure_runtime_dirs()` does that at
start-up, private to the user (0700) outside Windows.
"""
import os
import re

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ENV_FILE = os.path.join(BASE_DIR, ".env")

_DIR_VARS = ("NEXUS_DATA_DIR", "NEXUS_CACHE_DIR", "NEXUS_LOG_DIR", "NEXUS_HOLDOUT_DIR")
# Folders and secret files are the user's alone outside Windows (0700 / 0600): on macOS a
# home folder can be listed by the machine's other accounts. Windows keeps its ACLs.
POSIX_PRIVATE = os.name != "nt"
PRIVATE_DIR_MODE = 0o700

_VAR_REF = re.compile(r"\$\{(\w+)\}|\$(\w+)")
_VAR_LEFT = re.compile(r"\$\{[^}]*\}|\$\w+")          # what expansion left: unset, or a form not supported


def _env_file_values() -> dict:
    """The NEXUS_*_DIR entries of the repo's .env as written ({} without the file or
    python-dotenv, or when NEXUS_SKIP_ENV_FILE is set). Not interpolated by dotenv:
    it would resolve `${NEXUS_DATA_DIR}` from the file even when the environment
    sets another one (code review/codex.md 2026-12-17 P0 2); `_dir_setting` does it."""
    # NEXUS_SKIP_ENV_FILE (anything but "" / "0"): tests/conftest.py and
    # tests/subprocess_isolation.py set it before the first `import paths`, so no test run
    # opens the real .env, its keys included (TESTING.md 4; codex.md 2026-12-17 P0 3).
    if os.environ.get("NEXUS_SKIP_ENV_FILE", "0").strip() not in ("", "0"):
        return {}
    if not os.path.isfile(ENV_FILE):
        return {}
    try:
        from dotenv import dotenv_values
    except ImportError:
        return {}
    try:
        values = dotenv_values(ENV_FILE, interpolate=False)
    except (OSError, UnicodeDecodeError):
        return {}
    return {k: v for k, v in values.items() if k in _DIR_VARS and v}


_ENV_FILE_VALUES = _env_file_values()


def _raw_setting(name: str) -> str:
    """`name` as set: the process environment first, then .env."""
    return (os.environ.get(name) or _ENV_FILE_VALUES.get(name) or "").strip()


def _expand(name: str, raw: str) -> str:
    """`raw` with `~`, `${VAR}` / `$VAR` (and %VAR% on Windows) resolved. One of the four
    folder variables resolves to the value in effect (environment, then .env), anything
    else to the process environment. A variable that is not set raises ValueError."""
    def own(match):
        ref = match.group(1) or match.group(2)
        return _raw_setting(ref) if ref in _DIR_VARS and ref != name and _raw_setting(ref) else match.group(0)

    for _ in _DIR_VARS:                       # a folder variable may name one that names another
        raw, before = _VAR_REF.sub(own, raw), raw
        if raw == before:
            break
    raw = os.path.expandvars(os.path.expanduser(raw))
    left = _VAR_LEFT.search(raw)
    if left:
        raise ValueError(f"{name}: the variable {left.group(0)} in {raw!r} is not set "
                         f"(environment or {ENV_FILE})")
    return raw


def _dir_setting(name: str, default: str) -> str:
    """Absolute folder from the environment variable `name` (then .env), else `default`."""
    raw = _raw_setting(name)
    if not raw:
        return default
    return os.path.normpath(os.path.join(BASE_DIR, _expand(name, raw)))     # an absolute raw ignores BASE_DIR


DATA_DIR = _dir_setting("NEXUS_DATA_DIR", BASE_DIR)
CACHE_DIR = _dir_setting("NEXUS_CACHE_DIR", os.path.join(DATA_DIR, "cache"))
LOG_DIR = _dir_setting("NEXUS_LOG_DIR", DATA_DIR)
HOLDOUT_DIR = _dir_setting("NEXUS_HOLDOUT_DIR", DATA_DIR)


def root_path(*parts: str) -> str:
    """Absolute path of a file/folder in the data folder (the repo root by default)."""
    return os.path.join(DATA_DIR, *parts)


def cache_path(*parts: str) -> str:
    """Absolute path of a file/folder in the cache folder."""
    return os.path.join(CACHE_DIR, *parts)


def runtime_roots() -> list:
    """The folders that hold runtime files, repo root first, each one once and none
    inside an earlier one (the cache folder under the data folder is no root of its own).
    The test isolation (tests/subprocess_isolation.py) moves every path under one of them
    to a temporary folder."""
    out = []
    for d in (BASE_DIR, DATA_DIR, CACHE_DIR, LOG_DIR, HOLDOUT_DIR):
        low = os.path.normcase(os.path.abspath(d))
        if not any(low == o or low.startswith(o + os.sep)
                   for o in (os.path.normcase(os.path.abspath(r)) for r in out)):
            out.append(d)
    return out


def ensure_runtime_dirs() -> None:
    """Create the data / cache / log / hold-out folders when missing (app and tool start-up).

    Outside Windows a folder made here is the user's alone (0700; code review/codex.md
    2026-12-17 P0 4): it holds portfolio.db and the KIS token. A folder that exists is
    left as it is -- its permissions are the user's choice -- and so are the parents
    os.makedirs has to make on the way. Windows is unchanged."""
    for d in (DATA_DIR, CACHE_DIR, LOG_DIR, HOLDOUT_DIR):
        if POSIX_PRIVATE:
            os.makedirs(d, mode=PRIVATE_DIR_MODE, exist_ok=True)
        else:
            os.makedirs(d, exist_ok=True)


APP_LOG_FILE = os.path.join(LOG_DIR, "app.log")
SERVER_LOG_FILE = os.path.join(LOG_DIR, "server.log")   # the web server (src/server, roadmap 4-1)

# Trade log (SQLite, source of truth)
DB_FILE = root_path("portfolio.db")

# Per-tab state / caches
CUSTOM_SETTINGS_FILE = root_path("custom_settings.json")
# The UI language and Trading History's 예수금 (app_settings.py; QSettings until 2026-12-17).
APP_SETTINGS_FILE = root_path("app_settings.json")
UNIVERSE_CACHE_FILE = root_path("universe_cache.json")
VKOSPI_CACHE_FILE = root_path("vkospi_cache.json")
KIS_TOKEN_CACHE_FILE = root_path("kis_token_cache.json")

# Automatic backups (AutoBackupThread) go to archive/auto_<timestamp>/
ARCHIVE_DIR = root_path("archive")

# Research data caches for the strategy layer (gitignored, rebuildable):
# per-ticker investor-flow history (data/flows.py) and the CD 91-day rate
# series (data/rates.py). An optional hand-made cd91.csv (Date,Rate in %) in
# the data folder is the offline source for the risk-free rate.
FLOWS_CACHE_DIR = cache_path("investor_flows")
CD91_CACHE_FILE = cache_path("cd91.json")
CD91_CSV_FILE = root_path("cd91.csv")
# Last downloaded JP 10Y JGB yield series (data/collectors/krx.py), served when the
# MOF download fails.
JP10Y_CACHE_FILE = cache_path("jp10y.json")
# KRX open/closed days from the KIS holiday API (data/krx_calendar.py).
KRX_CALENDAR_CACHE_FILE = cache_path("krx_calendar.json")
# Daily USD/KRW 매매기준율 (data/fx.py get_usd_krw_base_history; Total Assets).
USD_KRW_BASE_CACHE_FILE = cache_path("usd_krw_base.json")
# KIS dividend schedules per stock (data/dividend_schedule.py; the 입출금 장부's dividend memo).
KSD_DIVIDEND_CACHE_FILE = cache_path("ksd_dividends.json")
# The Nasdaq-100's constituents, last list received (data/listing.py get_nasdaq100).
NASDAQ100_CACHE_FILE = cache_path("nasdaq100.json")
# The US index rows' PER / PBR as last received (services/universe.py us_index_valuation).
US_INDEX_VALUATION_FILE = cache_path("us_index_valuation.json")
# The US Treasury par yield curve, this year and last (data/yield_curve.py; the
# Dashboard's curve chart, docs/ui.md 8.171), served when the request fails.
US_YIELD_CURVE_CACHE_FILE = cache_path("us_yield_curve.json")

# DART financial statements (src/data/dart/, docs/dart_db_plan_2026-11-26.md):
# the SQLite DB in the data folder (not a cache: it holds years of collected filings),
# and the raw API replies under cache/dart/. The collector's lock is cache/dart/sync.lock
# in dart.db's own folder (data/dart/lock.py lock_path_for), whatever NEXUS_CACHE_DIR is.
DART_DB_FILE = root_path("dart.db")
DART_CACHE_DIR = cache_path("dart")

# The local LLM's readings (src/llm/, docs/dart_llm_plan.md 4): their own SQLite DB in the data
# folder, apart from dart.db so an LLM run never contends for the collector's write lock.
LLM_DB_FILE = root_path("llm.db")

# The news titles collected every night (src/data/news/, docs/news_llm_plan.md 4.2): six months of
# them; KIS gives a few months back only, so data and not a cache.
NEWS_DB_FILE = root_path("news.db")

# One JSON line per Strategy-tab research run whose dates reach past the
# development window (trend_following.md 6-5 / 9-23 / 10-7): the record of
# when the hold-out was opened. Not a cache -- never delete it to "clean up".
HOLDOUT_LEDGER_FILE = os.path.join(HOLDOUT_DIR, "holdout_ledger.jsonl")

# The KIS (Korea Investment & Securities) key folder when KIS_KEY_PATH is not set
# (data/collectors/kis.py): the Windows PC's long-standing folder there, a
# per-user config folder elsewhere. The key files never live in the repo.
KIS_KEY_DIR_DEFAULT = (r"D:\Source Code\Trading MCP" if os.name == "nt"
                       else os.path.join(os.path.expanduser("~"), ".config", "nexus-trading", "kis"))
