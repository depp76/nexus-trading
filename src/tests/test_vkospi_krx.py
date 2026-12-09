"""VKOSPI from the KRX Open API's derivative-index service (docs/ui.md 8.122,
code review/codex.md P1): the right endpoint, an old cache brought up to the
newest published session, recent empty replies asked again, and the session
date carried to the Dashboard card."""
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, patch

import pandas as pd
from PyQt6.QtWidgets import QApplication

from data import market
from data.collectors import krx
from portfolio.dashboard_calc import as_of_label, market_cards

app = QApplication.instance() or QApplication([])


def _item(bd: str, close: float) -> dict:
    return {"BAS_DD": bd, "IDX_NM": krx.VKOSPI_INDEX_NAME, "CLSPRC_IDX": f"{close:.2f}",
            "OPNPRC_IDX": f"{close:.2f}", "HGPRC_IDX": f"{close:.2f}", "LWPRC_IDX": f"{close:.2f}"}


def _bdays(start: date, end: date) -> list[str]:
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(start, end)]


class TestEndpoint(unittest.TestCase):

    def test_asks_the_open_api_service_not_the_portal_page(self):
        # The portal page answered 403 HTML from 2026-08-28; the service is at data-dbg.
        self.assertEqual(krx._KRX_DERIV_IDX_URL, "https://data-dbg.krx.co.kr/svc/apis/idx/drvprod_dd_trd")
        self.assertFalse(hasattr(krx, "_VKOSPI_API_DISABLED"))
        reply = MagicMock(status_code=200)
        reply.json.return_value = {"OutBlock_1": [
            {"IDX_NM": "코스피 200 변동성 매도지수", "CLSPRC_IDX": "1.00"}, _item("20261208", 51.27)]}
        with patch.object(krx, "_get_krx_auth_key", return_value="KEY"), \
                patch.object(krx._KRX_SESSION, "get", return_value=reply) as get:
            item = krx.fetch_krx_derivative_index_day("20261208")
        self.assertEqual(item["CLSPRC_IDX"], "51.27")
        self.assertEqual(get.call_args.kwargs["headers"], {"AUTH_KEY": "KEY"})
        self.assertEqual(get.call_args.kwargs["params"], {"basDd": "20261208"})

    def test_empty_reply_is_none(self):
        reply = MagicMock(status_code=200)
        reply.json.return_value = {"OutBlock_1": []}       # today's session, not published yet
        with patch.object(krx, "_get_krx_auth_key", return_value="KEY"), \
                patch.object(krx._KRX_SESSION, "get", return_value=reply):
            self.assertIsNone(krx.fetch_krx_derivative_index_day("20261209"))


