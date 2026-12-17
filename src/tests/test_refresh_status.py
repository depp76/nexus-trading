"""tests/test_refresh_status.py — auto-refresh failure reporting and the
Universe heatmap legend (docs/ui.md 8.7).

UniverseLightweightFetchThread imports its fetch functions from the
`data_fetcher` facade inside run(), so these tests patch the facade names
(the project's usual rule is to patch the implementation modules; here the
facade binding is the one the thread actually calls).
"""
import pytest
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

from data.collectors.naver import NaverQuote
from threads.universe_threads import UniverseLightweightFetchThread
from ui.common import refresh_state

app = QApplication.instance() or QApplication([])

_KR = [{"ticker": "005930", "market": "KOSPI", "price": 100.0, "changes": {}}]


def _run(thread):
    failures, finished = [], []
    thread.failed.connect(failures.append)
    thread.finished_all.connect(finished.append)
    thread.run()   # synchronous: signals are delivered directly
    return failures, finished


class TestLightweightFailure(unittest.TestCase):
    def test_no_quotes_is_a_failure(self):
        with patch("data_fetcher.get_kr_quotes", return_value={}):
            failures, finished = _run(UniverseLightweightFetchThread(_KR))
        self.assertEqual(failures, ["시세를 받지 못함 (Naver/KIS/Yahoo)"])
        self.assertEqual(len(finished), 1)   # finished_all still fires (table keeps its data)

    def test_exception_is_a_failure(self):
        with patch("data_fetcher.get_kr_quotes", side_effect=ConnectionError("timed out")):
            failures, _ = _run(UniverseLightweightFetchThread(_KR))
        self.assertEqual(failures, ["timed out"])

    def test_quotes_received_is_not_a_failure(self):
        with patch("data_fetcher.get_kr_quotes",
                   return_value={"005930": NaverQuote(100.0, 100.0, None)}):
            failures, finished = _run(UniverseLightweightFetchThread(_KR))
        self.assertEqual(failures, [])
        self.assertEqual(len(finished), 1)


@pytest.mark.ui
class TestUniverseForwardsFailure(unittest.TestCase):
    def test_failed_tick_keeps_sync_time_and_reports_reason(self):
        from ui.universe_tab import UniverseTab
        with patch.object(UniverseTab, "refresh_data"), \
             patch("ui.universe_tab.safe_load_json", return_value=None):
            tab = UniverseTab()
        reasons, syncs, statuses = [], [], []
        tab.refresh_failed.connect(reasons.append)
        tab.sync_time_changed.connect(syncs.append)
        tab.status_text_changed.connect(statuses.append)
        tab._on_universe_lightweight_failed("no quotes received (Naver/Yahoo)")
        tab._on_universe_lightweight_loaded(list(tab.all_data))
        self.assertEqual(reasons, ["no quotes received (Naver/Yahoo)"])
        self.assertEqual(syncs, [])                       # last good update time is kept
        self.assertTrue(statuses and statuses[-1].startswith("자동 갱신 실패"))
        # the next good tick clears it
        tab._on_universe_lightweight_loaded(list(tab.all_data))
        self.assertEqual(len(syncs), 1)
        self.assertEqual(len(reasons), 1)


class TestRefreshState(unittest.TestCase):
    NOW = datetime(2026, 10, 25, 10, 0, 0)

    def state(self, sync_ago=None, fail_ago=None):
        sync = None if sync_ago is None else self.NOW - timedelta(seconds=sync_ago)
        fail = None if fail_ago is None else (self.NOW - timedelta(seconds=fail_ago), "boom")
        return refresh_state(sync, fail, self.NOW, 60000)[0]

    def test_states(self):
        self.assertEqual(self.state(), "waiting")
        self.assertEqual(self.state(sync_ago=30), "ok")
        self.assertEqual(self.state(sync_ago=121), "late")
        # An active failure shows even after a later success elsewhere; only
        # the failing source's own success clears it (RefreshFailures).
        self.assertEqual(self.state(sync_ago=60, fail_ago=1), "failed")
        self.assertEqual(self.state(sync_ago=1, fail_ago=60), "failed")
        self.assertEqual(self.state(fail_ago=5), "failed")

    @pytest.mark.ui
    def test_failed_tooltip_has_time_and_reason(self):
        _, tip = refresh_state(None, (self.NOW, "boom"), self.NOW, 60000)
        self.assertEqual(tip, "10:00:00 갱신 실패: boom")


