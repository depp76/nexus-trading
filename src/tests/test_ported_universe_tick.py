"""tests/test_ported_universe_tick.py -- services.universe's 60-second refresh
(refresh_quotes), the switched-off markets' members (index_members) and the full
load (load_universe) tested without Qt.

Ported on 2026-12-18 from desktop tests that reached this code only through
threads/universe_threads.py (UniverseLightweightFetchThread, IndexMembersThread,
AllDataFetchThread). UniverseLightweightFetchThread copies each row
(`dict(item)`), calls refresh_quotes on the copies and emits them, with
`failed(error)` first when the error is not ""; `_refresh` below does the same.
Each test names the desktop test it was ported from. No network."""
import threading
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import polars as pl

from data import indicators
from data.quotes import Quote
from services import universe

WED, THU = date(2026, 12, 9), date(2026, 12, 10)
KST = ZoneInfo("Asia/Seoul")


def _together(n):
    """A function each of `n` concurrent callers must reach before any goes on."""
    barrier = threading.Barrier(n, timeout=5)
    return lambda: barrier.wait()


def _refresh(rows):
    """What UniverseLightweightFetchThread.run does: (the refreshed copies, the error)."""
    data = [dict(item) for item in rows]
    error = universe.refresh_quotes(data, on_status=lambda text: None)
    return data, error


def _settled_tick(rows, quotes, now, answers):
    """One tick at `now` (KST) with get_kr_quotes answering `quotes` and
    fetch_historical_changes answering from `answers` (a dict: every call; a
    list: in turn). (refreshed rows, how many changes were computed)."""
    real = indicators.session_settled
    changes_patch = (dict(return_value=answers) if isinstance(answers, dict) else dict(side_effect=answers))
    with patch("data_fetcher.get_kr_quotes", return_value=quotes), \
            patch("data_fetcher.attach_market_pulse"), patch("data_fetcher.refresh_close_only_rows"), \
            patch("data_fetcher.session_settled", side_effect=lambda tk, d: real(tk, d, now)), \
            patch.object(indicators, "_session_clock", return_value=now.replace(tzinfo=None)), \
            patch("data_fetcher.fetch_historical_changes", **changes_patch) as changes:
        data, error = _refresh(rows)
    return data, changes.call_count


class TestAtrCatchUp(unittest.TestCase):
    """code review/codex.md 2026-12-16 on the ATR period choice (docs/ui.md 8.181)."""

    def _old_row(self, **kw):
        return {"ticker": "005930", "market": "KOSPI", "price": 100.0, "currency": "₩", "market_cap": 1e12,
                "cap_price": 100.0, "quote_day": THU.isoformat(),
                "changes": {"1d": 1.0, "reversal": {"date": WED.isoformat(), "code": 0},
                            "atr": {"date": WED.isoformat()}},
                **kw}

    def _full(self, day):
        return {"1d": 2.0, "reversal": {"date": day, "code": 0}, "atr": {"date": day}, "atr14": {"date": day}}

    def test_1_a_failed_catch_up_keeps_the_old_changes_and_retries(self):
        """Ported from tests.desktop.test_atr_period.TestReviewCodex.
        test_1_a_failed_catch_up_keeps_the_old_changes_and_retries."""
        noon = datetime(2026, 12, 10, 12, 0, tzinfo=KST)
        quotes = {"005930": Quote(100.0, 100.0, THU, "naver")}
        row = self._old_row(reversal_day=THU.isoformat())
        (row,), calls = _settled_tick([row], quotes, noon, [{"1d": None}])          # no bars: defaults only
        self.assertEqual(calls, 1)
        self.assertEqual((row["changes"]["1d"], row["changes"]["atr"]), (1.0, {"date": WED.isoformat()}))
        self.assertEqual(row["reversal_day"], THU.isoformat())                      # as it was
        (row,), calls = _settled_tick([row], quotes, noon, [self._full(WED.isoformat())])   # tried again, filled
        self.assertEqual((calls, row["changes"]["atr14"]), (1, {"date": WED.isoformat()}))


class TestReversalAfterTheClose(unittest.TestCase):

    def _row(self, **kw):
        return {"ticker": "005930", "market": "KOSPI", "price": 100.0, "currency": "₩", "market_cap": 1e12,
                "cap_price": 100.0, "quote_day": THU.isoformat(),
                "changes": {"1d": 1.0, "reversal": {"date": WED.isoformat(), "code": 0}}, **kw}

    def test_reversal_is_brought_up_once_after_the_close(self):
        """Ported from tests.desktop.test_review_2026_12_10_gemini.TestTick.
        test_reversal_is_brought_up_once_after_the_close (docs/ui.md 8.129)."""
        quotes = {"005930": Quote(100.0, 100.0, THU, "naver")}
        answer = {"1d": 1.0, "reversal": {"date": THU.isoformat(), "code": 1}}
        evening = datetime(2026, 12, 10, 20, 45, tzinfo=KST)
        (row,), calls = _settled_tick([self._row()], quotes, evening - timedelta(hours=1), answer)
        self.assertEqual((calls, row["changes"]["reversal"]["date"]), (0, WED.isoformat()))
        (row,), calls = _settled_tick([row], quotes, evening, answer)
        self.assertEqual((calls, row["changes"]["reversal"]["code"]), (1, 1))
        self.assertEqual(row["reversal_day"], THU.isoformat())
        # A session the pattern cannot be judged on is not asked again either.
        row["changes"] = {"reversal": None}
        self.assertEqual(_settled_tick([row], quotes, evening, answer)[1], 0)


