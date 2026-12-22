"""services/backup.py — the automatic backup, without Qt (roadmap 4-1 step 1, 2026-12-17).

What `threads.fetch_threads.AutoBackupThread` did, as a function the desktop thread and
the web server both call: `run_backup()` copies portfolio.db (SQLite's online backup API,
`trade_db.backup_to`) and the settings files into `archive/auto_<timestamp>/` and keeps
the newest `keep` such folders. Only `auto_*` folders are ever pruned: a manual
`archive/backup_*` copy, or anything else in the folder, is never touched.

The copy is made in `archive/.tmp_auto_<timestamp>/` and renamed when it is whole, so a
process stopped half-way (launchd's SIGKILL after a SIGTERM that took too long) leaves no
`auto_*` folder with a torn file in it; a `.tmp_auto_*` left behind is removed by the
next run.

`DailyBackup` is the server's schedule (server/app.py; user decision 2026-12-17: once a
day, early in the morning): a backup at `BACKUP_TIME` (04:30 local time) every day --
due at a minute tick when none has been made since that day's 04:30, so a server that
was down at 04:30 makes it when it is back. At the server's start one is made only when
the newest `auto_*` folder is older than 24 hours or there is none: a restart (launchd's
KeepAlive, a deploy) makes no other, so a crash loop cannot push the good days out of
the kept ones. The last 7 are kept, as on the desktop, which keeps its own rule: one at
every start.

dart.db is not in the daily folders (decision 2026-12-17): ~110 MB, nothing typed by hand --
it can be collected again from OpenDART, though only over days within the API's daily limit.
Since 2026-12-18 (user decision) the server keeps it apart, once a week and compressed:
`run_dart_backup()` writes `archive/dart_<timestamp>.db.gz` (SQLite's online backup to a
temporary file, gzip, rename -- ~111 MB -> ~21 MB, about 2 s) when the newest such file is
older than `DART_BACKUP_EVERY` or there is none, and keeps the newest `DART_BACKUP_KEEP` (4,
~85 MB). `DailyBackup.run` asks it after the daily copy, so it runs at a 04:30 tick (or at the
start, with the daily one); the desktop's AutoBackupThread never makes one. A failure there is
logged and leaves the daily backup as it was. news.db (the collected news titles, since
2026-12-22) is kept the same way, `archive/news_<timestamp>.db.gz`, weekly, the last 4.
"""
import datetime as _dt
import gzip
import logging
import os
import re
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import paths
from paths import ARCHIVE_DIR, CUSTOM_SETTINGS_FILE, DATA_DIR, DB_FILE

logger = logging.getLogger(__name__)

AUTO_PREFIX = "auto_"
TMP_PREFIX = ".tmp_auto_"
AUTO_BACKUP_MAX_KEEP = 7            # the newest kept: the desktop's (one per start) and the server's (one per day)
BACKUP_TIME = _dt.time(4, 30)       # the server's daily backup, local time (user decision 2026-12-17)
START_MAX_AGE = _dt.timedelta(hours=24)   # at the server's start: only when the newest backup is older
_STAMP = "%Y%m%d_%H%M%S"

DART_PREFIX = "dart_"
DART_SUFFIX = ".db.gz"
DART_TMP_PREFIX = ".tmp_dart_"
NEWS_PREFIX = "news_"
NEWS_TMP_PREFIX = ".tmp_news_"
DART_BACKUP_KEEP = 4                # four weeks, ~85 MB (user decision 2026-12-18)
# A week, less an hour: the 04:30 tick a week later is due even when the last one ran a few
# seconds after its own 04:30 (or at a start a little later in the day).
DART_BACKUP_EVERY = _dt.timedelta(days=7) - _dt.timedelta(hours=1)


def backup_files() -> list:
    """Everything typed in by hand: portfolio.db (trades, the cash-flow ledger, the
    weekly snapshots) and the settings files -- custom_settings.json and, since
    2026-12-17, app_settings.json (the language and 예수금, QSettings before). Read at
    call time, so the tests' paths are the ones used."""
    return [DB_FILE, CUSTOM_SETTINGS_FILE, paths.APP_SETTINGS_FILE]


