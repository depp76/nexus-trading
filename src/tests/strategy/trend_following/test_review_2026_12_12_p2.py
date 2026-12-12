"""Code review 2026-12-12, P2 strategy items (trend_following.md 9-36): SignalPicksThread
echoes its variant and cache generation; load_dataset refuses a pinned ticker list with
markets other than KOSPI; the research loader's listing goes through a public data.listing
function; a BM mix holding a price-only ETF is not labelled total return; research warns
about fill years outside the transaction-tax table."""
import unittest
from datetime import date
from unittest.mock import patch

import numpy as np
import polars as pl

from strategy.trend_following.costs import CostModel
from strategy.trend_following.research import ResearchRequest, run_research
from tests.strategy.trend_following.helpers import business_days, synthetic_dataset


class TestSignalPicksThreadEcho(unittest.TestCase):
    def _run(self, **patch_kw):
        from threads.strategy_threads import SignalPicksThread
        worker = SignalPicksThread([], "C2", generation=7)
        got = []
        worker.finished.connect(lambda *a: got.append(a))
        with patch("threads.strategy_threads.signal_api.run_picks", **patch_kw):
            worker.run()                         # synchronously, on this thread
        self.assertEqual(len(got), 1)
        return got[0]

    def test_success_echoes_variant_and_generation(self):
        picks, err, vid, gen = self._run(return_value="PICKS")
        self.assertEqual((picks, err, vid, gen), ("PICKS", "", "C2", 7))

    def test_failure_echoes_variant_and_generation(self):
        picks, err, vid, gen = self._run(side_effect=RuntimeError("boom"))
        self.assertEqual((picks, err, vid, gen), (None, "boom", "C2", 7))

    def test_generation_set_after_construction_is_echoed(self):
        from threads.strategy_threads import SignalPicksThread
        worker = SignalPicksThread([], "A0")
        worker.cache_generation = 3
        got = []
        worker.finished.connect(lambda *a: got.append(a))
        with patch("threads.strategy_threads.signal_api.run_picks", return_value=None):
            worker.run()
        self.assertEqual(got[0][2:], ("A0", 3))


class TestPinnedTickersAndMarkets(unittest.TestCase):
    def test_pinned_list_with_other_markets_is_refused_before_any_fetch(self):
        from strategy.trend_following import dataset as dsmod
        with patch.object(dsmod, "get_historical_data") as hist, \
                patch.object(dsmod, "record_holdout_open") as ledger:
            with self.assertRaises(ValueError):
                dsmod.load_dataset(date(2021, 1, 4), date(2022, 12, 30), tickers=["005930"],
                                   markets=("KOSPI", "KOSDAQ"))
        hist.assert_not_called()
        ledger.assert_not_called()

    def test_pinned_list_on_kospi_still_takes_the_pinned_path(self):
        from strategy.trend_following import dataset as dsmod
        with patch.object(dsmod, "_load_kospi_calendar", side_effect=RuntimeError("stop here")), \
                patch.object(dsmod, "_load_multi_market") as multi:
            with self.assertRaisesRegex(RuntimeError, "stop here"):
                dsmod.load_dataset(date(2021, 1, 4), date(2022, 12, 30), tickers=["005930"])
        multi.assert_not_called()


class TestListingSeam(unittest.TestCase):
    def test_dataset_imports_no_private_listing_reader(self):
        from strategy.trend_following import dataset as dsmod
        self.assertFalse(hasattr(dsmod, "_fetch_kr_listing_naver"))
        self.assertFalse(hasattr(dsmod, "_fetch_kr_listing_fdr_fallback"))

    def test_naver_failure_falls_back_to_fdr(self):
        from data import listing
        fdr_rows = [{"Code": "005930", "Name": "A", "Marcap": 1.0}]
        with patch.object(listing, "_fetch_kr_listing_naver", side_effect=RuntimeError("down")), \
                patch.object(listing, "_fetch_kr_listing_fdr_fallback", return_value=fdr_rows) as fdr:
            self.assertEqual(listing.get_kr_listing_ranked("KOSPI", 50), fdr_rows)
        fdr.assert_called_once_with("KOSPI", 50)

    def test_naver_rows_are_used_and_fdr_is_not_asked(self):
        from data import listing
        rows = [{"Code": "000660", "Name": "B", "Marcap": 2.0}]
        with patch.object(listing, "_fetch_kr_listing_naver", return_value=rows), \
                patch.object(listing, "_fetch_kr_listing_fdr_fallback") as fdr:
            self.assertEqual(listing.get_kr_listing_ranked("KOSDAQ", 10), rows)
        fdr.assert_not_called()

    def test_both_empty_is_an_empty_list(self):
        from data import listing
        with patch.object(listing, "_fetch_kr_listing_naver", return_value=[]), \
                patch.object(listing, "_fetch_kr_listing_fdr_fallback", return_value=None):
            self.assertEqual(listing.get_kr_listing_ranked("KOSPI", 10), [])


