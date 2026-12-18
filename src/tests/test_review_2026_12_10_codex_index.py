"""Regression tests for code review/codex.md of 2026-12-10, second file (docs/ui.md
8.132): the forward EPS of Naver's annual table, and the index ratios' sums."""
import unittest
from unittest.mock import MagicMock, patch


from data import market
from data.collectors import naver
from data.quotes import Quote
from services.index_valuation import MIN_MEMBERS, apply_index_valuation, summed_ratio


def _reply(payload, status=200):
    return MagicMock(status_code=status, json=MagicMock(return_value=payload))


def _annual(eps, bps):
    return {"financeInfo": {
        "trTitleList": [{"key": "202512", "title": "2025.12.", "isConsensus": "N"},
                        {"key": "202612", "title": "2026.12.", "isConsensus": "Y"}],
        "rowList": [{"title": t, "columns": {"202512": {"value": "1"}, "202612": {"value": v}}}
                    for t, v in (("EPS", eps), ("BPS", bps))]}}


def _summary(feps):
    return {"totalInfos": [{"code": "eps", "value": "1,000원"}, {"code": "bps", "value": "5,000원"},
                           {"code": "cnsPer", "value": "N/A"}, {"code": "cnsEps", "value": feps}]}


# code -> (the summary page's 추정EPS, the annual table's EPS); the two real cases and a covered stock.
_STOCKS = {"042700": ("N/A", "2,761"), "302440": ("N/A", "-982"), "005930": ("45,460원", "45,460")}


class TestAnnualEps(unittest.TestCase):
    def setUp(self):
        naver._BOOK_DAY_CACHE.clear()
        self.addCleanup(naver._BOOK_DAY_CACHE.clear)

    def _rows(self):
        def get(url, **_):
            code = url.split("/stock/")[1].split("/")[0]
            feps, annual = _STOCKS[code]
            return _reply(_annual(annual, "9,387") if url.endswith("/annual") else _summary(feps))
        listing = [{"Code": c, "Name": c, "Marcap": 1e12} for c in _STOCKS]
        quotes = {c: Quote(100_000.0, 100_000.0, None, "naver") for c in _STOCKS}
        with patch.object(naver._NAVER_SESSION, "get", side_effect=get), \
                patch.object(market, "_kr_listing", return_value=listing), \
                patch.object(market, "get_kr_quotes", return_value=quotes):
            return {r["ticker"]: r for r in market.fetch_index_members("KOSPI", 3)}

    def test_a_missing_summary_estimate_comes_from_the_annual_table(self):
        rows = self._rows()
        self.assertEqual({c: r["eps_forward"] for c, r in rows.items()},
                         {"042700": 2761.0, "302440": -982.0, "005930": 45460.0})
        self.assertEqual((rows["042700"]["forward_per"], rows["302440"]["forward_per"]), (36.2, -101.8))
        self.assertEqual({c: r["eps_forward_annual"] for c, r in rows.items()},
                         {"042700": "2026.12", "302440": "2026.12", "005930": None})
        self.assertEqual(rows["042700"]["bps_forward"], 9387.0)

    def test_both_count_in_the_index_earnings(self):
        rows = self._rows()
        members = [dict(rows[c], ticker=f"{c}{i}") for c in ("042700", "302440") for i in range(25)]
        per, used = summed_ratio(members, "eps_forward", 1)
        self.assertEqual((per, used), (round(200_000 / (2761 - 982), 1), 50))


def _stock(i, cap=1000.0, price=100.0, **kw):
    return {"ticker": str(i), "market": "KOSPI", "currency": "₩", "price": price, "cap_price": price,
            "market_cap": cap, **kw}


class TestIndexSums(unittest.TestCase):
    def _index(self, rows):
        index = {"ticker": "^KS11", "is_index": True}
        apply_index_valuation([index] + rows)
        return index


    def test_a_pbr_that_rounds_to_zero_still_counts(self):
        rows = [_stock(i, bps_trailing=100.0) for i in range(MIN_MEMBERS - 1)]
        rows.append(_stock("low", cap=4000.0, price=4.0, bps_trailing=1000.0, trailing_pbr=0.0))
        index = self._index(rows)
        self.assertEqual(index["pbr_basis"]["n"], MIN_MEMBERS)
        self.assertEqual(index["trailing_pbr"], round((49 * 1000 + 4000) / (49 * 1000 + 1_000_000), 2))


if __name__ == "__main__":
    unittest.main()
