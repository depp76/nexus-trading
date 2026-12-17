"""The reviews of the late-network fix (code review/codex.md and gemini.md, 2026-12-17).

What 8aa6e58 left open, each reproduced through the real services.universe.load_universe
with the collectors replaced where it is about the rows:

- a market whose listing was read and then got no price for any stock counted as
  loaded (rows at 0, no retry, no error);
- index rows that did not come while others did were never asked again, and a load
  with fewer index rows dropped the rows the server had;
- a network that came up while the failed load ran was read as "up", so the data
  layer's remembered failures were not forgotten before the retry;
- a DNS lookup that hangs held the start's wait past its limit, and the wait could not
  be ended at a shutdown;
- a minute's :00 before the retry of a first load that gave nothing counted as an update;
- the switched-off markets' members kept their ten-minute wait after the network was back;
- the minute loop read the wall clock for a retry time set by the state's clock.
"""
import asyncio
import datetime as dt
import socket
import threading
import time
import unittest
from unittest.mock import patch

import polars as pl
from fastapi.testclient import TestClient

from data import market as market_mod
from data.quotes import Quote
from server.app import create_app
from server.auth import Auth
from server.state import UniverseState
from services import network
from services import universe as svc


class _Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now

    def add(self, **kw):
        self.now += dt.timedelta(**kw)


CODES = {"KOSPI": ["000010", "000020", "000030"], "KOSDAQ": ["100010", "100020"]}
NAVER_INDICES = ("KOSPI", "KOSDAQ")         # the index rows Naver's history gives; the rest are Yahoo's


class _Sources:
    """The collectors behind load_universe, each switched on or off: Naver's listing,
    the KR quotes, the daily bars and the index rows by label."""

    def __init__(self):
        self.listing = True
        self.quotes = True
        self.bars = True
        self.indices = set(market_mod.INDEX_TICKERS)
        self.listing_calls = 0
        self.index_calls = []

    def kr_listing(self, market, top_n):
        self.listing_calls += 1
        if not self.listing:
            raise market_mod.IncompleteListing(f"{market} listing: no page of Naver's listing was read")
        return [{"Code": code, "Name": f"name {code}", "Marcap": 1e12} for code in CODES[market]]

    def kr_quotes(self, codes, nxt=False):
        if not self.quotes:
            return {}
        return {code: Quote(100.0 + i, 100.0 + i, dt.date(2026, 12, 17), "naver") for i, code in enumerate(codes)}

    def history(self, ticker, start=None, *args, **kw):
        if not self.bars:
            return pl.DataFrame()
        return pl.DataFrame({"Date": [dt.date(2026, 12, 16)], "Close": [90.0]})

    def index_row(self, item):
        label, (ticker, _color) = item
        self.index_calls.append(label)
        if label not in self.indices:
            return None
        return {"ticker": ticker, "name": label, "market": "Index", "price": 1000.0, "is_index": True,
                "changes": {}, "index_order": list(market_mod.INDEX_TICKERS).index(label)}

    def patched(self):
        """Every collector the full load and the index retry reach, replaced."""
        stack = unittest.mock.patch.multiple(
            market_mod,
            _fetch_kr_listing_naver=self.kr_listing,
            get_kr_quotes=self.kr_quotes,
            get_historical_data=self.history,
            fetch_historical_changes=lambda *a, **kw: {},
            fetch_naver_per_batch=lambda codes: {},
            fetch_naver_annual_consensus_batch=lambda codes: {},
            fetch_indice_as_stock=self.index_row,
            attach_market_pulse=lambda rows: False,
        )
        return stack


def _markets(rows):
    return {r.get("market") for r in rows}


def _index_tickers(rows):
    return [r["ticker"] for r in rows if r.get("is_index")]