class TestBenchmarkMixTotalReturn(unittest.TestCase):
    def _bm(self, markets):
        from strategy.trend_following import dataset as dsmod
        days = business_days(date(2021, 1, 4), 30)
        frame = pl.DataFrame({"Date": days, "Open": np.full(30, 100.0), "High": np.full(30, 101.0),
                              "Low": np.full(30, 99.0), "Close": np.full(30, 100.0),
                              "Volume": np.full(30, 1e6)})
        with patch.object(dsmod, "get_historical_data", return_value=frame):
            return dsmod._load_market_benchmarks(markets, "2021-01-04", date(2021, 3, 1), None, None)

    def test_kosdaq_price_etf_makes_the_mix_price_only(self):
        frames, tr, missing = self._bm(("KOSPI", "KOSDAQ"))
        self.assertEqual(set(frames), {"278530", "229200"})
        self.assertFalse(tr)
        self.assertEqual(missing, [])

    def test_kospi_tr_and_us_etfs_stay_total_return(self):
        _, tr, _ = self._bm(("KOSPI", "NASDAQ", "NYSE"))
        self.assertTrue(tr)

    def test_research_names_the_price_only_etfs(self):
        ds = synthetic_dataset()
        ds.info["bm_is_total_return"] = False
        ds.info["bm_price_only"] = ["229200"]
        res = run_research(ds, ResearchRequest(start=date(2021, 1, 4), variant_ids=("A0",),
                                               cost_multipliers=(1.0,), run_event_study=False))
        self.assertTrue(any("price-only ETF series (229200)" in w for w in res.warnings))
        self.assertFalse(any("KODEX 200TR unavailable" in w for w in res.warnings))

    def test_kospi_fallback_warning_is_unchanged(self):
        ds = synthetic_dataset()
        ds.info["bm_is_total_return"] = False
        res = run_research(ds, ResearchRequest(start=date(2021, 1, 4), variant_ids=("A0",),
                                               cost_multipliers=(1.0,), run_event_study=False))
        self.assertTrue(any("KODEX 200TR unavailable" in w for w in res.warnings))


class TestTaxTableCoverage(unittest.TestCase):
    def test_years_outside_the_table(self):
        cm = CostModel()
        self.assertEqual(cm.years_outside_tax_table([2019, 2020, 2021, 2024, 2027]), [2019, 2020, 2027])
        self.assertEqual(cm.years_outside_tax_table(range(2021, 2027)), [])
        self.assertEqual(CostModel(tax_table={}).years_outside_tax_table([2019]), [])

    def test_rate_for_an_untabled_year_is_unchanged(self):
        cm = CostModel()
        self.assertEqual(cm.tax_rate(date(2019, 6, 3), "KOSPI"), cm.tax_rate(date(2021, 6, 3), "KOSPI"))

    def test_research_warns_for_a_window_before_2021(self):
        ds = synthetic_dataset(first_day=date(2019, 1, 2), start=date(2020, 1, 2))
        res = run_research(ds, ResearchRequest(start=date(2020, 1, 2), variant_ids=("A0",),
                                               cost_multipliers=(1.0,), run_event_study=False))
        tax = [w for w in res.warnings if w.startswith("Transaction tax")]
        self.assertEqual(len(tax), 1)
        self.assertIn("2020", tax[0])
        self.assertNotIn("2021", tax[0].split(";")[0])

    def test_no_tax_warning_inside_the_development_window(self):
        ds = synthetic_dataset()
        res = run_research(ds, ResearchRequest(start=date(2021, 1, 4), variant_ids=("A0",),
                                               cost_multipliers=(1.0,), run_event_study=False))
        self.assertFalse(any(w.startswith("Transaction tax") for w in res.warnings))


if __name__ == "__main__":
    unittest.main()
