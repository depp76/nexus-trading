"""tests/test_review_2026_12_17_codex.py — code review/codex.md 2026-12-17, the four
findings on the server migration prep (NEXUS_*_DIR, paths.py):

1. the DART collector's lock follows dart.db, not the cache folder;
2. a NEXUS_*_DIR value that names another one uses the value in effect (environment
   before .env), and a variable that is not set stops the start-up;
3. a test run -- conftest and the child-process isolation -- never opens the real .env;
4. outside Windows the runtime folders made at start-up are 0700 and the KIS token 0600.
"""
import builtins
import datetime as dt
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

import pytest

import paths
from data import cache as data_cache
from data.dart import sync as dart_sync
from data.dart.lock import SyncLock, lock_path_for
from data.dart.sync import run_sync
from tests.subprocess_isolation import child_env
from tests.test_dart import DartClient, _TmpMixin

_VARS = ("NEXUS_DATA_DIR", "NEXUS_CACHE_DIR", "NEXUS_LOG_DIR", "NEXUS_HOLDOUT_DIR")
_SRC = os.path.dirname(os.path.abspath(paths.__file__))
_REAL_ENV_FILE = os.path.join(os.path.dirname(_SRC), ".env")


# ---------------------------------------------------------------------------
# 1. One lock per dart.db
# ---------------------------------------------------------------------------
class TestDartLockFollowsTheDatabase(_TmpMixin, unittest.TestCase):
    def _run(self, cache, client_factory):
        # No lock_path: the collectors' own choice of lock is what is under test.
        return run_sync("auto", "cli", api_key="k" * 40, db_path=self.db, cache_dir=cache,
                        today=dt.date(2025, 11, 26), priority=[], client_factory=client_factory)

    def test_the_lock_is_named_by_the_database_alone(self):
        base = os.path.join(self.dir, "repo")
        self.assertEqual(lock_path_for(os.path.join(base, "dart.db")),
                         os.path.join(base, "cache", "dart", "sync.lock"))      # where it always was
        self.assertEqual(lock_path_for(paths.DART_DB_FILE),
                         os.path.join(os.path.dirname(paths.DART_DB_FILE), "cache", "dart", "sync.lock"))

    def test_a_collector_with_another_cache_folder_meets_the_same_lock(self):
        other_cache = os.path.join(self.dir, "other_cache")
        seen = {}

        def other_factory(conn, key, run_id):
            return DartClient(conn, key, other_cache, run_id=run_id, session=self.fake, min_interval=0, backoff=0)

        def first_factory(conn, key, run_id):
            # The first run holds its lock and has recorded its 'running' row. A second
            # collector on the same dart.db with its own cache folder starts now, then a vacuum.
            seen["second"] = self._run(other_cache, other_factory).status
            with mock.patch.object(paths, "DART_CACHE_DIR", os.path.join(self.dir, "third_cache")):
                seen["vacuum"] = dart_sync.vacuum(self.db)
            seen["first_row"] = conn.execute("SELECT status FROM sync_run WHERE run_id = ?",
                                             (run_id,)).fetchone()[0]
            seen["requests"] = len(self.fake.requests)
            return self.factory()(conn, key, run_id)

        res = self._run(self.cache, first_factory)
        self.assertEqual(seen["second"], "skipped")
        self.assertIsNone(seen["vacuum"])
        self.assertEqual(seen["first_row"], "running")          # not closed as interrupted by the second
        self.assertEqual(seen["requests"], 0)                   # the second made no API call
        self.assertEqual(res.status, "done", res.error)
        self.assertFalse(os.path.exists(lock_path_for(self.db)))        # released at the end

    def test_run_and_vacuum_respect_a_lock_held_beside_the_database(self):
        held = SyncLock(lock_path_for(self.db))
        self.assertTrue(held.acquire())
        try:
            self.assertEqual(self._run(self.cache, self.factory()).status, "skipped")
            self.assertIsNone(dart_sync.vacuum(self.db))
        finally:
            held.release()
        self.assertEqual(self._run(self.cache, self.factory()).status, "done")


