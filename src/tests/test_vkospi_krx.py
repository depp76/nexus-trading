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


def _no_kis(case: unittest.TestCase) -> None:
    """KRX alone: no KIS fill of the history nor live figure (8.141, tested in
    test_vkospi_kis.py)."""
    for target, name, value in ((krx, "_fill_from_kis", False), (market, "_vkospi_live", None)):
        p = patch.object(target, name, return_value=value)
        p.start()
        case.addCleanup(p.stop)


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

    def _error(self, status: int, body: dict | None):
        reply = MagicMock(status_code=status, text="raw body")
        if body is None:
            reply.json.side_effect = ValueError("not json")
        else:
            reply.json.return_value = body
        with patch.object(krx, "_get_krx_auth_key", return_value="KEY"), \
                patch.object(krx._KRX_SESSION, "get", return_value=reply), \
                self.assertRaises(krx.KrxApiError) as ctx:
            krx.fetch_krx_derivative_index_day("20261211")
        return str(ctx.exception)

    def test_a_missing_path_is_not_reported_as_an_approval_problem(self):
        """codex.md P1: the 404 of 2026-12-12 named the path, not the key."""
        msg = self._error(404, {"respMsg": "[svc/apis/idx/drvprod_dd_trd] API referenced by the path does not exist.",
                                "respCode": "404"})
        self.assertIn("HTTP 404", msg)
        self.assertIn("API referenced by the path does not exist.", msg)
        self.assertNotIn("..", msg)
        self.assertNotIn("approval", msg)
        self.assertNotIn("approval", self._error(500, None))          # a server error, a non-JSON body
        self.assertIn("raw body", self._error(500, None))

    def test_an_unauthorized_key_gets_the_approval_hint(self):
        msg = self._error(401, {"respMsg": "Unauthorized API Call", "respCode": "401"})
        self.assertIn("HTTP 401 (respCode 401): Unauthorized API Call.", msg)
        self.assertIn("approval", msg)


class TestHistoryCatchUp(unittest.TestCase):
    """An old cache and the newest sessions' replies (codex.md P1's test)."""

    def setUp(self):
        self._fail_ts = krx._VKOSPI_LAST_FAIL_TS["ts"]
        krx._VKOSPI_LAST_FAIL_TS["ts"] = 0.0
        _no_kis(self)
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
                patch.object(krx, "_get_krx_auth_key", return_value="KEY"), \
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


class TestRefusedBatch(unittest.TestCase):
    """A missing or refused key fails once, not once per date (code review 2026-12-09)."""

    def setUp(self):
        self._fail_ts = krx._VKOSPI_LAST_FAIL_TS["ts"]
        krx._VKOSPI_LAST_FAIL_TS["ts"] = 0.0
        self.addCleanup(krx._VKOSPI_LAST_FAIL_TS.__setitem__, "ts", self._fail_ts)
        _no_kis(self)
        self._key = dict(krx._KRX_KEY_CACHE)
        krx._KRX_KEY_CACHE.clear()
        self.addCleanup(krx._KRX_KEY_CACHE.update, self._key)
        self.start = (datetime.now().date() - timedelta(days=60)).isoformat()

    def _patches(self):
        return (patch.object(krx, "_load_vkospi_cache", return_value={}),
                patch.object(krx, "_save_vkospi_cache"))

    def test_no_key_asks_nothing_and_logs_one_line(self):
        load, save = self._patches()
        with load, save, patch.dict("os.environ", {"KRX_AUTH_KEY": ""}), \
                patch.object(krx._KRX_SESSION, "get") as get, \
                self.assertLogs("data.collectors.krx", level="WARNING") as logs:
            df = krx.fetch_vkospi_history(self.start, request_delay=0)
        self.assertTrue(df.is_empty())
        get.assert_not_called()
        self.assertEqual(len(logs.records), 1)
        self.assertGreater(krx._VKOSPI_LAST_FAIL_TS["ts"], 0)               # the cooldown holds the retries

    def test_a_refused_reply_stops_the_batch(self):
        refused = MagicMock(status_code=401, text="unauthorized")
        refused.json.return_value = {"respCode": "401", "respMsg": "Unauthorized Key"}
        load, save = self._patches()
        with load, save, patch.dict("os.environ", {"KRX_AUTH_KEY": "BAD"}), \
                patch.object(krx._KRX_SESSION, "get", return_value=refused) as get, \
                self.assertLogs("data.collectors.krx", level="WARNING") as logs:
            krx.fetch_vkospi_history(self.start, max_workers=1, request_delay=0)
        dates = len(_bdays(datetime.fromisoformat(self.start).date(), datetime.now().date()))
        self.assertGreater(dates, 30)
        self.assertLessEqual(get.call_count, 2)                             # not one per date
        self.assertEqual(len(logs.records), 1)
        self.assertGreater(krx._VKOSPI_LAST_FAIL_TS["ts"], 0)