def _history(end: date, last_two) -> pl.DataFrame:
    dates, d = [], end
    while len(dates) < 70:
        if d.weekday() < 5:
            dates.append(d)
        d -= timedelta(days=1)
    dates.reverse()
    closes = [3.7] * 68 + list(last_two)
    return pl.DataFrame({"Date": dates, "Close": closes, "Open": closes, "High": closes, "Low": closes,
                         "Volume": [0.0] * 70})


class TestKr3yTick(unittest.TestCase):
    ROW = {"ticker": "KR3YT", "is_index": True, "is_bond": True, "price": 3.683, "usd_price": 3.683,
           "currency": "%", "change_mode": "bp", "changes": {"1d": -1.9}}

    def test_a_new_session_at_the_last_close_recomputes_the_change(self):
        """Ported from tests.desktop.test_kr3y_live.TestLightweightTick.
        test_a_new_session_at_the_last_close_recomputes_the_change: 12-09 ended at
        3.656 (-2.7 bp); 12-10 opens at 3.656: the price is the same, the session is
        not, so 1d is 0 bp, not the last session's -2.7 (code review 2026-12-09)."""
        row = dict(self.ROW, price=3.656, usd_price=3.656, changes={"1d": -2.7}, quote_day="2026-12-09")
        history = _history(date(2026, 12, 9), [3.683, 3.656])
        with patch("data_fetcher.get_kr3y_quote", return_value=(3.656, date(2026, 12, 10))), \
                patch("data_fetcher.attach_market_pulse", return_value=False), \
                patch("data.indicators.get_historical_data", return_value=history), \
                patch("data.indicators.datetime") as mdt:
            mdt.now.return_value = datetime(2026, 12, 10, 9, 1)
            (new,), error = _refresh([row])
        self.assertEqual(error, "")
        self.assertEqual(new["quote_day"], "2026-12-10")
        self.assertAlmostEqual(new["changes"]["1d"], 0.0, places=6)


def _lightweight_rows():
    return [{"ticker": "005930", "market": "KOSPI", "price": 100.0, "changes": {}},
            {"ticker": "000660", "market": "KOSPI", "price": 200.0, "changes": {}},
            {"ticker": "AAPL", "market": "NASDAQ 100", "price": 1400.0, "usd_price": 1.0, "currency": "$",
             "changes": {}},
            {"ticker": "^KS11", "is_index": True, "price": 1.0, "pulse": {"old": 1}},
            {"ticker": "VKOSPI", "is_index": True, "price": 20.0}]


