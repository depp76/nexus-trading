"""tests/test_cma_account.py — the CMA account (docs/ui.md 8.37): the KIS
collector's CMA balance. No network. (The summary maths' CMA inputs went on
2026-12-18: Total Asset computes the CMA from the ledger.)"""
import math
import unittest
from unittest.mock import MagicMock, patch


from data.collectors import kis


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