class TestHistoryCatchUp(unittest.TestCase):
    """An old cache and the newest sessions' replies (codex.md P1's test)."""

    def setUp(self):
        self._fail_ts = krx._VKOSPI_LAST_FAIL_TS["ts"]
        krx._VKOSPI_LAST_FAIL_TS["ts"] = 0.0
        self.today = datetime.now().date()
        self.start = self.today - timedelta(days=60)
        days = _bdays(self.start, self.today)
        self.past = [d for d in days if d < self.today.strftime("%Y%m%d")]
        self.prev, self.last = self.past[-2], self.past[-1]       # the two newest published sessions
        old_end = (self.today - timedelta(days=30)).strftime("%Y%m%d")
        # The stale cache: closes up to a month ago (like vkospi_cache.json's 2026-08-28).
        self.cache = {bd: _item(bd, 40.0) for bd in days if bd <= old_end}
        self.saved = None

    def tearDown(self):
        krx._VKOSPI_LAST_FAIL_TS["ts"] = self._fail_ts

    def _run(self, replies: dict):
        asked = []

        def fetch(bd, index_name=krx.VKOSPI_INDEX_NAME):
            asked.append(bd)
            return replies.get(bd)

        def save(cache):
            self.saved = dict(cache)
        with patch.object(krx, "_load_vkospi_cache", return_value=dict(self.cache)), \
                patch.object(krx, "_save_vkospi_cache", side_effect=save), \
                patch.object(krx, "fetch_krx_derivative_index_day", side_effect=fetch):
            df = krx.fetch_vkospi_history(self.start.isoformat(), request_delay=0)
        return df, asked

    def test_old_cache_catches_up_to_the_newest_session(self):
        df, asked = self._run({self.prev: _item(self.prev, 50.80), self.last: _item(self.last, 51.27)})
        self.assertNotIn(min(self.cache), asked)                           # cached dates are not asked again
        self.assertIn(self.last, asked)
        self.assertEqual(df.get_column("Date")[-1].strftime("%Y%m%d"), self.last)
        self.assertAlmostEqual(df.get_column("Close")[-1], 51.27)
        self.assertAlmostEqual(df.get_column("Close")[-2], 50.80)
        # The row the Universe builds from it: the newest close, its one-session
        # change in points and the session it is (docs/ui.md 8.122).
        pdf = df.to_pandas()
        pdf["Date"] = pd.to_datetime(pdf["Date"])
        with patch.object(market, "_get_vkospi_pdf", return_value=pdf.set_index("Date")):
            row = market.fetch_indice_as_stock(("VKOSPI", market.INDEX_TICKERS["VKOSPI"]))
        self.assertAlmostEqual(row["price"], 51.27)
        self.assertAlmostEqual(row["changes"]["1d"], 0.47, places=6)
        self.assertEqual(row["change_mode"], "abs")
        last = datetime.strptime(self.last, "%Y%m%d").date()
        self.assertEqual(row["as_of"], last.isoformat())

    def test_recent_empty_replies_are_asked_again_older_ones_are_closed_days(self):
        _df, _asked = self._run({self.prev: _item(self.prev, 50.80)})     # the newest not published yet
        recent = (self.today - timedelta(days=krx._VKOSPI_RECENT_DAYS)).strftime("%Y%m%d")
        self.assertNotIn(self.last, self.saved)                             # left out: asked next time
        self.assertIn(self.prev, self.saved)
        older_empty = [bd for bd in self.saved if self.saved[bd] is None]
        self.assertTrue(older_empty)
        self.assertTrue(all(bd < recent for bd in older_empty))
        # The next run asks the missing recent session again and gets it.
        self.cache = self.saved
        df, asked = self._run({self.last: _item(self.last, 51.27)})
        self.assertIn(self.last, asked)
        self.assertNotIn(older_empty[0], asked)                           # a closed day stays closed
        self.assertAlmostEqual(df.get_column("Close")[-1], 51.27)

    def test_a_recent_none_from_an_older_cache_is_asked_again(self):
        # Before 2026-12-09 any empty reply but today's was cached as None.
        self.cache[self.last] = None
        _df, asked = self._run({self.last: _item(self.last, 51.27)})
        self.assertIn(self.last, asked)
        self.assertEqual(self.saved[self.last]["CLSPRC_IDX"], "51.27")


class TestDashboardSession(unittest.TestCase):

    ROWS = [{"ticker": "^KS11", "price": 2612.35, "changes": {"1d": 0.83}},
            {"ticker": "VKOSPI", "price": 51.27, "changes": {"1d": 0.47}, "as_of": "2026-12-08"}]

    def test_card_carries_the_session(self):
        cards = {c["ticker"]: c for c in market_cards(self.ROWS)}
        self.assertEqual(cards["VKOSPI"]["as_of"], "2026-12-08")
        self.assertIsNone(cards["^KS11"]["as_of"])
        self.assertEqual(as_of_label(cards["VKOSPI"]), "12/08")
        self.assertEqual(as_of_label(cards["^KS11"]), "")
        self.assertEqual(as_of_label({"as_of": "garbage"}), "")
        # No usable price: no session either.
        cards = {c["ticker"]: c for c in market_cards([{"ticker": "VKOSPI", "price": 0, "as_of": "2026-12-08"}])}
        self.assertIsNone(cards["VKOSPI"]["as_of"])

    def test_caption_and_tooltips_name_the_session(self):
        import trade_db
        trade_db.init_db()
        from ui.dashboard_tab import DashboardTab
        tab = DashboardTab()
        self.addCleanup(tab.close)
        tab.resize(1600, 700)
        tab.show()
        tab.set_index_rows(self.ROWS)
        app.processEvents()
        strip = tab._market
        self.assertEqual(strip.captions["VKOSPI"].text(), "VKOSPI · 12/08")
        self.assertIn("2026-12-08", strip.cells["VKOSPI"][0].toolTip())
        self.assertIn("2026-12-08", strip.cells["VKOSPI"][1].toolTip())
        self.assertEqual(strip.captions["^KS11"].text(), "KOSPI")
        # 8.110: the date does not widen the cell -- one width over both market strips.
        widths = {w.width() for s in (tab._market, tab._us) for w in s.cell_widgets.values()}
        self.assertEqual(len(widths), 1)
        # A row without a session (an older Universe cache) drops the date again.
        tab.set_index_rows([dict(self.ROWS[1], as_of=None)])
        self.assertEqual(strip.captions["VKOSPI"].text(), "VKOSPI")
        self.assertEqual(strip.cells["VKOSPI"][0].toolTip(), "")


if __name__ == "__main__":
    unittest.main()
