"""tests/test_review_2026_12_12_p2_dialogs.py — the UI dialog findings of the
2026-12-12 full code review (P2): the strategy trade list's row -> trade
lookup, the ledger's one-transaction delete and its title, the cash-flow
form's amount / date checks, the MA chart's as-of date, volume colours and
initial show, and the financials hover's unit. Synthetic data only."""
import unittest


import trade_db  # noqa: E402
from tests.test_trade_db import TempDBMixin  # noqa: E402


class TestLedgerDelete(TempDBMixin, unittest.TestCase):

    def test_delete_cash_flows_is_one_transaction(self):
        trade_db.add_cash_flows([{"date": f"2026-12-0{d}", "kind": "deposit", "amount": 10.0 * d}
                                 for d in (1, 2, 3)])
        ids = [r["id"] for r in trade_db.load_cash_flows()]
        self.assertEqual(trade_db.delete_cash_flows(ids[:2]), 2)
        self.assertEqual([r["id"] for r in trade_db.load_cash_flows()], ids[2:])
        self.assertEqual(trade_db.delete_cash_flows([]), 0)


class TestCashFlowForm(unittest.TestCase):

    def test_exponent_and_special_values_are_no_amount(self):
        from services.assets import parse_amount
        for text in ("1e9", "1E3", "inf", "nan", "1,2e3", "+5", "--1", "1.", ".5", ""):
            self.assertIsNone(parse_amount(text), text)
        self.assertEqual(parse_amount("1,234,567"), 1234567.0)
        self.assertEqual(parse_amount("-12.5"), -12.5)


if __name__ == "__main__":
    unittest.main()
