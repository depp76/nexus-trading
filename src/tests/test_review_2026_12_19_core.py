"""tests/test_review_2026_12_19_core.py — code review/gemini.md 2026-12-19 fixes outside the
strategy package: the TWR divisor floor (portfolio/assets_calc.chain_twr), app_settings telling
a file it cannot read just now from a corrupt one, and trade_db._immediate not masking the
original error with a ROLLBACK that has nothing to roll back."""
import json
import os
import sqlite3
import unittest
from unittest.mock import patch

import app_settings
import paths
import trade_db
from portfolio.assets_calc import chain_twr


def _row(s: float, flow: float, accruing: float) -> dict:
    return {"securities": s, "flow": flow, "fx": None, "accruing": accruing}


class TestChainTwrDivisor(unittest.TestCase):
    def test_negative_accruing_never_lets_a_zero_divisor_through(self):
        # Day 3: prev_s 0 with accruing -5 put the guarded base at 5 while the divisor
        # (prev_s + inflow) was 0 -> ZeroDivisionError before the fix.
        daily = [_row(100.0, 100.0, 0.0), _row(0.0, 0.0, -5.0), _row(10.0, 0.0, -5.0)]
        out = chain_twr(daily)
        self.assertEqual([r["twr"] for r in out], [0.0, 0.0, 0.0])

    def test_negative_accruing_never_flips_the_growth_sign(self):
        # prev_s -3 (a gap in the records) with accruing -10: guarded base 7, divisor -3.
        daily = [_row(100.0, 100.0, 0.0), _row(-3.0, 0.0, -10.0), _row(10.0, 0.0, 0.0)]
        out = chain_twr(daily)
        self.assertTrue(all(r["twr"] > -1.0 for r in out))
        self.assertEqual(out[2]["twr"], out[1]["twr"])

    def test_an_ordinary_day_still_chains(self):
        out = chain_twr([_row(100.0, 100.0, 0.0), _row(110.0, 0.0, 0.0)])
        self.assertAlmostEqual(out[1]["twr"], 0.10)


def _file_text() -> str:
    with open(paths.APP_SETTINGS_FILE, encoding="utf-8") as f:
        return f.read()


class TestAppSettingsUnavailable(unittest.TestCase):
    def setUp(self):
        self.assertTrue(app_settings.set_value("ui/language", "en"))
        self.assertTrue(app_settings.set_value("trading_history/deposit", "7,000"))
        self.before = _file_text()

    def tearDown(self):
        folder = os.path.dirname(paths.APP_SETTINGS_FILE)
        for name in os.listdir(folder):
            if name.startswith("app_settings.json"):
                os.remove(os.path.join(folder, name))

    def _aside(self) -> list[str]:
        folder = os.path.dirname(paths.APP_SETTINGS_FILE)
        return [n for n in os.listdir(folder) if n.startswith("app_settings.json.corrupt-")]

    def test_a_permission_error_is_no_corrupt_file(self):
        real_open = open

        def fake_open(file, *args, **kwargs):
            if file == paths.APP_SETTINGS_FILE and not args and kwargs.get("encoding") == "utf-8":
                raise PermissionError("locked")
            return real_open(file, *args, **kwargs)

        with patch("builtins.open", side_effect=fake_open), \
                self.assertLogs("app_settings", level="WARNING"):
            self.assertFalse(app_settings.set_value("ui/language", "ko"))
        self.assertEqual(_file_text(), self.before)          # nothing written, nothing lost
        self.assertEqual(self._aside(), [])                  # and nothing put aside
        self.assertEqual(json.loads(self.before), {"ui/language": "en", "trading_history/deposit": "7,000"})

    def test_a_read_during_the_error_gives_defaults(self):
        with patch("builtins.open", side_effect=PermissionError("locked")), \
                self.assertLogs("app_settings", level="WARNING"):
            self.assertEqual(app_settings.load(), {})

    def test_a_corrupt_file_that_cannot_be_put_aside_is_not_written_over(self):
        with open(paths.APP_SETTINGS_FILE, "w", encoding="utf-8") as f:
            f.write("{not json")
        with patch("app_settings.os.replace", side_effect=OSError("busy")), \
                self.assertLogs("app_settings", level="WARNING"):
            self.assertFalse(app_settings.set_value("ui/language", "ko"))
        self.assertEqual(_file_text(), "{not json")

    def test_invalid_utf8_still_counts_as_corrupt(self):
        with open(paths.APP_SETTINGS_FILE, "wb") as f:
            f.write(b"\xff\xfe{")
        with self.assertLogs("app_settings", level="WARNING"):
            self.assertTrue(app_settings.set_value("ui/language", "ko"))
        self.assertEqual(len(self._aside()), 1)
        self.assertEqual(json.loads(_file_text()), {"ui/language": "ko"})


class TestImmediateRollback(unittest.TestCase):
    def test_the_original_error_is_not_masked(self):
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE TABLE t (x INTEGER)")
            with self.assertRaises(ValueError):
                with trade_db._immediate(conn):
                    conn.execute("INSERT INTO t VALUES (1)")
                    conn.execute("ROLLBACK")      # as SQLite does itself after some errors
                    raise ValueError("original")
            self.assertFalse(conn.in_transaction)
        finally:
            conn.close()

    def test_an_error_still_rolls_back(self):
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE TABLE t (x INTEGER)")
            with self.assertRaises(ValueError):
                with trade_db._immediate(conn):
                    conn.execute("INSERT INTO t VALUES (1)")
                    raise ValueError("boom")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM t").fetchone()[0], 0)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
