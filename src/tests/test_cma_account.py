"""tests/test_cma_account.py — the CMA account in Trading History and Total
Assets (docs/ui.md 8.37): the KIS collector, KisAccountThread, the summary
maths, the tab's CMA fields and the report's cash anchor. No network."""
import datetime as dt
import math
import unittest
from unittest.mock import MagicMock, patch


from data.collectors import kis
from portfolio.history_calc import summarize_positions


def _reply(body):
    r = MagicMock()
    r.json.return_value = body
    r.headers = {}
    return r


class TestFetchCmaBalance(unittest.TestCase):

    def _fetch(self, body, env=None):
        with patch.object(kis, "_get_kis_account", return_value=("12345678", "01")), \
                patch.object(kis, "_kis_get", return_value=_reply(body)) as get, \
                patch.dict("os.environ", env or {}, clear=False):
            return kis.fetch_cma_balance(), get

    def test_reads_the_total_of_the_cma_product_code(self):
        val, get = self._fetch({"rt_cd": "0", "output1": [], "output2": {"tot_asst_amt": "100,012,345"}})
        self.assertEqual(val, 100_012_345.0)
        path, tr_id, params = get.call_args.args[:3]
        self.assertEqual((path, tr_id), ("/uapi/domestic-stock/v1/trading/inquire-account-balance", "CTRP6548R"))
        self.assertEqual((params["CANO"], params["ACNT_PRDT_CD"]), ("12345678", "21"))

    def test_product_code_override_and_list_shaped_output2(self):
        val, get = self._fetch({"rt_cd": "0", "output2": [{"tot_asst_amt": "5"}]}, {"KIS_CMA_PRDT_CD": "19"})
        self.assertEqual(val, 5.0)
        self.assertEqual(get.call_args.args[2]["ACNT_PRDT_CD"], "19")

    def test_unreadable_total_is_nan_not_zero(self):
        self.assertTrue(math.isnan(self._fetch({"rt_cd": "0", "output2": {}})[0]))
        self.assertTrue(math.isnan(self._fetch({"rt_cd": "0", "output2": []})[0]))
        self.assertEqual(self._fetch({"rt_cd": "0", "output2": {"tot_asst_amt": "0"}})[0], 0.0)

    def test_api_error_and_bad_override_raise_kis_errors(self):
        with self.assertRaises(kis.KIS_ERRORS):
            self._fetch({"rt_cd": "7", "msg1": "계좌번호를 확인하세요"})
        with self.assertRaises(kis.KIS_ERRORS):
            self._fetch({"rt_cd": "0"}, {"KIS_CMA_PRDT_CD": "x"})


class TestSummaryWithCma(unittest.TestCase):

    def test_cma_is_in_the_total_but_not_the_position_pl(self):
        lot = {"market": "KOSPI", "buy_date": "2026-11-01", "buy_amount": 1000.0, "qty": 10.0, "curr_price": 110.0}
        agg = summarize_positions([lot], [], deposit=500.0, withdrawal=200.0, principal=10_000.0,
                                  cma=8000.0, cma_principal=7900.0, today=dt.date(2026, 12, 1))
        self.assertAlmostEqual(agg["nav"], 1100.0 + 500.0 + 8000.0)
        self.assertAlmostEqual(agg["cumulative_asset"], 9800.0)
        self.assertAlmostEqual(agg["total_pl"], -200.0)
        self.assertAlmostEqual(agg["pos_pl_pct"], 10.0)                 # 100 / cost 1,000
        self.assertAlmostEqual(agg["cma_interest"], 100.0)

    def test_transfer_to_the_cma_leaves_the_total_unchanged(self):
        before = summarize_positions([], [], deposit=150.0, withdrawal=0.0, principal=150.0)
        after = summarize_positions([], [], deposit=50.0, withdrawal=0.0, principal=150.0,
                                    cma=100.0, cma_principal=100.0)
        self.assertEqual(before["cumulative_asset"], after["cumulative_asset"])
        self.assertEqual(after["cma_interest"], 0.0)

    def test_no_cma_principal_no_interest(self):
        agg = summarize_positions([], [], deposit=0.0, withdrawal=0.0, principal=0.0, cma=100.0)
        self.assertEqual(agg["cma_interest"], 0.0)


