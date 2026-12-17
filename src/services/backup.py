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

`DailyBackup` is the server's schedule (server/app.py): one backup a day, due when the
newest `auto_*` folder is not of today -- at the server's start and then at the first
minute tick after midnight, which keeps the day just ended. A restart (launchd's
KeepAlive, a deploy) on a day that has its backup makes no other one, so a crash loop
cannot push the good days out of the kept ones. The desktop keeps its rule: one at
every start, the last 7.

dart.db is not in it (decision 2026-12-17): ~110 MB, nothing typed by hand -- it can be
collected again from OpenDART -- and a copy in every kept folder would be gigabytes.
Until the DART collection moves to the server the server's dart.db is itself a copy.
"""
import datetime as _dt
import logging
import os
import shutil
from dataclasses import dataclass

import paths
from paths import ARCHIVE_DIR, CUSTOM_SETTINGS_FILE, DATA_DIR, DB_FILE

logger = logging.getLogger(__name__)

AUTO_PREFIX = "auto_"
TMP_PREFIX = ".tmp_auto_"
AUTO_BACKUP_MAX_KEEP = 7            # the desktop: one per start, the last 7
SERVER_BACKUP_MAX_KEEP = 30         # the server: one per day, the last 30 days
_STAMP = "%Y%m%d_%H%M%S"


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


def _auto_dirs(archive_dir: str) -> list:
    """The archive's auto_* folder names, oldest first (the names sort by time)."""
    if not os.path.isdir(archive_dir):
        return []
    return sorted(d for d in os.listdir(archive_dir)
                  if d.startswith(AUTO_PREFIX) and os.path.isdir(os.path.join(archive_dir, d)))


def prune_old_backups(keep: int = AUTO_BACKUP_MAX_KEEP, archive_dir: str | None = None) -> None:
    """Keep only the `keep` newest archive/auto_* folders, and remove the unfinished
    .tmp_auto_* ones. Nothing else in the folder is looked at."""
    archive_dir = archive_dir or ARCHIVE_DIR
    if not os.path.isdir(archive_dir):
        return
    auto_dirs = _auto_dirs(archive_dir)
    excess = len(auto_dirs) - max(int(keep), 1)
    stale = [d for d in os.listdir(archive_dir)
             if d.startswith(TMP_PREFIX) and os.path.isdir(os.path.join(archive_dir, d))]
    for old_dir in auto_dirs[:max(excess, 0)] + stale:
        try:
            shutil.rmtree(os.path.join(archive_dir, old_dir))
        except OSError:
            logger.warning("Failed to remove old auto-backup dir=%s", old_dir, exc_info=True)


def last_backup_day(archive_dir: str | None = None) -> _dt.date | None:
    """The day of the newest archive/auto_<YYYYMMDD_HHMMSS> folder (None without one)."""
    for name in reversed(_auto_dirs(archive_dir or ARCHIVE_DIR)):
        try:
            return _dt.datetime.strptime(name[len(AUTO_PREFIX):], _STAMP).date()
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


class DailyBackup:
    """The server's schedule: `due(now)` is True when no backup has been made on
    `now`'s day -- by this process or, at its start, by an earlier one (the newest
    auto_* folder's day). `run(now)` makes one and never raises."""

    def __init__(self, keep: int = SERVER_BACKUP_MAX_KEEP, backup=None):
        self.keep = keep
        self._backup = backup or run_backup
        self._day: _dt.date | None = None        # the day of the last attempt that ended
        self._seeded = False

    def due(self, now: _dt.datetime) -> bool:
        if not self._seeded:
            self._seeded = True
            try:
                self._day = last_backup_day()
            except OSError:
                logger.warning("The archive folder could not be listed", exc_info=True)
        return self._day != now.date()

    def run(self, now: _dt.datetime) -> BackupResult | None:
        """One backup for `now`'s day. A failure is logged and the day still counts as
        tried -- a broken disk is not hammered every minute; the next day tries again."""
        self._seeded = True
        self._day = now.date()
        try:
            return self._backup(now, self.keep)
        except Exception:
            # boundary: a failed backup must never stop the server; logged with traceback.
            logger.warning("Auto-backup failed", exc_info=True)
            return None