# ---------------------------------------------------------------------------
# 2. / 3. paths.py and the .env file
# ---------------------------------------------------------------------------
def _repo_copy(tmp_path, env_text=None):
    """A stand-in checkout: <tmp>/repo/src/paths.py (a copy) and, with `env_text`, its .env."""
    src = tmp_path / "repo" / "src"
    src.mkdir(parents=True)
    shutil.copy(paths.__file__, src / "paths.py")
    if env_text is not None:
        (tmp_path / "repo" / ".env").write_text(textwrap.dedent(env_text), encoding="utf-8")
    return str(src / "paths.py")


def _load(monkeypatch, paths_file, env=None, skip_env_file=False):
    """`paths_file` executed as a module of its own with exactly `env` set."""
    for name in _VARS:
        monkeypatch.delenv(name, raising=False)
    if skip_env_file:
        monkeypatch.setenv("NEXUS_SKIP_ENV_FILE", "1")
    else:
        monkeypatch.delenv("NEXUS_SKIP_ENV_FILE", raising=False)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    spec = importlib.util.spec_from_file_location("_review_paths", paths_file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_REFERRING_ENV = """\
    DART_API_KEY=fake-key-not-for-paths
    NEXUS_DATA_DIR=staging
    NEXUS_HOLDOUT_DIR=${NEXUS_DATA_DIR}/ledger
    """


def test_a_reference_uses_the_environments_folder_not_the_files(monkeypatch, tmp_path):
    # codex.md P0 2: dotenv resolved ${NEXUS_DATA_DIR} from the file, so with the process
    # on "production" the hold-out openings of the production DB went to staging/ledger.
    p = _load(monkeypatch, _repo_copy(tmp_path, _REFERRING_ENV), env={"NEXUS_DATA_DIR": "production"})
    production = os.path.join(p.BASE_DIR, "production")
    assert p.DB_FILE == os.path.join(production, "portfolio.db")
    assert p.DART_DB_FILE == os.path.join(production, "dart.db")
    assert p.HOLDOUT_LEDGER_FILE == os.path.join(production, "ledger", "holdout_ledger.jsonl")
    assert "DART_API_KEY" not in os.environ


def test_a_reference_within_the_file_still_resolves(monkeypatch, tmp_path):
    p = _load(monkeypatch, _repo_copy(tmp_path, _REFERRING_ENV))
    staging = os.path.join(p.BASE_DIR, "staging")
    assert p.DB_FILE == os.path.join(staging, "portfolio.db")
    assert p.HOLDOUT_LEDGER_FILE == os.path.join(staging, "ledger", "holdout_ledger.jsonl")


def test_a_reference_to_a_home_relative_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    p = _load(monkeypatch, _repo_copy(tmp_path, """\
        NEXUS_DATA_DIR=~/nexus/data
        NEXUS_CACHE_DIR=$NEXUS_DATA_DIR/cache
        NEXUS_LOG_DIR=${NEXUS_REVIEW_ROOT}/logs
        """), env={"NEXUS_REVIEW_ROOT": str(tmp_path / "var")})
    assert p.DATA_DIR == os.path.join(str(tmp_path), "nexus", "data")
    assert p.CACHE_DIR == os.path.join(str(tmp_path), "nexus", "data", "cache")
    assert p.LOG_DIR == os.path.join(str(tmp_path), "var", "logs")          # any other variable: the environment


@pytest.mark.parametrize("value", ["${NEXUS_REVIEW_NOT_SET}/logs", "$NEXUS_REVIEW_NOT_SET/logs",
                                   "${NEXUS_LOG_DIR}/logs", "${NEXUS_REVIEW_NOT_SET:-fallback}/logs"])
def test_a_variable_that_is_not_set_stops_the_start(monkeypatch, tmp_path, value):
    # Never a folder literally called "${NAME}" with the ledger or the DB in it.
    monkeypatch.delenv("NEXUS_REVIEW_NOT_SET", raising=False)
    paths_file = _repo_copy(tmp_path, f"NEXUS_LOG_DIR={value}\n")
    with pytest.raises(ValueError, match="NEXUS_LOG_DIR"):
        _load(monkeypatch, paths_file)
    with pytest.raises(ValueError, match="NEXUS_HOLDOUT_DIR"):
        _load(monkeypatch, _repo_copy(tmp_path / "b"), env={"NEXUS_HOLDOUT_DIR": value})


def _spy_on_open(monkeypatch, watched):
    opened = []
    real_open = builtins.open

    def spy(file, *args, **kwargs):
        if isinstance(file, (str, os.PathLike)) and os.path.normcase(os.path.abspath(file)) == \
                os.path.normcase(os.path.abspath(watched)):
            opened.append(file)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", spy)
    return opened


def test_the_skip_variable_leaves_the_env_file_unopened(monkeypatch, tmp_path):
    paths_file = _repo_copy(tmp_path, _REFERRING_ENV)
    env_file = os.path.join(os.path.dirname(os.path.dirname(paths_file)), ".env")
    opened = _spy_on_open(monkeypatch, env_file)
    p = _load(monkeypatch, paths_file, skip_env_file=True)
    assert opened == []
    assert p.DATA_DIR == p.BASE_DIR and p.HOLDOUT_DIR == p.BASE_DIR
    p = _load(monkeypatch, paths_file, env={"NEXUS_DATA_DIR": "from_env"}, skip_env_file=True)
    assert p.DATA_DIR == os.path.join(p.BASE_DIR, "from_env")       # the environment is still read
    assert opened == []
    assert _load(monkeypatch, paths_file).DATA_DIR == os.path.join(p.BASE_DIR, "staging")   # the spy sees a read
    assert len(opened) == 1


def test_this_test_run_was_told_not_to_read_the_env_file(tmp_path):
    # conftest sets it before its first app import; child processes get it both ways.
    assert os.environ.get("NEXUS_SKIP_ENV_FILE") == "1"
    assert paths._ENV_FILE_VALUES == {}
    assert child_env(str(tmp_path))["NEXUS_SKIP_ENV_FILE"] == "1"


_CHILD = r"""
import builtins, os, sys
real_env, tmp = os.path.normcase(sys.argv[1]), sys.argv[2]
opened = []
_open, _isfile = builtins.open, os.path.isfile

def spy(file, *args, **kwargs):
    if isinstance(file, (str, os.PathLike)) and os.path.normcase(os.path.abspath(file)) == real_env:
        opened.append(file)
    return _open(file, *args, **kwargs)

builtins.open = spy
# The file counts as present on a machine without one (CI), so a read would be attempted.
os.path.isfile = lambda p: True if os.path.normcase(os.path.abspath(p)) == real_env else _isfile(p)
if sys.argv[3] == "isolate":
    from tests.subprocess_isolation import isolate, isolation_flag
    isolate(tmp)
    import paths
    print(isolation_flag(tmp))
else:
    import paths
print("ENV_VALUES", paths._ENV_FILE_VALUES)
print("ENV_OPENS", len(opened))
"""


class TestChildProcessesDoNotOpenTheRealEnvFile(unittest.TestCase):
    def _child(self, mode, env):
        out = subprocess.run([sys.executable, "-c", _CHILD, _REAL_ENV_FILE, self.tmp, mode], env=env, cwd=_SRC,
                             capture_output=True, text=True, encoding="utf-8", timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nexus_review_env_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_isolate_alone_keeps_the_file_closed(self):
        # Even started without child_env's variable, isolate() sets it before `import paths`.
        env = {k: v for k, v in child_env(self.tmp).items() if k != "NEXUS_SKIP_ENV_FILE"}
        out = self._child("isolate", env)
        self.assertIn("ISOLATED True", out)
        self.assertIn("ENV_VALUES {}", out)
        self.assertIn("ENV_OPENS 0", out)

    def test_child_env_alone_keeps_the_file_closed(self):
        out = self._child("plain", child_env(self.tmp))
        self.assertIn("ENV_VALUES {}", out)
        self.assertIn("ENV_OPENS 0", out)


# ---------------------------------------------------------------------------
# 4. Private folders and token file outside Windows
# ---------------------------------------------------------------------------
def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def _folders(tmp_path):
    return dict(zip(_VARS, (str(tmp_path / "new" / n) for n in ("data", "cache", "logs", "holdout"))))


def test_new_runtime_folders_are_asked_for_as_private_outside_windows(monkeypatch, tmp_path):
    # Runs on every OS: the mode handed to os.makedirs.
    env = _folders(tmp_path)
    p = _load(monkeypatch, _repo_copy(tmp_path), env=env)
    calls = []
    monkeypatch.setattr(os, "makedirs", lambda d, *a, **k: calls.append((d, a, k)))
    monkeypatch.setattr(p, "POSIX_PRIVATE", True)
    p.ensure_runtime_dirs()
    assert calls == [(d, (), {"mode": 0o700, "exist_ok": True}) for d in env.values()]
    calls.clear()
    monkeypatch.setattr(p, "POSIX_PRIVATE", False)             # Windows: as it always was
    p.ensure_runtime_dirs()
    assert calls == [(d, (), {"exist_ok": True}) for d in env.values()]
    assert paths.POSIX_PRIVATE == (os.name != "nt")


def test_the_private_token_file_is_created_with_0600_where_that_applies(monkeypatch, tmp_path):
    # Runs on every OS: the flags and mode handed to os.open, and the chmod of a file already there.
    target = str(tmp_path / "data" / "kis_token_cache.json")
    opened, chmods = [], []
    real_open, real_chmod = os.open, os.chmod
    monkeypatch.setattr(os, "open", lambda *a, **k: (opened.append(a), real_open(*a, **k))[1])
    monkeypatch.setattr(os, "chmod", lambda path, mode, **k: (chmods.append((path, mode)), real_chmod(path, mode, **k))[1])
    log = mock.Mock()

    monkeypatch.setattr(paths, "POSIX_PRIVATE", True)
    assert data_cache.save_json_cache(target, {"token": "t1", "expires": 1}, log=log, what="KIS token", private=True)
    assert opened == [(target + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)]
    assert chmods == [(target + ".tmp", 0o600)]
    with open(target, encoding="utf-8") as f:
        assert json.load(f) == {"token": "t1", "expires": 1}
    assert not os.path.exists(target + ".tmp")

    opened.clear(), chmods.clear()
    assert data_cache.save_json_cache(target, {"a": 1}, log=log, what="x")              # not private: plain open
    monkeypatch.setattr(paths, "POSIX_PRIVATE", False)                                   # Windows: plain open
    assert data_cache.save_json_cache(target, {"token": "t2", "expires": 2}, log=log, what="KIS token", private=True)
    assert opened == [] and chmods == []
    with open(target, encoding="utf-8") as f:
        assert json.load(f) == {"token": "t2", "expires": 2}
    log.warning.assert_not_called()


def test_the_kis_token_is_saved_as_private(monkeypatch):
    from data.collectors import kis
    saved = mock.Mock(return_value=True)
    monkeypatch.setattr(kis, "save_json_cache", saved)
    kis._save_kis_token_cache({"token": "fake", "expires": 0})
    (path, payload), kwargs = saved.call_args
    assert path == kis._KIS_TOKEN_CACHE_PATH and payload == {"token": "fake", "expires": 0}
    assert kwargs["private"] is True
    assert os.path.normcase(os.path.abspath(path)) != os.path.normcase(os.path.join(os.path.dirname(_SRC),
                                                                                  "kis_token_cache.json"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits; Windows keeps its ACLs (covered by the two tests above)")
def test_posix_folders_and_token_have_no_group_or_other_access(monkeypatch, tmp_path):
    old = os.umask(0o022)
    try:
        env = _folders(tmp_path)
        (tmp_path / "new").mkdir()
        existing = tmp_path / "new" / "logs"
        existing.mkdir()                                        # the user's own folder: left as made (0755)
        p = _load(monkeypatch, _repo_copy(tmp_path), env=env)
        p.ensure_runtime_dirs()
        for name in ("NEXUS_DATA_DIR", "NEXUS_CACHE_DIR", "NEXUS_HOLDOUT_DIR"):
            assert _mode(env[name]) == 0o700, name
        assert _mode(str(existing)) == 0o755

        from data.collectors import kis
        token = str(tmp_path / "open_folder" / "kis_token_cache.json")
        monkeypatch.setattr(kis, "_KIS_TOKEN_CACHE_PATH", token)
        kis._save_kis_token_cache({"token": "fake-1", "expires": 1})         # first save
        assert _mode(token) == 0o600
        kis._save_kis_token_cache({"token": "fake-2", "expires": 2})         # renewal
        assert _mode(token) == 0o600
        os.chmod(token, 0o644)                                  # a token file written before this change
        with open(token + ".tmp", "w") as f:                    # ... and a leftover temporary file
            f.write("{}")
        os.chmod(token + ".tmp", 0o644)
        kis._save_kis_token_cache({"token": "fake-3", "expires": 3})
        assert _mode(token) == 0o600
        assert kis._load_kis_token_cache() == {"token": "fake-3", "expires": 3}
    finally:
        os.umask(old)
