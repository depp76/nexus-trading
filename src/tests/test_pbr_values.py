"""tPBR / fPBR (2026-11-30): Naver's BPS and consensus BPS for KR rows, Naver's
ratio for US rows (Yahoo's priceToBook is wrong for ADRs), the 60 s update,
the index rows' summed PBR and the table cells."""
import pytest
import unittest
from unittest.mock import MagicMock, patch


def _reply(status=200, payload=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload or {}
    return r


def _annual(bps_by_key, consensus_key="202612"):
    titles = [{"isConsensus": "N", "key": "202512"}]
    if consensus_key:
        titles.append({"isConsensus": "Y", "key": consensus_key})
    return {"financeInfo": {"trTitleList": titles, "rowList": [
        {"title": "EPS", "columns": {k: {"value": "1"} for k in bps_by_key}},
        {"title": "BPS", "columns": {k: {"value": v} for k, v in bps_by_key.items()}},
    ]}}


class _CacheReset(unittest.TestCase):
    def setUp(self):
        from data.collectors import naver
        naver._BOOK_DAY_CACHE.clear()
        naver._NAVER_US_CODES.clear()


class TestPbrFromBps(unittest.TestCase):
    def test_signed_and_rounded(self):
        from data.cache import pbr_from_bps
        self.assertEqual(pbr_from_bps(186600, 92903), 2.01)
        self.assertEqual(pbr_from_bps(108.8, -6.727), -16.17)

    def test_missing_or_zero_is_none(self):
        from data.cache import pbr_from_bps
        for price, bps in ((None, 1.0), (10.0, None), (10.0, 0), (0, 1.0), (float("nan"), 1.0)):
            self.assertIsNone(pbr_from_bps(price, bps), (price, bps))

    def test_fields_are_the_price_over_each_bps(self):
        from data.cache import pbr_fields
        kr = {"price": 200.0, "market_cap": 1000.0, "currency": "₩"}
        out = pbr_fields(kr, 100.0, 50.0)
        self.assertEqual((out["trailing_pbr"], out["forward_pbr"]), (2.0, 4.0))
        self.assertEqual((out["bps_trailing"], out["bps_forward"]), (100.0, 50.0))
        us = {"price": 1400.0 * 10, "usd_price": 10.0, "market_cap": 1e6, "currency": "$"}
        out = pbr_fields(us, -5.0, None)
        self.assertEqual(out["trailing_pbr"], -2.0)
        self.assertIsNone(out["forward_pbr"])


class TestNaverKrBook(_CacheReset):
    def test_integration_reads_bps(self):
        from data.collectors import naver
        infos = {"totalInfos": [{"code": "pbr", "value": "2.00배"}, {"code": "bps", "value": "92,903원"}]}
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply(payload=infos)):
            self.assertEqual(naver._fetch_naver_per_single("005930")[1]["bps"], 92903.0)

    def test_forward_figures_are_the_first_consensus_column(self):
        from data.collectors import naver
        reply = _reply(payload=_annual({"202512": "63,997", "202612": "108,332"}))
        with patch.object(naver._NAVER_SESSION, "get", return_value=reply):
            self.assertEqual(naver.fetch_naver_annual_consensus_batch(["005930"]), {"005930": {"period": "202612", "eps": 1.0, "bps": 108332.0}})

    def test_no_consensus_column_is_none(self):
        from data.collectors import naver
        reply = _reply(payload=_annual({"202512": "63,997"}, consensus_key=None))
        with patch.object(naver._NAVER_SESSION, "get", return_value=reply):
            self.assertEqual(naver.fetch_naver_annual_consensus_batch(["000001"]), {"000001": {}})

    def test_answers_are_kept_for_the_day_failures_are_not(self):
        from data.collectors import naver
        get = MagicMock(side_effect=[_reply(status=500), _reply(payload=_annual({"202612": "1,000"})), ])
        one = {"period": "202612", "eps": 1.0, "bps": 1000.0}
        with patch.object(naver._NAVER_SESSION, "get", get):
            self.assertEqual(naver.fetch_naver_annual_consensus_batch(["A"]), {"A": {}})     # failed: asked again
            self.assertEqual(naver.fetch_naver_annual_consensus_batch(["A"]), {"A": one})
            self.assertEqual(naver.fetch_naver_annual_consensus_batch(["A"]), {"A": one})   # from the day cache
        self.assertEqual(get.call_count, 2)


