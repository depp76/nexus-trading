"""Code review 2026-12-12, P2 findings on the UI tabs: a switched-on market
whose fetch failed or was cut short is fetched again, an index row cannot be
removed, apply_col_filters restores repaints in a finally, the language switch
carries the sorts / sub-tab / KIS retry, the Strategy date bound follows the
day, the saved report header is English, benchmark labels and the progress
line's width follow the UI language, 종목 거래 이력 groups by ticker and a
chart still loading is not requested twice."""
import unittest
from types import SimpleNamespace


class TestLabelsFollowTheLanguage(unittest.TestCase):

    def test_benchmark_description_is_korean_in_korean(self):
        from services.strategy import entry_label
        run = SimpleNamespace(kind="benchmark", id="BM1", label="BM1: KOSPI 200 TR buy & hold")
        self.assertEqual(entry_label(run), "BM1: KOSPI 200 TR 매수 후 보유")


if __name__ == "__main__":
    unittest.main()