class TestHeatLegend(unittest.TestCase):
    def test_text_follows_column_scales(self):
        from ui.heat_legend import HeatLegend
        from ui.universe_columns import COLUMNS
        scale = {c.key: c.scale for c in COLUMNS}
        text = HeatLegend.scale_text()
        self.assertIn(f"등락 ±{scale['chg']:g}%", text)
        self.assertIn(f"±{scale['w1']:g}%", text)
        self.assertIn(f"MA Div 100 ±{scale['ma20div']:g}", text)

    @pytest.mark.ui
    def test_universe_footer_shows_legend(self):
        from ui.universe_tab import UniverseTab
        with patch.object(UniverseTab, "refresh_data"), \
             patch("ui.universe_tab.safe_load_json", return_value=None):
            tab = UniverseTab()
        self.assertGreater(tab.heat_legend.sizeHint().width(), tab.heat_legend.BAR_W)


class TestRefreshFailures(unittest.TestCase):
    def test_per_source_clear(self):
        from ui.common import RefreshFailures
        t0, t1 = datetime(2026, 10, 25, 9, 0), datetime(2026, 10, 25, 9, 1)
        f = RefreshFailures()
        self.assertIsNone(f.active())
        f.fail("Trading Universe", "no quotes", t0)
        f.fail("Trading History", "prices: timed out", t1)
        at, text = f.active()
        self.assertEqual(at, t1)
        self.assertEqual(text, "Trading History: prices: timed out; Trading Universe: no quotes")
        f.clear("Trading Universe")              # a Universe success does not clear History
        self.assertEqual(f.active()[1], "Trading History: prices: timed out")
        f.clear("Trading History")
        self.assertIsNone(f.active())


class TestRealtimePriceFailure(unittest.TestCase):
    def _run(self, **patches):
        from threads.realtime import RealtimePriceThread
        t = RealtimePriceThread(["005930"], [])
        failures, fetched = [], []
        t.failed.connect(failures.append)
        t.prices_fetched.connect(lambda prices, complete: fetched.append(prices))
        with patch("data_fetcher.get_kr_prices", **patches):
            t.run()
        return failures, fetched

    @pytest.mark.ui
    def test_no_quotes(self):
        failures, fetched = self._run(return_value={})
        self.assertEqual(failures, ["시세를 받지 못함 (Naver/KIS/Yahoo)"])
        self.assertEqual(fetched, [{}])

    def test_exception_no_longer_kills_the_thread_silently(self):
        failures, fetched = self._run(side_effect=OSError("KIS key folder missing"))
        self.assertEqual(failures, ["KIS key folder missing"])
        self.assertEqual(fetched, [{}])

    def test_ok(self):
        failures, _ = self._run(return_value={"005930": 70000.0})
        self.assertEqual(failures, [])