@dataclass(frozen=True)
class BackupResult:
    dest_dir: str           # archive/auto_<timestamp>
    rel_dest: str           # ... relative to the data folder (what the status line shows)
    files: tuple            # base names copied


def _stamped(name: str, prefix: str, suffix: str = "") -> bool:
    """`name` is exactly prefix + a valid YYYYMMDD_HHMMSS + suffix, as the backups name
    themselves: a folder or file somebody named by hand with the same prefix
    (auto_0_manual, dart_0_manual.db.gz) is never pruned (code review/codex.md 2026-12-18 P0)."""
    m = re.fullmatch(re.escape(prefix) + r"(\d{8}_\d{6})" + re.escape(suffix), name)
    if not m:
        return False
    try:
        _dt.datetime.strptime(m.group(1), _STAMP)
    except ValueError:
        return False
    return True


def _auto_dirs(archive_dir: str) -> list:
    """The archive's auto_<timestamp> folder names, oldest first (the names sort by time)."""
    if not os.path.isdir(archive_dir):
        return []
    return sorted(d for d in os.listdir(archive_dir)
                  if _stamped(d, AUTO_PREFIX) and os.path.isdir(os.path.join(archive_dir, d)))


def prune_old_backups(keep: int = AUTO_BACKUP_MAX_KEEP, archive_dir: str | None = None) -> None:
    """Keep only the `keep` newest archive/auto_* folders, and remove the unfinished
    .tmp_auto_* ones. Nothing else in the folder is looked at."""
    archive_dir = archive_dir or ARCHIVE_DIR
    if not os.path.isdir(archive_dir):
        return
    auto_dirs = _auto_dirs(archive_dir)
    excess = len(auto_dirs) - max(int(keep), 1)
    stale = [d for d in os.listdir(archive_dir)
             if _stamped(d, TMP_PREFIX) and os.path.isdir(os.path.join(archive_dir, d))]
    for old_dir in auto_dirs[:max(excess, 0)] + stale:
        try:
            shutil.rmtree(os.path.join(archive_dir, old_dir))
        except OSError:
            logger.warning("Failed to remove old auto-backup dir=%s", old_dir, exc_info=True)


def last_backup_time(archive_dir: str | None = None) -> _dt.datetime | None:
    """When the newest archive/auto_<YYYYMMDD_HHMMSS> folder was made, from its name
    (None without one)."""
    for name in reversed(_auto_dirs(archive_dir or ARCHIVE_DIR)):
        try:
            return _dt.datetime.strptime(name[len(AUTO_PREFIX):], _STAMP)
        except ValueError:
            continue                      # an auto_* folder somebody named by hand
    return None


def run_backup(now: _dt.datetime | None = None, keep: int = AUTO_BACKUP_MAX_KEEP) -> BackupResult | None:
    """Copy the files that exist to archive/auto_<timestamp>/ and prune; None when there
    is nothing to back up yet (the very first run). Raises what the copy raises
    (OSError, sqlite3.Error): the caller is the boundary."""
    import trade_db
    now = now or _dt.datetime.now()
    stamp = now.strftime(_STAMP)
    dest_dir = os.path.join(ARCHIVE_DIR, f"{AUTO_PREFIX}{stamp}")
    tmp_dir = os.path.join(ARCHIVE_DIR, f"{TMP_PREFIX}{stamp}")

    existing = [f for f in backup_files() if os.path.exists(f)]
    if not existing:
        return None

    os.makedirs(tmp_dir, exist_ok=True)
    for fpath in existing:
        dest = os.path.join(tmp_dir, os.path.basename(fpath))
        if fpath == DB_FILE:
            # SQLite's own backup API rather than checkpoint + file copy: it includes
            # committed WAL frames and holds the locks itself, so a write landing
            # mid-copy cannot leave a torn or stale snapshot.
            trade_db.backup_to(dest)
        else:
            shutil.copy2(fpath, dest)
    if os.path.isdir(dest_dir):           # two runs within one second: the later copy stands
        shutil.rmtree(dest_dir)
    os.replace(tmp_dir, dest_dir)

    prune_old_backups(keep)
    # Relative to the data folder (NEXUS_DATA_DIR, the repo root by default).
    try:
        rel_dest = os.path.relpath(dest_dir, DATA_DIR)
    except ValueError:                    # another drive (Windows)
        rel_dest = dest_dir
    names = tuple(os.path.basename(f) for f in existing)
    logger.info("Auto-backup completed: %s (%s)", rel_dest, ", ".join(names))
    return BackupResult(dest_dir, rel_dest, names)


