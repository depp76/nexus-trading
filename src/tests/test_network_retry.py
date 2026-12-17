"""A server started before the network (2026-12-17, Mac mini LaunchDaemon at boot).

The server came up before Wi-Fi and DNS: the Naver lists and the Yahoo quotes failed
with a NameResolutionError, the Universe kept the two index rows, and the 10-minute
retry met the failures the data layer remembers. Now the start waits for DNS (with a
time limit), a load that missed a part is tried again after 30 s doubling to 5
minutes, the remembered failures are forgotten when the network is back, and
/api/health, /api/universe and the WebSocket notice say where it stands.
"""
import datetime as dt
import socket
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from server.app import create_app
from server.auth import Auth
from server.state import UniverseState, retry_delay
from services import network


class _Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now

    def add(self, **kw):
        self.now += dt.timedelta(**kw)


INDEX = [{"ticker": "^KS11", "is_index": True, "price": 2500.0}, {"ticker": "^KQ11", "is_index": True, "price": 800.0}]


def _market(market, n=3):
    return [{"ticker": f"{market}{i}", "market": market, "price": 10.0} for i in range(n)]


FULL = INDEX + _market("KOSPI") + _market("KOSDAQ")


class _Network:
    """A network that comes up when told: the resolver and the Universe load fail until then."""
    def __init__(self):
        self.up = False
        self.loads = 0

    def resolve(self, host, port):
        if not self.up:
            raise socket.gaierror(8, "nodename nor servname provided, or not known")
        return [("addr",)]

    def load_universe(self, *args, **kw):
        self.loads += 1
        if self.up:
            return list(FULL), []
        # Yahoo's index quotes may get through a cache while the lists fail: indices only.
        return list(INDEX), ["KOSPI", "KOSDAQ"]


class TestRetryDelay(unittest.TestCase):
    def test_doubles_from_the_first_and_stops_at_the_most(self):
        self.assertEqual([retry_delay(n, 30, 300) for n in range(1, 8)], [30, 60, 120, 240, 300, 300, 300])


class TestDnsWait(unittest.TestCase):
    def test_dns_ready_is_false_on_a_resolver_error(self):
        net = _Network()
        self.assertFalse(network.dns_ready(resolve=net.resolve))
        net.up = True
        self.assertTrue(network.dns_ready(resolve=net.resolve))

    def test_waits_until_the_network_is_up(self):
        clock = _Clock(0.0)
        net = _Network()
        slept = []

        def sleep(s):
            slept.append(s)
            clock.now += s
            if clock.now >= 20:
                net.up = True
        self.assertTrue(network.wait_for_dns(timeout_s=180, poll_s=5, resolve=net.resolve,
                                             sleep=sleep, clock=lambda: clock.now))
        self.assertEqual(slept, [5, 5, 5, 5])

    def test_gives_up_at_the_time_limit(self):
        now = [0.0]
        slept = []

        def sleep(s):
            slept.append(s)
            now[0] += s
        self.assertFalse(network.wait_for_dns(timeout_s=12, poll_s=5, resolve=_Network().resolve,
                                              sleep=sleep, clock=lambda: now[0]))
        self.assertEqual(slept, [5, 5, 2])                   # never past the limit
        self.assertEqual(now[0], 12)


class TestLateNetworkState(unittest.TestCase):
    """The state's schedule on a fake clock while the network comes up late."""

    def setUp(self):
        self.clock = _Clock(dt.datetime(2026, 12, 17, 7, 0, 0))
        self.net = _Network()
        self.state = UniverseState(("KOSPI", "KOSDAQ"), clock=self.clock,
                                   network_ok=lambda: network.dns_ready(resolve=self.net.resolve))

    def _tick(self, quotes=True):
        with patch("services.universe.load_universe", side_effect=self.net.load_universe), \
                patch("services.universe.refresh_quotes", return_value="") as refresh, \
                patch("services.network.forget_failures") as forget:
            self.state.tick(quotes=quotes)
        return refresh.call_count, forget.call_count

    def test_retries_back_off_and_fill_the_markets_once_the_network_is_up(self):
        self._tick()                                                  # the boot's load: indices only
        self.assertEqual(self.net.loads, 1)
        status = self.state.retry_status()
        self.assertEqual((status["failures"], status["failed_parts"], status["network_down"]),
                         (1, ["KOSPI", "KOSDAQ"], True))
        self.assertEqual(status["next_retry_at"], self.clock.now + dt.timedelta(seconds=30))
        self.assertEqual(self.state.seconds_to_retry(self.clock.now), 30)
        waits = []
        for _ in range(4):                                           # still no network
            wait = self.state.seconds_to_retry(self.clock.now)
            waits.append(wait)
            self.clock.add(seconds=wait - 1)
            self.assertEqual(self._tick(quotes=False), (0, 0))       # a wake too early does nothing
            self.clock.add(seconds=1)
            self._tick(quotes=False)
        self.assertEqual(waits, [30, 60, 120, 240])
        self.assertEqual(self.net.loads, 5)
        self.assertEqual(self.state.seconds_to_retry(self.clock.now), 300)
        self.assertEqual({r.get("market") for r in self.state.rows}, {None})   # the index rows stay meanwhile

        self.net.up = True                                           # Wi-Fi and DNS come
        self.clock.add(seconds=300)
        _refresh, forgot = self._tick(quotes=False)
        self.assertEqual(forgot, 1)                                  # the remembered failures go first
        self.assertEqual({r.get("market") for r in self.state.rows}, {None, "KOSPI", "KOSDAQ"})
        self.assertEqual(self.state.error, "")
        status = self.state.retry_status()
        self.assertEqual((status["failures"], status["next_retry_at"], status["network_down"]), (0, None, False))
        self.clock.add(minutes=1)
        self.assertEqual(self._tick(), (1, 0))                       # complete: the quotes from here

    def test_a_source_failure_with_the_network_up_forgets_nothing(self):
        self.net.up = True
        with patch("services.universe.load_universe", return_value=(list(INDEX), ["KOSPI"])):
            self.state.tick()
        self.assertFalse(self.state.retry_status()["network_down"])
        self.clock.add(seconds=30)
        self.assertEqual(self._tick(quotes=False)[1], 0)             # the breakers keep a broken source aside

    def test_every_retry_changes_the_notice(self):
        self._tick()
        first = self.state.notice()
        self.assertTrue(first["status"].startswith("retry 1 "))
        self.clock.add(seconds=30)
        self._tick(quotes=False)
        second = self.state.notice()
        self.assertTrue(second["status"].startswith("retry 2 "))
        self.assertNotEqual(first, second)                           # the page hears of every try
        self.net.up = True
        self.clock.add(seconds=60)
        self._tick(quotes=False)
        self.assertEqual(self.state.notice()["status"], "")

    def test_a_first_load_with_nothing_waits_for_the_retry_too(self):
        with patch("services.universe.load_universe", return_value=([], ["Indices", "KOSPI", "KOSDAQ"])) as load:
            self.state.tick()
            self.clock.add(seconds=29)
            self.state.tick(quotes=False)
            self.assertEqual(load.call_count, 1)
            self.clock.add(seconds=1)
            self.state.tick(quotes=False)
            self.assertEqual(load.call_count, 2)
        self.assertFalse(self.state.loaded)