class TestAMarketWithNoPriceIsAFailedPart(unittest.TestCase):
    """codex P1 (services/universe.py:138): the listing was read, then no quote and no
    daily bar came. Every stock was a row at price 0 and the market counted as loaded."""

    def setUp(self):
        self.src = _Sources()

    def test_no_quote_and_no_bar_for_any_stock_fails_the_market(self):
        self.src.quotes = self.src.bars = False
        with self.src.patched():
            rows, failed = svc.load_universe(("KOSPI", "KOSDAQ"))
        self.assertEqual(failed, ["KOSPI", "KOSDAQ"])
        self.assertEqual(_markets(rows), {"Index"})                  # the index rows alone, none at price 0

    def test_the_last_close_still_stands_in_for_a_missing_quote(self):
        self.src.quotes = False                                      # the designed fallback is no failure
        with self.src.patched():
            rows, failed = svc.load_universe(("KOSPI", "KOSDAQ"))
        self.assertEqual(failed, [])
        self.assertEqual({r["price"] for r in rows if not r.get("is_index")}, {90.0})

    def test_the_server_keeps_its_prices_says_so_and_tries_again(self):
        clock = _Clock(dt.datetime(2026, 12, 17, 7, 0, 0))
        state = UniverseState(("KOSPI", "KOSDAQ"), clock=clock)
        with self.src.patched(), patch("services.universe.refresh_quotes", return_value=""):
            state.tick()                                             # a good load
            before = {r["ticker"]: r["price"] for r in state.rows if not r.get("is_index")}
            self.assertEqual(len(before), 5)
            self.src.quotes = self.src.bars = False                  # the next day's load gets no price
            clock.add(days=1)
            state.tick()
            status = state.retry_status()
            self.assertEqual((status["failures"], status["failed_parts"]), (1, ["KOSPI", "KOSDAQ"]))
            self.assertEqual(status["next_retry_at"], clock.now + dt.timedelta(seconds=30))
            self.assertIn("KOSPI", state.error)
            self.assertEqual({r["ticker"]: r["price"] for r in state.rows if not r.get("is_index")}, before)
            self.src.quotes = self.src.bars = True                   # the prices are back
            clock.add(seconds=30)
            state.tick(quotes=False)
        status = state.retry_status()
        self.assertEqual((status["failures"], status["failed_parts"], status["next_retry_at"]), (0, [], None))
        self.assertEqual(state.error, "")


class TestIndexRowsThatDidNotCome(unittest.TestCase):
    """codex P1 (services/universe.py:197): Yahoo's index quotes failed while Naver's two
    came, the index part counted as loaded, and the others waited for the next day."""

    def setUp(self):
        self.src = _Sources()
        self.clock = _Clock(dt.datetime(2026, 12, 17, 7, 0, 0))
        self.state = UniverseState(("KOSPI", "KOSDAQ"), clock=self.clock)

    def _tick(self, quotes=True):
        with self.src.patched(), patch("services.universe.refresh_quotes", return_value=""):
            return self.state.tick(quotes=quotes)

    def test_missing_indices_are_named(self):
        rows = [{"ticker": "^KS11", "is_index": True}, {"ticker": "^KQ11", "is_index": True},
                {"ticker": "^GSPC", "market": "S&P500"}]            # a stock row is no index row
        missing = svc.missing_indices(rows)
        self.assertNotIn("KOSPI", missing)
        self.assertIn("S&P500", missing)
        self.assertEqual(len(missing), len(market_mod.INDEX_TICKERS) - 2)

    def test_only_the_missing_indices_are_asked_again_until_they_come(self):
        self.src.indices = set(NAVER_INDICES)                        # Yahoo is not answering yet
        self._tick()
        yahoo = [label for label in market_mod.INDEX_TICKERS if label not in NAVER_INDICES]
        status = self.state.retry_status()
        self.assertEqual((status["failures"], status["failed_parts"], status["missing_indices"]), (1, [], yahoo))
        self.assertEqual(status["next_retry_at"], self.clock.now + dt.timedelta(seconds=30))
        self.assertIn("S&P500", self.state.error)
        self.assertEqual(_markets(self.state.rows), {"Index", "KOSPI", "KOSDAQ"})   # the markets are there
        listings = self.src.listing_calls

        self.src.index_calls.clear()
        self.clock.add(seconds=30)
        self._tick(quotes=False)                                     # still not: the next try is later
        self.assertEqual(self.src.index_calls and sorted(self.src.index_calls), sorted(yahoo))
        status = self.state.retry_status()
        self.assertEqual((status["failures"], status["next_retry_at"]),
                         (2, self.clock.now + dt.timedelta(seconds=60)))

        self.src.indices = set(market_mod.INDEX_TICKERS) - {"VKOSPI"}     # all but one come
        self.clock.add(seconds=60)
        version = self.state.version
        self.assertTrue(self._tick(quotes=False))
        self.assertEqual(self.state.version, version + 1)
        self.assertEqual(self.state.retry_status()["missing_indices"], ["VKOSPI"])
        expected = [t for label, (t, _c) in market_mod.INDEX_TICKERS.items() if label != "VKOSPI"]
        self.assertEqual(_index_tickers(self.state.rows), expected)  # in the indices' order, before the stocks
        self.assertTrue(all(r.get("is_index") for r in self.state.rows[:len(expected)]))

        self.src.indices = set(market_mod.INDEX_TICKERS)
        self.src.index_calls.clear()
        self.clock.add(seconds=120)
        self._tick(quotes=False)
        self.assertEqual(self.src.index_calls, ["VKOSPI"])
        status = self.state.retry_status()
        self.assertEqual((status["failures"], status["missing_indices"], status["next_retry_at"]), (0, [], None))
        self.assertEqual(self.state.error, "")
        self.assertEqual(self.src.listing_calls, listings)           # the markets were never loaded again for it

    def test_a_load_with_fewer_index_rows_keeps_the_rows_it_had(self):
        self._tick()                                                 # all sixteen
        self.assertEqual(len(_index_tickers(self.state.rows)), len(market_mod.INDEX_TICKERS))
        self.src.indices = set(NAVER_INDICES)
        self.clock.add(days=1)
        self._tick()                                                 # the new day's load: Yahoo fails
        self.assertEqual(len(_index_tickers(self.state.rows)), len(market_mod.INDEX_TICKERS))
        status = self.state.retry_status()                           # every index has a row: nothing to retry
        self.assertEqual((status["failures"], status["missing_indices"], status["next_retry_at"]), (0, [], None))

    def test_an_index_that_never_comes_does_not_put_the_new_day_off(self):
        self.src.indices = set(market_mod.INDEX_TICKERS) - {"VKOSPI"}
        self._tick()
        self.assertEqual(self.state.retry_status()["missing_indices"], ["VKOSPI"])
        listings = self.src.listing_calls
        self.clock.add(days=1)                                       # far past the retry's time: that comes first
        self._tick()
        self.assertEqual(self.src.listing_calls, listings)
        self.clock.add(seconds=1)                                    # ... and the new day's full load at the next step
        self._tick()
        self.assertEqual(self.src.listing_calls, listings + 2)

    def test_only_the_asked_labels_are_fetched(self):
        with self.src.patched():
            rows = svc.load_indices(["S&P500", "VIX"])
        self.assertEqual([r["ticker"] for r in rows], ["^GSPC", "^VIX"])
        self.assertEqual(sorted(self.src.index_calls), ["S&P500", "VIX"])


