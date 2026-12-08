"""tests/test_kis_realtime.py — KRX trading-hours guard and the KIS quotes that
data.quotes falls back to (docs/ui.md 8.102; the WebSocket path was removed)."""
import unittest
from unittest.mock import MagicMock, patch
from datetime import datetime

from data.collectors.kis import _KST, fetch_kis_index_prices, fetch_kis_multi_quotes, is_krx_market_open


class TestKrxMarketHours(unittest.TestCase):
    """Test KRX trading hours detection."""

    def test_weekend_saturday_is_closed(self):
        # 2026-09-12 is Saturday
        mock_dt = datetime(2026, 9, 12, 11, 0, 0, tzinfo=_KST)
        with patch("data.collectors.kis.datetime") as mock_datetime:
            mock_datetime.now.return_value = mock_dt
            self.assertFalse(is_krx_market_open())

    def test_weekend_sunday_is_closed(self):
        # 2026-09-13 is Sunday
        mock_dt = datetime(2026, 9, 13, 11, 0, 0, tzinfo=_KST)
        with patch("data.collectors.kis.datetime") as mock_datetime:
            mock_datetime.now.return_value = mock_dt
            self.assertFalse(is_krx_market_open())

    def test_weekday_before_market_open_is_closed(self):
        # Weekday (Friday) at 08:59:59 KST
        mock_dt = datetime(2026, 9, 11, 8, 59, 59, tzinfo=_KST)
        with patch("data.collectors.kis.datetime") as mock_datetime:
            mock_datetime.now.return_value = mock_dt
            self.assertFalse(is_krx_market_open())

    def test_weekday_during_trading_hours_is_open(self):
        # Weekday (Friday) at 10:30:00 KST
        mock_dt = datetime(2026, 9, 11, 10, 30, 0, tzinfo=_KST)
        with patch("data.collectors.kis.datetime") as mock_datetime:
            mock_datetime.now.return_value = mock_dt
            self.assertTrue(is_krx_market_open())

    def test_weekday_at_market_close_is_open(self):
        # Weekday (Friday) at 15:30:00 KST
        mock_dt = datetime(2026, 9, 11, 15, 30, 0, tzinfo=_KST)
        with patch("data.collectors.kis.datetime") as mock_datetime:
            mock_datetime.now.return_value = mock_dt
            self.assertTrue(is_krx_market_open())

    def test_weekday_after_market_close_is_closed(self):
        # Weekday (Friday) at 15:30:01 KST
        mock_dt = datetime(2026, 9, 11, 15, 30, 1, tzinfo=_KST)
        with patch("data.collectors.kis.datetime") as mock_datetime:
            mock_datetime.now.return_value = mock_dt
            self.assertFalse(is_krx_market_open())


def _reply(body):
    r = MagicMock()
    r.json.return_value = body
    return r


def _multi(params_by_div):
    """A fake _kis_get for intstock-multprice: {div: {code: price}}."""
    calls = []

    def get(path, tr_id, params, timeout, tr_cont=""):
        n = sum(1 for k in params if k.startswith("FID_INPUT_ISCD_"))
        div = params["FID_COND_MRKT_DIV_CODE_1"]
        calls.append((div, n))
        rows = [{"inter_shrn_iscd": params[f"FID_INPUT_ISCD_{i}"],
                 "inter2_prpr": str(params_by_div[div].get(params[f"FID_INPUT_ISCD_{i}"], 0))}
                for i in range(1, n + 1)]
        return _reply({"rt_cd": "0", "output": rows})
    return get, calls


class TestKisMultiQuotes(unittest.TestCase):

    def test_krx_prices_in_one_call(self):
        get, calls = _multi({"J": {"005930": 185900, "000660": 1252000}})
        with patch("data.collectors.kis._kis_get", side_effect=get):
            got = fetch_kis_multi_quotes(["005930", "000660"])
        self.assertEqual(got, {"005930": (185900.0, 185900.0), "000660": (1252000.0, 1252000.0)})
        self.assertEqual(calls, [("J", 2)])

    def test_nxt_price_where_nxt_trades_else_krx(self):
        # 069500 (an ETF) has no NXT trading: NX answers 0 and the KRX price stands.
        get, calls = _multi({"J": {"005930": 185900, "069500": 82845}, "NX": {"005930": 185800}})
        with patch("data.collectors.kis._kis_get", side_effect=get):
            got = fetch_kis_multi_quotes(["005930", "069500"], nxt=True)
        self.assertEqual(got, {"005930": (185800.0, 185900.0), "069500": (82845.0, 82845.0)})
        self.assertEqual(sorted(calls), [("J", 2), ("NX", 2)])

    def test_thirty_codes_a_call(self):
        codes = [f"{i:06d}" for i in range(65)]
        get, calls = _multi({"J": {c: 100 for c in codes}})
        with patch("data.collectors.kis._kis_get", side_effect=get):
            self.assertEqual(len(fetch_kis_multi_quotes(codes)), 65)
        self.assertEqual([n for _d, n in calls], [30, 30, 5])

    def test_an_error_reply_raises(self):
        with patch("data.collectors.kis._kis_get", return_value=_reply({"rt_cd": "1", "msg1": "x"})):
            with self.assertRaises(RuntimeError):
                fetch_kis_multi_quotes(["005930"])

    def test_index_levels(self):
        def get(path, tr_id, params, timeout, tr_cont=""):
            level = {"0001": "5301.39", "1001": "723.36"}[params["FID_INPUT_ISCD"]]
            return _reply({"rt_cd": "0", "output": {"bstp_nmix_prpr": level}})
        with patch("data.collectors.kis._kis_get", side_effect=get):
            self.assertEqual(fetch_kis_index_prices(), {"KOSPI": 5301.39, "KOSDAQ": 723.36})


if __name__ == "__main__":
    unittest.main()
