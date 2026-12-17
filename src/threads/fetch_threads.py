"""threads/fetch_threads.py — the app-level threads: AutoBackupThread (the
start-up copy of portfolio.db and the settings files, services.backup) and
GeminiStockReportThread (the per-stock AI report).

The chart, Universe and account threads that lived here were split out on
2026-12-03 (code review gemini.md #1) into threads/chart_threads.py,
threads/universe_threads.py and threads/account_threads.py.
"""
import logging

from PyQt6.QtCore import QThread, pyqtSignal

from i18n import tr
from services import backup as backup_service

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Auto-backup thread (runs on app start)
# ---------------------------------------------------------------------------
class AutoBackupThread(QThread):
    """Copies portfolio.db (trades + asset snapshots) and the settings files
    into archive/auto_<timestamp>/ on every app start, then prunes old
    automatic backups beyond services.backup.AUTO_BACKUP_MAX_KEEP.

    The work is services.backup.run_backup (Qt-free since 2026-12-17, roadmap 4-1:
    the web server runs the same function once a day); this thread only calls it
    off the UI thread, so startup is never blocked by disk I/O, and emits the status
    line. A safety net for normal runtime use, not a replacement for git.
    """
    backup_done = pyqtSignal(str)  # short status message for the shown tab's footer row

    def run(self):
        try:
            result = backup_service.run_backup()
            if result is None:
                return  # nothing to back up yet (e.g. very first run)
            self.backup_done.emit(tr(f"자동 백업 완료: {result.rel_dest}",
                                     f"Auto-backup complete: {result.rel_dest}"))
        except Exception:
            # boundary: a failed backup must never affect startup; logged with traceback.
            logger.warning("Auto-backup failed", exc_info=True)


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