class _Network:
    def __init__(self, up=False):
        self.up = up

    def __call__(self):
        return self.up


INDEX = [{"ticker": "^KS11", "is_index": True, "price": 2500.0}]
STOCKS = [{"ticker": "000010", "market": "KOSPI", "price": 10.0}]


class TestANetworkThatCameUpDuringTheLoad(unittest.TestCase):
    """codex P1 (server/state.py:151), gemini P0: the check after the load alone said
    "up", and the retry met the failures remembered from the load that ran without it."""

    def setUp(self):
        self.clock = _Clock(dt.datetime(2026, 12, 17, 7, 0, 0))
        self.net = _Network(up=False)
        self.state = UniverseState(("KOSPI",), clock=self.clock, network_ok=self.net)

    def test_the_failures_are_forgotten_before_the_retry(self):
        def load_while_the_network_comes(*args, **kw):
            self.net.up = True
            return list(INDEX), ["KOSPI"]
        with patch("services.universe.load_universe", side_effect=load_while_the_network_comes), \
                patch("services.network.forget_failures") as forget:
            self.state.tick()
            self.assertEqual(forget.call_count, 0)
            self.assertTrue(self.state.retry_status()["network_down"])
        self.clock.add(seconds=30)
        order = []
        with patch("services.universe.load_universe",
                   side_effect=lambda *a, **kw: order.append("load") or (INDEX + STOCKS, [])), \
                patch("services.network.forget_failures", side_effect=lambda: order.append("forget")):
            self.state.tick(quotes=False)
        self.assertEqual(order, ["forget", "load"])                  # once, and before the load
        self.assertFalse(self.state.retry_status()["network_down"])

    def test_a_network_that_went_during_the_load_counts_too(self):
        self.net.up = True

        def load_while_the_network_goes(*args, **kw):
            self.net.up = False
            return list(INDEX), ["KOSPI"]
        with patch("services.universe.load_universe", side_effect=load_while_the_network_goes):
            self.state.tick()
        self.assertTrue(self.state.retry_status()["network_down"])

    def test_the_members_of_the_switched_off_markets_are_due_again(self):
        """gemini P2: their fetch failed without the network and waited ten minutes on."""
        with patch("services.universe.load_universe", return_value=(list(INDEX), ["KOSPI"])), \
                patch("services.universe.index_members", return_value={}) as members, \
                patch("services.network.forget_failures"):
            self.state.tick()
            self.state.refresh_index_members()                       # fails: due in ten minutes
            self.assertEqual(members.call_count, 1)
            self.state.refresh_index_members()
            self.assertEqual(members.call_count, 1)
            self.net.up = True
            self.clock.add(seconds=30)
            self.state.tick(quotes=False)                            # the network is back
            self.state.refresh_index_members()
            self.assertEqual(members.call_count, 2)


