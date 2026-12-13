"""VKOSPI from KIS (docs/ui.md 8.141): index code 0503's daily bars fill the days
KRX has not published (or failed on), KRX's own row replaces them later, and
the live figure follows KIS while the day's KRX session runs."""
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, patch

import pandas as pd
from PyQt6.QtWidgets import QApplication

from data import market
from data.collectors import kis, krx
from portfolio.dashboard_calc import as_of_label, market_cards

app = QApplication.instance() or QApplication([])


def _bar(day: str, close: float) -> dict:
    return {"stck_bsop_date": day, "bstp_nmix_prpr": f"{close:.2f}", "bstp_nmix_oprc": f"{close - 1:.2f}",
            "bstp_nmix_hgpr": f"{close + 1:.2f}", "bstp_nmix_lwpr": f"{close - 2:.2f}"}


def _reply(rows: list) -> MagicMock:
    r = MagicMock()
    r.json.return_value = {"rt_cd": "0", "output1": {"hts_kor_isnm": "VKOSPI"}, "output2": rows}
    return r


def _bdays(start: date, end: date) -> list[str]:
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(start, end)]


class TestKisIndexDaily(unittest.TestCase):

    def test_reads_page_by_page_back_to_the_start(self):
        days = _bdays(date(2026, 8, 3), date(2026, 12, 11))          # 95 sessions: two pages
        pages = [list(reversed(days))[:50], list(reversed(days))[50:]]
        calls = []

        def get(path, tr_id, params, timeout):
            calls.append(params)
            return _reply([_bar(d, 40.0 + i % 7) for i, d in enumerate(pages[len(calls) - 1])])
        with patch.object(kis, "_kis_get", side_effect=get):
            bars = kis.fetch_kis_index_daily("VKOSPI", "20260810", "20261211")
        self.assertEqual(calls[0]["FID_INPUT_ISCD"], "0503")
        self.assertEqual(calls[0]["FID_INPUT_DATE_2"], "20261211")
        # The second page ends the day before the first page's oldest bar.
        oldest = min(pages[0])
        self.assertEqual(calls[1]["FID_INPUT_DATE_2"],
                         (datetime.strptime(oldest, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d"))
        self.assertEqual(sorted(bars), [d for d in days if d >= "20260810"])   # out of range left out
        o, h, lo, c = bars["20261211"]
        self.assertEqual((h - c, c - o, c - lo), (1.0, 1.0, 2.0))

    def test_first_page_failure_raises(self):
        refused = MagicMock()
        refused.json.return_value = {"rt_cd": "1", "msg1": "no"}
        with patch.object(kis, "_kis_get", return_value=refused), self.assertRaises(RuntimeError):
            kis.fetch_kis_index_daily("VKOSPI", "20261201", "20261211")


class TestFillFromKis(unittest.TestCase):

    def setUp(self):
        for d in (krx._VKOSPI_LAST_FAIL_TS, krx._VKOSPI_KIS_FAIL_TS):
            self.addCleanup(d.__setitem__, "ts", d["ts"])
            d["ts"] = 0.0
        self.today = datetime.now().date()
        self.start = self.today - timedelta(days=40)
        self.past = [d for d in _bdays(self.start, self.today) if d < self.today.strftime("%Y%m%d")]
        self.saved = None

    def _run(self, cache: dict, krx_replies: dict, kis_bars=None, kis_error=None, krx_error=None):
        def save(c):
            self.saved = dict(c)
        kis_call = MagicMock(return_value=kis_bars or {}, side_effect=kis_error)

        def krx_day(bd, *_a):
            if krx_error is not None:
                raise krx_error
            return krx_replies.get(bd)
        with patch.object(krx, "_load_vkospi_cache", return_value=dict(cache)), \
                patch.object(krx, "_save_vkospi_cache", side_effect=save), \
                patch.object(krx, "_get_krx_auth_key", return_value="KEY"), \
                patch.object(krx, "fetch_krx_derivative_index_day", side_effect=krx_day), \
                patch.object(kis, "fetch_kis_index_daily", kis_call):
            df = krx.fetch_vkospi_history(self.start.isoformat(), request_delay=0)
        return df, kis_call

    def test_unpublished_days_come_from_kis_until_krx_has_them(self):
        last = self.past[-1]
        krx_rows = {bd: {"BAS_DD": bd, "IDX_NM": krx.VKOSPI_INDEX_NAME, "CLSPRC_IDX": "40.00"} for bd in self.past[:-1]}
        df, kis_call = self._run({}, krx_rows, kis_bars={last: (47.94, 50.85, 47.58, 49.54)})
        self.assertEqual(kis_call.call_args.args, ("VKOSPI", last, last))     # only the gap, never today
        self.assertEqual(self.saved[last]["_src"], "kis")
        self.assertAlmostEqual(df.get_column("Close")[-1], 49.54)
        self.assertAlmostEqual(df.get_column("High")[-1], 50.85)
        # KRX still without it: the KIS bar stands and KIS is not asked again.
        df, kis_call = self._run(self.saved, {})
        kis_call.assert_not_called()
        self.assertEqual(self.saved[last]["_src"], "kis")
        # KRX publishes it: its row replaces KIS's.
        df, _ = self._run(self.saved, {last: {"BAS_DD": last, "IDX_NM": krx.VKOSPI_INDEX_NAME, "CLSPRC_IDX": "49.54"}})
        self.assertNotIn("_src", self.saved[last])

    def test_krx_failure_is_filled_and_old_days_without_a_bar_are_closed(self):
        holiday = self.past[3]
        bars = {bd: (40.0, 41.0, 39.0, 40.5) for bd in self.past if bd != holiday}
        with self.assertLogs("data.collectors.krx", level="WARNING"):       # KRX timed out on every day
            df, kis_call = self._run({}, {}, kis_bars=bars, krx_error=ValueError("read timed out"))
        self.assertEqual(kis_call.call_args.args[1:], (self.past[0], self.past[-1]))
        self.assertIsNone(self.saved[holiday])                               # inside KIS's answer, a week old: closed
        self.assertEqual(df.height, len(self.past) - 1)

    def test_an_old_session_krx_has_no_row_for_comes_from_kis(self):
        # 2026-08-13 traded (KIS 55.28) but KRX answered it empty, and it was cached
        # as a closed day for good (8.153). Now KIS decides: its bar, else closed.
        cached = {bd: {"BAS_DD": bd, "IDX_NM": krx.VKOSPI_INDEX_NAME, "CLSPRC_IDX": "40.00"} for bd in self.past}
        hole, holiday = self.past[5], self.past[8]
        del cached[hole], cached[holiday]
        bars = {bd: (40.0, 41.0, 39.0, 40.5) for bd in self.past if bd != holiday}
        df, kis_call = self._run(cached, {}, kis_bars=bars)                 # KRX: both empty
        self.assertEqual(self.saved[hole]["_src"], "kis")
        self.assertAlmostEqual(float(self.saved[hole]["CLSPRC_IDX"]), 40.5)
        self.assertIsNone(self.saved[holiday])
        self.assertEqual(df.height, len(self.past) - 1)

    def test_kis_failure_logs_once_and_waits(self):
        with self.assertLogs("data.collectors.krx", level="WARNING") as logs:
            df, _ = self._run({}, {}, kis_error=FileNotFoundError("no KIS keys"), krx_error=ValueError("timeout"))
        self.assertTrue(df.is_empty())
        self.assertEqual(sum("KIS VKOSPI fill skipped" in r.getMessage() for r in logs.records), 1)
        self.assertGreater(krx._VKOSPI_KIS_FAIL_TS["ts"], 0)
        _df, kis_call = self._run({}, {}, krx_error=ValueError("timeout"))   # KRX waits out its own cooldown too
        kis_call.assert_not_called()                                          # the cooldown holds


class TestLiveFigure(unittest.TestCase):
    """KIS's VKOSPI while today's KRX session runs (8.141)."""

    MON_10 = datetime(2026, 12, 14, 10, 0, tzinfo=kis._KST)

    def _live(self, now, level=49.54, open_day=True, error=None):
        fetch = MagicMock(return_value=(level, 2.45) if level else None, side_effect=error)
        with patch.object(market, "fetch_kis_index_quote", fetch), \
                patch.object(market, "is_krx_open_day", return_value=open_day):
            return market._vkospi_live(now), fetch

    def test_asks_kis_directly_during_the_day(self):
        level, fetch = self._live(self.MON_10)
        self.assertEqual(level, (49.54, 2.45))
        fetch.assert_called_once_with("VKOSPI")

    def test_none_before_the_open_on_a_closed_day_or_on_failure(self):
        for now, open_day in ((self.MON_10.replace(hour=8, minute=59), True),
                              (self.MON_10 - timedelta(days=1), True),      # Sunday
                              (self.MON_10, False)):                        # a KRX holiday
            level, fetch = self._live(now, open_day=open_day)
            self.assertIsNone(level)
            fetch.assert_not_called()
        self.assertIsNone(self._live(self.MON_10, error=FileNotFoundError("no keys"))[0])
        self.assertIsNone(self._live(self.MON_10, level=0.0)[0])

    def _pdf(self):
        days = pd.to_datetime(["2026-12-09", "2026-12-10", "2026-12-11"])
        closes = [49.76, 47.09, 47.09]
        return pd.DataFrame({"Close": closes, "Open": closes, "High": closes, "Low": closes, "Volume": 0},
                            index=pd.DatetimeIndex(days, name="Date"))

    def test_row_carries_the_live_figure_against_the_last_close(self):
        today = datetime.now(kis._KST).date()
        with patch.object(market, "_get_vkospi_pdf", return_value=self._pdf()), \
                patch.object(market, "_vkospi_live", return_value=(49.54, None)):
            row = market.fetch_indice_as_stock(("VKOSPI", market.INDEX_TICKERS["VKOSPI"]))
        self.assertAlmostEqual(row["price"], 49.54)
        self.assertAlmostEqual(row["changes"]["1d"], 2.45, places=6)        # 49.54 - 47.09, even at an equal close
        self.assertEqual((row["as_of"], row["live"]), (today.isoformat(), True))

    def test_tick_follows_the_live_figure(self):
        row = {"ticker": "VKOSPI", "is_index": True, "price": 49.00, "usd_price": 49.00, "changes": {"1d": 1.91},
               "change_mode": "abs", "as_of": datetime.now(kis._KST).date().isoformat(), "live": True}
        rows = [row]
        with patch.object(market, "_get_vkospi_pdf", return_value=self._pdf()), \
                patch.object(market, "_vkospi_live", return_value=(49.54, 2.45)):
            self.assertTrue(market.refresh_close_only_rows(rows))
            self.assertFalse(market.refresh_close_only_rows(rows))         # unchanged: no move
        self.assertAlmostEqual(rows[0]["price"], 49.54)

    def test_the_change_is_kis_own_not_the_series(self):
        # 8.153: the series one session short (yesterday not filled yet) made the
        # live 1d a two-session change; a holiday KIS's calendar could not name got
        # the last close as "today's" and 0. KIS's own change is right in both.
        with patch.object(market, "_get_vkospi_pdf", return_value=self._pdf()), \
                patch.object(market, "_vkospi_live", return_value=(51.0, 1.46)):
            row = market.fetch_indice_as_stock(("VKOSPI", market.INDEX_TICKERS["VKOSPI"]))
        self.assertAlmostEqual(row["changes"]["1d"], 1.46)                 # not 51.0 - 47.09
        with patch.object(market, "_get_vkospi_pdf", return_value=self._pdf()), \
                patch.object(market, "_vkospi_live", return_value=(47.09, -2.67)):
            row = market.fetch_indice_as_stock(("VKOSPI", market.INDEX_TICKERS["VKOSPI"]))
        self.assertAlmostEqual(row["changes"]["1d"], -2.67)               # not 0 at the last close

    def test_kis_quote_reads_level_and_signed_change(self):
        def reply(prpr, vrss, sign):
            r = MagicMock()
            r.json.return_value = {"rt_cd": "0", "output": {"bstp_nmix_prpr": prpr, "bstp_nmix_prdy_vrss": vrss,
                                                             "prdy_vrss_sign": sign}}
            return r
        for args, want in (((("49.54", "2.45", "2")), (49.54, 2.45)),
                           ((("47.09", "2.67", "5")), (47.09, -2.67)),
                           ((("47.09", "-2.67", "5")), (47.09, -2.67)),
                           ((("47.09", "0.00", "3")), (47.09, 0.0)),
                           ((("47.09", "", "2")), (47.09, None))):
            with patch.object(kis, "_kis_get", return_value=reply(*args)) as get:
                self.assertEqual(kis.fetch_kis_index_quote("VKOSPI"), want)
            self.assertEqual(get.call_args.args[2]["FID_INPUT_ISCD"], "0503")
        with patch.object(kis, "_kis_get", return_value=reply("0", "0", "3")):
            self.assertIsNone(kis.fetch_kis_index_quote("VKOSPI"))

    def test_live_card_names_no_session(self):
        card = market_cards([{"ticker": "VKOSPI", "price": 49.54, "changes": {"1d": 2.45},
                              "as_of": "2026-12-14", "live": True}])
        card = next(c for c in card if c["ticker"] == "VKOSPI")
        self.assertTrue(card["live"])
        self.assertEqual(as_of_label(card), "")

    def test_live_flag_reaches_the_dashboard_rows(self):
        from ui.universe_tab import UniverseTab
        self.assertIn("live", UniverseTab._LW_FIELDS)


if __name__ == "__main__":
    unittest.main()