def _dart_files(archive_dir: str, prefix: str = DART_PREFIX) -> list:
    """The archive's <prefix><timestamp>.db.gz names (dart_ by default), oldest first (the names sort by time)."""
    if not os.path.isdir(archive_dir):
        return []
    return sorted(f for f in os.listdir(archive_dir)
                  if _stamped(f, prefix, DART_SUFFIX) and os.path.isfile(os.path.join(archive_dir, f)))


def last_dart_backup_time(archive_dir: str | None = None, prefix: str = DART_PREFIX) -> _dt.datetime | None:
    """When the newest archive/dart_<YYYYMMDD_HHMMSS>.db.gz was made, from its name."""
    for name in reversed(_dart_files(archive_dir or ARCHIVE_DIR, prefix)):
        try:
            return _dt.datetime.strptime(name[len(prefix):-len(DART_SUFFIX)], _STAMP)
        except ValueError:
            continue
    return None


def prune_dart_backups(keep: int = DART_BACKUP_KEEP, archive_dir: str | None = None, prefix: str = DART_PREFIX,
                       tmp_prefix: str = DART_TMP_PREFIX) -> None:
    """Keep the `keep` newest dart_*.db.gz files and remove unfinished .tmp_dart_* ones."""
    archive_dir = archive_dir or ARCHIVE_DIR
    if not os.path.isdir(archive_dir):
        return
    files = _dart_files(archive_dir, prefix)
    stale = [f for f in os.listdir(archive_dir)
             if _stamped(f, tmp_prefix, ".db") or _stamped(f, tmp_prefix, ".db.gz")]
    for name in files[:max(len(files) - max(int(keep), 1), 0)] + stale:
        try:
            os.remove(os.path.join(archive_dir, name))
        except OSError:
            logger.warning("Failed to remove old database backup=%s", name, exc_info=True)


def dart_backup_due(now: _dt.datetime, every: _dt.timedelta = DART_BACKUP_EVERY) -> bool:
    """True when dart.db exists and the newest compressed copy is older than `every` (or
    there is none)."""
    if not os.path.exists(paths.DART_DB_FILE):
        return False
    last = last_dart_backup_time()
    return last is None or now - last >= every


def run_dart_backup(now: _dt.datetime | None = None, keep: int = DART_BACKUP_KEEP) -> str | None:
    """Write archive/dart_<timestamp>.db.gz from dart.db and prune; the file's path, or None
    without a dart.db. dart.db is opened read-only and copied with SQLite's online backup
    (consistent while the collector writes), then compressed into a temporary name and
    renamed when whole. Raises what the copy raises (OSError, sqlite3.Error)."""
    return _compressed_backup(paths.DART_DB_FILE, DART_PREFIX, DART_TMP_PREFIX, now, keep)


def news_backup_due(now: _dt.datetime, every: _dt.timedelta = DART_BACKUP_EVERY) -> bool:
    """dart_backup_due for news.db."""
    if not os.path.exists(paths.NEWS_DB_FILE):
        return False
    last = last_dart_backup_time(prefix=NEWS_PREFIX)
    return last is None or now - last >= every


def run_news_backup(now: _dt.datetime | None = None, keep: int = DART_BACKUP_KEEP) -> str | None:
    """run_dart_backup for news.db: archive/news_<timestamp>.db.gz."""
    return _compressed_backup(paths.NEWS_DB_FILE, NEWS_PREFIX, NEWS_TMP_PREFIX, now, keep)