class TestATickWithNoRows(unittest.TestCase):
    """codex P1 (server/state.py:210): a minute's :00 before the retry of a first load
    that gave nothing refreshed no quote and called it an update."""

    def test_nothing_is_refreshed_and_nothing_changes(self):
        clock = _Clock(dt.datetime(2026, 12, 17, 7, 0, 36))
        state = UniverseState(("KOSPI", "KOSDAQ"), clock=clock, network_ok=lambda: True)
        with patch("services.universe.load_universe", return_value=([], ["Indices", "KOSPI", "KOSDAQ"])) as load, \
                patch("services.universe.refresh_quotes", return_value="") as refresh:
            state.tick()
            clock.now = dt.datetime(2026, 12, 17, 7, 1, 0)           # the minute's :00, before the retry
            self.assertFalse(state.tick())
            self.assertEqual((refresh.call_count, load.call_count), (0, 1))
            snap = state.snapshot()
            self.assertEqual((snap["version"], snap["updated_at"], snap["loaded"]), (0, None, False))
            clock.add(seconds=6)                                     # 07:01:06: the retry
            state.tick(quotes=False)
            self.assertEqual(load.call_count, 2)


class _Hanging:
    """A resolver that does not answer until released."""

    def __init__(self):
        self.release = threading.Event()
        self.calls = 0

    def __call__(self, host, port):
        self.calls += 1
        self.release.wait(10)
        return [("addr",)]


class TestADnsLookupThatHangs(unittest.TestCase):
    """codex P1 (services/network.py:55): the time limit was looked at only after the
    blocking lookups came back."""

    def setUp(self):
        self.hang = _Hanging()
        self.addCleanup(self.hang.release.set)

    def test_a_check_gives_up_at_its_limit(self):
        started = time.monotonic()
        self.assertFalse(network.dns_ready(resolve=self.hang, timeout_s=0.1))
        self.assertLess(time.monotonic() - started, 2)

    def test_lookups_do_not_pile_up(self):
        for _ in range(3):
            self.assertFalse(network.dns_ready(hosts=("a.example",), resolve=self.hang, timeout_s=0.05))
        self.assertEqual(self.hang.calls, 1)                         # the later checks waited for the first
        self.hang.release.set()
        self.assertTrue(network.dns_ready(hosts=("a.example",), resolve=self.hang, timeout_s=5))

    def test_the_wait_holds_its_limit(self):
        started = time.monotonic()
        self.assertFalse(network.wait_for_dns(timeout_s=0.3, poll_s=0.05, resolve=self.hang))
        self.assertLess(time.monotonic() - started, 2)               # 200 s with two 100 s lookups before

    def test_the_first_load_starts_and_its_retry_is_on_record(self):
        state = UniverseState(("KOSPI", "KOSDAQ"))
        with patch.object(network, "_resolve", self.hang), patch.object(network, "DNS_WAIT_S", 0.3), \
                patch.object(network, "DNS_POLL_S", 0.05), patch.object(network, "DNS_CHECK_S", 0.1), \
                patch("services.universe.load_universe", return_value=([], ["Indices", "KOSPI", "KOSDAQ"])) as load:
            started = time.monotonic()
            self.assertFalse(state.wait_for_network())
            state.full_load()
            self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(load.call_count, 1)
        status = state.retry_status()
        self.assertEqual((status["failures"], status["network_down"]), (1, True))
        self.assertIsNotNone(status["next_retry_at"])


def _down(host, port):
    raise socket.gaierror(8, "nodename nor servname provided, or not known")