class TestForgetNetworkFailures(unittest.TestCase):
    def test_the_data_layers_memos_are_dropped(self):
        from data import history, listing, quotes
        from data.collectors import naver
        from data.recovery import forget_network_failures
        quotes._HEALTH["stock:naver"] = quotes.ProviderHealth()
        for _ in range(naver._DAILY_BREAKER.fails_to_skip):
            naver._DAILY_BREAKER.failed(RuntimeError("no network"))
        self.assertTrue(naver._DAILY_BREAKER.aside())
        history._EMPTY_AT["k"] = (time.monotonic(), False)
        calls = []
        with patch.object(listing, "get_stock_listing") as cached, \
                patch.object(listing, "_get_listing_with_norm") as norm:
            cached.cache_clear.side_effect = lambda: calls.append("listing")
            norm.cache_clear.side_effect = lambda: calls.append("norm")
            forget_network_failures()
        self.assertEqual(quotes._HEALTH, {})
        self.assertEqual(naver._DAILY_BREAKER.fails, 0)
        self.assertFalse(naver._DAILY_BREAKER.aside())
        self.assertEqual(history._EMPTY_AT, {})
        self.assertEqual(calls, ["listing", "norm"])


class TestServerStartsBeforeTheNetwork(unittest.TestCase):
    """The whole server: DNS comes after the start, the page and /api/health say it is
    waiting, and the markets arrive by the retries alone, long before a minute's :00."""

    def test_late_network_end_to_end(self):
        net = _Network()
        state = UniverseState(("KOSPI", "KOSDAQ"))
        state.RETRY_FIRST_S, state.RETRY_MAX_S = 0.3, 0.3
        app = create_app(state, Auth(password="pw", secret="s"), start_loop=True)
        app.state.backup_task = None

        def bring_up():
            time.sleep(0.8)
            net.up = True
        with patch.object(network, "_resolve", net.resolve), \
                patch.object(network, "DNS_WAIT_S", 0.4), patch.object(network, "DNS_POLL_S", 0.05), \
                patch("services.universe.load_universe", side_effect=net.load_universe), \
                patch("services.universe.refresh_quotes", return_value=""), \
                patch("services.universe.index_members", return_value={}), \
                patch("services.network.forget_failures") as forget, \
                patch("services.backup.DailyBackup.due", return_value=False):
            with TestClient(app) as client:
                health = client.get("/api/health").json()
                self.assertTrue(health["retry"]["waiting_for_network"])          # the start waits for DNS
                threading.Thread(target=bring_up, daemon=True).start()
                deadline = time.monotonic() + 8
                seen_retry = False
                while time.monotonic() < deadline:
                    health = client.get("/api/health").json()
                    seen_retry = seen_retry or health["retry"]["failures"] > 0
                    if health["loaded"] and not health["retry"]["failures"] and net.up and net.loads >= 2:
                        break
                    time.sleep(0.05)
                self.assertTrue(seen_retry, "the time limit passed with no network: a failed load and its retry")
                self.assertTrue(health["loaded"])
                self.assertEqual((health["error"], health["retry"]["next_retry_at"]), ("", None))
                self.assertEqual({r.get("market") for r in state.rows}, {None, "KOSPI", "KOSDAQ"})
                self.assertGreaterEqual(forget.call_count, 1)


if __name__ == "__main__":
    unittest.main()
