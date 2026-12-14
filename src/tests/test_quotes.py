"""tests/test_quotes.py — the live-quote provider chain (docs/ui.md 8.102)."""
import datetime as dt
import unittest
from unittest.mock import patch

import requests

from data import quotes
from data.collectors.naver import NaverQuote


def _naver(prices):
    return {c: NaverQuote(p, p, dt.date(2026, 12, 8)) for c, p in prices.items()}


class TestChain(unittest.TestCase):

    def setUp(self):
        quotes.reset()
        self.addCleanup(quotes.reset)
        self.now = [1000.0]
        p = patch("data.quotes.time.monotonic", side_effect=lambda: self.now[0])
        p.start()
        self.addCleanup(p.stop)
        p = patch("data.krx_calendar.is_krx_session_open", return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def _run(self, naver, kis=None, codes=("005930",)):
        with patch("data.collectors.naver.fetch_naver_realtime_quotes", **naver) as nv, \
                patch("data.collectors.kis.fetch_kis_multi_quotes", **(kis or {"return_value": {}})) as ks:
            got = quotes.get_kr_quotes(list(codes), nxt=True)
        return got, nv.call_count, ks.call_count

    def test_naver_first(self):
        got, nv, ks = self._run({"return_value": _naver({"005930": 100.0})})
        self.assertEqual(got["005930"], quotes.Quote(100.0, 100.0, dt.date(2026, 12, 8), "naver"))
        self.assertEqual((nv, ks), (1, 0))
        self.assertEqual(quotes.provider_status(), [])

    def test_kis_answers_in_the_same_call_when_naver_has_nothing(self):
        got, nv, ks = self._run({"return_value": {}}, {"return_value": {"005930": (101.0, 100.0)}})
        self.assertEqual(got, {"005930": quotes.Quote(101.0, 100.0, None, "kis")})
        status = quotes.provider_status()
        self.assertEqual([s[:3] for s in status], [("stock", "naver", "kis")])

    def test_a_naver_error_is_a_failure_too(self):
        got, _nv, ks = self._run({"side_effect": requests.ConnectionError("blocked")},
                                 {"return_value": {"005930": (101.0, 100.0)}})
        self.assertEqual(got["005930"].source, "kis")

    def test_a_naver_failure_is_logged_as_naver_s(self):
        """8.164: kis_error_text worded every network error "KIS connection failed"."""
        with self.assertLogs("data.quotes", "INFO") as logs:
            self._run({"side_effect": requests.ConnectionError("Connection aborted.")},
                      {"side_effect": requests.ConnectionError("refused")})
        naver_line = next(line for line in logs.output if "stock naver failed" in line)
        self.assertIn("ConnectionError: Connection aborted.", naver_line)
        self.assertNotIn("KIS", naver_line)
        self.assertTrue(any("stock kis failed: KIS connection failed" in line for line in logs.output))

    def test_some_codes_missing_is_not_a_failure(self):
        got, nv, ks = self._run({"return_value": _naver({"005930": 100.0})}, codes=("005930", "000001"))
        self.assertEqual(list(got), ["005930"])
        self.assertEqual(ks, 0)

    def test_three_failures_skip_naver_until_the_retry_time(self):
        kis_ok = {"return_value": {"005930": (101.0, 100.0)}}
        for _ in range(quotes.FAILS_TO_SKIP):
            self._run({"side_effect": requests.ConnectionError("down")}, kis_ok)
        _got, nv, ks = self._run({"return_value": _naver({"005930": 100.0})}, kis_ok)
        self.assertEqual((nv, ks), (0, 1))                       # put aside: not even asked
        self.now[0] += quotes.RETRY_AFTER_S
        got, nv, ks = self._run({"return_value": _naver({"005930": 100.0})}, kis_ok)
        self.assertEqual((nv, ks, got["005930"].source), (1, 0, "naver"))   # back after one success
        self.assertEqual(quotes.provider_status(), [])

    def test_a_provider_put_aside_is_retried_when_the_rest_fail(self):
        # Naver put aside, then KIS fails in the same call: Naver is asked once more
        # rather than answering nothing for RETRY_AFTER_S.
        kis_ok = {"return_value": {"005930": (101.0, 100.0)}}
        for _ in range(quotes.FAILS_TO_SKIP):
            self._run({"side_effect": requests.ConnectionError("down")}, kis_ok)
        got, nv, ks = self._run({"return_value": _naver({"005930": 100.0})},
                                {"side_effect": requests.Timeout("down")})
        self.assertEqual((nv, ks, got["005930"].source), (1, 1, "naver"))
        self.assertEqual(quotes.provider_status(), [])
        _got, nv, ks = self._run({"return_value": _naver({"005930": 100.0})}, kis_ok)
        self.assertEqual((nv, ks), (1, 0))                       # back in use after the success

    def test_a_provider_put_aside_that_fails_again_gives_nothing(self):
        kis_ok = {"return_value": {"005930": (101.0, 100.0)}}
        for _ in range(quotes.FAILS_TO_SKIP):
            self._run({"side_effect": requests.ConnectionError("down")}, kis_ok)
        got, nv, ks = self._run({"side_effect": requests.ConnectionError("down")},
                                {"side_effect": requests.Timeout("down")})
        self.assertEqual((got, nv, ks), ({}, 1, 1))
        _got, nv, ks = self._run({"return_value": _naver({"005930": 100.0})}, kis_ok)
        self.assertEqual((nv, ks), (0, 1))                       # still put aside

    def test_one_code_without_a_quote_does_not_put_naver_aside(self):
        # A suspended / delisted single code answers {} from both (code review/gemini.md
        # 2026-12-08 P1): no failure is counted, so a many-code call still asks Naver.
        for _ in range(quotes.FAILS_TO_SKIP + 1):
            got, nv, ks = self._run({"return_value": {}}, codes=("999999",))
            self.assertEqual((got, nv, ks), ({}, 1, 1))
        _got, nv, ks = self._run({"return_value": _naver({"005930": 100.0, "000660": 50.0})},
                                 codes=("005930", "000660"))
        self.assertEqual((nv, ks), (1, 0))

    def test_an_empty_answer_for_many_codes_still_counts(self):
        for _ in range(quotes.FAILS_TO_SKIP):
            self._run({"return_value": {}}, {"return_value": {"005930": (1.0, 1.0)}}, codes=("005930", "000660"))
        _got, nv, ks = self._run({"return_value": _naver({"005930": 100.0})},
                                 {"return_value": {"005930": (1.0, 1.0)}}, codes=("005930", "000660"))
        self.assertEqual((nv, ks), (0, 1))

    def test_every_provider_failing_gives_nothing(self):
        got, nv, ks = self._run({"return_value": {}}, {"side_effect": requests.Timeout("down")})
        self.assertEqual((got, nv, ks), ({}, 1, 1))

    def test_no_codes_asks_nobody(self):
        got, nv, ks = self._run({"return_value": {}}, codes=())
        self.assertEqual((got, nv, ks), ({}, 0, 0))

    def test_kis_nxt_only_outside_the_krx_session(self):
        with patch("data.collectors.naver.fetch_naver_realtime_quotes", return_value={}), \
                patch("data.collectors.kis.fetch_kis_multi_quotes", return_value={"005930": (1.0, 1.0)}) as ks:
            quotes.get_kr_quotes(["005930"], nxt=True)                   # session open (setUp)
            with patch("data.krx_calendar.is_krx_session_open", return_value=False):
                quotes.get_kr_quotes(["005930"], nxt=True)
            quotes.get_kr_quotes(["005930"])
        self.assertEqual([c.args[1] for c in ks.call_args_list], [False, True, False])

    def test_index_aliases_and_fallback(self):
        with patch("data.collectors.naver.fetch_naver_realtime_index_prices", return_value={}), \
                patch("data.collectors.kis.fetch_kis_index_prices", return_value={"KOSPI": 5300.0}):
            got = quotes.get_kr_index_prices(("^KS11",))
        self.assertEqual(got, {"KOSPI": 5300.0, "^KS11": 5300.0, "KS11": 5300.0})
        self.assertEqual([s[:3] for s in quotes.provider_status()], [("index", "naver", "kis")])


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
