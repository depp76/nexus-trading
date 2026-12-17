"""tests/test_paths_env.py — runtime folders from NEXUS_DATA_DIR / NEXUS_CACHE_DIR /
NEXUS_LOG_DIR / NEXUS_HOLDOUT_DIR (paths.py, server migration prep 2026-12-17).

Each test loads paths.py afresh as a separate module (the app's `paths` stays as
conftest left it) with the environment and the .env reader under its control."""
import importlib.util
import os

import pytest

import paths

_VARS = ("NEXUS_DATA_DIR", "NEXUS_CACHE_DIR", "NEXUS_LOG_DIR", "NEXUS_HOLDOUT_DIR")


def _fresh_paths(monkeypatch, env=None, env_file=None):
    """paths.py executed anew with exactly `env` set and `env_file` as the .env's values."""
    import dotenv
    monkeypatch.delenv("NEXUS_SKIP_ENV_FILE", raising=False)     # conftest's; the .env below is a stub
    for name in _VARS:
        monkeypatch.delenv(name, raising=False)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(dotenv, "dotenv_values", lambda *_a, **_k: dict(env_file or {}))
    monkeypatch.setattr(os.path, "isfile", lambda p, _real=os.path.isfile: True if p.endswith(".env") else _real(p))
    spec = importlib.util.spec_from_file_location("_fresh_paths", paths.__file__)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_without_settings_every_file_stays_at_the_repo_root(monkeypatch):
    # The Windows PC's layout, unchanged: nothing set means the repo root as before.
    p = _fresh_paths(monkeypatch)
    base = p.BASE_DIR
    assert p.DATA_DIR == base
    assert p.DB_FILE == os.path.join(base, "portfolio.db")
    assert p.DART_DB_FILE == os.path.join(base, "dart.db")
    assert p.UNIVERSE_CACHE_FILE == os.path.join(base, "universe_cache.json")
    assert p.KIS_TOKEN_CACHE_FILE == os.path.join(base, "kis_token_cache.json")
    assert p.APP_LOG_FILE == os.path.join(base, "app.log")
    assert p.HOLDOUT_LEDGER_FILE == os.path.join(base, "holdout_ledger.jsonl")
    assert p.CACHE_DIR == os.path.join(base, "cache")
    assert p.DART_CACHE_DIR == os.path.join(base, "cache", "dart")
    assert p.FLOWS_CACHE_DIR == os.path.join(base, "cache", "investor_flows")
    assert p.ARCHIVE_DIR == os.path.join(base, "archive")
    assert p.ENV_FILE == os.path.join(base, ".env")
    assert p.runtime_roots() == [base]


def test_each_variable_moves_its_files(monkeypatch, tmp_path):
    data, cache, logs, hold = (str(tmp_path / n) for n in ("data", "cache", "logs", "holdout"))
    p = _fresh_paths(monkeypatch, env={"NEXUS_DATA_DIR": data, "NEXUS_CACHE_DIR": cache,
                                       "NEXUS_LOG_DIR": logs, "NEXUS_HOLDOUT_DIR": hold})
    assert p.DB_FILE == os.path.join(data, "portfolio.db")
    assert p.DART_DB_FILE == os.path.join(data, "dart.db")
    assert p.CUSTOM_SETTINGS_FILE == os.path.join(data, "custom_settings.json")
    assert p.VKOSPI_CACHE_FILE == os.path.join(data, "vkospi_cache.json")
    assert p.ARCHIVE_DIR == os.path.join(data, "archive")
    assert p.DART_CACHE_DIR == os.path.join(cache, "dart")
    assert p.KRX_CALENDAR_CACHE_FILE == os.path.join(cache, "krx_calendar.json")
    assert p.APP_LOG_FILE == os.path.join(logs, "app.log")
    assert p.HOLDOUT_LEDGER_FILE == os.path.join(hold, "holdout_ledger.jsonl")
    assert p.ENV_FILE == os.path.join(p.BASE_DIR, ".env")          # .env stays with the code
    assert p.runtime_roots() == [p.BASE_DIR, data, cache, logs, hold]