def _compressed_backup(src_path: str, prefix: str, tmp_prefix: str, now: _dt.datetime | None, keep: int) -> str | None:
    if not os.path.exists(src_path):
        return None
    now = now or _dt.datetime.now()
    stamp = now.strftime(_STAMP)
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    tmp_db = os.path.join(ARCHIVE_DIR, f"{tmp_prefix}{stamp}.db")
    tmp_gz = tmp_db + ".gz"
    dest = os.path.join(ARCHIVE_DIR, f"{prefix}{stamp}{DART_SUFFIX}")
    try:
        # A file: URI from the path, not "file:" + the path: a '#' or '?' in a folder name
        # cut the path short and dropped mode=ro, so a new empty database was opened
        # elsewhere and backed up as if it were dart.db (code review/codex.md 2026-12-18 P0).
        src = sqlite3.connect(Path(src_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        try:
            out = sqlite3.connect(tmp_db)
            try:
                # In steps, so the collector's writes are not held off for the whole copy.
                src.backup(out, pages=1024, sleep=0.01)
                _check_copy(src, out)
            finally:
                out.close()
        finally:
            src.close()
        with open(tmp_db, "rb") as fin, gzip.open(tmp_gz, "wb", compresslevel=6) as fout:
            shutil.copyfileobj(fin, fout, 1 << 20)
        os.replace(tmp_gz, dest)
    finally:
        for leftover in (tmp_db, tmp_gz):
            if os.path.exists(leftover):
                try:
                    os.remove(leftover)
                except OSError:
                    logger.warning("Failed to remove %s", leftover, exc_info=True)
    prune_dart_backups(keep, prefix=prefix, tmp_prefix=tmp_prefix)
    logger.info("%s backup completed: %s (%.1f MB)", os.path.basename(src_path), os.path.basename(dest), os.path.getsize(dest) / 1e6)
    return dest


def _check_copy(src: sqlite3.Connection, out: sqlite3.Connection) -> None:
    """The copy has the source's tables: a copy that is not the database it should be (an
    empty one, a cut path) is no backup, and the older copies are kept (code review/codex.md
    2026-12-18 P0). Row counts are not compared -- the collector may commit between the copy
    and the count. Raises sqlite3.DatabaseError."""
    names_sql = "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    names = [r[0] for r in src.execute(names_sql)]
    if not names:
        raise sqlite3.DatabaseError("database backup: the source has no tables")
    if [r[0] for r in out.execute(names_sql)] != names:
        raise sqlite3.DatabaseError("database backup: the copy's tables differ from the source's")


class DailyBackup:
    """The server's schedule (module docstring). `due(now)` is asked at the start and at
    every minute tick; `run(now)` makes the backup and never raises."""

    def __init__(self, keep: int = AUTO_BACKUP_MAX_KEEP, backup=None, at: _dt.time = BACKUP_TIME,
                 start_max_age: _dt.timedelta = START_MAX_AGE, dart_backup=None, dart_due=None,
                 news_backup=None, news_due=None):
        self.keep = keep
        self._dart_backup = dart_backup or run_dart_backup
        self._dart_due = dart_due or dart_backup_due
        self._news_backup = news_backup or run_news_backup
        self._news_due = news_due or news_backup_due
        self.at = at
        self.start_max_age = start_max_age
        self._backup = backup or run_backup
        self._last: _dt.datetime | None = None   # the newest backup, or the last attempt
        self._started = False

    def due(self, now: _dt.datetime) -> bool:
        if not self._started:
            # The start: the newest folder on disk, and a backup when it is too old.
            self._started = True
            try:
                self._last = last_backup_time()
            except OSError:
                logger.warning("The archive folder could not be listed", exc_info=True)
            if self._last is None or now - self._last >= self.start_max_age:
                return True
        mark = _dt.datetime.combine(now.date(), self.at)
        return now >= mark and (self._last is None or self._last < mark)

    def run(self, now: _dt.datetime) -> BackupResult | None:
        """One backup, then the weekly dart.db and news.db copies when they are due. A failure is logged
        and still counts as the attempt -- a broken disk is not hammered every minute; the
        next 04:30 tries again. They are apart: one failing leaves the others."""
        self._started = True
        self._last = now
        try:
            result = self._backup(now, self.keep)
        except Exception:
            # boundary: a failed backup must never stop the server; logged with traceback.
            logger.warning("Auto-backup failed", exc_info=True)
            result = None
        try:
            if self._dart_due(now):
                self._dart_backup(now)
        except Exception:
            # boundary: as above; dart.db can be collected again, the daily copy stands.
            logger.warning("dart.db backup failed", exc_info=True)
        try:
            if self._news_due(now):
                self._news_backup(now)
        except Exception:
            # boundary: as above.
            logger.warning("news.db backup failed", exc_info=True)
        return result
