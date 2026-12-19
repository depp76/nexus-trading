"""tests/test_valuation_history.py — the closes Total Assets and the split
test value holdings with (docs/ui.md 8.60): split-adjusted, not
dividend-adjusted, so a later ex-dividend day does not change a past week.
No network: yfinance and the fetchers are patched."""
import datetime as dt
import unittest
from unittest.mock import MagicMock, patch

import pandas as pd
import polars as pl

import data.cache as dcache
import data.history as dh
from portfolio.assets_calc import build, reconcile_snapshots


def _reset_hist_cache():
    dcache._HIST_CACHE.clear()
    dcache._HIST_CACHE_FETCHED_AT.clear()


def _yahoo_frame(closes: dict, adj: float = 1.0) -> pd.DataFrame:
    """A yfinance .history(auto_adjust=False) frame: Close as listed, Adj Close lower."""
    idx = pd.DatetimeIndex(list(closes), tz="America/New_York", name="Date")
    return pd.DataFrame({"Open": list(closes.values()), "Close": list(closes.values()),
                         "Adj Close": [c * adj for c in closes.values()]}, index=idx)


class TestGetValuationHistory(unittest.TestCase):

    def setUp(self):
        _reset_hist_cache()
        self.addCleanup(_reset_hist_cache)

    def test_kr_code_is_get_historical_data_unchanged(self):
        frame = pl.DataFrame({"Date": [dt.date(2026, 1, 5)], "Close": [70000.0]})
        with patch("data.history._fetch_historical_uncached", return_value=frame) as fetch, \
                patch("data.history._fetch_unadjusted_uncached") as raw:
            got = dh.get_valuation_history("005930", "2026-01-01")
        self.assertEqual(got["Close"].to_list(), [70000.0])
        fetch.assert_called_once_with("005930", "2026-01-01")
        raw.assert_not_called()

    def test_us_ticker_asks_yahoo_for_unadjusted_closes(self):
        ticker = MagicMock()
        ticker.history.return_value = _yahoo_frame({"2026-06-18": 303.85, "2026-06-22": 303.58}, adj=0.998)
        with patch("yfinance.Ticker", return_value=ticker) as make, \
                patch("data.history._fetch_historical_uncached") as adjusted:
            got = dh.get_valuation_history("BRK.B", "2026-06-01")
        make.assert_called_once_with("BRK-B")
        self.assertIs(ticker.history.call_args.kwargs["auto_adjust"], False)
        self.assertEqual(ticker.history.call_args.kwargs["start"], "2026-06-01")
        self.assertEqual(got["Close"].to_list(), [303.85, 303.58])          # Close, not Adj Close
        self.assertEqual([str(d) for d in got["Date"]], ["2026-06-18", "2026-06-22"])
        adjusted.assert_not_called()

    def test_cached_under_its_own_key(self):
        """The chart's adjusted frame and the valuation frame of one ticker never mix."""
        today = dt.date.today()
        adjusted = pl.DataFrame({"Date": [today], "Close": [99.0]})
        raw = pl.DataFrame({"Date": [today], "Close": [100.0]})
        with patch("data.history._fetch_historical_uncached", return_value=adjusted) as f_adj, \
                patch("data.history._fetch_unadjusted_uncached", return_value=raw) as f_raw:
            for _ in range(2):
                self.assertEqual(dh.get_historical_data("QQQM", "2026-01-01")["Close"].to_list(), [99.0])
                self.assertEqual(dh.get_valuation_history("QQQM", "2026-01-01")["Close"].to_list(), [100.0])
        f_adj.assert_called_once()
        f_raw.assert_called_once()
        self.assertIn(("QQQM", "2026-01-01"), dcache._HIST_CACHE)
        self.assertIn(("QQQM", "2026-01-01", "valuation"), dcache._HIST_CACHE)

    def test_failed_unadjusted_fetch_falls_back_to_the_adjusted_series(self):
        adjusted = pl.DataFrame({"Date": [dt.date(2026, 6, 18)], "Close": [303.0]})
        with patch("yfinance.Ticker", side_effect=RuntimeError("yahoo down")), \
                patch("data.history._fetch_historical_uncached", return_value=adjusted):
            with self.assertLogs("data.history", level="WARNING"):
                got = dh.get_valuation_history("QQQM", "2026-06-01")
        self.assertEqual(got["Close"].to_list(), [303.0])
        self.assertNotIn(("QQQM", "2026-06-01", "valuation"), dcache._HIST_CACHE)   # an empty frame is not cached

    def test_facade_exports_it(self):
        import data_fetcher
        self.assertIs(data_fetcher.get_valuation_history, dh.get_valuation_history)