class TestLightweightTickAtOnce(unittest.TestCase):
    """Ported from tests.desktop.test_perf_2026_12_12_data.TestLightweightTickAtOnce
    (code review/gemini.md 2026-12-12 P0: the sources asked at once)."""

    def _run(self, rows, **patches):
        import data_fetcher
        defaults = {
            "get_kr_quotes": lambda codes, nxt=False: {c: Quote(150.0, 150.0, None, "naver") for c in codes},
            "get_kr_index_prices": lambda symbols: {"^KS11": 2.0},
            "fetch_us_quotes": lambda tickers: {"AAPL": (2.0, None)},
            "get_kr3y_quote": lambda: None,
            "fetch_historical_changes": lambda t, p, df_pd=None, mode="pct", quote_date=None: {"for": (t, p)},
            "refresh_close_only_rows": lambda rs: False,
            "attach_market_pulse": lambda rs: False,
            # Not patched in the desktop test (a US row's dividend-unadjusted closes
            # were asked of Yahoo for real); patched here so no test reaches the network.
            "get_valuation_history": lambda ticker, start: None,
        }
        defaults.update(patches)
        with patch.multiple(data_fetcher, **{k: MagicMock(side_effect=v) for k, v in defaults.items()}):
            data, error = _refresh(rows)
        got = {"data": data}
        if error:
            got["error"] = error
        return got

    def test_a_failed_side_call_is_logged_and_keeps_what_it_wrote(self):
        """Ported from ...test_a_failed_side_call_is_logged_and_keeps_what_it_wrote."""
        def pulse(rows):
            next(r for r in rows if r["ticker"] == "^KS11")["pulse"] = {"part": 1}
            raise RuntimeError("bug")
        with self.assertLogs("services.universe", "WARNING") as logs:
            got = self._run(_lightweight_rows(), attach_market_pulse=pulse)
        self.assertNotIn("error", got)
        by = {r["ticker"]: r for r in got["data"]}
        self.assertEqual(by["^KS11"]["pulse"], {"part": 1})
        self.assertTrue(any("Market pulse failed" in line for line in logs.output))
        # The index row's change follows its quote, and its usd_price with it.
        self.assertEqual(by["^KS11"]["usd_price"], 2.0)
        self.assertEqual(by["^KS11"]["changes"], {"for": ("^KS11", 2.0)})
        self.assertEqual(by["AAPL"]["changes"], {"for": ("AAPL", 2.0)})

    def test_a_failed_quote_stage_writes_no_side_result(self):
        """Ported from ...test_a_failed_quote_stage_writes_no_side_result."""
        def pulse(rows):
            for r in rows:
                if r["ticker"] == "^KS11":
                    r["pulse"] = {"new": 1}
        got = self._run(_lightweight_rows(), get_kr_quotes=RuntimeError("down"), attach_market_pulse=pulse)
        self.assertEqual(got["error"], "down")
        by = {r["ticker"]: r for r in got["data"]}
        self.assertEqual(by["^KS11"]["pulse"], {"old": 1})
        self.assertEqual(by["005930"]["price"], 100.0)

    def test_the_changes_are_computed_at_once_and_one_failure_stays_apart(self):
        """Ported from ...test_the_changes_are_computed_at_once_and_one_failure_stays_apart."""
        meet = _together(2)

        def changes(ticker, price, df_pd=None, mode="pct", quote_date=None):
            meet()
            if ticker == "000660":
                raise RuntimeError("bug")
            return {"for": ticker}
        rows = [r for r in _lightweight_rows() if not r.get("is_index")]
        got = self._run(rows, fetch_historical_changes=changes, fetch_us_quotes=lambda t: {})
        by = {r["ticker"]: r for r in got["data"]}
        self.assertEqual(by["005930"]["changes"], {"for": "005930"})
        self.assertEqual(by["000660"]["changes"], {})
        self.assertEqual(by["000660"]["price"], 150.0)                # the price is still written


class TestIndexMembersAtOnce(unittest.TestCase):

    def test_the_markets_are_asked_at_once_and_a_failure_kept_apart(self):
        """Ported from tests.desktop.test_perf_2026_12_12_data.TestIndexMembersAtOnce.
        test_the_thread_asks_the_markets_at_once_and_keeps_a_failure_apart."""
        meet = _together(2)

        def members(market_name, top_n):
            meet()
            if market_name == "KOSDAQ":
                raise RuntimeError("bug")
            return [{"ticker": "AAPL"}]
        with patch("services.universe.fetch_index_members", side_effect=members):
            got = universe.index_members(["KOSPI", "KOSDAQ"])
        self.assertEqual(got, {"KOSPI": [{"ticker": "AAPL"}], "KOSDAQ": []})


class TestLoadUniverse(unittest.TestCase):

    def test_the_us_market_waits_for_the_indices_and_korea_does_not(self):
        """docs/ui.md 8.243: both ask Yahoo, and the 518 names must not crowd the indices out."""
        import threading
        order, korea = [], threading.Event()

        def indices():
            self.assertTrue(korea.wait(5))           # KOSPI started beside the indices
            order.append("Indices")
            return [{"ticker": "^IXIC", "is_index": True}]

        def market(name, _n, _cb):
            order.append(name)
            if name == "KOSPI":
                korea.set()
            return [{"ticker": name, "market": name}]
        with patch("data_fetcher.fetch_major_indices_as_stocks", side_effect=indices), \
                patch("services.universe.fetch_market_data", side_effect=market):
            rows, failed = universe.load_universe(("KOSPI", "US"))
        self.assertEqual((order, failed), (["KOSPI", "Indices", "US"], []))
        self.assertEqual([r["ticker"] for r in rows], ["^IXIC", "KOSPI", "US"])

    def test_a_failed_index_step_keeps_the_markets(self):
        """Ported from tests.desktop.test_speed_2026_11.TestIndicesRunAlongsideMarkets.
        test_a_failed_index_step_keeps_the_markets: AllDataFetchThread emitted
        failed(text, ["Indices"]) and the markets' rows (all three since 2026-12-26)."""
        with patch("data_fetcher.fetch_major_indices_as_stocks", side_effect=RuntimeError("down")), \
                patch("services.universe.fetch_market_data",
                      side_effect=lambda m, n, cb: [{"ticker": m, "market": m}]), \
                self.assertLogs("services.universe", level="WARNING"):
            rows, failed = universe.load_universe()
        self.assertEqual([x["ticker"] for x in rows], ["KOSPI", "KOSDAQ", "US"])
        self.assertEqual(failed, ["Indices"])
        self.assertEqual(universe.failed_parts_text(failed), "데이터 없음: Indices")


if __name__ == "__main__":
    unittest.main()