class TestNaverUsBook(_CacheReset):
    def test_code_candidates(self):
        from data.collectors.naver import _naver_us_code_candidates
        self.assertEqual(_naver_us_code_candidates("AAPL", True), ["AAPL.O", "AAPL", "AAPL.K"])
        self.assertEqual(_naver_us_code_candidates("BRK.B", False), ["BRKb", "BRKb.O", "BRKb.K"])
        self.assertEqual(_naver_us_code_candidates("BF-B", False)[0], "BFb")

    def test_book_is_naver_close_over_naver_pbr(self):
        from data.collectors import naver
        basic = {"closePriceRaw": "353.34", "stockItemTotalInfos": [
            {"code": "pbr", "value": "8.64배"}, {"code": "bps", "value": "1,349.42"}]}
        get = MagicMock(side_effect=[_reply(status=409), _reply(payload=basic)])
        with patch.object(naver._NAVER_SESSION, "get", get):
            out = naver.fetch_naver_us_bps_batch(["TSM"], nasdaq_first=True)
        self.assertAlmostEqual(out["TSM"], 353.34 / 8.64)
        self.assertEqual(naver._NAVER_US_CODES["TSM"], "TSM")        # ".O" missed, the bare code answered

    def test_no_pbr_is_none(self):
        from data.collectors import naver
        basic = {"closePriceRaw": "580.79", "stockItemTotalInfos": [{"code": "pbr", "value": "N/A"}]}
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply(payload=basic)):
            self.assertEqual(naver.fetch_naver_us_bps_batch(["BRK.B"], nasdaq_first=False), {"BRK.B": None})

    def test_unknown_symbol_is_none(self):
        from data.collectors import naver
        with patch.object(naver._NAVER_SESSION, "get", return_value=_reply(status=409)) as get:
            self.assertEqual(naver.fetch_naver_us_bps_batch(["ZZZZ"]), {"ZZZZ": None})
        self.assertEqual(get.call_count, 3)


class TestRowsAndRefresh(unittest.TestCase):
    def test_assembled_kr_row_has_both_pbrs(self):
        from data.market import _assemble_kr_results
        rows = _assemble_kr_results([{"Code": "005930"}], {"005930": ("S", 1_000_000, 186600.0, {})}, "KOSPI",
                                    {"005930": {"tper": 5.8, "bps": 92903.0}}, {"005930": {"period": "202612", "eps": 1.0, "bps": 108332.0}})
        self.assertEqual((rows[0]["trailing_pbr"], rows[0]["forward_pbr"]), (2.01, 1.72))
        self.assertEqual(rows[0]["bps_forward"], 108332.0)

    def test_refresh_moves_pbr_with_the_price(self):
        from data.cache import refresh_row_per
        kr = {"price": 200000.0, "trailing_pbr": 2.01, "bps_trailing": 92903.0, "bps_forward": 108332.0}
        refresh_row_per(kr)
        self.assertEqual((kr["trailing_pbr"], kr["forward_pbr"]), (2.15, 1.85))
        us = {"currency": "$", "price": 1.0, "usd_price": 360.0, "trailing_pbr": 46.5,
              "bps_trailing": 7.71, "bps_forward": None}
        refresh_row_per(us)
        self.assertEqual(us["trailing_pbr"], 46.69)
        self.assertNotIn("forward_pbr", us)


def _stock(market, book, pbr, fpbr=None, also_in=None):
    """One share whose BPS is `book`, at `pbr` times it; `fpbr` gives its consensus BPS."""
    price = book * pbr
    row = {"market": market, "price": price, "usd_price": price, "cap_price": price, "market_cap": price,
           "bps_trailing": book, "bps_forward": price / fpbr if fpbr else None}
    if also_in:
        row["also_in"] = also_in
    return row