class TestFullRefreshFailure(unittest.TestCase):
    def _tab(self):
        from ui.universe_tab import UniverseTab
        with patch.object(UniverseTab, "refresh_data"), \
             patch("ui.universe_tab.safe_load_json", return_value=None):
            return UniverseTab()

    def _row(self, ticker, market):
        return {"ticker": ticker, "name": ticker, "market": market, "price": 1.0, "changes": {}}

    @pytest.mark.ui
    def test_failed_market_keeps_previous_rows_and_reports(self):
        tab = self._tab()
        tab._prev_data = [self._row("A", "KOSPI"), self._row("B", "KOSDAQ"), self._row("^KS11", "Index")]
        reasons, syncs = [], []
        tab.refresh_failed.connect(reasons.append)
        tab.sync_time_changed.connect(syncs.append)
        tab._on_full_refresh_failed("no data for KOSDAQ", ["KOSDAQ"])
        with patch.object(tab, "_save_universe_cache") as save, \
             patch.object(tab, "load_custom_settings"):
            tab.custom_settings = {"deleted": [], "added": []}
            tab.on_finished_all([self._row("A2", "KOSPI"), self._row("^KS11", "Index")])
        tickers = {x["ticker"] for x in tab.all_data}
        self.assertEqual(tickers, {"A2", "^KS11", "B"})   # KOSDAQ's old row kept, KOSPI replaced
        self.assertEqual(reasons, ["전체 갱신: no data for KOSDAQ"])
        self.assertEqual(syncs, [])
        save.assert_called_once()

    @pytest.mark.ui
    def test_rows_stay_while_a_full_refresh_runs(self):
        # Code review fable 2026-12-08 ui 3: refresh_data emptied all_data and
        # each market refilled it, so a double-click or a market switched off
        # mid-refresh read a partial list (and could save it).
        from ui.universe_tab import UniverseTab
        tab = self._tab()
        rows = [self._row("A", "KOSPI"), self._row("B", "KOSDAQ")]
        tab.all_data = list(rows)
        with patch("ui.universe_tab.AllDataFetchThread"):
            UniverseTab.refresh_data(tab)
        self.assertEqual(tab.all_data, rows)
        with patch("ui.universe_tab.stale_sender", return_value=False):
            tab.on_market_loaded("KOSPI", [self._row("A2", "KOSPI")])
        self.assertEqual(tab.all_data, rows)

    @pytest.mark.ui
    def test_empty_table_never_overwrites_the_cache(self):
        tab = self._tab()
        tab.all_data = []
        with patch("ui.universe_tab.atomic_save_json") as save:
            tab._save_universe_cache()
        save.assert_not_called()

    @pytest.mark.ui
    def test_thread_reports_failed_parts(self):
        from threads.universe_threads import AllDataFetchThread
        t = AllDataFetchThread()
        failures = []
        t.failed.connect(lambda reason, parts: failures.append((reason, parts)))
        with patch("data_fetcher.fetch_major_indices_as_stocks", return_value=[{"ticker": "^KS11"}]), \
             patch("threads.universe_threads.fetch_market_data",
                   side_effect=lambda m, n, cb: [{"ticker": "A"}] if m == "KOSPI" else []):
            t.run()
        self.assertEqual(failures, [("데이터 없음: KOSDAQ", ["KOSDAQ"])])

    def test_thread_fetches_only_the_given_markets_and_dedupes_us_names(self):
        """docs/ui.md 2.1: only switched-on markets are fetched; a name in
        both NASDAQ 100 and S&P500 is one row, under NASDAQ 100."""
        from threads.universe_threads import AllDataFetchThread
        t = AllDataFetchThread(markets=["S&P500", "NASDAQ 100"], include_indices=False)
        asked = []
        done = []
        t.finished_all.connect(done.append)
        rows = {"NASDAQ 100": [{"ticker": "AAPL", "market": "NASDAQ 100"}],
                "S&P500": [{"ticker": "AAPL", "market": "S&P500"}, {"ticker": "JPM", "market": "S&P500"}]}
        with patch("data_fetcher.fetch_major_indices_as_stocks") as indices, \
             patch("threads.universe_threads.fetch_market_data",
                   side_effect=lambda m, n, cb: asked.append(m) or rows[m]):
            t.run()
        indices.assert_not_called()
        self.assertEqual(sorted(asked), ["NASDAQ 100", "S&P500"])
        self.assertEqual([(x["ticker"], x["market"]) for x in done[0]],
                         [("AAPL", "NASDAQ 100"), ("JPM", "S&P500")])
        self.assertEqual(done[0][0]["also_in"], ["S&P500"])                  # its other market, kept
        self.assertEqual(AllDataFetchThread().markets, ("KOSPI", "KOSDAQ"))   # default: KR only


if __name__ == "__main__":
    unittest.main()