class TestTickPicksUpTheNewSession(unittest.TestCase):
    """KRX publishes a session the next morning, after the day's first full
    refresh: the 60 s tick brings the row up (code review 2026-12-09)."""

    ROW = {"ticker": "VKOSPI", "is_index": True, "price": 50.80, "usd_price": 50.80,
           "changes": {"1d": 2.09}, "change_mode": "abs", "as_of": "2026-12-07"}

    def setUp(self):
        _no_kis(self)

    @staticmethod
    def _pdf(days, closes):
        return pd.DataFrame({"Close": closes, "Open": closes, "High": closes, "Low": closes, "Volume": 0},
                            index=pd.DatetimeIndex(pd.to_datetime(days), name="Date"))

    def test_new_session_moves_the_row(self):
        rows = [dict(self.ROW)]
        pdf = self._pdf(["2026-12-04", "2026-12-07", "2026-12-08"], [48.71, 50.80, 51.27])
        with patch.object(market, "_get_vkospi_pdf", return_value=pdf):
            self.assertTrue(market.refresh_close_only_rows(rows))
        self.assertEqual(rows[0]["as_of"], "2026-12-08")
        self.assertAlmostEqual(rows[0]["price"], 51.27)
        self.assertAlmostEqual(rows[0]["usd_price"], 51.27)
        self.assertAlmostEqual(rows[0]["changes"]["1d"], 0.47, places=6)

    def test_same_session_or_no_series_leaves_the_row(self):
        rows = [dict(self.ROW)]
        same = self._pdf(["2026-12-04", "2026-12-07"], [48.71, 50.80])
        with patch.object(market, "_get_vkospi_pdf", return_value=same):
            self.assertFalse(market.refresh_close_only_rows(rows))
        with patch.object(market, "_get_vkospi_pdf", return_value=None):
            self.assertFalse(market.refresh_close_only_rows(rows))
        self.assertEqual(rows[0], self.ROW)
        with patch.object(market, "_get_vkospi_pdf") as get:
            self.assertFalse(market.refresh_close_only_rows([{"ticker": "^KS11", "is_index": True}]))
        get.assert_not_called()

    def test_the_tick_carries_the_session_to_the_universe_rows(self):
        from threads.universe_threads import UniverseLightweightFetchThread
        from ui.universe_tab import UniverseTab
        self.assertIn("as_of", UniverseTab._LW_FIELDS)
        out = []
        moved = {"price": 51.27, "usd_price": 51.27, "changes": {"1d": 0.47}, "as_of": "2026-12-08"}
        with patch("data_fetcher.refresh_close_only_rows",
                   side_effect=lambda rows: rows[0].update(moved) or True) as refresh, \
                patch("data_fetcher.attach_market_pulse", return_value=False):
            t = UniverseLightweightFetchThread([dict(self.ROW)])
            t.finished_all.connect(out.append)
            t.run()
        refresh.assert_called_once()
        self.assertEqual(out[0][0]["as_of"], "2026-12-08")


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