class TestIndexPbr(unittest.TestCase):
    def test_total_cap_over_total_book(self):
        from ui.index_valuation import apply_index_valuation, MIN_MEMBERS
        stocks = [_stock("KOSPI", 100.0, 1.0, 0.5) for _ in range(MIN_MEMBERS)]
        stocks += [_stock("KOSPI", 100.0, 3.0)]                           # no consensus: tPBR only
        stocks += [_stock("KOSDAQ", 100.0, 9.0)]                          # another market
        index = {"ticker": "^KS11", "is_index": True}
        rows = [index] + stocks
        self.assertEqual(apply_index_valuation(rows), [0])
        n = MIN_MEMBERS
        self.assertEqual(index["trailing_pbr"], round((n * 100 + 300) / ((n + 1) * 100), 2))
        self.assertEqual(index["forward_pbr"], 0.5)
        self.assertEqual(index["pbr_basis"], {"market": "KOSPI", "n": n + 1, "fn": n, "f_trailing": 1.0,
                                              "f_share": round(n * 100 / (n * 100 + 300), 3)})
        self.assertEqual(apply_index_valuation(rows), [])                       # unchanged: not reported

    def test_too_few_members_or_unmapped_index_is_empty(self):
        from ui.index_valuation import apply_index_valuation
        sp = {"ticker": "^GSPC", "is_index": True, "trailing_pbr": 4.0}
        dow = {"ticker": "^DJI", "is_index": True}
        rows = [sp, dow] + [_stock("S&P500", 10.0, 5.0) for _ in range(3)]
        apply_index_valuation(rows)
        self.assertIsNone(sp["trailing_pbr"])                             # S&P500 switched off: 3 user-added rows
        self.assertNotIn("trailing_pbr", dow)

    def test_also_in_rows_count_for_their_second_market(self):
        from ui.index_valuation import apply_index_valuation, MIN_MEMBERS
        sp = {"ticker": "^GSPC", "is_index": True}
        rows = [sp] + [_stock("NASDAQ 100", 10.0, 5.0, also_in=["S&P500"]) for _ in range(MIN_MEMBERS)]
        apply_index_valuation(rows)
        self.assertEqual(sp["trailing_pbr"], 5.0)
        self.assertIsNone(sp["forward_pbr"])

    def test_share_classes_of_one_us_company_count_once(self):
        from ui.index_valuation import apply_index_valuation, MIN_MEMBERS
        sp = {"ticker": "^GSPC", "is_index": True}
        others = [dict(_stock("S&P500", 10.0, 2.0), currency="$", name=f"Co {i}", market_cap=20.0)
                  for i in range(MIN_MEMBERS)]
        googl = dict(_stock("S&P500", 1000.0, 5.0), currency="$", name="Alphabet Inc.", market_cap=5000.0)
        goog = dict(_stock("S&P500", 1000.0, 4.9), currency="$", name="Alphabet Inc.", market_cap=4900.0)
        apply_index_valuation([sp] + others + [goog, googl])
        n = MIN_MEMBERS
        self.assertEqual(sp["trailing_pbr"], round((n * 20 + 5000) / (n * 10 + 1000), 2))   # GOOGL only
        self.assertEqual(sp["pbr_basis"]["n"], n + 1)

    def test_kr_rows_with_one_name_are_not_merged(self):
        from ui.index_valuation import apply_index_valuation, MIN_MEMBERS
        ks = {"ticker": "^KS11", "is_index": True}
        stocks = [dict(_stock("KOSPI", 10.0, 2.0), name="Same", currency="₩") for _ in range(MIN_MEMBERS)]
        apply_index_valuation([ks] + stocks)
        self.assertEqual(ks["pbr_basis"]["n"], MIN_MEMBERS)


@pytest.mark.ui
class TestPbrCells(unittest.TestCase):
    def test_format_color_and_index_tooltip(self):
        from PyQt6.QtGui import QColor
        from ui.colors import OK, WARN
        from ui.theme import TEXT
        from ui.universe_columns import COL_TPBR, COL_FPBR
        from ui.universe_table import StockTable
        table = StockTable()
        table.setRowCount(4)
        for row, val in enumerate((0.85, 2.5, 46.48, -581.47)):
            table._set_pbr_cells(row, {"trailing_pbr": val, "forward_pbr": None})
        self.assertEqual([table.item(r, COL_TPBR).text() for r in range(4)], ["0.85", "2.50", "46.5", "-581"])
        self.assertEqual([table.item(r, COL_TPBR).foreground().color() for r in range(4)],
                         [QColor(OK), QColor(TEXT), QColor(WARN), QColor(WARN)])
        self.assertEqual(table.item(0, COL_FPBR).text(), "-")
        table._set_pbr_cells(0, {"is_index": True, "trailing_pbr": 1.2, "forward_pbr": 1.1,
                                 "pbr_basis": {"market": "NASDAQ 100", "n": 148, "fn": 0}})
        self.assertIn("148", table.item(0, COL_TPBR).toolTip())
        self.assertIn("NASDAQ 100 148종목", table.item(0, COL_TPBR).toolTip())


if __name__ == "__main__":
    unittest.main()