class TestAShutdownDuringTheWaitForDns(unittest.TestCase):
    """gemini P1 (services/network.py:46): the wait slept in a worker thread a cancelled
    task does not reach, so a restart in the first minutes after a boot hung on it."""

    def test_stop_ends_the_wait(self):
        stop = threading.Event()
        threading.Timer(0.2, stop.set).start()
        started = time.monotonic()
        self.assertFalse(network.wait_for_dns(timeout_s=60, poll_s=30, resolve=_down, stop=stop))
        self.assertLess(time.monotonic() - started, 5)

    def test_the_server_going_down_ends_the_worker(self):
        state = UniverseState(("KOSPI", "KOSDAQ"))
        app = create_app(state, Auth(password="pw", secret="s"), start_loop=True)
        with patch.object(network, "_resolve", _down), patch.object(network, "DNS_WAIT_S", 60), \
                patch.object(network, "DNS_POLL_S", 30), \
                patch("services.universe.load_universe", return_value=([], ["Indices"])), \
                patch("services.universe.index_members", return_value={}), \
                patch("services.backup.DailyBackup.due", return_value=False):
            with TestClient(app) as client:
                deadline = time.monotonic() + 5
                while not client.get("/api/health").json()["retry"]["waiting_for_network"]:
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.02)
                leaving = time.monotonic()
            # Out of the server, and soon (60 s before): the worker's wait has ended (it
            # clears the mark as it leaves).
            self.assertLess(time.monotonic() - leaving, 10)
            deadline = time.monotonic() + 3
            while state.retry_status()["waiting_for_network"] and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertFalse(state.retry_status()["waiting_for_network"])


class TestTheLoopReadsTheStatesClock(unittest.TestCase):
    """gemini P1 (server/app.py:125): the retry's time is set by the state's clock and
    was compared with the wall clock."""

    def test_seconds_to_retry_is_by_the_states_own_clock(self):
        clock = _Clock(dt.datetime(2020, 1, 2, 7, 0, 36))
        state = UniverseState(("KOSPI",), clock=clock, network_ok=lambda: True)
        with patch("services.universe.load_universe", return_value=([], ["Indices", "KOSPI"])):
            state.tick()
        self.assertEqual(state.seconds_to_retry(), 30)
        clock.add(seconds=10)
        self.assertEqual(state.seconds_to_retry(), 20)

    def test_the_loop_does_not_spin_on_a_retry_time_of_another_clock(self):
        clock = _Clock(dt.datetime(2020, 1, 2, 7, 0, 20))            # long before the wall clock's now
        state = UniverseState(("KOSPI",), clock=clock, network_ok=lambda: True)
        app = create_app(state, Auth(password="pw", secret="s"), start_loop=True)
        retries = []
        with patch("services.universe.load_universe", return_value=([], ["Indices", "KOSPI"])), \
                patch("services.universe.index_members", return_value={}), \
                patch("services.backup.DailyBackup.due", return_value=False), \
                patch.object(UniverseState, "retry", side_effect=lambda: retries.append(1) or False):
            with TestClient(app):
                deadline = time.monotonic() + 5
                while state.retry_status()["failures"] < 1:
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.02)
                time.sleep(0.5)                                      # the retry is 30 s away by the state's clock
        self.assertEqual(retries, [])


class TestTheMembersTaskIsAwaited(unittest.TestCase):
    """gemini P1: the loop's end cancelled the members task without awaiting it. No
    task was seen left behind before the change either; this holds the shutdown to it."""

    def test_no_task_is_left_when_the_server_stops(self):
        state = UniverseState(("KOSPI",), network_ok=lambda: True)
        app = create_app(state, Auth(password="pw", secret="s"), start_loop=True)
        entered, left = threading.Event(), threading.Event()

        def slow_members(markets):
            entered.set()
            left.wait(5)
            return {}
        pending = []

        async def serve():
            async with app.router.lifespan_context(app):
                while not entered.is_set():
                    await asyncio.sleep(0.01)
            current = asyncio.current_task()
            pending.extend(t for t in asyncio.all_tasks() if t is not current and not t.done())
        with patch("services.universe.load_universe", return_value=(INDEX + STOCKS, [])), \
                patch("services.universe.refresh_quotes", return_value=""), \
                patch("services.universe.index_members", side_effect=slow_members), \
                patch("services.backup.DailyBackup.due", return_value=False):
            try:
                loop = asyncio.new_event_loop()
                loop.run_until_complete(serve())
            finally:
                left.set()
                loop.run_until_complete(loop.shutdown_default_executor())
                loop.close()
        self.assertEqual(pending, [])


if __name__ == "__main__":
    unittest.main()
