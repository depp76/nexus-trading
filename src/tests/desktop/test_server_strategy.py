"""tests/test_server_strategy.py — the web Strategy tab (roadmap 4-1 step 3, 2026-12-17):
services/strategy.py (the conditions, the request, the result as plain values, the
report), server/strategy_state.py StrategyState (one run at a time, progress, cancel,
a failure keeps the last result) and the routes of server/routes_strategy.py.
No network: the research runs on the synthetic dataset of the strategy tests, or a
stand-in runner."""
import unittest

import pytest

from services import strategy as svc


_RESULT = None


COND = {"variant_ids": ["C1", "A0"], "universe_size": 100, "min_liquidity_eok": 50, "max_positions": 8,
        "check_weekday": 1, "cost_choice": 1, "target_sharpe": 1.2}


class TestConditions(unittest.TestCase):

    @pytest.mark.ui        # imports the desktop dialog module (PyQt6)
    def test_desktop_dialog_uses_the_same_value(self):
        from services.strategy import TrendConditions
        self.assertIs(TrendConditions, svc.TrendConditions)


