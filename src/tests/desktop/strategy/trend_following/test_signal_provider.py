"""signal_provider (trend following's strategy.signal_api provider): the
Universe "전략 신호" lists and the MA chart "전략 점검" come from the
backtest's own signal code (2026-11-16). Synthetic paths (helpers), no network."""
import unittest


class TestSignalApi(unittest.TestCase):

    def test_registry_is_the_one_strategy_list(self):
        from strategy.registry import STRATEGIES
        from ui.strategy_tab import STRATEGY_TABS
        self.assertEqual([t for t, _ in STRATEGY_TABS], [e.title() for e in STRATEGIES if e.page])


if __name__ == "__main__":
    unittest.main()
