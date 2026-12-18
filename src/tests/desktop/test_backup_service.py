"""tests/test_backup_service.py — services/backup.py (roadmap 4-1 step 1, 2026-12-17):
the automatic backup as a Qt-free function (the desktop's AutoBackupThread calls it),
its once-a-day schedule and the web server's backup loop."""
import os
import unittest


import services.backup as backup
import trade_db


def _prepare(with_settings=True):
    """A portfolio.db with one trade and a settings file, in the test's own folder."""
    trade_db.init_db()
    trade_db.upsert_trade({"company": "A", "market": "KOSPI", "buy_date": "2026-01-02", "buy_price": 100.0,
                           "qty": 1.0, "buy_amount": 100.0})
    if with_settings:
        with open(backup.CUSTOM_SETTINGS_FILE, "w", encoding="utf-8") as f:
            f.write('{"markets": ["KOSPI"]}')


def _archive() -> list:
    return sorted(os.listdir(backup.ARCHIVE_DIR)) if os.path.isdir(backup.ARCHIVE_DIR) else []


class TestRunBackup(unittest.TestCase):


    def test_the_desktop_thread_calls_the_service(self):
        from threads.fetch_threads import AutoBackupThread
        _prepare()
        heard = []
        thread = AutoBackupThread()
        thread.backup_done.connect(heard.append)
        thread.run()                                                   # in this thread: no event loop needed
        self.assertEqual(len(_archive()), 1)
        self.assertEqual(len(heard), 1)
        self.assertIn(os.path.join("archive", _archive()[0]), heard[0])
        self.assertTrue(heard[0].startswith("자동 백업 완료"))


if __name__ == "__main__":
    unittest.main()
