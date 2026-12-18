"""Isolation for the tests that run the app in a child process (`import main`, `import server`).

conftest.py does not reach a child process, and `import main` runs
`load_dotenv(paths.ENV_FILE)`, so a child left alone reads the real `.env`
keys, the registry settings and the runtime files at the repo root
(reviews/gemini.md 2026-12-01 P0/P1). The parent starts the child with
`child_env(tmp)`; the child script calls `isolate(tmp)` before importing any
app module and prints `isolation_flag(tmp)` for the parent to assert.
"""
import os

# Environment variables the app reads secrets or account settings from.
SECRET_ENV = ("DART_API_KEY", "GOOGLE_API_KEY", "GEMINI_MODEL", "KRX_AUTH_KEY", "ECOS_API_KEY",
              "KIS_KEY_PATH", "KIS_CMA_PRDT_CD", "NEXUS_WEB_PASSWORD", "NEXUS_WEB_SECRET")


_ORIGINAL_ROOTS: list = []


def original_roots(paths_module) -> list:
    """The runtime folders (`paths.runtime_roots()`: the repo root plus any NEXUS_*_DIR
    folder outside it) as they were the first time this was asked -- before conftest or
    `isolate` moved them -- so a check made after the move still knows the real ones."""
    if not _ORIGINAL_ROOTS:
        _ORIGINAL_ROOTS.extend(os.path.abspath(r) for r in paths_module.runtime_roots())
    return list(_ORIGINAL_ROOTS)


def relocate(path: str, roots, root: str):
    """`path` moved under `root` when it is one of `roots` or lies inside one, else None.

    A path in the repo (roots[0]) keeps its place relative to the repo root, as it always
    has; one in an outside folder (NEXUS_DATA_DIR=~/nexus/data, ...) goes under
    `root/_ext<i>/`, i the outermost such folder's index, so a folder nested in another
    keeps its relative place too."""
    full = os.path.abspath(path)
    low = os.path.normcase(full)
    roots = [os.path.abspath(r) for r in ([roots] if isinstance(roots, str) else roots)]
    order = [0] + sorted(range(1, len(roots)), key=lambda i: len(roots[i]))
    for i in order:
        base = os.path.normcase(roots[i])
        if low == base or low.startswith(base + os.sep):
            rel = os.path.relpath(full, roots[i])
            dest = root if i == 0 else os.path.join(root, f"_ext{i}")
            return os.path.normpath(os.path.join(dest, rel))
    return None


def redirected_paths(paths_module, root: str) -> dict:
    """name -> new path for every runtime path `paths` puts in the repo or a NEXUS_*_DIR
    folder (BASE_DIR itself excepted), moved to the same relative place under `root`."""
    roots = original_roots(paths_module)
    out = {}
    for name, value in vars(paths_module).items():
        if not name.isupper() or name == "BASE_DIR" or not isinstance(value, str):
            continue
        new = relocate(value, roots, root)
        if new is not None and os.path.normcase(new) != os.path.normcase(os.path.abspath(value)):
            out[name] = new
    return out


def child_env(tmp: str) -> dict:
    """The environment for the child: the parent's without the secrets, the KIS
    key folder pointing at an empty temporary folder, Qt offscreen, and paths.py
    told not to open the real .env (NEXUS_SKIP_ENV_FILE)."""
    env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV}
    env.update(QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8",
               KIS_KEY_PATH=os.path.join(tmp, "kis_keys"), NEXUS_SKIP_ENV_FILE="1")
    return env


def _swap_qsettings(ini: str) -> None:
    """QSettings(org, app) -> `ini`; an explicit file is left alone. Only where PyQt6 is
    installed: the server's child processes run without it (desktop removal stage A)."""
    try:
        import PyQt6.QtCore as QtCore
    except ImportError:
        return
    real = QtCore.QSettings

    class _TempSettings(real):
        def __init__(self, *args, **kwargs):
            if len(args) >= 2 and isinstance(args[1], real.Format):
                super().__init__(*args, **kwargs)
            else:
                super().__init__(ini, real.Format.IniFormat)

    QtCore.QSettings = _TempSettings


def isolate(tmp: str) -> str:
    """In the child, before any app import: QSettings(org, app) becomes
    `<tmp>/settings.ini` (with PyQt6 installed), every `paths.*` runtime path (`.env`,
    app.log, the DBs, caches, reports, ledger) moves under `<tmp>/runtime`, and the
    secret variables are dropped. Returns the INI path."""
    ini = os.path.join(tmp, "settings.ini")
    _swap_qsettings(ini)                      # before any app module imports it
    for key in SECRET_ENV:
        os.environ.pop(key, None)
    os.environ["KIS_KEY_PATH"] = os.path.join(tmp, "kis_keys")
    os.environ["NEXUS_SKIP_ENV_FILE"] = "1"   # the first `import paths` does not open the real .env
    import paths
    root = os.path.join(tmp, "runtime")
    for name, value in redirected_paths(paths, root).items():
        setattr(paths, name, value)
    paths.root_path = lambda *parts: os.path.join(paths.DATA_DIR, *parts)
    paths.cache_path = lambda *parts: os.path.join(paths.CACHE_DIR, *parts)
    import trade_db                           # copies paths at import; set in case it was imported already
    trade_db._DB_FILE = paths.DB_FILE
    trade_db._ASSET_JSON = paths.TRADING_RECORD_FILE
    return ini


def isolation_flag(tmp: str) -> str:
    """"ISOLATED True" when, after `import main`, settings, every runtime path
    the code reads and the environment are the child's own."""
    import paths
    import trade_db
    tmp_abs = os.path.abspath(tmp).lower()

    def inside(p):
        return os.path.abspath(p).lower().startswith(tmp_abs + os.sep)

    try:
        from PyQt6.QtCore import QSettings
        settings_ok = inside(QSettings("PortfolioManagement", "PortfolioManagement").fileName())
    except ImportError:                      # no Qt, no QSettings to reach
        settings_ok = True
    checks = [settings_ok,
              not redirected_paths(paths, tmp),            # no runtime path left under the repo
              inside(paths.ENV_FILE), inside(paths.DART_DB_FILE), inside(paths.HOLDOUT_LEDGER_FILE),
              inside(trade_db._DB_FILE), inside(os.environ.get("KIS_KEY_PATH", "")),
              not any(os.environ.get(k) for k in SECRET_ENV if k != "KIS_KEY_PATH")]
    return f"ISOLATED {all(checks)}"
