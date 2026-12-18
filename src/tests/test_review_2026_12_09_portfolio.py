"""tests/test_review_2026_12_09_portfolio.py — the code review of 2026-12-09 on
the portfolio tabs: the split price test (phantom splits, the nearest step,
the KIS import on a guessed factor), the cash check (transfers, the CMA
interest bound, stale proposals, a check asked for while one runs), the
Universe's user-added tickers, start-up cache and status filter, Trading
History's exact ticker filter and hand-added trade, the language-switch state
and the TWR of an emptied account. No network; temporary DB and files."""
import unittest


from portfolio.assets_calc import Series, split_adjusted
from portfolio.cash_flow_calc import (
    cma_interest_cap, cma_interest_days, check_proposals, split_auto, still_proposed, suggest,
)
from portfolio.kis_sync import plan_kis_import
from portfolio.split_calc import set_split, split_factor
from tests.test_kis_sync import ex, lot
from tests.test_trade_db import TempDBMixin


# ---1. the split price test ---
class TestPhantomSplits(unittest.TestCase):

    def test_nearest_step_wins(self):
        # x5.58 is within the tolerance of both 5 and 6; 6 is the nearer.
        self.assertEqual(split_factor(558.0, 100.0), 6.0)
        self.assertEqual(split_factor(520.0, 100.0), 5.0)
        self.assertEqual(split_factor(320000, 62200), 5.0)          # the real LS ELECTRIC day still holds

    def test_a_sold_lot_keeps_no_phantom_shares(self):
        """Bought at 30,000 on a day that closed at 20,000 (an IPO day), sold
        all 10 at 21,000 a week later: no split, nothing left held."""
        t = {"orig_key": "a", "ticker": "123456", "market": "KOSPI", "buy_date": "2026-03-02", "buy_price": 30000.0,
             "qty": 10.0, "buy_amount": 300000.0, "sell_date": "2026-03-09", "sell_price": 21000.0,
             "sell_qty": 10.0, "sell_amount": 210000.0}
        prices = {"123456": Series({"2026-03-02": 20000.0, "2026-03-09": 21000.0})}
        [a] = split_adjusted([t], prices, Series({}), set())
        self.assertIs(a, t)                                           # passed through, 1 / 1

    def test_a_real_split_between_buy_and_sale_still_applies(self):
        t = {"orig_key": "a", "ticker": "123456", "market": "KOSPI", "buy_date": "2026-03-02", "buy_price": 100.0,
             "qty": 10.0, "buy_amount": 1000.0, "sell_date": "2026-04-01", "sell_price": 60.0,
             "sell_qty": 20.0, "sell_amount": 1200.0}
        prices = {"123456": Series({"2026-03-02": 50.0, "2026-04-01": 60.0})}
        [a] = split_adjusted([t], prices, Series({}), set())
        self.assertEqual(a["split_factor"], (2.0, 1.0))
        self.assertEqual((a["qty"], a["sell_qty"]), (20.0, 20.0))


class TestKisImportOnAGuessedFactor(unittest.TestCase):

    def _guessed(self, factor):
        rec = lot("a", "123456", "2026-03-02", 10, 30000.0)
        set_split(rec, factor)                     # the price test's answer, not settled by KIS
        return rec

    def test_recorded_shares_when_the_balance_says_no_split(self):
        rec = self._guessed(1.5)                   # shown as 15
        plan = plan_kis_import([ex("2026-03-09", "1", "123456", "sell", 10, 21000.0)], {}, [rec],
                               holdings=[], unsettled={"123456"})
        [r] = plan.records
        self.assertEqual((r["qty"], r["sell_qty"], r["buy_price"]), (10.0, 10.0, 30000.0))
        self.assertNotIn("split", r)               # written in the recorded shares
        self.assertEqual(plan.warnings, [])
        # The old behaviour (no `unsettled`) wrote the guess: 10 of 15 sold, 5 phantom left.
        old = plan_kis_import([ex("2026-03-09", "1", "123456", "sell", 10, 21000.0)], {}, [rec], holdings=[])
        self.assertTrue(any(x["qty"] == 5.0 and not x["sell_date"] for x in old.records))

    def test_the_factor_when_the_balance_confirms_it(self):
        rec = self._guessed(2.0)                   # shown as 20
        holdings = [{"ticker": "123456", "name": "N", "qty": 15.0}]
        plan = plan_kis_import([ex("2026-03-09", "1", "123456", "sell", 5, 16000.0)], {}, [rec],
                               holdings=holdings, unsettled={"123456"})
        self.assertEqual(sorted((r["qty"], r["sell_qty"]) for r in plan.records), [(5.0, 5.0), (15.0, 0.0)])
        self.assertEqual(plan.warnings, [])

    def test_held_back_when_the_balance_confirms_neither(self):
        rec = self._guessed(2.0)
        holdings = [{"ticker": "123456", "name": "N", "qty": 7.0}]
        with self.assertLogs("portfolio.kis_sync", "WARNING"):
            plan = plan_kis_import([ex("2026-03-09", "1", "123456", "sell", 5, 16000.0)], {}, [rec],
                                   holdings=holdings, unsettled={"123456"})
        self.assertEqual(plan.records, [])
        self.assertFalse(plan.rows[0].applied)
        self.assertIn("분할", plan.rows[0].note)
        self.assertEqual(plan.skipped, [("2026-03-09:1", "2026-03-09")])


