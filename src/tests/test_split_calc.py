"""tests/test_split_calc.py — stock splits between the trade records and the
prices in both Trading History and Total Assets (docs/ui.md 8.57, 8.58):
the price test, the KIS balance as the deciding count, the trade_splits table
and the History tab in current shares. No network; a temporary DB."""
import unittest


import trade_db
from tests.test_kis_sync import lot
from tests.test_trade_db import TempDBMixin
from portfolio.split_calc import (
    kis_factor, kis_split_corrections, recorded, set_split, split_explanations, split_factor,
)


class TestRules(unittest.TestCase):

    def test_price_test(self):
        self.assertEqual(split_factor(320000, 62200), 5.0)
        self.assertEqual(split_factor(130, 100), 1.0)

    def test_kis_factor_is_exact(self):
        self.assertEqual(kis_factor(10, 50), 5.0)
        self.assertEqual(kis_factor(10, 10), 1.0)
        self.assertEqual(kis_factor(50, 5), 0.1)
        self.assertIsNone(kis_factor(10, 49))        # no step makes 49
        self.assertIsNone(kis_factor(10, 0))

    def test_set_split_and_recorded(self):
        rec = lot("k1", "010120", "2025-10-21", 10, 320000.0)
        set_split(rec, 5.0)
        self.assertEqual((rec["qty"], rec["buy_price"], rec["split"]), (50.0, 64000.0, 5.0))
        self.assertEqual(rec["buy_amount"], 3_200_000.0)                   # amounts never change
        back = recorded(rec)
        self.assertEqual((back["qty"], back["buy_price"]), (10.0, 320000.0))
        self.assertNotIn("split", back)
        set_split(rec, 1.0)                                                 # 1 restores the record
        self.assertEqual((rec["qty"], rec["buy_price"]), (10.0, 320000.0))


class TestKisCorrections(unittest.TestCase):
    LOTS = [lot("a", "010120", "2025-10-21", 10, 320000.0), lot("b", "010120", "2025-11-04", 5, 476500.0)]

    def _holding(self, qty, avg):
        return [{"ticker": "010120", "name": "LS ELECTRIC", "qty": float(qty), "avg_price": float(avg)}]

    def test_a_split_kis_shows(self):
        avg = (10 * 320000 + 5 * 476500) / 15 / 5          # the broker divides its average too
        self.assertEqual(kis_split_corrections(self.LOTS, self._holding(75, avg)), {"a": 5.0, "b": 5.0})

    def test_a_missing_buy_is_not_a_split(self):
        """Recorded 15, KIS 30 at the same average: a buy is missing, not a 2-for-1."""
        avg = (10 * 320000 + 5 * 476500) / 15
        self.assertEqual(kis_split_corrections(self.LOTS, self._holding(30, avg)), {})

    def test_matching_counts_skips_and_cut_off_pages(self):
        avg = (10 * 320000 + 5 * 476500) / 15
        self.assertEqual(kis_split_corrections(self.LOTS, self._holding(15, avg)), {})
        self.assertEqual(kis_split_corrections(self.LOTS, self._holding(75, avg / 5), skip={"010120"}), {})
        self.assertEqual(kis_split_corrections(self.LOTS, [], holdings_complete=False), {})
        self.assertEqual(kis_split_corrections(self.LOTS, None), {})

    def test_kis_overrules_a_wrong_price_test(self):
        """The price test said x5, KIS still holds the recorded 15 at the recorded average."""
        lots = [dict(x) for x in self.LOTS]
        for x in lots:
            set_split(x, 5.0)
        avg = (10 * 320000 + 5 * 476500) / 15
        self.assertEqual(kis_split_corrections(lots, self._holding(15, avg)), {"a": 1.0, "b": 1.0})

    def test_us_lots_are_not_in_the_domestic_balance(self):
        us = [dict(lot("u", "NVDA", "2024-01-02", 1, 600000.0), market="US")]
        self.assertEqual(kis_split_corrections(us, []), {})