def test_the_data_folder_alone_carries_cache_logs_and_ledger(monkeypatch, tmp_path):
    data = str(tmp_path / "data")
    p = _fresh_paths(monkeypatch, env={"NEXUS_DATA_DIR": data})
    assert p.CACHE_DIR == os.path.join(data, "cache")
    assert p.APP_LOG_FILE == os.path.join(data, "app.log")
    assert p.HOLDOUT_LEDGER_FILE == os.path.join(data, "holdout_ledger.jsonl")


def test_dotenv_values_are_read_and_the_environment_wins(monkeypatch, tmp_path):
    from_file, from_env = str(tmp_path / "file_data"), str(tmp_path / "env_logs")
    p = _fresh_paths(monkeypatch, env={"NEXUS_LOG_DIR": from_env},
                     env_file={"NEXUS_DATA_DIR": from_file, "NEXUS_LOG_DIR": str(tmp_path / "file_logs"),
                               "KRX_AUTH_KEY": "not-for-paths"})
    assert p.DATA_DIR == from_file
    assert p.LOG_DIR == from_env
    assert "KRX_AUTH_KEY" not in os.environ        # only the folder names are taken, nothing is exported


def test_home_and_relative_values(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    p = _fresh_paths(monkeypatch, env={"NEXUS_DATA_DIR": os.path.join("~", "nexus", "data"),
                                       "NEXUS_LOG_DIR": "logs"})
    assert p.DATA_DIR == os.path.join(str(tmp_path), "nexus", "data")
    assert p.LOG_DIR == os.path.join(p.BASE_DIR, "logs")


def test_ensure_runtime_dirs_creates_the_folders(monkeypatch, tmp_path):
    names = ("data", "cache", "logs", "holdout")
    p = _fresh_paths(monkeypatch, env=dict(zip(_VARS, (str(tmp_path / n) for n in names))))
    p.ensure_runtime_dirs()
    assert all((tmp_path / n).is_dir() for n in names)


@pytest.mark.parametrize("nested", [False, True])
def test_isolation_moves_paths_in_outside_folders(tmp_path, nested):
    # conftest / the child-process isolation redirect a NEXUS_* folder outside the repo too,
    # so a server whose .env names ~/nexus/data never has a test touch it.
    from tests.subprocess_isolation import relocate
    repo, data = str(tmp_path / "repo"), str(tmp_path / "data")
    cache = os.path.join(data, "cache") if nested else str(tmp_path / "cache")
    roots = [repo, data, cache]
    dest = str(tmp_path / "t")
    assert relocate(os.path.join(repo, "portfolio.db"), roots, dest) == os.path.join(dest, "portfolio.db")
    assert relocate(os.path.join(data, "dart.db"), roots, dest) == os.path.join(dest, "_ext1", "dart.db")
    moved = relocate(os.path.join(cache, "dart", "sync.lock"), roots, dest)
    assert moved.startswith(dest + os.sep) and moved.endswith(os.path.join("dart", "sync.lock"))
    assert relocate(data, roots, dest) == os.path.join(dest, "_ext1")
    assert relocate(str(tmp_path / "elsewhere" / "x"), roots, dest) is None


def test_kis_key_folder_default_and_override(monkeypatch, tmp_path):
    from data.collectors import kis
    monkeypatch.setenv("KIS_KEY_PATH", str(tmp_path))
    assert kis._kis_key_dir() == str(tmp_path)
    monkeypatch.delenv("KIS_KEY_PATH")
    assert kis._kis_key_dir() == os.path.expanduser(paths.KIS_KEY_DIR_DEFAULT)
    if os.name == "nt":
        assert paths.KIS_KEY_DIR_DEFAULT == r"D:\Source Code\Trading MCP"
    else:
        assert paths.KIS_KEY_DIR_DEFAULT.endswith(os.path.join(".config", "nexus-trading", "kis"))