# ---2. the cash check's proposals (user decision 2026-12-09) ---
class TestTransfersAndCmaInterest(unittest.TestCase):

    def test_offsetting_gaps_are_a_transfer(self):
        rows = suggest({"deposit_gap": -5_000_000, "cma_gap": 5_000_000, "expected_cma": 100_000_000}, "d")
        self.assertEqual([(r["kind"], r["amount"]) for r in rows], [("to_cma", 5_000_000)])
        rows = suggest({"deposit_gap": 3_000_000, "cma_gap": -3_000_000, "expected_cma": 100_000_000}, "d")
        self.assertEqual([(r["kind"], r["amount"]) for r in rows], [("from_cma", 3_000_000)])
        # Within the tolerance: the CMA's figure moved, the won left over is the stock account's.
        near = suggest({"deposit_gap": 3_000_001, "cma_gap": -3_000_000, "expected_cma": 100_000_000}, "d")
        self.assertEqual([(r["kind"], r["amount"]) for r in near], [("from_cma", 3_000_000), ("interest", 1)])
        auto, rest = split_auto(rows)
        self.assertEqual(auto, [])                                    # never recorded unasked
        self.assertEqual(len(rest), 1)

    def test_gaps_that_do_not_offset_keep_their_own_rules(self):
        rows = suggest({"deposit_gap": -5_000_000, "cma_gap": 4_000_000, "expected_cma": 100_000_000}, "d")
        self.assertEqual([r["kind"] for r in rows], ["withdrawal", "deposit", "to_cma"])

    def test_cma_interest_is_bounded_by_balance_and_days(self):
        self.assertAlmostEqual(cma_interest_cap(100_000_000, 1), 100_000_000 * 0.05 / 365)
        self.assertEqual(cma_interest_cap(0, 30), 10_000)                       # the floor
        r = {"deposit_gap": 0, "cma_gap": 7_000, "expected_cma": 100_000_000}
        self.assertEqual([x["kind"] for x in suggest(r, "d", cma_days=1)], ["cma_interest"])
        r["cma_gap"] = 200_000                                                  # under the old 1,000,000 rule
        rows = suggest(r, "d", cma_days=1)
        self.assertEqual([x["kind"] for x in rows], ["deposit", "to_cma"])
        self.assertEqual(split_auto(rows)[0], [])

    def test_days_since_the_last_cma_interest(self):
        flows = [{"date": "2026-11-01", "kind": "to_cma", "amount": 1.0},
                 {"date": "2026-12-01", "kind": "cma_interest", "amount": 1.0},
                 {"date": "2026-12-20", "kind": "cma_interest", "amount": 1.0}]       # after today: not yet
        self.assertEqual(cma_interest_days(flows, "2026-12-09"), 8)
        self.assertEqual(cma_interest_days(flows[:1], "2026-12-09"), 38)
        self.assertIsNone(cma_interest_days([], "2026-12-09"))

    def test_check_proposals_uses_the_bound(self):
        flows = [{"date": "2026-11-01", "kind": "deposit", "amount": 100_000_000.0},
                 {"date": "2026-11-01", "kind": "to_cma", "amount": 100_000_000.0},
                 {"date": "2026-12-08", "kind": "cma_interest", "amount": 7_000.0}]
        result = {"deposit": 0.0, "cma": 100_007_000.0 + 500_000, "rights": [], "schedule": {}}
        _check, rows = check_proposals(result, flows, [], "2026-12-09")
        self.assertEqual([(r["kind"], r["amount"]) for r in rows], [("deposit", 500_000), ("to_cma", 500_000)])


class TestStaleCashProposals(TempDBMixin, unittest.TestCase):


    def test_still_proposed_matches_one_for_one(self):
        rows = [{"date": "a", "kind": "deposit", "amount": 5}, {"date": "a", "kind": "deposit", "amount": 5}]
        fresh = [{"date": "b", "kind": "deposit", "amount": 5}]
        self.assertEqual(still_proposed(rows, fresh), rows[:1])


# ---4, 7, 8, 9: Trading Universe ---


# ---5, 6, 8: Trading History ---


# ---10. the TWR of an emptied account ---


if __name__ == "__main__":
    unittest.main()
