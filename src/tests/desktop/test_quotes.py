"""tests/test_quotes.py — the live-quote provider chain (docs/ui.md 8.102)."""
import datetime as dt
import unittest


class TestHeaderLine(unittest.TestCase):

    def test_fallback_text_and_dot(self):
        from ui.common import fallback_text, refresh_state
        since = dt.datetime(2026, 12, 8, 14, 5)
        text = fallback_text([("stock", "naver", "kis", since)])
        self.assertEqual(text, "실시간 시세: Naver 실패 → KIS 사용 중 (14:05부터)")
        self.assertEqual(fallback_text([]), "")
        now = since + dt.timedelta(seconds=30)
        self.assertEqual(refresh_state(now, None, now, 60000, text), ("fallback", text))
        self.assertEqual(refresh_state(now, None, now, 60000, "")[0], "ok")
        failed = refresh_state(now, (now, "x"), now, 60000, text)[0]
        self.assertEqual(failed, "failed")                       # a real failure still wins


if __name__ == "__main__":
    unittest.main()
