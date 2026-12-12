"""docs/ui.md 8.135: a US class share (BRK.B) reaches FinanceDataReader, which asks
Yahoo, in Yahoo's spelling -- adding one and opening its MA chart both failed."""
import unittest
from unittest.mock import MagicMock, patch

import pandas as pd

from data import history, market


def _frame():
    return pd.DataFrame({"Open": [1.0], "High": [1.0], "Low": [1.0], "Close": [571.5], "Volume": [1]},
                        index=pd.DatetimeIndex(["2026-12-09"], name="Date"))


class TestClassShares(unittest.TestCase):
    def setUp(self):
        self.fdr = MagicMock()
        self.fdr.DataReader.return_value = _frame()
        p = patch.object(market, "fdr", self.fdr)
        p.start()
        self.addCleanup(p.stop)

    def _asked(self):
        return self.fdr.DataReader.call_args.args[0]

    def test_added_stock_price(self):
        """The bars come from data.history since 8.136: Yahoo, then FinanceDataReader,
        each asked in Yahoo's spelling."""
        yf, yq = MagicMock(), MagicMock()
        yf.Ticker.return_value.history.return_value = pd.DataFrame()
        yq.Ticker.return_value.history.return_value = pd.DataFrame()
        with patch.dict("sys.modules", {"yfinance": yf, "yahooquery": yq}), \
                patch.object(history, "fdr", self.fdr), \
                patch.object(market, "get_historical_data", side_effect=history._fetch_historical_uncached):
            self.assertEqual(market._fetch_us_close("BRK.B")[1], 571.5)
        self.assertEqual((yf.Ticker.call_args.args[0], yq.Ticker.call_args.args[0], self._asked()), ("BRK-B",) * 3)

    def test_chart_window(self):
        for end in (None, "2026-12-09"):
            self.assertFalse(market._load_ohlcv_window("BF.B", "2026-12-01", end).is_empty())
            self.assertEqual(self._asked(), "BF-B")

    def test_other_symbols_are_unchanged(self):
        for ticker in ("AAPL", "^GSPC", "CL=F", "DX-Y.NYB", "KRW=X"):
            market._load_ohlcv_window(ticker, "2026-12-01")
            self.assertEqual(self._asked(), ticker)

    def test_chart_window_drops_rows_without_a_close(self):
        """Yahoo's empty Sunday / holiday rows (DX-Y.NYB) are no sessions: kept,
        they broke the close line weekly and nulled every strict SMA."""
        nan = float("nan")
        self.fdr.DataReader.return_value = pd.DataFrame(
            {"Open": [99.0, nan, 99.5, None], "High": [99.0, nan, 99.5, None], "Low": [99.0, nan, 99.5, None],
             "Close": [99.1, nan, 99.6, None], "Volume": [0, nan, 0, None]},
            index=pd.DatetimeIndex(["2026-12-04", "2026-12-06", "2026-12-07", "2026-12-08"], name="Date"))
        df = market._load_ohlcv_window("DX-Y.NYB", "2026-12-01")
        self.assertEqual([str(d) for d in df.get_column("Date")], ["2026-12-04", "2026-12-07"])


if __name__ == "__main__":
    unittest.main()
