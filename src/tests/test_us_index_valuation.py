"""docs/ui.md 8.245: the US indices' PER / PBR from Yahoo alone -- an ETF's holdings for the
trailing ones, the constituents' next-year consensus for fPER."""
import unittest
from unittest.mock import MagicMock, patch

import requests

from data.collectors import naver, yahoo
from portfolio.dashboard_calc import pbr_tip
from services import universe
from services.index_valuation import (
    MIN_MEMBERS, US_INDEX_SOURCES, apply_index_valuation, merge_us_valuation, us_valuation, us_valuation_complete,
)

DAY = "2026-12-26"
ETFS = {"SPY": (22.23, 4.89), "ONEQ": (23.52, 6.395), "QQQ": (24.74, 7.505), "DIA": (19.68, 5.248)}


def _member(name, price=100.0, eps=5.0, cap=1000.0, indices=("S&P500",)):
    return {"ticker": name, "name": name, "currency": "$", "price": price, "usd_price": price, "cap_price": price,
            "market_cap": cap, "eps_forward": eps, "indices": list(indices)}


def _members():
    dow = [_member(f"D{i}", price=100.0 + i, eps=5.0, indices=("S&P500", "NASDAQ 100", "Dow Jones")) for i in range(30)]
    return dow + [_member(f"M{i}", indices=("S&P500", "NASDAQ 100")) for i in range(MIN_MEMBERS)]


class TestValuation(unittest.TestCase):
    def test_every_index_from_its_own_source(self):
        got = us_valuation(ETFS, _members(), DAY)
        self.assertEqual((got["^IXIC"]["trailing_per"], got["^IXIC"]["trailing_pbr"]), (23.5, 6.39))
        self.assertNotIn("forward_per", got["^IXIC"])
        # A price average: 30 prices (100..129) over 30 EPS, whatever the caps.
        self.assertEqual(got["^DJI"]["forward_per"], round(sum(range(100, 130)) / 150, 1))
        self.assertEqual(got["^GSPC"]["fn"], 30 + MIN_MEMBERS)
        self.assertTrue(us_valuation_complete(got))

    def test_the_dow_needs_all_thirty(self):
        members = _members()
        members[0]["eps_forward"] = None
        got = us_valuation(ETFS, members, DAY)
        self.assertNotIn("forward_per", got["^DJI"])
        self.assertFalse(us_valuation_complete(got))

    def test_a_company_with_two_share_classes_counts_once(self):
        two = [_member("GOOGL", cap=5000.0, eps=50.0), _member("GOOG", cap=4900.0, eps=50.0)]
        for r in two:
            r["name"] = "Alphabet Inc."
        got = us_valuation({}, _members() + two, DAY)
        self.assertEqual(got["^GSPC"]["fn"], 31 + MIN_MEMBERS)

    def test_what_did_not_come_keeps_its_last_value_and_day(self):
        old = us_valuation(ETFS, _members(), "2026-12-20")
        merged = merge_us_valuation(old, us_valuation({"SPY": (25.0, 5.0)}, [], DAY))
        spx = merged["^GSPC"]
        self.assertEqual((spx["trailing_per"], spx["etf_day"], spx["forward_per"], spx["f_day"]),
                         (25.0, DAY, old["^GSPC"]["forward_per"], "2026-12-20"))
        self.assertEqual(merged["^NDX"], old["^NDX"])

    def test_the_rows(self):
        rows = [{"ticker": t, "is_index": True} for t in (*US_INDEX_SOURCES, "^SOX")]
        self.assertEqual(len(apply_index_valuation(rows, {"US": us_valuation(ETFS, _members(), DAY)})), 4)
        by = {r["ticker"]: r for r in rows}
        self.assertEqual((by["^DJI"]["trailing_per"], by["^DJI"]["trailing_pbr"], by["^DJI"]["forward_pbr"]), (19.7, 5.25, None))
        self.assertIsNone(by["^IXIC"]["forward_per"])
        self.assertNotIn("trailing_per", by["^SOX"])
        self.assertEqual(pbr_tip(rows, "^GSPC"), "tPBR 4.89 (SPY ETF 보유 종목 기준, Yahoo)")


class TestFetch(unittest.TestCase):
    def test_the_etf_s_holdings_not_its_nav(self):
        answer = {"SPY": {"equityHoldings": {"priceToEarnings": 0.04498, "priceToBook": 0.2045}},
                  "DIA": {"topHoldings": {"equityHoldings": {"priceToEarnings": 20.0, "priceToBook": 5.0}}},
                  "QQQ": {"equityHoldings": {"priceToEarnings": 0.04, "priceToBook": 0}}, "ONEQ": "No data"}
        with patch.object(yahoo, "_yq_modules", return_value=answer):
            got = yahoo.fetch_etf_ratios(["SPY", "ONEQ", "QQQ", "DIA"])
        self.assertEqual({k: tuple(round(x, 2) for x in v) for k, v in got.items()},
                         {"SPY": (22.23, 4.89), "DIA": (20.0, 5.0)})

    def test_the_dow_list_is_thirty_names_or_none(self):
        def names(n):
            return MagicMock(json=lambda: {"stocks": [{"symbolCode": f"S{i}"} for i in range(n)]})
        with patch.object(naver._NAVER_SESSION, "get", return_value=names(30)):
            self.assertEqual(len(naver.fetch_dow_symbols()), 30)
        for bad in ({"return_value": names(29)}, {"side_effect": requests.ConnectionError("down")}):
            with patch.object(naver._NAVER_SESSION, "get", **bad), self.assertLogs("data.collectors.naver", "WARNING"):
                self.assertEqual(naver.fetch_dow_symbols(), [])

    def test_saved_and_kept_when_yahoo_is_down(self):
        with patch.object(universe, "fetch_etf_ratios", return_value=ETFS), \
                patch.object(universe, "fetch_index_members", return_value=_members()):
            first, complete = universe.index_members(["US"])["US"]
        self.assertTrue(complete)
        self.assertEqual(universe.load_us_valuation(), first)
        with patch.object(universe, "fetch_etf_ratios", side_effect=RuntimeError("down")), \
                patch.object(universe, "fetch_index_members", return_value=[]), \
                self.assertLogs("services.universe", "WARNING"):
            self.assertEqual(universe.us_index_valuation(), (first, False))


if __name__ == "__main__":
    unittest.main()
