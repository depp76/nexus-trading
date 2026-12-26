"""docs/ui.md 8.131: the index rows' PER / PBR for markets that are switched off,
their uncolored cells and the forward ratio's tooltip."""
import unittest
from unittest.mock import patch


from services.index_valuation import MIN_MEMBERS, apply_index_valuation


def _row(ticker, market="US", cap=1000.0, eps=10.0, feps=20.0, pbr=2.0, indices=("S&P500",), **kw):
    return {"ticker": ticker, "name": ticker, "market": market, "indices": list(indices), "currency": "$", "price": 100.0, "usd_price": 100.0,
            "cap_price": 100.0, "market_cap": cap, "eps_trailing": eps, "eps_forward": feps,
            "bps_trailing": 100.0 / pbr, "changes": {}, **kw}


def _members(n=MIN_MEMBERS, **kw):
    return [_row(f"M{i}", **kw) for i in range(n)]


def _index(ticker="^GSPC"):
    return {"ticker": ticker, "name": ticker, "is_index": True, "market": "Index", "price": 5000.0, "changes": {}}


class TestApply(unittest.TestCase):
    def test_given_members_stand_in_for_an_off_market(self):
        index = _index()
        overlap = [_row(f"N{i}", eps=1.0) for i in range(MIN_MEMBERS)]
        apply_index_valuation([index] + overlap, {"US": _members()})
        self.assertEqual((index["trailing_per"], index["forward_per"], index["trailing_pbr"]), (10.0, 5.0, 2.0))

    def test_an_off_market_not_fetched_yet_is_empty(self):
        index = _index()
        overlap = [_row(f"N{i}", cap=2000.0) for i in range(MIN_MEMBERS)]
        apply_index_valuation([index] + overlap, {"US": []})
        self.assertIsNone(index["trailing_per"])

    def test_the_us_market_s_rows_are_split_by_their_index(self):
        """docs/ui.md 8.242: a name in both indices counts for both, an added one for neither."""
        sp, ndx = _index(), _index("^NDX")
        both = _members(cap=1000.0, eps=10.0, indices=("S&P500", "NASDAQ 100"))
        only = [_row(f"S{i}", cap=1000.0, eps=5.0) for i in range(MIN_MEMBERS)]
        apply_index_valuation([sp, ndx, *both, *only, _row("ADDED", cap=1e9, eps=1.0, indices=())])
        self.assertEqual((ndx["trailing_per"], ndx["per_basis"]["n"]), (10.0, MIN_MEMBERS))
        self.assertEqual((sp["trailing_per"], sp["per_basis"]["n"]), (13.3, 2 * MIN_MEMBERS))

    def test_forward_basis_compares_the_same_companies(self):
        index = _index()
        apply_index_valuation([index] + _members(cap=3000.0, eps=5.0) + [_row("X", cap=50000.0, feps=None)])
        basis = index["per_basis"]
        self.assertEqual((basis["fn"], basis["f_trailing"], basis["f_share"]), (MIN_MEMBERS, 20.0, 0.75))


class TestFetch(unittest.TestCase):

    def test_kr_members_and_a_failure(self):
        from data import market
        from data.quotes import Quote
        with patch.object(market, "_kr_listing", return_value=[{"Code": "005930", "Name": "S", "Marcap": 1000}]), \
                patch.object(market, "get_kr_quotes", return_value={"005930": Quote(110.0, 100.0, None, "naver")}), \
                patch.object(market, "fetch_historical_changes", side_effect=AssertionError("no daily bars")), \
                patch.object(market, "fetch_naver_per_batch", return_value={"005930": {"eps": 10.0, "bps": 50.0}}), \
                patch.object(market, "fetch_naver_annual_consensus_batch", return_value={}):
            (row,) = market.fetch_index_members("KOSPI", 500)
        self.assertEqual((row["cap_price"], row["eps_trailing"], row["bps_trailing"]), (100.0, 10.0, 50.0))
        with patch.object(market, "fetch_us_index_members", side_effect=OSError("down")):
            self.assertEqual(market.fetch_index_members("US", 620), [])


if __name__ == "__main__":
    unittest.main()