def _kr_frame(closes: dict) -> pl.DataFrame:
    """A Naver-shaped KR daily frame (Date as pl.Date, prices as floats)."""
    days = [dt.date.fromisoformat(d) for d in closes]
    vals = [float(v) for v in closes.values()]
    return pl.DataFrame({"Date": days, "Open": vals, "High": vals, "Low": vals, "Close": vals,
                         "Volume": [1.0] * len(vals)})


class TestKrxClosesForHoldings(unittest.TestCase):
    """docs/ui.md 8.156: a KR holding is valued at KRX's close. Naver's bars are
    KRX's up to 2026-09-11 and combined KRX + NXT from 2026-09-14, so from then
    on the closes come from KIS's KRX-only ("J") daily bars."""

    def setUp(self):
        _reset_hist_cache()
        dh._EMPTY_AT.clear()
        self.addCleanup(_reset_hist_cache)
        self.naver = _kr_frame({"2026-09-10": 100, "2026-09-11": 101, "2026-12-10": 190_900, "2026-12-11": 179_500})

    def test_krx_bars_replace_the_combined_ones_from_the_boundary(self):
        krx = _kr_frame({"2026-12-10": 188_800, "2026-12-11": 175_900})
        with patch.object(dh, "get_historical_data", return_value=self.naver), \
                patch.object(dh, "get_kis_daily_history", return_value=krx) as kis:
            df = dh.get_valuation_history("005930", "2026-09-01", krx=True)
        kis.assert_called_once_with("005930", "2026-09-14", market="J")
        self.assertEqual(dict(zip((str(d) for d in df["Date"]), df["Close"])),
                         {"2026-09-10": 100.0, "2026-09-11": 101.0, "2026-12-10": 188_800.0, "2026-12-11": 175_900.0})
        self.assertEqual(df.schema, self.naver.schema)

    def test_without_krx_or_for_an_early_sale_naver_stands(self):
        with patch.object(dh, "get_historical_data", return_value=self.naver), \
                patch.object(dh, "get_kis_daily_history") as kis:
            df = dh.get_valuation_history("005930", "2026-09-01")
        kis.assert_not_called()
        self.assertEqual(df["Close"].to_list()[-1], 179_500.0)

    def test_a_kis_failure_keeps_the_combined_closes(self):
        with patch.object(dh, "get_historical_data", return_value=self.naver), \
                patch.object(dh, "get_kis_daily_history", side_effect=RuntimeError("no KIS")), \
                self.assertLogs("data.history", "WARNING"):
            df = dh.get_valuation_history("005930", "2026-09-01", krx=True)
        self.assertEqual(df["Close"].to_list()[-1], 179_500.0)

    def test_a_kis_failure_keeps_the_held_krx_bars_and_backs_off(self):
        # Review fable 2026-12-13 data #2: a raise dropped the cached KRX bars
        # (the build re-valued every day since 2026-09-14 at the combined
        # closes) and KIS was asked again on every 60-second tick.
        krx = _kr_frame({"2026-12-10": 188_800, "2026-12-11": 175_900})
        key = ("005930", "2026-09-14", "krx")
        with patch.object(dh, "get_historical_data", return_value=self.naver), \
                patch.object(dh, "get_kis_daily_history", return_value=krx):
            dh.get_valuation_history("005930", "2026-09-01", krx=True)
        dcache._HIST_CACHE_FETCHED_AT[key] = dt.datetime(2026, 1, 1)        # stale now
        with patch.object(dh, "get_historical_data", return_value=self.naver), \
                patch.object(dh, "get_kis_daily_history", side_effect=RuntimeError("EGW00201")) as kis, \
                self.assertLogs("data.history", "WARNING"):
            first = dh.get_valuation_history("005930", "2026-09-01", krx=True)
            again = dh.get_valuation_history("005930", "2026-09-01", krx=True)
        self.assertEqual(kis.call_count, 1)                                  # not on the next tick
        for df in (first, again):
            self.assertEqual(df["Close"].to_list()[-2:], [188_800.0, 175_900.0])

    def test_a_day_kis_lacks_keeps_naver_s_bar(self):
        krx = _kr_frame({"2026-12-10": 188_800})
        with patch.object(dh, "get_historical_data", return_value=self.naver), \
                patch.object(dh, "get_kis_daily_history", return_value=krx):
            df = dh.get_valuation_history("005930", "2026-09-01", krx=True)
        self.assertEqual(df["Close"].to_list(), [100.0, 101.0, 188_800.0, 179_500.0])


