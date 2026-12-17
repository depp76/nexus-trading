"""threads/fetch_threads.py — the app-level threads: AutoBackupThread (the
start-up copy of portfolio.db and custom_settings.json) and
GeminiStockReportThread (the per-stock AI report).

The chart, Universe and account threads that lived here were split out on
2026-12-03 (code review gemini.md #1) into threads/chart_threads.py,
threads/universe_threads.py and threads/account_threads.py.
"""
import os
import shutil
import datetime as _dt
import logging

from PyQt6.QtCore import QThread, pyqtSignal

from i18n import tr
from paths import DATA_DIR, DB_FILE, CUSTOM_SETTINGS_FILE, ARCHIVE_DIR

logger = logging.getLogger(__name__)

# portfolio.db holds both the trade log and (since 2026-09-19) the Total Assets
# snapshots, so it and custom_settings.json are everything typed in by hand.
_AUTO_BACKUP_FILES = [DB_FILE, CUSTOM_SETTINGS_FILE]
_AUTO_BACKUP_MAX_KEEP = 7  # keep only the most recent N automatic backups

# ---------------------------------------------------------------------------
# Auto-backup thread (runs on app start)
# ---------------------------------------------------------------------------
class AutoBackupThread(QThread):
    """Copies portfolio.db (trades + asset snapshots) and custom_settings.json
    into archive/auto_<timestamp>/ on every app start, then prunes old
    automatic backups beyond _AUTO_BACKUP_MAX_KEEP.

    Runs off the UI thread so startup is never blocked by disk I/O. This does not
    replace the manual archive/backup_<timestamp>/ convention used before editing
    main.py/data_fetcher.py/trade_db.py — it's a safety net for normal runtime use.
    """
    backup_done = pyqtSignal(str)  # short status message for the shown tab's footer row

    def run(self):
        try:
            timestamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            dest_dir = os.path.join(ARCHIVE_DIR, f"auto_{timestamp}")

            existing = [f for f in _AUTO_BACKUP_FILES if os.path.exists(f)]
            if not existing:
                return  # nothing to back up yet (e.g. very first run)

            os.makedirs(dest_dir, exist_ok=True)
            for fpath in existing:
                dest = os.path.join(dest_dir, os.path.basename(fpath))
                if fpath == DB_FILE:
                    # SQLite's own backup API rather than checkpoint + file
                    # copy: it includes committed WAL frames and holds the
                    # locks itself, so a write landing mid-copy cannot leave a
                    # torn or stale snapshot.
                    import trade_db
                    trade_db.backup_to(dest)
                else:
                    shutil.copy2(fpath, dest)

            self._prune_old_backups()
            # Relative to the data folder (NEXUS_DATA_DIR, the repo root by default).
            try:
                rel_dest = os.path.relpath(dest_dir, DATA_DIR)
            except ValueError:          # another drive (Windows)
                rel_dest = dest_dir
            logger.info("Auto-backup completed: %s (%s)", rel_dest,
                        ", ".join(os.path.basename(f) for f in existing))
            self.backup_done.emit(tr(f"자동 백업 완료: {rel_dest}", f"Auto-backup complete: {rel_dest}"))
        except Exception:
            # boundary: a failed backup must never affect startup; logged with traceback.
            logger.warning("Auto-backup failed", exc_info=True)

    @staticmethod
    def _prune_old_backups():
        """Keep only the _AUTO_BACKUP_MAX_KEEP most recent archive/auto_* folders."""
        archive_dir = ARCHIVE_DIR
        if not os.path.isdir(archive_dir):
            return
        auto_dirs = sorted(
            d for d in os.listdir(archive_dir)
            if d.startswith("auto_") and os.path.isdir(os.path.join(archive_dir, d))
        )
        excess = len(auto_dirs) - _AUTO_BACKUP_MAX_KEEP
        for old_dir in auto_dirs[:max(excess, 0)]:
            try:
                shutil.rmtree(os.path.join(archive_dir, old_dir))
            except OSError:
                logger.warning("Failed to remove old auto-backup dir=%s", old_dir, exc_info=True)


# ---------------------------------------------------------------------------
# Gemini AI Background Threads
# ---------------------------------------------------------------------------
class GeminiStockReportThread(QThread):
    """Background thread for the per-stock AI report (roadmap 2-1, review.md 2-1)."""
    finished = pyqtSignal(str, str, str, str)  # ticker, name, result_text, error_message ("" on success)

    def __init__(self, item: dict):
        super().__init__()
        self.item = item

    def run(self):
        ticker = self.item.get("ticker", "")
        name = self.item.get("name", ticker)
        try:
            import gemini_helper
            result_text = gemini_helper.stock_report_summary(self.item)
            self.finished.emit(ticker, name, result_text, "")
        except Exception as e:
            # boundary: the thread must always emit finished; the Gemini SDK raises arbitrary types.
            logger.warning("Gemini stock report failed for ticker=%s", ticker, exc_info=True)
            self.finished.emit(ticker, name, "", str(e))