class TestLotsOnBothSidesOfASplit(unittest.TestCase):
    """docs/ui.md 8.60: 10 shares bought before a 2-for-1 and 10 after it make
    KIS's 30 -- and so would 20 shares that all took a 3-for-2. The balance
    alone must not spread x1.5 over both lots (it did until 2026-12-04)."""
    HOLDING = [{"ticker": "005930", "name": "S", "qty": 30.0, "avg_price": 50000.0}]

    def _lots(self):
        return [lot("old", "005930", "2026-01-05", 10, 100000.0), lot("new", "005930", "2026-03-02", 10, 50000.0)]

    def test_explanations(self):
        self.assertEqual(split_explanations([10, 10], ["2026-01-05", "2026-03-02"], 30),
                         [[2.0, 1.0], [1.5, 1.5]])
        self.assertEqual(split_explanations([10, 5], ["2025-10-21", "2025-11-04"], 75), [[5.0, 5.0]])
        # Lots of one day are never told apart: only "both" is tried.
        self.assertEqual(split_explanations([10, 10], ["2026-01-05", "2026-01-05"], 30), [[1.5, 1.5]])
        self.assertEqual(split_explanations([10, 10], ["2026-01-05", "2026-03-02"], 20), [])     # no split
        self.assertEqual(split_explanations([10, 10], ["2026-01-05", "2026-03-02"], 37), [])     # no step fits

    def test_without_price_evidence_nothing_is_settled(self):
        """The start-up order: the KIS reply before the price test answered."""
        self.assertEqual(kis_split_corrections(self._lots(), self.HOLDING), {})
        self.assertEqual(kis_split_corrections(self._lots(), self.HOLDING, evidence={}), {})

    def test_price_evidence_picks_the_explanation(self):
        want = {"old": 2.0, "new": 1.0}
        self.assertEqual(kis_split_corrections(self._lots(), self.HOLDING, evidence={"old": 2.0, "new": 1.0}), want)
        self.assertEqual(kis_split_corrections(self._lots(), self.HOLDING, evidence={"new": 1.0}), want)
        self.assertEqual(kis_split_corrections(self._lots(), self.HOLDING, evidence={"old": 2.0}), want)
        # Evidence that fits neither explanation settles nothing.
        self.assertEqual(kis_split_corrections(self._lots(), self.HOLDING, evidence={"old": 1.0}), {})
        self.assertEqual(kis_split_corrections(self._lots(), self.HOLDING, evidence={"old": 5.0, "new": 1.0}), {})

    def test_factors_in_use_that_make_the_kis_count_are_kept(self):
        lots = self._lots()
        set_split(lots[0], 2.0)                    # the price test's answer, applied by the tab
        self.assertEqual(kis_split_corrections(lots, self.HOLDING), {"old": 2.0, "new": 1.0})
        # ... but not against KIS's average (a count that fits by accident).
        self.assertEqual(kis_split_corrections(lots, [dict(self.HOLDING[0], avg_price=80000.0)]), {})

    def test_both_lots_before_the_split_with_evidence(self):
        lots = [lot("a", "005930", "2026-01-05", 10, 100000.0), lot("b", "005930", "2026-01-20", 10, 104000.0)]
        holding = [{"ticker": "005930", "name": "S", "qty": 30.0, "avg_price": 68000.0}]
        self.assertEqual(kis_split_corrections(lots, holding), {})                              # 2/1 or 1.5/1.5
        self.assertEqual(kis_split_corrections(lots, holding, evidence={"a": 1.5, "b": 1.5}), {"a": 1.5, "b": 1.5})

    def test_a_single_explanation_stands_against_the_price_test(self):
        """One lot, KIS holds five times as many at a fifth of the price: the
        count is the broker's, whatever the price test made of it."""
        lots = [lot("a", "010120", "2025-10-21", 10, 320000.0)]
        holding = [{"ticker": "010120", "name": "LS", "qty": 50.0, "avg_price": 64000.0}]
        self.assertEqual(kis_split_corrections(lots, holding, evidence={"a": 1.0}), {"a": 5.0})

    def test_table_order_does_not_matter(self):
        lots = list(reversed(self._lots()))
        self.assertEqual(kis_split_corrections(lots, self.HOLDING, evidence={"new": 1.0}), {"old": 2.0, "new": 1.0})


class TestStoreAndTotalAssets(TempDBMixin, unittest.TestCase):

    def test_save_load_and_import_clears(self):
        trade_db.upsert_trades([lot("a", "010120", "2025-10-21", 10, 320000.0)])
        trade_db.save_split_factors({"a": 5.0})
        self.assertEqual(trade_db.load_split_factors(), {"a": 5.0})
        trade_db.save_split_factors({"a": 1.0})
        self.assertEqual(trade_db.load_split_factors(), {"a": 1.0})
        # A KIS import writes the lot in current shares: its factor goes with it.
        rec = lot("a", "010120", "2025-10-21", 10, 320000.0)
        set_split(rec, 5.0)
        rec.update(sell_date="2026-02-03", sell_qty=50.0, sell_price=96000.0, sell_amount=4_800_000.0)
        trade_db.apply_kis_import([rec], [("2026-02-03:1", 50.0, 4_800_000.0)])
        self.assertEqual(trade_db.load_split_factors(), {})
        [row] = trade_db.load_all_trades()
        self.assertEqual((row["qty"], row["buy_price"], row["sell_qty"]), (50.0, 64000.0, 50.0))

    def test_total_assets_takes_the_kis_factor(self):
        from portfolio.assets_calc import build
        t = lot("a", "010120", "2025-10-21", 10, 320000.0)
        inputs = {"flows": [{"id": 1, "date": "2025-10-21", "kind": "deposit", "amount": 4e6, "source": "manual"}],
                  "trades": [t], "prices": {"010120": {"2025-10-21": 64000.0, "2025-10-22": 66000.0}},
                  "kospi": {"2025-10-21": 100.0, "2025-10-22": 100.0}, "fx": {}}
        d = {r["date"]: r for r in build(inputs, "2025-10-22")["daily"]}
        self.assertAlmostEqual(d["2025-10-22"]["stocks"], 50 * 66000.0)              # the price test
        d = {r["date"]: r for r in build(dict(inputs, splits={"a": 1.0}), "2025-10-22")["daily"]}
        self.assertAlmostEqual(d["2025-10-22"]["stocks"], 10 * 66000.0)              # KIS wins


if __name__ == "__main__":
    unittest.main()