class TestUniverseUsRowsArePriceMoves(unittest.TestCase):
    """Trading Universe's US stock rows read the listed closes too (docs/ui.md
    8.154): JPM's 120D was -8.49 % on the dividend-adjusted closes for a -9.35 %
    price move, and NVDA's 52-week high 238.86 for a traded 239.24."""

    def test_staged_bulk_frame_serves_the_valuation_history(self):
        _reset_hist_cache()
        self.addCleanup(_reset_hist_cache)
        frame = pl.DataFrame({"Date": [dt.date(2026, 12, 10)], "Close": [100.0]})
        held = set()
        dcache.yf_bulk_put(dh.valuation_bulk_key("JPM", "2025-01-01"), frame, held)
        self.addCleanup(dcache.yf_bulk_release, held)
        with patch("yfinance.Ticker", side_effect=AssertionError("no request")):
            self.assertIs(dh.get_valuation_history("JPM", "2025-01-01"), frame)
        self.assertTrue(dh.has_fresh_history("JPM", "2025-01-01", valuation=True))
        self.assertFalse(dh.has_fresh_history("JPM", "2025-01-01"))

    def test_single_add_reads_the_listed_closes(self):
        from data import market
        listed = pl.DataFrame({"Date": [dt.date(2026, 12, 10), dt.date(2026, 12, 11)], "Close": [330.0, 302.9]})
        with patch.object(market, "get_valuation_history", return_value=listed) as val, \
                patch.object(market, "get_historical_data", side_effect=AssertionError("adjusted series")):
            df, price = market._fetch_us_close("JPM")
        self.assertIs(df, listed)
        self.assertEqual(price, 302.9)
        self.assertEqual(val.call_args.args[0], "JPM")


class TestExDividendLeavesClosedWeeksAlone(unittest.TestCase):
    """The reason for the series: with dividend-adjusted closes every earlier
    close drops at an ex-dividend day and each closed week holding the stock
    differed from its snapshot (14 weeks of QQQM, 2026-W17..W30, by about
    45,000 won each). The listed closes of past days never change."""
    FLOWS = [{"id": 1, "date": "2026-04-20", "kind": "deposit", "amount": 5e6, "source": "manual"}]
    TRADES = [{"orig_key": "q", "ticker": "QQQM", "market": "US", "company": "QQQM", "buy_date": "2026-04-21",
               "buy_price": 392200.0, "qty": 10.0, "buy_amount": 3_922_000.0, "sell_date": "",
               "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0}]
    FX = {"2026-04-20": 1480.0, "2026-04-21": 1480.0, "2026-04-24": 1480.0, "2026-05-01": 1480.0}
    KOSPI = {d: 3000.0 for d in FX}
    LISTED = {"2026-04-21": 265.0, "2026-04-24": 268.0, "2026-05-01": 270.0}

    def _weekly(self, prices, snapshots=None, today="2026-05-11"):
        return build({"flows": self.FLOWS, "trades": self.TRADES, "prices": {"QQQM": prices}, "kospi": self.KOSPI,
                      "fx": self.FX, "snapshots": snapshots or {}}, today)

    def test_adjusted_closes_differ_after_a_dividend_and_listed_ones_do_not(self):
        first = self._weekly(self.LISTED)
        saved = {s["week"]: s for s in first["snapshot_new"]}
        self.assertEqual(len(saved), 2)                      # W17 and W18 are closed
        # Later, after an ex-dividend day: the listed closes of April are what they were.
        later = dict(self.LISTED, **{"2026-06-22": 280.0})
        self.assertEqual(self._weekly(later, saved, "2026-06-29")["snapshot_diffs"], {})
        # The dividend-adjusted series would have moved them (0.1%).
        adjusted = {d: c * 0.999 for d, c in self.LISTED.items()}
        weekly = self._weekly(adjusted, saved, "2026-06-29")["weekly"]
        _new, diffs = reconcile_snapshots(weekly, saved, "2026-06-29")
        self.assertEqual(sorted(diffs), sorted(saved))


class TestFallbackClosesFreezeNoWeek(unittest.TestCase):
    """Review fable 2026-12-13 money #3: a week valued at the combined closes
    because KIS gave no KRX ones is neither frozen nor held against its snapshot."""
    FLOWS = [{"id": 1, "date": "2026-11-30", "kind": "deposit", "amount": 5e6, "source": "manual"}]
    TRADES = [{"orig_key": "s", "ticker": "005930", "market": "KOSPI", "company": "삼성전자", "buy_date": "2026-12-01",
               "buy_price": 200_000.0, "qty": 10.0, "buy_amount": 2_000_000.0, "sell_date": "",
               "sell_price": 0.0, "sell_qty": 0.0, "sell_amount": 0.0}]
    DAYS = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]

    def _build(self, fallback, snapshots=None):
        return build({"flows": self.FLOWS, "trades": self.TRADES,
                      "prices": {"005930": {d: 200_000.0 for d in self.DAYS}},
                      "kospi": {d: 3000.0 for d in self.DAYS}, "fx": {}, "snapshots": snapshots or {},
                      "close_fallback": fallback}, "2026-12-13")

    def test_no_snapshot_and_no_diff_on_fallback_closes(self):
        self.assertEqual(len(self._build([])["snapshot_new"]), 1)
        got = self._build(["005930"])
        self.assertEqual(got["snapshot_new"], [])
        snap = dict(self._build([])["snapshot_new"][0], total=1.0)          # would differ
        self.assertEqual(self._build(["005930"], {snap["week"]: snap})["snapshot_diffs"], {})
        self.assertIn(snap["week"], self._build([], {snap["week"]: snap})["snapshot_diffs"])

    def test_the_data_layer_reports_the_fallback(self):
        _reset_hist_cache()
        dh._EMPTY_AT.clear()
        naver = _kr_frame({"2026-12-11": 179_500})
        with patch.object(dh, "get_historical_data", return_value=naver), \
                patch.object(dh, "get_kis_daily_history", side_effect=RuntimeError("down")), \
                self.assertLogs("data.history", "WARNING"):
            dh.get_valuation_history("005930", "2026-09-01", krx=True)
        self.assertIn("005930", dh.krx_fallback_codes())
        _reset_hist_cache()
        dh._EMPTY_AT.clear()
        with patch.object(dh, "get_historical_data", return_value=naver), \
                patch.object(dh, "get_kis_daily_history", return_value=_kr_frame({"2026-12-11": 175_900})):
            dh.get_valuation_history("005930", "2026-09-01", krx=True)
        self.assertNotIn("005930", dh.krx_fallback_codes())


class TestAdjustedFallbackFreezesNoWeek(unittest.TestCase):
    """docs/ui.md 8.201: a US lot valued at the dividend-adjusted closes because
    the listed ones could not be fetched freezes no week it is held in and is
    held against no snapshot. On 2026-12-18 such a run's QQQM weeks (W17..W30)
    were saved about 90,000 won low and then showed as 14 changed weeks."""
    FLOWS = [{"id": 1, "date": "2026-04-20", "kind": "deposit", "amount": 5e6, "source": "manual"}]
    TRADES = [{"orig_key": "q", "ticker": "QQQM", "market": "US", "company": "QQQM", "buy_date": "2026-04-21",
               "buy_price": 392200.0, "qty": 10.0, "buy_amount": 3_922_000.0, "sell_date": "2026-05-06",
               "sell_price": 400000.0, "sell_qty": 10.0, "sell_amount": 4_000_000.0}]
    DAYS = ["2026-04-20", "2026-04-21", "2026-04-24", "2026-05-01", "2026-05-06", "2026-05-08"]
    FX = {d: 1480.0 for d in DAYS}
    KOSPI = {d: 3000.0 for d in DAYS}
    CLOSES = {"2026-04-21": 265.0, "2026-04-24": 268.0, "2026-05-01": 270.0, "2026-05-06": 270.0}

    def _build(self, adjusted, snapshots=None):
        return build({"flows": self.FLOWS, "trades": self.TRADES, "prices": {"QQQM": self.CLOSES},
                      "kospi": self.KOSPI, "fx": self.FX, "snapshots": snapshots or {},
                      "adjusted_fallback": adjusted}, "2026-05-18")

    def test_held_weeks_are_neither_saved_nor_compared(self):
        listed = self._build([])
        saved = {s["week"]: s for s in listed["snapshot_new"]}
        self.assertEqual(sorted(saved), ["2026-W17", "2026-W18", "2026-W19"])
        got = self._build(["QQQM"])
        # W17 and W18 hold QQQM on their last day; W19 (sold on Wednesday) does not.
        self.assertEqual([s["week"] for s in got["snapshot_new"]], ["2026-W19"])
        low = {k: dict(v, total=v["total"] - 90_000.0) for k, v in saved.items()}
        self.assertEqual(sorted(self._build(["QQQM"], low)["snapshot_diffs"]), ["2026-W19"])
        self.assertEqual(sorted(self._build([], low)["snapshot_diffs"]), sorted(saved))

    def test_before_the_combined_bars_boundary_too(self):
        """Unlike the KR fallback (8.156), every held week counts: the adjustment
        lowers all the closes before an ex-dividend day, however old."""
        rows = {w["date"]: w["close_fallback"] for w in self._build(["QQQM"])["weekly"]}
        self.assertTrue(rows["2026-04-24"])
        self.assertFalse(rows["2026-05-08"])

    def test_the_data_layer_reports_the_fallback_by_start(self):
        adjusted = pl.DataFrame({"Date": [dt.date(2026, 6, 18)], "Close": [303.0]})
        _reset_hist_cache()
        self.addCleanup(_reset_hist_cache)
        dh._EMPTY_AT.clear()
        with patch("yfinance.Ticker", side_effect=RuntimeError("yahoo down")), \
                patch("data.history._fetch_historical_uncached", return_value=adjusted), \
                self.assertLogs("data.history", level="WARNING"):
            dh.get_valuation_history("QQQM", "2026-04-20")
        self.assertEqual(dh.adjusted_fallback_tickers("2026-04-20"), {"QQQM"})
        self.assertEqual(dh.adjusted_fallback_tickers("2025-12-01"), set())     # another caller's start
        _reset_hist_cache()
        dh._EMPTY_AT.clear()
        ticker = MagicMock()
        ticker.history.return_value = _yahoo_frame({"2026-06-18": 303.85})
        with patch("yfinance.Ticker", return_value=ticker):
            dh.get_valuation_history("QQQM", "2026-04-20")
        self.assertEqual(dh.adjusted_fallback_tickers("2026-04-20"), set())

    def test_the_row_s_note_says_why(self):
        from services import assets as svc
        built = self._build(["QQQM"])
        result = dict(built, today="2026-05-18", snapshots={})
        row = next(w for w in built["weekly"] if w["date"] == "2026-04-24")
        note, diff = svc._week_note(result, row)
        self.assertIn("대체 종가", note)
        self.assertIsNone(diff)

    def test_the_job_passes_it_on(self):
        import data_fetcher
        self.assertIs(data_fetcher.adjusted_fallback_tickers, dh.adjusted_fallback_tickers)


if __name__ == "__main__":
    unittest.main()
